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
DEFAULT_SETTINGS = {"max_position_pct": "8"}


class JournalError(ValueError):
    """User-facing: the message says what to do."""


def get_setting(store: Store, key: str) -> str:
    return store.get_setting(key, DEFAULT_SETTINGS.get(key)) or ""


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
        lines.append("Crisis report card: coming in build step 5.")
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
    now: dt.datetime | None = None,
) -> Pick:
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
