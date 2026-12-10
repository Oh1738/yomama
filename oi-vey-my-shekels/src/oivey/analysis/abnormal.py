"""Unusual moves: abnormal return = stock return - index return.

A day is flagged when |abnormal| >= 3x the stock's normal daily swing (standard deviation
of its daily returns over the previous ~year, not counting the day itself). A week is
flagged the same way with the swing scaled by sqrt(trading days in the week), and only
when none of its days was already flagged - it catches slow slides that no single day
shows.

Pure functions over bars: no network, testable offline.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import deque
from typing import Literal

from pydantic import BaseModel

from oivey.data.providers.base import PriceBar

THRESHOLD = 3.0          # x normal swing
NORMAL_WINDOW = 250      # ~1 trading year
MIN_WINDOW = 60          # need at least ~3 months of history to know what "normal" is
MAX_GAP_DAYS = 10        # a longer hole between closes is missing data, not one move
MARKET_MOVE = 2.0        # index moved >= 2x its own normal swing -> "market moved too"


class Move(BaseModel):
    date: dt.date                     # the day (for a week: its last trading day)
    period: Literal["day", "week"]
    from_date: dt.date                # previous close the return is measured from
    stock_return: float
    index_return: float
    abnormal: float                   # stock - index
    normal_swing: float | None        # stock's normal swing for this period length
    index_swing: float | None         # index's normal swing, same length
    sigmas: float | None              # |abnormal| / normal_swing
    flagged: bool

    @property
    def direction(self) -> str:
        return "up" if self.abnormal > 0 else "down"

    @property
    def market_moved_too(self) -> bool:
        return bool(self.index_swing) and abs(self.index_return) >= MARKET_MOVE * self.index_swing

    def line(self, index_name: str) -> str:
        span = f"{self.date}" if self.period == "day" else f"week {self.from_date}..{self.date}"
        sig = f", {self.sigmas:.1f}x its normal {self.period} swing" if self.sigmas is not None else ""
        return (f"{span}: stock {self.stock_return * 100:+.1f}%, {index_name} {self.index_return * 100:+.1f}% "
                f"-> {self.abnormal * 100:+.1f} pts vs the index{sig}")


class _Rolling:
    """Running sample stdev over the last `n` values (O(1) per step)."""

    def __init__(self, n: int) -> None:
        self.n, self.q, self.s, self.ss = n, deque(), 0.0, 0.0

    def std(self) -> float | None:
        k = len(self.q)
        if k < MIN_WINDOW:
            return None
        var = (self.ss - self.s * self.s / k) / (k - 1)
        return math.sqrt(var) if var > 0 else None

    def push(self, x: float) -> None:
        self.q.append(x)
        self.s += x
        self.ss += x * x
        if len(self.q) > self.n:
            old = self.q.popleft()
            self.s -= old
            self.ss -= old * old


def aligned_daily(bars: list[PriceBar], bench_bars: list[PriceBar]) -> list[tuple[dt.date, dt.date, float, float]]:
    """(date, previous date, stock return, index return) on days both traded."""
    s = {b.date: b.close for b in bars if b.close > 0}
    i = {b.date: b.close for b in bench_bars if b.close > 0}
    days = sorted(set(s) & set(i))
    out = []
    for prev, cur in zip(days, days[1:]):
        if (cur - prev).days > MAX_GAP_DAYS:
            continue
        out.append((cur, prev, s[cur] / s[prev] - 1, i[cur] / i[prev] - 1))
    return out


def daily_moves(bars: list[PriceBar], bench_bars: list[PriceBar], threshold: float = THRESHOLD) -> list[Move]:
    """Every aligned day with its stats; .flagged marks the unusual ones."""
    roll_s, roll_i = _Rolling(NORMAL_WINDOW), _Rolling(NORMAL_WINDOW)
    out: list[Move] = []
    for day, prev, rs, ri in aligned_daily(bars, bench_bars):
        sd, si = roll_s.std(), roll_i.std()
        ab = rs - ri
        sig = abs(ab) / sd if sd else None
        out.append(Move(date=day, period="day", from_date=prev, stock_return=rs, index_return=ri, abnormal=ab,
                        normal_swing=sd, index_swing=si, sigmas=sig, flagged=sig is not None and sig >= threshold))
        roll_s.push(rs)
        roll_i.push(ri)
    return out


def weekly_moves(days: list[Move], threshold: float = THRESHOLD) -> list[Move]:
    """Compound each ISO week; flag only weeks with no flagged day inside."""
    weeks: dict[tuple[int, int], list[Move]] = {}
    for m in days:
        weeks.setdefault(m.date.isocalendar()[:2], []).append(m)
    out: list[Move] = []
    for group in weeks.values():
        rs = math.prod(1 + m.stock_return for m in group) - 1
        ri = math.prod(1 + m.index_return for m in group) - 1
        first = group[0]
        k = math.sqrt(len(group))
        sd = first.normal_swing * k if first.normal_swing else None
        si = first.index_swing * k if first.index_swing else None
        ab = rs - ri
        sig = abs(ab) / sd if sd else None
        flagged = sig is not None and sig >= threshold and not any(m.flagged for m in group)
        out.append(Move(date=group[-1].date, period="week", from_date=first.from_date, stock_return=rs,
                        index_return=ri, abnormal=ab, normal_swing=sd, index_swing=si, sigmas=sig, flagged=flagged))
    return out


def find_abnormal_moves(
    bars: list[PriceBar], bench_bars: list[PriceBar], start: dt.date | None = None,
    end: dt.date | None = None, threshold: float = THRESHOLD,
) -> list[Move]:
    """Flagged days + flagged weeks in [start, end], oldest first.

    Pass bars from ~1 year before `start` so the first days have a "normal" to compare with.
    """
    days = daily_moves(bars, bench_bars, threshold)
    flagged = [m for m in days if m.flagged] + [w for w in weekly_moves(days, threshold) if w.flagged]
    flagged = [m for m in flagged if (start is None or m.date >= start) and (end is None or m.date <= end)]
    return sorted(flagged, key=lambda m: (m.date, m.period))


def move_on(bars: list[PriceBar], bench_bars: list[PriceBar], day: dt.date, threshold: float = THRESHOLD) -> Move | None:
    """The day's move (flagged or not); if `day` had no trading, the next trading day within 5 days."""
    for m in daily_moves(bars, bench_bars, threshold):
        if day <= m.date <= day + dt.timedelta(days=5):
            return m
    return None
