"""SQLite storage: one file (data/oivey.db). Doubles as the price cache so we stay under
free-tier rate limits. All timestamps are stored as UTC ISO-8601 strings."""

from __future__ import annotations

import datetime as dt
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from oivey.data.providers.base import CompanyEvent, Financials, FundamentalValue, PriceBar

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    ticker TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL, high REAL, low REAL,
    close REAL NOT NULL,
    adj_close REAL,
    volume INTEGER,
    currency TEXT,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (ticker, date)
);

-- Which date ranges we already asked a provider for. Needed because weekends and
-- holidays have no rows, so "no row" alone can't tell us whether we already looked.
CREATE TABLE IF NOT EXISTS price_fetches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    range_start TEXT NOT NULL,
    range_end TEXT NOT NULL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_price_fetches_ticker ON price_fetches(ticker);

CREATE TABLE IF NOT EXISTS fundamentals (
    ticker TEXT NOT NULL,
    field TEXT NOT NULL,
    value REAL,
    as_of TEXT NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (ticker, field, source)
);

-- Whole statement bundle per ticker as JSON (statements change quarterly; cheap to refetch).
CREATE TABLE IF NOT EXISTS financials_cache (
    ticker TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategies (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    rules_json TEXT NOT NULL,
    evidence TEXT,
    added_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scores (
    ticker TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    score REAL,
    details_json TEXT,
    computed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_scores ON scores(ticker, strategy_id, computed_at);

CREATE TABLE IF NOT EXISTS picks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    score REAL,
    red_flags_json TEXT,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'approved', 'rejected', 'waiting')),
    user_reason TEXT,
    decided_at TEXT
);

-- Decision journal: every approve / reject / wait with the user's reason.
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pick_id INTEGER NOT NULL REFERENCES picks(id),
    decision TEXT NOT NULL CHECK (decision IN ('approve', 'reject', 'wait')),
    reason TEXT NOT NULL,
    decided_at TEXT NOT NULL
);

-- Trades the user placed HIMSELF in his broker and then logged here. Source of truth for
-- holdings (positions are derived from it, average-cost method).
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    shares REAL NOT NULL CHECK (shares > 0),
    price REAL NOT NULL CHECK (price > 0),
    currency TEXT NOT NULL,
    fees REAL NOT NULL DEFAULT 0,
    traded_at TEXT NOT NULL,
    note TEXT,
    logged_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watchlist (
    ticker TEXT PRIMARY KEY,
    note TEXT,
    added_at TEXT NOT NULL
);

-- Kept from the brief's starting schema; holdings are derived from `trades` instead.
CREATE TABLE IF NOT EXISTS positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT NOT NULL,
    shares REAL NOT NULL,
    cost_per_share REAL NOT NULL,
    currency TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    closed_at TEXT
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticker TEXT,
    trigger TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_via TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT,
    scope TEXT NOT NULL CHECK (scope IN ('world', 'market', 'company')),
    ticker TEXT,
    source TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- "this once-a-day/once-an-hour check already ran" markers for the watcher
