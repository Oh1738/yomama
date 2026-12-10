"""Small helpers over date-sorted daily bars."""

from __future__ import annotations

import bisect
import datetime as dt
import math

from oivey.data.providers.base import PriceBar

# A "close on date X" may come from up to this many days earlier (weekends, holidays).
MAX_GAP_DAYS = 7


def bar_on_or_before(bars: list[PriceBar], day: dt.date, max_gap: int = MAX_GAP_DAYS) -> PriceBar | None:
    dates = [b.date for b in bars]
    i = bisect.bisect_right(dates, day) - 1
    if i < 0:
        return None
    bar = bars[i]
    return bar if (day - bar.date).days <= max_gap else None


def ret_between(bars: list[PriceBar], start: dt.date, end: dt.date) -> float | None:
    a, b = bar_on_or_before(bars, start), bar_on_or_before(bars, end)
    if a is None or b is None or a.close <= 0 or a.date >= b.date:
        return None
    return b.close / a.close - 1


def daily_returns(bars: list[PriceBar]) -> dict[dt.date, float]:
    out: dict[dt.date, float] = {}
    for prev, cur in zip(bars, bars[1:]):
        if prev.close > 0 and cur.close > 0:
            out[cur.date] = math.log(cur.close / prev.close)
    return out


def annualized_vol(returns: list[float]) -> float | None:
    n = len(returns)
    if n < 60:
        return None
    mean = sum(returns) / n
    var = sum((r - mean) ** 2 for r in returns) / (n - 1)
    return math.sqrt(var) * math.sqrt(252)


def beta(stock: dict[dt.date, float], bench: dict[dt.date, float]) -> float | None:
    days = sorted(set(stock) & set(bench))
    if len(days) < 60:
        return None
    xs = [bench[d] for d in days]
    ys = [stock[d] for d in days]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    var = sum((x - mx) ** 2 for x in xs)
    return cov / var if var > 0 else None


def sma(bars: list[PriceBar], n: int) -> float | None:
    if len(bars) < n:
        return None
    return sum(b.close for b in bars[-n:]) / n
