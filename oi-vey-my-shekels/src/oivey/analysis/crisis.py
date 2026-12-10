"""Crisis report card: how did this stock do in each big sell-off vs just holding the index?

For every crisis window in data/events.yaml that applies to the stock's market:
  previous high  = stock's highest close in the 2 weeks up to the crisis start (its pre-crisis level)
  low            = stock's lowest close from the start to the window end
  drop           = low / previous high - 1           (same for the index, on its own closes)
  recovered      = first close back at or above the previous high, after the low
  came back...   = recovered AND beat the index from the crisis start to 1 year after its low

Prices are split-adjusted closes without dividends (price return), same as the benchmark
comparison, so both sides are measured the same way. Research only - not financial advice.
"""

from __future__ import annotations

import bisect
import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

from oivey.analysis.events import WorldEvent, crises_for
from oivey.analysis.prices import bar_on_or_before
from oivey.analysis.snapshot import benchmark_for
from oivey.data.providers.base import PriceBar
from oivey.data.service import MarketData, normalize_ticker

CRISIS_HISTORY_START = dt.date(2007, 1, 1)
PRE_HIGH_DAYS = 14           # "previous high" = highest close in the 2 weeks up to the start
STRONGER_HORIZON = 365       # "came back stronger" is judged 1 year after the low
BROKEN_AFTER_DAYS = 730      # not back at the old high 2 years after the low = stayed broken
HELD_UP = -0.05              # fell less than 5% = held up
MIN_CRISES_FOR_SCORE = 2     # fewer than this -> card shown but not blended into the overall

Verdict = Literal["held up", "came back stronger", "recovered, lagged the index", "not recovered yet",
                  "stayed broken", "not listed yet", "no data"]
OUTCOME_POINTS = {"held up": 50, "came back stronger": 50, "recovered, lagged the index": 30,
                  "not recovered yet": 15, "stayed broken": 0}


class Leg(BaseModel):
    """One side (stock or index) through one crisis."""

    high: float
    high_date: dt.date
    low: float
    low_date: dt.date
    drop: float
    recovered_on: dt.date | None
    days_to_recover: int | None = Field(None, description="calendar days from the low back to the previous high")


class CrisisResult(BaseModel):
    name: str
    event_date: dt.date
    start: dt.date
    end: dt.date
    source: str
    verdict: Verdict
    stock: Leg | None = None
    index: Leg | None = None
    vs_index: float | None = Field(None, description="stock drop - index drop (positive = fell less)")
    after_stock: float | None = Field(None, description="stock return from crisis start to 1y after its low")
    after_index: float | None = None
    score: float | None = None

    def row(self) -> str:
        if self.stock is None:
            return f"| {self.name} | - | - | - | - | {self.verdict} | - |"
        s, i = self.stock, self.index
        rec = _fmt_recovery(s)
        irec = _fmt_recovery(i) if i else "n/a"
        idx = f"{i.drop * 100:.0f}%" if i else "n/a"
        vs = f"{self.vs_index * 100:+.0f} pts" if self.vs_index is not None else "n/a"
        sc = f"{self.score:.0f}" if self.score is not None else "-"
        return f"| {self.name} | {s.drop * 100:.0f}% | {idx} | {vs} | {rec} (index {irec}) | {self.verdict} | {sc} |"


def _fmt_recovery(leg: Leg) -> str:
    if leg.recovered_on is None:
        return "not yet"
    d = leg.days_to_recover or 0
    return f"{d} days" if d < 60 else f"{d / 30.44:.0f} months"


class CrisisCard(BaseModel):
    ticker: str
    benchmark: str
    results: list[CrisisResult]
    score: float | None
    counts_in_overall: bool
    explanation: str
    source: str
    basis: str = "split-adjusted closes, price return (dividends excluded on both sides)"

    def measured(self) -> list[CrisisResult]:
        return [r for r in self.results if r.score is not None]

    def to_markdown(self) -> str:
        lines = [f"## Crisis report card vs {self.benchmark}"]
        if not self.results:
            return "\n".join(lines + ["No crisis windows apply to this stock's market."])
        lines.append(f"**Crisis score: {self.score:.0f}/100**" if self.score is not None else "**Crisis score: n/a**")
        lines.append(self.explanation)
        lines += ["", "| crisis | stock drop | index drop | vs index | back to old high | verdict | score |",
                  "|---|---|---|---|---|---|---|"]
        lines += [r.row() for r in self.results]
        lines.append(f"_{self.basis}. source: {self.source}. Crisis windows and their links: data/events.yaml._")
        return "\n".join(lines)

    def short_lines(self) -> list[str]:
        out = []
        for r in self.results:
            if r.stock is None:
                continue
            vs = f", {r.vs_index * 100:+.0f} pts vs index" if r.vs_index is not None else ""
            out.append(f"{r.name}: {r.stock.drop * 100:.0f}%{vs}, {r.verdict}")
        return out


def _closes(bars: list[PriceBar]) -> tuple[list[dt.date], list[float]]:
    return [b.date for b in bars], [b.close for b in bars]