CREATE TABLE IF NOT EXISTS watcher_marks (
    key TEXT PRIMARY KEY,
    at TEXT NOT NULL
);
"""


def _iso(ts: dt.datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(dt.timezone.utc).isoformat()


def _parse_ts(s: str) -> dt.datetime:
    ts = dt.datetime.fromisoformat(s)
    return ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # timeout: the watcher and dashboard may hit the file at the same time.
        # check_same_thread=False: the MCP server runs tools in worker threads. Callers must
        # serialize access (the server holds one lock around every data call).
        self.conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after a DB was first created (idempotent)."""
        for table, col, decl in [
            ("picks", "details_json", "TEXT"),
            ("picks", "wait_until", "TEXT"),
            ("alerts", "dedupe_key", "TEXT"),
            ("alerts", "sent_at", "TEXT"),
            ("alerts", "last_error", "TEXT"),
        ]:
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
        # One alert per situation: the watcher runs every 5 minutes and must not repeat itself.
        self.conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS alerts_dedupe ON alerts(dedupe_key)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS events_lookup ON events(scope, ticker, date)")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---------------------------------------------------------------- prices
    def upsert_prices(self, bars: Iterable[PriceBar]) -> int:
        rows = [
            (
                b.ticker, b.date.isoformat(), b.open, b.high, b.low, b.close, b.adj_close,
                b.volume, b.currency, b.source, _iso(b.fetched_at),
            )
            for b in bars
        ]
        with self.conn:
            self.conn.executemany(
                """INSERT INTO prices (ticker, date, open, high, low, close, adj_close, volume,
                                       currency, source, fetched_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(ticker, date) DO UPDATE SET
                     open=excluded.open, high=excluded.high, low=excluded.low,
                     close=excluded.close, adj_close=excluded.adj_close, volume=excluded.volume,
                     currency=excluded.currency, source=excluded.source,
                     fetched_at=excluded.fetched_at""",
                rows,
            )
        return len(rows)

    def get_prices(self, ticker: str, start: dt.date, end: dt.date) -> list[PriceBar]:
        cur = self.conn.execute(
            "SELECT * FROM prices WHERE ticker=? AND date BETWEEN ? AND ? ORDER BY date",
            (ticker, start.isoformat(), end.isoformat()),
        )
        return [
            PriceBar(
                ticker=r["ticker"],
                date=dt.date.fromisoformat(r["date"]),
                open=r["open"], high=r["high"], low=r["low"], close=r["close"],
                adj_close=r["adj_close"], volume=r["volume"], currency=r["currency"],
                source=r["source"], fetched_at=_parse_ts(r["fetched_at"]),
            )
            for r in cur
        ]

    def record_fetch(
        self, ticker: str, start: dt.date, end: dt.date, source: str, fetched_at: dt.datetime
    ) -> None:
        with self.conn:
            # Older fetches fully inside this one are now redundant -> keep the table small.
            self.conn.execute(
                "DELETE FROM price_fetches WHERE ticker=? AND range_start>=? AND range_end<=? "
                "AND fetched_at<=?",
                (ticker, start.isoformat(), end.isoformat(), _iso(fetched_at)),
            )
            self.conn.execute(
                "INSERT INTO price_fetches (ticker, range_start, range_end, source, fetched_at) "
                "VALUES (?,?,?,?,?)",
                (ticker, start.isoformat(), end.isoformat(), source, _iso(fetched_at)),
            )

    def get_fetches(self, ticker: str) -> list[tuple[dt.date, dt.date, dt.datetime]]:
        cur = self.conn.execute(
            "SELECT range_start, range_end, fetched_at FROM price_fetches WHERE ticker=?", (ticker,)
        )
        return [
            (dt.date.fromisoformat(r[0]), dt.date.fromisoformat(r[1]), _parse_ts(r[2])) for r in cur
        ]

    # ---------------------------------------------------------- fundamentals
    def replace_fundamentals(self, ticker: str, source: str, values: Iterable[FundamentalValue]) -> None:
        """Swap a ticker's fundamentals from one source for a fresh set (drops fields that vanished)."""
        values = list(values)
        with self.conn:
            self.conn.execute("DELETE FROM fundamentals WHERE ticker=? AND source=?", (ticker, source))
            self.conn.executemany(
                """INSERT INTO fundamentals (ticker, field, value, as_of, source) VALUES (?,?,?,?,?)
                   ON CONFLICT(ticker, field, source) DO UPDATE SET
                     value=excluded.value, as_of=excluded.as_of""",
                [(v.ticker, v.field, v.value, _iso(v.as_of), v.source) for v in values],
            )

    def get_fundamentals(self, ticker: str) -> list[FundamentalValue]:
        cur = self.conn.execute(
            "SELECT * FROM fundamentals WHERE ticker=? ORDER BY field", (ticker,)
        )
        return [
            FundamentalValue(
                ticker=r["ticker"], field=r["field"], value=r["value"],
                as_of=_parse_ts(r["as_of"]), source=r["source"],
            )
            for r in cur
        ]

    # ------------------------------------------------------------ financials
    def put_financials(self, fin: Financials) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO financials_cache (ticker, payload_json, source, fetched_at) VALUES (?,?,?,?) "
                "ON CONFLICT(ticker) DO UPDATE SET payload_json=excluded.payload_json, "
                "source=excluded.source, fetched_at=excluded.fetched_at",
                (fin.ticker, fin.model_dump_json(), fin.source, _iso(fin.fetched_at)),
            )

    def get_financials(self, ticker: str) -> Financials | None:
        row = self.conn.execute(
            "SELECT payload_json FROM financials_cache WHERE ticker=?", (ticker,)
        ).fetchone()
        return Financials.model_validate_json(row[0]) if row else None

    # -------------------------------------------------------------- settings
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )

    # ---------------------------------------------------------------- alerts
    def add_alert(self, key: str, ticker: str | None, trigger: str, message: str, now: dt.datetime) -> bool:
        """Queue an alert; False if one with the same dedupe key already exists (sent or not)."""
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO alerts (dedupe_key, ticker, trigger, message, created_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(dedupe_key) DO NOTHING",
                (key, ticker, trigger, message, _iso(now)),
            )
        return cur.rowcount == 1

    def alert_exists(self, key: str) -> bool:
        return self.conn.execute("SELECT 1 FROM alerts WHERE dedupe_key=?", (key,)).fetchone() is not None

    def pending_alerts(self) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM alerts WHERE sent_via IS NULL ORDER BY id")]

    def mark_alert(self, alert_id: int, sent_via: str | None, now: dt.datetime, error: str | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE alerts SET sent_via=?, sent_at=?, last_error=? WHERE id=?",
                (sent_via, _iso(now) if sent_via else None, error, alert_id),
            )

    def recent_alerts(self, limit: int = 20) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (limit,))]

    def alerts_since(self, since: dt.datetime) -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM alerts WHERE created_at >= ? ORDER BY id", (_iso(since),))]

    # ----------------------------------------------------------- watcher marks
    def has_mark(self, key: str) -> bool:
        return self.conn.execute("SELECT 1 FROM watcher_marks WHERE key=?", (key,)).fetchone() is not None

    def set_mark(self, key: str, now: dt.datetime) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO watcher_marks (key, at) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET at=excluded.at",
                (key, _iso(now)),
            )

    def get_mark(self, key: str) -> dt.datetime | None:
        r = self.conn.execute("SELECT at FROM watcher_marks WHERE key=?", (key,)).fetchone()
        return _parse_ts(r[0]) if r else None

    # ------------------------------------------------------------------ events
    def replace_company_events(self, ticker: str, events: Iterable[CompanyEvent]) -> None:
        """Company events are re-fetched whole, so replace them in one transaction.
        source column holds 'yahoo:earnings_dates@<fetched_at>' so the timestamp survives."""
        with self.conn:
            self.conn.execute("DELETE FROM events WHERE scope='company' AND ticker=?", (ticker,))
            self.conn.executemany(
                "INSERT INTO events (date, title, category, scope, ticker, source) VALUES (?,?,?,?,?,?)",
                [(e.date.isoformat(), e.title, e.kind, "company", ticker, f"{e.source}@{_iso(e.fetched_at)}")
                 for e in events],
            )

    def get_company_events(self, ticker: str) -> list[CompanyEvent]:
        out = []
        for r in self.conn.execute(
            "SELECT date, title, category, source FROM events WHERE scope='company' AND ticker=? ORDER BY date",
            (ticker,),
        ):
            src, _, fetched = (r["source"] or "").partition("@")
            out.append(CompanyEvent(
                ticker=ticker, date=dt.date.fromisoformat(r["date"]), kind=r["category"] or "",
                title=r["title"], source=src or "unknown",
                fetched_at=_parse_ts(fetched) if fetched else dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc),
            ))
        return out

    def replace_world_events(self, rows: Iterable[tuple[dt.date, str, str, str]]) -> None:
        """(date, title, category, source) from data/events.yaml - the file is the truth."""
        with self.conn:
            self.conn.execute("DELETE FROM events WHERE scope='world'")
            self.conn.executemany(
                "INSERT INTO events (date, title, category, scope, ticker, source) VALUES (?,?,?,'world',NULL,?)",
                [(d.isoformat(), t, c, s) for d, t, c, s in rows],
            )
