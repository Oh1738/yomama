"""Explain a price move - by listing what HAPPENED AT THE SAME TIME, never what caused it.

Matching order (= explanatory priority from the brief):
  1. company events (earnings, splits, dividends) within 2 trading days
  2. market-wide move (the index itself moved >= 2x its normal swing)
  3. world events from data/events.yaml within 3 days, or a crisis window the move sits in
  4. news headlines from GDELT around that date (only reaches back ~12 months)
Every match is labeled "happened at the same time". Overlap is not cause (hard rule 4).
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Literal

from pydantic import BaseModel, Field

from oivey.analysis.abnormal import Move, daily_moves, find_abnormal_moves, move_on
from oivey.analysis.events import EventsFileError, WorldEvent, sync_world_events, world_events_for
from oivey.analysis.snapshot import TA125, benchmark_for
from oivey.data.providers.base import CompanyEvent, NewsItem, ProviderError, utcnow
from oivey.data.providers.gdelt import LOOKBACK_DAYS, company_query
from oivey.data.service import MarketData, normalize_ticker

log = logging.getLogger(__name__)

OVERLAP_LABEL = "happened at the same time (overlap, not cause)"
DISCLAIMER = ("Events listed next to a move happened at the same time - that is not proof of cause. "
              "Research tool, not financial advice. Free data can be delayed or wrong.")
COMPANY_DAYS = 4   # calendar days ~ 2 trading days (earnings after the close show up next day)
WORLD_DAYS = 3
WARMUP_DAYS = 400  # history before the range so "normal swing" exists on day one


def index_name(benchmark: str) -> str:
    return "TA-125" if benchmark == TA125 else "S&P 500"


class Overlap(BaseModel):
    kind: Literal["company", "market", "world", "crisis", "news"]
    date: dt.date
    title: str
    source: str
    label: str = OVERLAP_LABEL
    url: str | None = None


class ExplainedMove(BaseModel):
    move: Move
    overlaps: list[Overlap] = Field(default_factory=list)
    news_note: str | None = None

    def to_markdown(self, idx: str) -> str:
        flag = "UNUSUAL" if self.move.flagged else "normal-sized"
        lines = [f"### {self.move.line(idx)} ({flag})"]
        if self.overlaps:
            lines.append("Happened at the same time (overlap, NOT proof of cause):")
            for o in self.overlaps:
                link = f" {o.url}" if o.url else ""
                lines.append(f"- [{o.kind}] {o.date}: {o.title} (source: {o.source}){link}")
        else:
            lines.append("Nothing in the event sources lines up with this move.")
        if self.news_note:
            lines.append(f"_news: {self.news_note}_")
        return "\n".join(lines)


def _company_window(move: Move) -> tuple[dt.date, dt.date]:
    """Earnings after the close on day D show up in D+1's move, so look a little back."""
    if move.period == "day":
        return move.date - dt.timedelta(days=COMPANY_DAYS), move.date + dt.timedelta(days=1)
    return move.from_date, move.date + dt.timedelta(days=1)


def match_events(
    move: Move, company: list[CompanyEvent], world: list[WorldEvent], idx: str,
) -> list[Overlap]:
    out: list[Overlap] = []
    c_lo, c_hi = _company_window(move)
    for e in company:
        if c_lo <= e.date <= c_hi:
            out.append(Overlap(kind="company", date=e.date, title=e.title,
                               source=f"{e.source}, fetched {e.fetched_at:%Y-%m-%d}"))
    lo = move.from_date if move.period == "week" else move.date
    if move.market_moved_too:
        out.append(Overlap(
            kind="market", date=move.date,
            title=f"the whole market moved: {idx} {move.index_return * 100:+.1f}% "
                  f"({abs(move.index_return) / move.index_swing:.1f}x its normal {move.period} swing)",
            source="same price data",
        ))
    for e in world:
        if lo - dt.timedelta(days=WORLD_DAYS) <= e.date <= move.date + dt.timedelta(days=WORLD_DAYS):
            out.append(Overlap(kind="world", date=e.date, title=e.title, source=e.source))
        elif e.crisis and e.crisis.start <= move.date <= e.crisis.end:
            out.append(Overlap(kind="crisis", date=e.date,
                               title=f"inside the '{e.crisis.name}' window ({e.crisis.start}..{e.crisis.end})",
                               source=e.source))
    return out


