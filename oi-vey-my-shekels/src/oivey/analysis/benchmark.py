"""Hard rule 7: always compare against just holding the index.

Price return on both sides (no dividends on either), because Yahoo has no TA-125 total-return
series. Dividends would add roughly 1-3%/yr to both stock and index.
"""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel

from oivey.analysis.prices import ret_between
from oivey.data.providers.base import PriceBar

PERIODS: dict[str, int] = {"1m": 30, "3m": 91, "1y": 365, "3y": 1095, "5y": 1826}


class PeriodComparison(BaseModel):
    period: str
    start: dt.date
    end: dt.date
    stock_return: float | None
    benchmark_return: float | None
    excess: float | None
    stock_annualized: float | None = None
    benchmark_annualized: float | None = None


class BenchmarkComparison(BaseModel):
    ticker: str
    benchmark: str
    basis: str = "price return, dividends excluded on both sides"
    source: str
    periods: list[PeriodComparison]

    def beat_count(self) -> tuple[int, int]:
        known = [p for p in self.periods if p.excess is not None]
        return sum(1 for p in known if p.excess > 0), len(known)


def _annualize(r: float | None, days: int) -> float | None:
    if r is None or days < 365 or r <= -1:
        return None
    return (1 + r) ** (365.25 / days) - 1


def compare(
    ticker: str, bars: list[PriceBar], benchmark: str, bench_bars: list[PriceBar]
) -> BenchmarkComparison:
    end = min(bars[-1].date, bench_bars[-1].date) if bars and bench_bars else dt.date.today()
    out: list[PeriodComparison] = []
    for name, days in PERIODS.items():
        start = end - dt.timedelta(days=days)
        s = ret_between(bars, start, end)
        b = ret_between(bench_bars, start, end)
        out.append(
            PeriodComparison(
                period=name, start=start, end=end, stock_return=s, benchmark_return=b,
                excess=(s - b) if s is not None and b is not None else None,
                stock_annualized=_annualize(s, days), benchmark_annualized=_annualize(b, days),
            )
        )
    src = bars[-1].source if bars else "n/a"
    fetched = bars[-1].fetched_at.isoformat() if bars else "n/a"
    return BenchmarkComparison(
        ticker=ticker, benchmark=benchmark, source=f"{src} closes to {end}, fetched {fetched}", periods=out
    )
