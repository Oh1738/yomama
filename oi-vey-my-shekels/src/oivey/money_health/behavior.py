"""Behavior guard: no buying right after a spike, no selling right after a crash.

Triggered when, for a BUY, the stock rose >= spike_pct (default 10%) over the last 5 trading
days or had an unusual up-day (step 5's 3x-normal-swing test) in its last 3 sessions - and
mirror-image for a SELL after a drop. Then a 24h cooling-off starts and the crisis report card
is shown first: how did this stock behave the last times everything fell?
The app can't stop you in your broker; it makes you look before you leap.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

from oivey.analysis.abnormal import daily_moves
from oivey.analysis.snapshot import benchmark_for
from oivey.data.providers.base import utcnow
from oivey.data.service import MarketData, normalize_ticker
from oivey.data.store import Store
from oivey.journal import get_float_setting

COOLOFF = dt.timedelta(hours=24)
LOOKBACK_SESSIONS = 5
UNUSUAL_SESSIONS = 3


class Guard(BaseModel):
    ticker: str
    side: Literal["buy", "sell"]
    triggered: bool
    reason: str
    return_5d: float | None = None
    unusual_days: list[str] = Field(default_factory=list)
    source: str | None = None


def check_move(md: MarketData, ticker: str, side: Literal["buy", "sell"], now: dt.datetime | None = None) -> Guard:
    now = now or utcnow()
    ticker = normalize_ticker(ticker)
    start = now.date() - dt.timedelta(days=420)
    bars = md.get_history(ticker, start, now.date(), now=now).bars
    if len(bars) <= LOOKBACK_SESSIONS:
        return Guard(ticker=ticker, side=side, triggered=False, reason="not enough recent prices to check")
    bench = md.get_history(benchmark_for(ticker), start, now.date(), now=now).bars
    r5 = bars[-1].close / bars[-1 - LOOKBACK_SESSIONS].close - 1
    limit = get_float_setting(md.store, "spike_pct") / 100
    want_up = side == "buy"
    recent = [m for m in daily_moves(bars, bench)[-UNUSUAL_SESSIONS:] if m.flagged and (m.abnormal > 0) == want_up]
    big = r5 >= limit if want_up else r5 <= -limit
    src = f"{bars[-1].source} closes to {bars[-1].date}, fetched {bars[-1].fetched_at:%Y-%m-%d %H:%M} UTC"
    days = [f"{m.date} {m.stock_return * 100:+.1f}% ({m.sigmas:.1f}x normal)" for m in recent]
    if not big and not recent:
        return Guard(ticker=ticker, side=side, triggered=False, return_5d=r5, source=src,
                     reason=f"no spike/crash: {r5 * 100:+.1f}% over 5 sessions")
    what = "jumped" if want_up else "dropped"
    why = [f"it {what} {r5 * 100:+.1f}% in the last 5 sessions (your limit {limit * 100:g}%)"] if big else []
    if recent:
        why.append("unusual " + ("up" if want_up else "down") + "-day(s): " + ", ".join(days))
    verb = "Buying right after a spike (FOMO)" if want_up else "Selling right after a crash (panic)"
    return Guard(ticker=ticker, side=side, triggered=True, return_5d=r5, unusual_days=days, source=src,
                 reason=f"{verb}: " + "; ".join(why) + ".")


def _key(ticker: str, side: str) -> str:
    return f"cooloff:{normalize_ticker(ticker)}:{side}"


def cooloff_until(store: Store, ticker: str, side: str, now: dt.datetime | None = None) -> dt.datetime | None:
    """End of an ACTIVE cooling-off for this stock+side, else None."""
    started = store.get_mark(_key(ticker, side))
    if started is None:
        return None
    until = started + COOLOFF
    return until if (now or utcnow()) < until else None


def start_cooloff(store: Store, ticker: str, side: str, now: dt.datetime | None = None) -> dt.datetime:
    """Start (or keep) a 24h cooling-off. Re-asking during it doesn't restart the clock."""
    now = now or utcnow()
    active = cooloff_until(store, ticker, side, now)
    if active:
        return active
    store.set_mark(_key(ticker, side), now)
    return now + COOLOFF


def cooled_off_recently(store: Store, ticker: str, side: str, now: dt.datetime | None = None, within: dt.timedelta = dt.timedelta(days=7)) -> bool:
    """A cooling-off for this stock+side finished within the last week -> don't force another."""
    now = now or utcnow()
    started = store.get_mark(_key(ticker, side))
    return started is not None and started + COOLOFF <= now <= started + COOLOFF + within