def _company_events(md: MarketData, ticker: str, notes: list[str]) -> list[CompanyEvent]:
    try:
        return md.get_company_events(ticker)
    except ProviderError as exc:
        notes.append(f"company events unavailable: {exc}")
        return []


def _world_events(md: MarketData, ticker: str, notes: list[str]) -> list[WorldEvent]:
    try:
        sync_world_events(md.store)  # keep the events table in step with the file (cheap no-op if unchanged)
        return world_events_for(ticker)
    except EventsFileError as exc:
        notes.append(str(exc))
        return []


def add_news(md: MarketData, ticker: str, em: ExplainedMove, today: dt.date) -> bool:
    """GDELT headlines around the move. Returns False when GDELT is rate-limiting (stop asking)."""
    if md.news_search is None:
        em.news_note = "historical news search is not set up"
        return True
    if em.move.date < today - dt.timedelta(days=LOOKBACK_DAYS):
        em.news_note = "GDELT only reaches back ~12 months; older moves use the events file only"
        return True
    name = md.get_company_name(ticker) or ticker.split(".")[0]
    try:
        items: list[NewsItem] = md.news_search.search(
            company_query(name), em.move.from_date - dt.timedelta(days=1), em.move.date + dt.timedelta(days=1),
            ticker=ticker, max_records=5, today=today,
        )
    except ProviderError as exc:
        em.news_note = str(exc)
        return "rate" not in type(exc).__name__.lower()
    # GDELT matches the name anywhere in the article; keep headlines that are about the company.
    # Titles in non-Latin scripts (Hebrew...) can't be checked this way, so they stay.
    key = name.split()[0].lower()
    kept = [n for n in items if key in n.headline.lower() or not re.search(r"[A-Za-z]", n.headline)]
    for n in kept:
        em.overlaps.append(Overlap(kind="news", date=n.published_at.date(), title=n.headline,
                                   source=f"GDELT ({n.news_source or 'unknown site'}), fetched {n.fetched_at:%Y-%m-%d %H:%M} UTC",
                                   url=n.url))
    dropped = len(items) - len(kept)
    em.news_note = (f"GDELT search for {company_query(name)}: {len(kept)} headline(s)"
                    + (f", {dropped} that didn't name the company in the title left out" if dropped else ""))
    return True


class ExplainReport(BaseModel):
    ticker: str
    benchmark: str
    asked_date: dt.date | None
    moves: list[ExplainedMove]
    source: str
    notes: list[str] = Field(default_factory=list)
    disclaimer: str = DISCLAIMER

    def to_markdown(self) -> str:
        idx = index_name(self.benchmark)
        head = f"on {self.asked_date}" if self.asked_date else "- biggest unusual moves in the last 12 months"
        lines = [f"# {self.ticker} price move {head}",
                 f"Abnormal move = stock return - {idx} return. Unusual = at least 3x the stock's normal swing."]
        if not self.moves:
            lines.append("No unusual moves found in this period." if not self.asked_date
                         else "No trading data for that date (weekend/holiday or before listing).")
        lines += ["\n" + m.to_markdown(idx) for m in self.moves]
        lines.append(f"\n_prices: {self.source}_")
        if self.notes:
            lines += ["", "## Data notes"] + [f"- {n}" for n in self.notes]
        lines += ["", f"_{self.disclaimer}_"]
        return "\n".join(lines)


