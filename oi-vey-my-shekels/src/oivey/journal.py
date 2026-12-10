"""Picks, the approval decision journal, and the watchlist.

Hard rules: nothing enters the portfolio without an explicit user action, and the app never
trades. "Approve" only records the decision - the user buys in his own broker, then logs the
trade with portfolio.log_trade.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Literal

from pydantic import BaseModel

from oivey.data.providers.base import utcnow
from oivey.data.store import Store, _iso, _parse_ts

WAIT = dt.timedelta(hours=24)


class JournalError(ValueError):
    """User-facing: the message says what to do."""


class SettingSpec(BaseModel):
    default: str
    low: float
    high: float
    help: str


# The knobs the user can turn (via oivey_settings or `oivey-watch --set key=value`).
SETTINGS: dict[str, SettingSpec] = {
    "max_position_pct": SettingSpec(default="8", low=0.5, high=100,
        help="Per-stock cap, % of your portfolio. The watcher warns near (90% of it) and over it."),
    "move_alert_pct": SettingSpec(default="5", low=0.5, high=50,
        help="Alert when a stock moves more than this % today (again at 2x, 3x...)."),
    "stop_loss_pct": SettingSpec(default="15", low=0, high=90,
        help="Default stop-loss: alert when a holding is this % below your average cost. 0 = off."),
    "score_drop_points": SettingSpec(default="10", low=1, high=100,
        help="Alert when a stock's overall strategy score falls this many points since the last check."),
    # ---- step 6: guardrails + behavior guard
    "satellite_max_pct": SettingSpec(default="20", low=0, high=50,
        help="Core/satellite: single stocks (app picks) at most this % of your investments; the rest in index funds."),
    "spike_pct": SettingSpec(default="10", low=2, high=50,
        help="Behavior guard: approving a buy after a rise this big in 5 trading days (or a sell after a fall) forces a 24h wait."),
    "fee_pct_tase": SettingSpec(default="0.1", low=0, high=5,
        help="Your broker's fee on TASE trades, % of the trade. Placeholder until you set yours."),
    "fee_min_tase": SettingSpec(default="0", low=0, high=500,
        help="Your broker's minimum fee per TASE trade, ILS. Placeholder until you set yours."),
    "fee_pct_us": SettingSpec(default="0.1", low=0, high=5,
        help="Your broker's fee on US trades, % of the trade. Placeholder until you set yours."),
    "fee_min_us": SettingSpec(default="0", low=0, high=100,
        help="Your broker's minimum fee per US trade, USD. Placeholder until you set yours."),
    "fx_spread_pct": SettingSpec(default="0.3", low=0, high=5,
        help="Cost of converting ILS<->USD at your bank/broker, % (spread + commission). Placeholder until you set yours."),
}
FEE_KEYS = ("fee_pct_tase", "fee_min_tase", "fee_pct_us", "fee_min_us", "fx_spread_pct")
CORE_KEY = "core_tickers"  # comma list of tickers you hold as index funds (core), e.g. "SPY, TCH-F1.TA"
DEFAULT_SETTINGS = {k: v.default for k, v in SETTINGS.items()}
STOP_PREFIX = "stop_loss:"  # per-stock stop price, e.g. stop_loss:TEVA.TA = 110 (ILS)


def get_setting(store: Store, key: str) -> str:
    return store.get_setting(key, DEFAULT_SETTINGS.get(key)) or ""


def get_float_setting(store: Store, key: str) -> float:
    raw = get_setting(store, key)
    try:
        return float(raw)
    except ValueError:
        return float(SETTINGS[key].default)  # a hand-edited bad value shouldn't kill the watcher


def set_user_setting(store: Store, key: str, value: str) -> str:
    """Validate and store one setting. Returns a one-line confirmation."""
    key = key.strip()
    value = value.strip()
    if key.lower().startswith(STOP_PREFIX):
        ticker = key[len(STOP_PREFIX):].strip().upper()
        if not ticker:
            raise JournalError("Say which stock: stop_loss:TEVA.TA = 110")
        if value.lower() in ("", "off", "none", "0"):
            with store.conn:
                store.conn.execute("DELETE FROM settings WHERE key=?", (STOP_PREFIX + ticker,))
            return f"Removed the stop-loss price for {ticker} (the default % below cost still applies)."
        price = _number(value, key)
        if price <= 0:
            raise JournalError("A stop-loss price must be above 0.")
        store.set_setting(STOP_PREFIX + ticker, f"{price:g}")
        unit = "ILS (not agorot)" if ticker.endswith(".TA") else "USD"
        return f"Stop-loss for {ticker} set at {price:g} {unit}. The watcher alerts if the price falls to it - it never sells."
    if key == CORE_KEY:
        tickers = sorted({t.strip().upper() for t in value.replace(";", ",").split(",") if t.strip()})
        if any(len(t) > 20 or " " in t for t in tickers):
            raise JournalError("core_tickers is a comma list of tickers, e.g. 'SPY, IVV'.")
        store.set_setting(CORE_KEY, ",".join(tickers))
        return (f"Core (index fund) tickers: {', '.join(tickers) or 'none'}. Everything else you log counts as satellite."
                if tickers else "Cleared core tickers: every logged holding now counts as satellite.")
    spec = SETTINGS.get(key)
    if spec is None:
        known = ", ".join(SETTINGS) + f", {CORE_KEY}, {STOP_PREFIX}<TICKER>"
        raise JournalError(f"Unknown setting '{key}'. Known: {known}.")
    num = _number(value, key)
    if not spec.low <= num <= spec.high:
        raise JournalError(f"{key} must be between {spec.low:g} and {spec.high:g}.")
    store.set_setting(key, f"{num:g}")
    return f"{key} = {num:g}. {spec.help}"


def _number(value: str, key: str) -> float:
    try:
        num = float(value.replace("%", "").replace(",", ""))
    except ValueError:
        raise JournalError(f"{key} needs a number, got '{value}'.") from None
    if num != num or num in (float("inf"), float("-inf")):
        raise JournalError(f"{key} needs a real number.")
    return num


def stop_prices(store: Store) -> dict[str, float]:
    out = {}
    for r in store.conn.execute("SELECT key, value FROM settings WHERE key LIKE ?", (STOP_PREFIX + "%",)):
        try:
            out[r[0][len(STOP_PREFIX):]] = float(r[1])
        except ValueError:
            continue
    return out


def core_tickers(store: Store) -> list[str]:
    raw = store.get_setting(CORE_KEY, "") or ""
    return [t for t in raw.split(",") if t]


def fees_are_placeholders(store: Store) -> bool:
    return all(store.get_setting(k) is None for k in FEE_KEYS)


def settings_markdown(store: Store) -> str:
    lines = ["| setting | value | default | what it does |", "|---|---|---|---|"]
    for k, spec in SETTINGS.items():
        lines.append(f"| {k} | {get_setting(store, k)} | {spec.default} | {spec.help} |")
    stops = stop_prices(store)
    lines.append("")
    lines.append(f"Core (index fund) tickers: {', '.join(core_tickers(store)) or 'none set'} "
                 f"(set with {CORE_KEY} = 'SPY, IVV'; everything else counts as satellite)")
    lines.append("Per-stock stop-loss prices: " + (", ".join(f"{t} {p:g}" for t, p in sorted(stops.items())) or "none set") +
                 f" (set with {STOP_PREFIX}<TICKER> = price; prices in ILS for .TA, USD for US)")
    return "\n".join(lines)


class Pick(BaseModel):
    id: int
    ticker: str
    score: float | None
    status: Literal["pending", "approved", "rejected", "waiting"]
    created_at: dt.datetime
    decided_at: dt.datetime | None
    wait_until: dt.datetime | None
    user_reason: str | None
    details: dict
    red_flags: dict

    def to_markdown(self, now: dt.datetime | None = None) -> str:
        d, now = self.details, now or utcnow()
        lines = [f"### Pick #{self.id}: {self.ticker} - {self.status.upper()}"]
        if d.get("price") is not None:
            lines.append(f"Price when proposed: {d['price']:.2f} {d.get('currency')} ({d.get('price_source')})")
        lines.append(f"Overall score: {self.score:.0f}/100" if self.score is not None else "Overall score: n/a")
        lines.append(f"Why: passes {', '.join(d.get('passes', [])) or 'nothing'}")
        lines += [f"- {c['name']}: {c['status']} ({c['score'] if c['score'] is not None else '-'})"
                  for c in d.get("cards", [])]
        flags = self.red_flags.get("flags", [])
        lines.append("Red flags: " + ("; ".join(f"{f['severity'].upper()} {f['title']} ({f['detail']})" for f in flags) or "none"))
        crisis = d.get("crisis")
        if crisis and crisis.get("lines"):
            sc = crisis.get("score")
            lines.append(f"Crisis report card vs {crisis.get('benchmark')}"
                         + (f" ({sc:.0f}/100)" if sc is not None else "") + ":")
            lines += [f"  - {ln}" for ln in crisis["lines"]]
        elif "crisis" in d:
            lines.append("Crisis report card: no crisis could be measured for this stock.")
        else:
            lines.append("Crisis report card: not stored with this pick (made before crisis cards existed).")
        lines.append(f"Suggested size: at most {d.get('max_position_pct', 8)}% of your portfolio (per-stock cap); "
                     "app picks belong in the satellite part, most money stays in index funds.")
        if self.status == "waiting" and self.wait_until:
            left = self.wait_until - now
            lines.append(f"Cooling off until {self.wait_until:%Y-%m-%d %H:%M} UTC"
                         + (f" ({left.total_seconds() / 3600:.0f}h left)." if left.total_seconds() > 0 else " (over - you can decide now)."))
        if self.user_reason:
            lines.append(f"Your last reason: \"{self.user_reason}\"")
        if self.status in ("pending", "waiting"):
            lines.append("Decide with: APPROVE / REJECT / WAIT 24H - plus your reason. Approving does NOT buy anything.")
        return "\n".join(lines)


def _row_to_pick(r) -> Pick:
    return Pick(
        id=r["id"], ticker=r["ticker"], score=r["score"], status=r["status"],
        created_at=_parse_ts(r["created_at"]),
        decided_at=_parse_ts(r["decided_at"]) if r["decided_at"] else None,
        wait_until=_parse_ts(r["wait_until"]) if r["wait_until"] else None,
        user_reason=r["user_reason"], details=json.loads(r["details_json"] or "{}"),
        red_flags=json.loads(r["red_flags_json"] or "{}"),
    )


def get_pick(store: Store, pick_id: int) -> Pick:
    r = store.conn.execute("SELECT * FROM picks WHERE id=?", (pick_id,)).fetchone()
    if r is None:
        raise JournalError(f"No pick #{pick_id}. List picks with oivey_list_picks.")
    return _row_to_pick(r)


def list_picks(store: Store, status: str = "open") -> list[Pick]:
    if status == "open":
        rows = store.conn.execute("SELECT * FROM picks WHERE status IN ('pending','waiting') ORDER BY id DESC")
    elif status == "all":
        rows = store.conn.execute("SELECT * FROM picks ORDER BY id DESC")
    else:
        rows = store.conn.execute("SELECT * FROM picks WHERE status=? ORDER BY id DESC", (status,))
    return [_row_to_pick(r) for r in rows]


def create_pick(store: Store, analysis, now: dt.datetime | None = None) -> tuple[Pick, bool]:
    """Record a pending pick from a StockAnalysis. Returns (pick, created). Refuses unless both
    layers pass. An already-open pick for the same ticker is returned instead of a duplicate."""
    from oivey.money_health.gate import gate_block_message, gate_status  # local: gate imports nothing from here

    gate = gate_status(store)
    if not gate.passed:
        raise JournalError(gate_block_message(gate))
    if not analysis.eligible_for_pick:
        raise JournalError(f"{analysis.ticker} can't be a pick: {analysis.verdict()}")
    existing = store.conn.execute(
        "SELECT * FROM picks WHERE ticker=? AND status IN ('pending','waiting') ORDER BY id DESC LIMIT 1",
        (analysis.ticker,),
    ).fetchone()
    if existing:
        return _row_to_pick(existing), False
    now = now or utcnow()
    details = {
        "passes": analysis.passes,
        "cards": [{"id": c.card_id, "name": c.name, "status": c.status, "score": c.score} for c in analysis.cards],
        "price": analysis.price, "currency": analysis.currency, "price_source": analysis.price_source,
        "verdict": analysis.verdict(), "as_of": analysis.as_of.isoformat(),
        "crisis": ({"score": analysis.crisis.score, "benchmark": analysis.crisis.benchmark,
                    "lines": analysis.crisis.short_lines(), "source": analysis.crisis.source}
                   if getattr(analysis, "crisis", None) is not None else None),
        "max_position_pct": float(get_setting(store, "max_position_pct")),
    }
    with store.conn:
        cur = store.conn.execute(
            "INSERT INTO picks (ticker, score, red_flags_json, created_at, status, details_json) VALUES (?,?,?,?,?,?)",
            (analysis.ticker, analysis.overall_score, analysis.red_flags.model_dump_json(exclude={"headlines"}),
             _iso(now), "pending", json.dumps(details)),
        )
    return get_pick(store, cur.lastrowid), True


def decide(
    store: Store, pick_id: int, decision: Literal["approve", "reject", "wait"], reason: str,
    now: dt.datetime | None = None, guard=None,
) -> Pick:
    """Record the user's decision. `guard` (money_health.behavior.Guard for a buy) turns an
    approve right after a spike into a forced 24h wait - unless this pick already sat through
    a cooling-off that has ended."""
    now = now or utcnow()
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise JournalError("Write down WHY (a short reason). The decision journal is the point: "
                           "later the scoreboard shows whether your reasons were good.")
    pick = get_pick(store, pick_id)
    if pick.status in ("approved", "rejected"):
        raise JournalError(f"Pick #{pick_id} was already {pick.status} on {pick.decided_at:%Y-%m-%d}. "
                           "Create a new pick to look at it again.")
    if decision == "approve" and pick.status == "waiting" and pick.wait_until and now < pick.wait_until:
        raise JournalError(f"Pick #{pick_id} is cooling off until {pick.wait_until:%Y-%m-%d %H:%M} UTC. "
                           "You chose to wait - sleep on it. You can still reject now.")
    if decision == "approve":
        from oivey.money_health.gate import gate_block_message, gate_status

        gate = gate_status(store)
        if not gate.passed:
            raise JournalError(gate_block_message(gate))
    cooled = pick.status == "waiting" and pick.wait_until is not None and now >= pick.wait_until
    if decision == "approve" and guard is not None and guard.triggered and not cooled:
        decision = "wait"
        reason = f"{reason} [auto 24h cooling-off: {guard.reason}]"
    with store.conn:
        store.conn.execute(
            "INSERT INTO decisions (pick_id, decision, reason, decided_at) VALUES (?,?,?,?)",
            (pick_id, decision, reason, _iso(now)),
        )
        if decision == "wait":
            store.conn.execute(
                "UPDATE picks SET status='waiting', user_reason=?, wait_until=? WHERE id=?",
                (reason, _iso(now + WAIT), pick_id),
            )
        else:
            status = "approved" if decision == "approve" else "rejected"
            store.conn.execute(
                "UPDATE picks SET status=?, user_reason=?, decided_at=? WHERE id=?",
                (status, reason, _iso(now), pick_id),
            )
    return get_pick(store, pick_id)


def decision_history(store: Store, pick_id: int) -> list[dict]:
    return [dict(r) for r in store.conn.execute(
        "SELECT decision, reason, decided_at FROM decisions WHERE pick_id=? ORDER BY id", (pick_id,))]


# ---------------------------------------------------------------- watchlist
def watchlist(store: Store) -> list[dict]:
    return [dict(r) for r in store.conn.execute("SELECT ticker, note, added_at FROM watchlist ORDER BY ticker")]


def watch_add(store: Store, ticker: str, note: str | None = None, now: dt.datetime | None = None) -> bool:
    with store.conn:
        cur = store.conn.execute(
            "INSERT INTO watchlist (ticker, note, added_at) VALUES (?,?,?) ON CONFLICT(ticker) DO NOTHING",
            (ticker, note, _iso(now or utcnow())),
        )
    return cur.rowcount == 1


def watch_remove(store: Store, ticker: str) -> bool:
    with store.conn:
        cur = store.conn.execute("DELETE FROM watchlist WHERE ticker=?", (ticker,))
    return cur.rowcount == 1