def _leg(dates: list[dt.date], closes: list[float], start: dt.date, end: dt.date) -> Leg | None:
    lo_i = bisect.bisect_left(dates, start - dt.timedelta(days=PRE_HIGH_DAYS))
    st_i = bisect.bisect_right(dates, start)          # first index after start
    en_i = bisect.bisect_right(dates, end)
    if st_i <= lo_i or en_i <= st_i or (start - dates[st_i - 1]).days > 7:
        return None
    pre = range(lo_i, st_i)
    hi = max(pre, key=lambda k: closes[k])
    low = min(range(st_i, en_i), key=lambda k: closes[k])
    high, lowv = closes[hi], closes[low]
    if lowv >= high:  # never went below the old high inside the window
        return Leg(high=high, high_date=dates[hi], low=lowv, low_date=dates[low], drop=0.0,
                   recovered_on=dates[st_i], days_to_recover=0)
    rec = next((k for k in range(low + 1, len(dates)) if closes[k] >= high), None)
    return Leg(
        high=high, high_date=dates[hi], low=lowv, low_date=dates[low], drop=lowv / high - 1,
        recovered_on=dates[rec] if rec is not None else None,
        days_to_recover=(dates[rec] - dates[low]).days if rec is not None else None,
    )


def _ret(bars: list[PriceBar], a: dt.date, b: dt.date) -> float | None:
    x, y = bar_on_or_before(bars, a), bar_on_or_before(bars, b)
    if x is None or y is None or x.close <= 0:
        return None
    return y.close / x.close - 1


def measure(event: WorldEvent, bars: list[PriceBar], bench_bars: list[PriceBar], today: dt.date) -> CrisisResult:
    c = event.crisis
    assert c is not None
    base = dict(name=c.name, event_date=event.date, start=c.start, end=c.end, source=event.source)
    if not bars:
        return CrisisResult(verdict="no data", **base)
    if bars[0].date > c.start - dt.timedelta(days=20):
        return CrisisResult(verdict="not listed yet", **base)
    end = min(c.end, today)
    sd, sc = _closes(bars)
    stock = _leg(sd, sc, c.start, end)
    if stock is None:
        return CrisisResult(verdict="no data", **base)
    bd, bc = _closes(bench_bars)
    index = _leg(bd, bc, c.start, end) if bench_bars else None
    vs = stock.drop - index.drop if index else None
    horizon = min(stock.low_date + dt.timedelta(days=STRONGER_HORIZON), today)
    a_s, a_i = _ret(bars, c.start, horizon), _ret(bench_bars, c.start, horizon)
    if stock.drop > HELD_UP:
        verdict: Verdict = "held up"
    elif stock.recovered_on is not None:
        beat = a_s is not None and a_i is not None and a_s > a_i
        verdict = "came back stronger" if beat else "recovered, lagged the index"
    elif (today - stock.low_date).days > BROKEN_AFTER_DAYS:
        verdict = "stayed broken"
    else:
        verdict = "not recovered yet"
    drop_pts = 25 + (vs * 100 * 1.25 if vs is not None else 0)
    score = round(max(0.0, min(50.0, drop_pts)) + OUTCOME_POINTS[verdict], 1)
    return CrisisResult(verdict=verdict, stock=stock, index=index, vs_index=vs, after_stock=a_s,
                        after_index=a_i, score=score, **base)


def crisis_card(
    ticker: str, bars: list[PriceBar], benchmark: str, bench_bars: list[PriceBar],
    crises: list[WorldEvent], today: dt.date,
) -> CrisisCard:
    results = [measure(e, bars, bench_bars, today) for e in crises if e.crisis and e.crisis.start <= today]
    scored = [r for r in results if r.score is not None]
    score = round(sum(r.score for r in scored) / len(scored), 1) if scored else None
    counts = len(scored) >= MIN_CRISES_FOR_SCORE
    if not scored:
        why = "No crisis could be measured (the stock is too new or history is missing)."
    else:
        why = (f"Average of {len(scored)} crises. Each: up to 50 for falling less than the index "
               f"(25 = fell the same), plus 50 came back stronger / held up, 30 recovered but lagged, "
               f"15 not recovered yet, 0 stayed broken.")
        if not counts:
            why += f" Only {len(scored)} measured, so it is shown but not counted in the overall score."
    src = f"{bars[-1].source} closes to {bars[-1].date}, fetched {bars[-1].fetched_at:%Y-%m-%d %H:%M} UTC" if bars else "n/a"
    return CrisisCard(ticker=ticker, benchmark=benchmark, results=results, score=score, counts_in_overall=counts,
                      explanation=why, source=src)


def load_crisis_card(md: MarketData, ticker: str, as_of: dt.date | None = None) -> CrisisCard:
    ticker = normalize_ticker(ticker)
    as_of = as_of or dt.date.today()
    bench = benchmark_for(ticker)
    bars = md.get_history(ticker, CRISIS_HISTORY_START, as_of).bars
    bench_bars = md.get_history(bench, CRISIS_HISTORY_START, as_of).bars
    return crisis_card(ticker, bars, bench, bench_bars, crises_for(ticker), as_of)