def explain_move(
    md: MarketData, ticker: str, day: dt.date | None = None, max_moves: int = 5,
    news: bool = True, now: dt.datetime | None = None,
) -> ExplainReport:
    ticker = normalize_ticker(ticker)
    today = (now or utcnow()).date()
    bench = benchmark_for(ticker)
    focus = day or today
    start = focus - dt.timedelta(days=WARMUP_DAYS if day else LOOKBACK_DAYS + WARMUP_DAYS)
    bars = md.get_history(ticker, start, min(focus + dt.timedelta(days=7), today)).bars
    bench_bars = md.get_history(bench, start, min(focus + dt.timedelta(days=7), today)).bars
    notes: list[str] = []
    if day:
        m = move_on(bars, bench_bars, day)
        moves = [m] if m else []
        if m and m.date != day:
            notes.append(f"{day} had no trading for this stock; showing the next trading day, {m.date}.")
    else:
        found = find_abnormal_moves(bars, bench_bars, start=today - dt.timedelta(days=LOOKBACK_DAYS))
        moves = sorted(sorted(found, key=lambda m: -(m.sigmas or 0))[:max_moves], key=lambda m: m.date, reverse=True)
    company = _company_events(md, ticker, notes) if moves else []
    world = _world_events(md, ticker, notes) if moves else []
    out = [ExplainedMove(move=m, overlaps=match_events(m, company, world, index_name(bench))) for m in moves]
    if news:
        for em in out[:3]:
            if not add_news(md, ticker, em, today):
                for rest in out[out.index(em) + 1:3]:
                    rest.news_note = "skipped: GDELT is rate-limiting"
                break
    src = (f"{bars[-1].source} closes to {bars[-1].date}, fetched {bars[-1].fetched_at:%Y-%m-%d %H:%M} UTC"
           if bars else "no price data")
    return ExplainReport(ticker=ticker, benchmark=bench, asked_date=day, moves=out, source=src, notes=notes)


# ------------------------------------------------------------------- chart data
class ChartPoint(BaseModel):
    date: dt.date
    close: float
    index_close: float
    index_rebased: float = Field(description="index scaled to start at the stock's first close")


class Marker(BaseModel):
    date: dt.date
    kind: Literal["company", "world"]
    category: str
    title: str
    source: str
    label: str = "overlapped"


class CrisisBand(BaseModel):
    name: str
    start: dt.date
    end: dt.date


class ChartData(BaseModel):
    """Everything the dashboard needs to draw one stock vs its index with event markers."""

    ticker: str
    benchmark: str
    currency: str | None
    source: str
    points: list[ChartPoint]
    abnormal_moves: list[ExplainedMove]
    markers: list[Marker]
    crisis_bands: list[CrisisBand]
    notes: list[str] = Field(default_factory=list)
    disclaimer: str = DISCLAIMER


def chart_data(md: MarketData, ticker: str, years: int = 5, now: dt.datetime | None = None) -> ChartData:
    ticker = normalize_ticker(ticker)
    today = (now or utcnow()).date()
    bench = benchmark_for(ticker)
    first = today - dt.timedelta(days=int(365.25 * years))
    bars = md.get_history(ticker, first - dt.timedelta(days=WARMUP_DAYS), today).bars
    bench_bars = md.get_history(bench, first - dt.timedelta(days=WARMUP_DAYS), today).bars
    notes: list[str] = []
    idx = {b.date: b.close for b in bench_bars}
    shown = [b for b in bars if b.date >= first and b.date in idx]
    points: list[ChartPoint] = []
    if shown:
        scale = shown[0].close / idx[shown[0].date]
        points = [ChartPoint(date=b.date, close=b.close, index_close=idx[b.date], index_rebased=idx[b.date] * scale)
                  for b in shown]
    company = _company_events(md, ticker, notes)
    world = _world_events(md, ticker, notes)
    moves = find_abnormal_moves(bars, bench_bars, start=first)
    explained = [ExplainedMove(move=m, overlaps=match_events(m, company, world, index_name(bench))) for m in moves]
    markers = [Marker(date=e.date, kind="company", category=e.kind, title=e.title, source=e.source)
               for e in company if first <= e.date <= today and e.kind in ("earnings", "split")]
    markers += [Marker(date=e.date, kind="world", category=e.category, title=e.title, source=e.source)
                for e in world if first <= e.date <= today]
    bands = [CrisisBand(name=e.crisis.name, start=e.crisis.start, end=e.crisis.end)
             for e in world if e.crisis and e.crisis.end >= first and e.crisis.start <= today]
    if not points:
        notes.append("No overlapping stock + index prices in this range.")
    src = (f"{bars[-1].source} closes to {bars[-1].date}, fetched {bars[-1].fetched_at:%Y-%m-%d %H:%M} UTC"
           if bars else "no price data")
    return ChartData(ticker=ticker, benchmark=bench, currency=bars[-1].currency if bars else None, source=src,
                     points=points, abnormal_moves=explained, markers=sorted(markers, key=lambda m: m.date),
                     crisis_bands=bands, notes=notes)
