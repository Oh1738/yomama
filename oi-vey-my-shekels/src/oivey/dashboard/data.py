"""Everything the dashboard shows, as plain JSON-ready dicts. No HTML here.

Each section is built on its own: if one fails (Yahoo down, odd data), the rest still shows and
the failure is listed under "problems" so the page can say so instead of showing stale numbers
as if they were fine. Every number carries its source + timestamp (hard rule 3).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from collections.abc import Callable

from oivey import market_hours as mh
from oivey.analysis.explain import DISCLAIMER as OVERLAP_DISCLAIMER
from oivey.analysis.explain import chart_data
from oivey.data.providers.base import ProviderError, utcnow
from oivey.data.service import MarketData, normalize_ticker
from oivey.data.store import Store
from oivey.journal import (
    SETTINGS, JournalError, Pick, core_tickers, decision_history, get_setting, list_picks, stop_prices, watchlist,
)
from oivey.money_health.gate import GateResult, gate_status, load_answers
from oivey.money_health.scoreboard import scoreboard
from oivey.portfolio import PortfolioView, portfolio_view
from oivey.strategies.cards import ALL_CARDS
from oivey.watcher import LAST_RUN_MARK

from .series import portfolio_series

log = logging.getLogger("oivey.dashboard")

NOT_ADVICE = ("Research and discipline tool - not financial advice. It never trades: you place every order "
              "yourself in your broker. Free data is delayed ~15-20 min and can be wrong.")
WATCH_EVERY = dt.timedelta(minutes=5)
MARKET_LABEL = {"TASE": "TASE", "US": "NYSE"}
ALERT_TONE = {"stop_loss": "red", "score_drop": "red", "red_flag": "red", "move": "amber", "cap": "amber",
              "earnings": "blue", "news": "blue", "summary": "muted", "test": "muted"}


def _iso(ts: dt.datetime | None) -> str | None:
    return ts.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z") if ts else None


def _safe(name: str, fn: Callable[[], object], problems: list[str], default=None):
    try:
        return fn()
    except (ProviderError, JournalError, ValueError, KeyError, ZeroDivisionError) as exc:
        log.warning("dashboard section %s failed: %s", name, exc)
        problems.append(f"{name}: {exc}")
        return default


# ------------------------------------------------------------------ header
def header(store: Store, now: dt.datetime) -> dict:
    markets, opens = [], []
    for m in mh.MARKETS:
        s = mh.todays_session(m, now)
        if s and s.open <= now <= s.close:
            state, text = "open", f"until {s.close:%H:%M} {s.close.tzname()}"
        elif s and now < s.open:
            state, text = "pre", f"opens {s.open:%H:%M} {s.open.tzname()}"
            opens.append(s.open)
        else:
            state, text = "closed", (f"closed {s.close:%H:%M} {s.close.tzname()}" if s else "no session today")
        if state != "pre":
            nd = mh.next_session_day(m, mh.local_today(m, now) + dt.timedelta(days=1))
            ns = mh.session_on(m, nd)
            if ns:
                opens.append(ns.open)
        markets.append({"market": m, "label": MARKET_LABEL.get(m, m), "state": state, "text": text})
    last = store.get_mark(LAST_RUN_MARK)
    any_open = any(x["state"] == "open" for x in markets)
    running = last is not None and now - last <= 3 * WATCH_EVERY
    if any_open and running:
        nxt, nxt_text = last + WATCH_EVERY, None
    elif any_open:
        nxt, nxt_text = None, "watcher not running? (no check in the last 15 min)"
    else:
        nxt = min(opens) if opens else None
        nxt_text = "at the next market open" if nxt else None
    return {"markets": markets, "status_line": mh.status_line(now), "watcher_last": _iso(last),
            "watcher_next": _iso(nxt), "watcher_next_text": nxt_text, "now": _iso(now)}


# ------------------------------------------------------------ money health
def _tone(status: str) -> str:
    return {"ok": "green", "warn": "amber", "fail": "red", "missing": "amber"}[status]


def money_health(store: Store, gate: GateResult, view: PortfolioView | None) -> dict:
    chips = [{"label": "MONEY HEALTH", "value": gate.status, "tone": "green" if gate.passed else "red",
              "detail": "Checks from Investor.gov / Israeli official sources - see oivey_money_health 'sources'."}]
    chips += [{"label": c.label, "value": c.detail, "tone": _tone(c.status), "detail": c.source} for c in gate.checks]
    core = set(core_tickers(store))
    elsewhere = load_answers(store).core_elsewhere or 0.0
    sat_max = float(get_setting(store, "satellite_max_pct"))
    if view and view.total_value_ils is not None:
        sat = sum(h.value_ils or 0 for h in view.holdings if h.ticker not in core)
        total = view.total_value_ils + elsewhere
        if total > 0:
            sat_pct = 100 * sat / total
            chips.append({"label": "CORE / SATELLITE", "value": f"{100 - sat_pct:.0f} / {sat_pct:.0f}",
                          "tone": "red" if sat_pct > sat_max else "text",
                          "detail": f"single stocks are {sat_pct:.1f}% of your investments (your limit {sat_max:g}%). "
                                    "Core = index funds elsewhere + tickers you marked core."})
    chips.append({"label": "MAX PER STOCK", "value": f"{float(get_setting(store, 'max_position_pct')):g}%",
                  "tone": "text", "detail": "your per-stock cap (setting max_position_pct)"})
    return {"status": gate.status, "passed": gate.passed, "chips": chips, "fixes": gate.fixes(),
            "answers_updated": _iso(gate.answers_updated)}


# ---------------------------------------------------------------- holdings
def latest_score(store: Store, ticker: str) -> dict | None:
    r = store.conn.execute(
        "SELECT score, details_json, computed_at FROM scores WHERE ticker=? AND strategy_id='overall' "
        "ORDER BY computed_at DESC LIMIT 1", (ticker,)).fetchone()
    if r is None:
        return None
    d = json.loads(r["details_json"] or "{}")
    return {"score": r["score"], "passes": d.get("passes", []), "computed_at": r["computed_at"],
            "method": d.get("method", "cards-v1")}


def holdings(store: Store, view: PortfolioView) -> dict:
    rows = []
    order = sorted(view.holdings, key=lambda h: (h.core, -(h.weight_pct or 0), h.ticker))  # picks first, core last
    for h in order:
        sc = None if h.core else latest_score(store, h.ticker)
        rows.append({
            "ticker": h.ticker, "shares": h.shares, "currency": h.currency, "avg_cost": h.avg_cost,
            "last_price": h.last_price, "price_date": h.price_date.isoformat() if h.price_date else None,
            "price_source": h.price_source, "value_ils": h.value_ils, "weight_pct": h.weight_pct,
            "over_cap": h.over_cap, "near_cap": bool(h.weight_pct and not h.over_cap and not h.core
                                                     and h.weight_pct >= 0.9 * view.cap_pct),
            "pl_pct": h.unrealized_pct, "since_buy": h.since_buy_return, "benchmark": h.benchmark,
            "benchmark_since_buy": h.benchmark_since_buy,
            "vs_index": (h.since_buy_return - h.benchmark_since_buy
                         if h.since_buy_return is not None and h.benchmark_since_buy is not None else None),
            "core": h.core, "score": sc["score"] if sc else None,
            "score_at": sc["computed_at"] if sc else None,
            "strategy": "core (index)" if h.core else (", ".join(sc["passes"]) if sc and sc["passes"] else None),
        })
    return {"rows": rows, "total_ils": view.total_value_ils, "usd_ils": view.usd_ils, "fx_source": view.fx_source,
            "cap_pct": view.cap_pct, "notes": view.notes}


# ------------------------------------------------------------------- picks
def pick_card(p: Pick, now: dt.datetime, total_ils: float | None, sat_room_ils: float | None) -> dict:
    d = p.details
    crisis = d.get("crisis")
    cap = float(d.get("max_position_pct", 8))
    size = None
    if total_ils:
        size = cap / 100 * total_ils
        if sat_room_ils is not None:
            size = max(0.0, min(size, sat_room_ils))
    waiting = p.status == "waiting" and p.wait_until is not None and now < p.wait_until
    flags = p.red_flags.get("flags", [])
    return {
        "id": p.id, "ticker": p.ticker, "status": p.status, "score": p.score,
        "created_at": _iso(p.created_at), "decided_at": _iso(p.decided_at), "wait_until": _iso(p.wait_until),
        "can_approve": p.status in ("pending", "waiting") and not waiting,
        "can_decide": p.status in ("pending", "waiting"),
        "price": d.get("price"), "currency": d.get("currency"), "price_source": d.get("price_source"),
        "as_of": d.get("as_of"), "verdict": d.get("verdict"), "passes": d.get("passes", []),
        "cards": d.get("cards", []),
        "flags": [{"severity": f.get("severity"), "title": f.get("title"), "detail": f.get("detail"),
                   "source": f.get("source")} for f in flags],
        "flags_checked": p.red_flags.get("checked", []), "flags_not_checked": p.red_flags.get("not_checked", []),
        "crisis": crisis,
        "crisis_note": (None if crisis and crisis.get("lines") else
                        "no crisis could be measured for this stock" if "crisis" in d else
                        "not stored with this pick (made before crisis cards existed)"),
        "max_position_pct": cap, "suggested_ils": size,
        "user_reason": p.user_reason,
    }


def satellite_room(store: Store, view: PortfolioView | None) -> tuple[float | None, float | None]:
    """(total investments ILS incl. core elsewhere, ILS still free under the satellite limit)."""
    if view is None or view.total_value_ils is None:
        elsewhere = load_answers(store).core_elsewhere
        return (elsewhere, None) if elsewhere else (None, None)
    core = set(core_tickers(store))
    total = view.total_value_ils + (load_answers(store).core_elsewhere or 0.0)
    sat = sum(h.value_ils or 0 for h in view.holdings if h.ticker not in core)
    return total, max(0.0, float(get_setting(store, "satellite_max_pct")) / 100 * total - sat)


def approval(store: Store, gate: GateResult, view: PortfolioView | None, now: dt.datetime) -> dict:
    if not gate.passed:
        return {"hidden": True, "status": gate.status, "fixes": gate.fixes(), "picks": []}
    total, room = satellite_room(store, view)
    return {"hidden": False, "picks": [pick_card(p, now, total, room) for p in list_picks(store, "open")]}


def picks_page(md: MarketData, now: dt.datetime | None = None) -> dict:
    now = now or utcnow()
    store = md.store
    problems: list[str] = []
    gate = gate_status(store)
    view = _safe("portfolio", lambda: portfolio_view(md, store, now=now), problems)
    total, room = satellite_room(store, view)
    decided = []
    for p in list_picks(store, "all"):
        if p.status in ("approved", "rejected"):
            card = pick_card(p, now, total, room)
            card["history"] = decision_history(store, p.id)
            decided.append(card)
    return {"open": approval(store, gate, view, now), "decided": decided, "problems": problems}


# ------------------------------------------------------------------- alerts
def alerts(store: Store, limit: int = 8) -> list[dict]:
    return [{"id": a["id"], "ticker": a["ticker"], "trigger": a["trigger"], "message": a["message"],
             "created_at": a["created_at"], "sent_via": a["sent_via"], "sent_at": a.get("sent_at"),
             "error": a.get("last_error"), "tone": ALERT_TONE.get(a["trigger"], "muted")}
            for a in store.recent_alerts(limit)]


def scoreboard_data(md: MarketData, now: dt.datetime) -> dict:
    sb = scoreboard(md, now=now)
    return {"line": sb.line(), "rows": [r.model_dump(mode="json") for r in sb.rows],
            "approved_avg_excess": sb.approved_avg_excess, "rejected_avg_excess": sb.rejected_avg_excess,
            "all_avg_excess": sb.all_avg_excess, "gut_edge": sb.gut_edge,
            "per_card": {k: {"n": n, "avg_excess": x} for k, (n, x) in sb.per_card.items()},
            "as_of": sb.as_of.isoformat(), "notes": sb.notes}


# -------------------------------------------------------------- dashboards
def dash(md: MarketData, now: dt.datetime | None = None, days: int = 365) -> dict:
    now = now or utcnow()
    store = md.store
    problems: list[str] = []
    gate = gate_status(store)
    view = _safe("portfolio", lambda: portfolio_view(md, store, now=now), problems)
    series = _safe("chart", lambda: portfolio_series(md, store, now=now, days=days), problems)
    sb = _safe("scoreboard", lambda: scoreboard_data(md, now), problems)
    return {
        "header": header(store, now),
        "money_health": money_health(store, gate, view),
        "series": ({"points": [p.model_dump(mode="json") for p in series.points],
                    "markers": [m.model_dump(mode="json") for m in series.markers],
                    "summary": series.summary(), "sources": series.sources, "notes": series.notes,
                    "start": series.start.isoformat() if series.start else None} if series else None),
        "holdings": holdings(store, view) if view else None,
        "approval": approval(store, gate, view, now),
        "alerts": alerts(store),
        "scoreboard": {"line": sb["line"]} if sb else None,
        "problems": problems,
        "disclaimer": NOT_ADVICE,
        "overlap_note": OVERLAP_DISCLAIMER,
    }


def stock_chart(md: MarketData, ticker: str, years: int = 1, now: dt.datetime | None = None) -> dict:
    cd = chart_data(md, normalize_ticker(ticker), years=years, now=now)
    return {
        "ticker": cd.ticker, "benchmark": cd.benchmark, "currency": cd.currency, "source": cd.source,
        "points": [{"date": p.date.isoformat(), "close": p.close, "index": p.index_rebased} for p in cd.points],
        "moves": [{"date": em.move.date.isoformat(), "period": em.move.period,
                   "stock_return": em.move.stock_return, "index_return": em.move.index_return,
                   "abnormal": em.move.abnormal, "sigmas": em.move.sigmas,
                   "overlaps": [{"kind": o.kind, "title": o.title, "source": o.source, "label": o.label}
                                for o in em.overlaps]} for em in cd.abnormal_moves],
        "markers": [m.model_dump(mode="json") for m in cd.markers],
        "crisis_bands": [b.model_dump(mode="json") for b in cd.crisis_bands],
        "notes": cd.notes, "disclaimer": cd.disclaimer,
    }


def watcher_page(md: MarketData, now: dt.datetime | None = None) -> dict:
    now = now or utcnow()
    store = md.store
    settings = [{"key": k, "value": get_setting(store, k), "default": s.default, "help": s.help}
                for k, s in SETTINGS.items()]
    return {"header": header(store, now), "alerts": alerts(store, 50), "watchlist": watchlist(store),
            "settings": settings, "core_tickers": core_tickers(store),
            "stops": [{"ticker": t, "price": p} for t, p in sorted(stop_prices(store).items())]}


def strategies_page(md: MarketData, now: dt.datetime | None = None) -> dict:
    problems: list[str] = []
    sb = _safe("scoreboard", lambda: scoreboard_data(md, now or utcnow()), problems)
    live = sb["per_card"] if sb else {}
    return {"cards": [{
        "id": c.id, "name": c.name, "source_book": c.source_book, "core_idea": c.core_idea,
        "rules": [r.label for r in c.rules], "pass_score": c.pass_score,
        "evidence_strength": c.evidence_strength,
        "evidence": [e.model_dump() for e in c.evidence], "when_it_fails": c.when_it_fails,
        "adaptations": c.adaptations, "live": live.get(c.name),
    } for c in ALL_CARDS], "problems": problems,
        "benchmark_note": "Every card is measured against just holding the index (TA-125 / S&P 500)."}
