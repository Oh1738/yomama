"""Portfolio vs benchmark over time, for the dashboard chart.

Simple version: "if every shekel had sat in the index instead, where would you be?"

Detailed version: a daily *time-weighted* return of what you held (close to close, in ILS), so
buying more doesn't look like "performance". Next to it:
- blend: each holding's money in its own index instead (TA-125 for .TA, S&P 500 for US), also in
  ILS - the fair "did my picking beat the index?" line (hard rule 7),
- TA-125 and S&P 500 alone, both in ILS, for reference.
Price return only (dividends excluded on both sides); the gap between your trade price and that
day's close is ignored. Event markers: world events + your holdings' unusual moves, labeled
"overlapped" - they happened at the same time, that is not proof of cause (hard rule 4).
"""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field

from oivey.analysis.abnormal import find_abnormal_moves
from oivey.analysis.events import EventsFileError, load_world_events, region_of, sync_world_events
from oivey.analysis.explain import WARMUP_DAYS, index_name, match_events
from oivey.analysis.snapshot import SP500, TA125, benchmark_for
from oivey.data.providers.base import PriceBar, ProviderError, utcnow
from oivey.data.service import MarketData
from oivey.data.store import Store, _parse_ts

FX_PAIR = "USDILS=X"
MAX_MARKERS = 10


class SeriesPoint(BaseModel):
    date: dt.date
    value_ils: float
    you: float = Field(description="growth of 1 ILS, time-weighted (1.10 = +10%)")
    blend: float
    ta125: float
    sp500: float | None


class SeriesMarker(BaseModel):
    n: int = 0
    date: dt.date
    kind: str  # "world" | "move"
    title: str
    detail: str = ""
    source: str
    label: str = "overlapped"


class PortfolioSeries(BaseModel):
    start: dt.date | None
    points: list[SeriesPoint]
    markers: list[SeriesMarker]
    sources: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    def _ret(self, attr: str) -> float | None:
        if not self.points:
            return None
        v = getattr(self.points[-1], attr)
        return None if v is None else v - 1

    @property
    def you_return(self) -> float | None:
        return self._ret("you")

    @property
    def blend_return(self) -> float | None:
        return self._ret("blend")

    def summary(self) -> dict:
        you, blend = self._ret("you"), self._ret("blend")
        return {"you": you, "blend": blend, "ta125": self._ret("ta125"), "sp500": self._ret("sp500"),
                "excess": (you - blend) if you is not None and blend is not None else None}


def _carry(bars: list[PriceBar], dates: list[dt.date]) -> dict[dt.date, float]:
    """Close on each date, carrying the last known close over days that market didn't trade."""
    out: dict[dt.date, float] = {}
    i, last = 0, None
    for d in dates:
        while i < len(bars) and bars[i].date <= d:
            last = bars[i].close
            i += 1
        if last is not None:
            out[d] = last
    return out


def _trades(store: Store) -> list[dict]:
    rows = [dict(r) for r in store.conn.execute("SELECT * FROM trades ORDER BY traded_at, id")]
    for r in rows:
        r["day"] = _parse_ts(r["traded_at"]).date()
    return rows


def portfolio_series(md: MarketData, store: Store, now: dt.datetime | None = None, days: int = 365) -> PortfolioSeries:
    now = now or utcnow()
    today = now.date()
    trades = _trades(store)
    if not trades:
        return PortfolioSeries(start=None, points=[], markers=[],
                               notes=["No trades logged yet - the chart starts with your first logged buy."])
    start = max(today - dt.timedelta(days=days), trades[0]["day"])
    notes: list[str] = []
    currency = {r["ticker"]: r["currency"] for r in trades}
    tickers = sorted(currency)
    odd = [t for t in tickers if currency[t] not in ("ILS", "USD")]
    if odd:
        notes.append(f"Left out (only ILS/USD supported): {', '.join(odd)}")
        tickers = [t for t in tickers if t not in odd]

    hist: dict[str, list[PriceBar]] = {}
    for t in tickers + [TA125, SP500, FX_PAIR]:
        try:
            hist[t] = md.get_history(t, start - dt.timedelta(days=10), today, now=now).bars
        except ProviderError as exc:
            hist[t] = []
            notes.append(f"{t}: no prices ({exc})")
    dates = sorted({b.date for t in tickers + [TA125, SP500] for b in hist[t] if start <= b.date <= today})
    if not dates:
        return PortfolioSeries(start=start, points=[], markers=[], notes=notes + ["No prices in range."])
    close = {t: _carry(hist[t], dates) for t in hist}
    usd = close[FX_PAIR]
    if any(currency[t] == "USD" for t in tickers) and not usd:
        notes.append("No USD/ILS rate: US holdings left out of the chart.")

    def px(t: str, d: dt.date) -> float | None:
        c = close.get(t, {}).get(d)
        if c is None:
            return None
        if t == SP500 or currency.get(t) == "USD":
            fx = usd.get(d)
            return c * fx if fx else None
        return c

    shares: dict[str, float] = {}
    ti = 0

    def apply_until(d: dt.date) -> None:
        nonlocal ti
        while ti < len(trades) and trades[ti]["day"] <= d:
            r = trades[ti]
            if r["ticker"] in currency and r["ticker"] in tickers:
                sign = 1 if r["side"] == "buy" else -1
                shares[r["ticker"]] = shares.get(r["ticker"], 0.0) + sign * r["shares"]
                if abs(shares[r["ticker"]]) < 1e-9:
                    shares[r["ticker"]] = 0.0
            ti += 1

    points: list[SeriesPoint] = []
    held_on: dict[str, set[dt.date]] = {t: set() for t in tickers}
    you = blend = ta = sp = 1.0
    sp_ok = bool(close[SP500]) and bool(usd)
    prev: dt.date | None = None
    for d in dates:
        if prev is not None and points:
            v0 = v1 = b_ret = 0.0
            for t, n in shares.items():
                if n <= 0:
                    continue
                a, b = px(t, prev), px(t, d)
                if a is None or b is None:
                    continue
                bench = benchmark_for(t)
                ba, bb = px(bench, prev), px(bench, d)
                v0 += n * a
                v1 += n * b
                b_ret += n * a * ((bb / ba - 1) if ba and bb else 0.0)
            if v0 > 0:
                you *= v1 / v0
                blend *= 1 + b_ret / v0
            ta_a, ta_b = px(TA125, prev), px(TA125, d)
            if ta_a and ta_b:
                ta *= ta_b / ta_a
            sp_a, sp_b = px(SP500, prev), px(SP500, d)
            if sp_a and sp_b:
                sp *= sp_b / sp_a
        apply_until(d)
        value = 0.0
        for t, n in shares.items():
            if n > 0:
                held_on[t].add(d)
                p = px(t, d)
                value += n * p if p is not None else 0.0
        if value > 0 or points:
            points.append(SeriesPoint(date=d, value_ils=value, you=you, blend=blend, ta125=ta,
                                      sp500=sp if sp_ok else None))
        prev = d

    sources = []
    for t in tickers + [TA125, SP500, FX_PAIR]:
        if hist.get(t):
            b = hist[t][-1]
            sources.append(f"{t}: {b.source} close {b.date}, fetched {b.fetched_at:%Y-%m-%d %H:%M} UTC")
    markers = _markers(md, tickers, held_on, points[0].date if points else start, today, notes, now)
    notes.append("Time-weighted, close to close, in ILS; price return only (dividends excluded on both sides).")
    return PortfolioSeries(start=points[0].date if points else start, points=points, markers=markers,
                           sources=sources, notes=notes)


def _markers(md: MarketData, tickers: list[str], held_on: dict[str, set[dt.date]], start: dt.date,
             today: dt.date, notes: list[str], now: dt.datetime) -> list[SeriesMarker]:
    regions = {region_of(t) for t in tickers if held_on.get(t)}
    world = []
    try:
        sync_world_events(md.store)
        world = [e for e in load_world_events() if any(e.applies_to(r) for r in regions or {"IL"})]
    except EventsFileError as exc:
        notes.append(str(exc))
    out = [SeriesMarker(date=e.date, kind="world", title=e.title, detail=e.category, source=e.source)
           for e in world if start <= e.date <= today]
    moves: list[tuple[float, SeriesMarker]] = []
    for t in tickers:
        if not held_on.get(t):
            continue
        bench = benchmark_for(t)
        try:
            bars = md.get_history(t, start - dt.timedelta(days=WARMUP_DAYS), today, now=now).bars
            bbars = md.get_history(bench, start - dt.timedelta(days=WARMUP_DAYS), today, now=now).bars
        except ProviderError:
            continue
        found = [m for m in find_abnormal_moves(bars, bbars, start=start) if m.period == "day" and m.date in held_on[t]]
        if not found:
            continue
        try:
            company = md.get_company_events(t, now=now)
        except ProviderError:
            company = []
        tw = [e for e in world if e.applies_to(region_of(t))]
        for m in found:
            ov = match_events(m, company, tw, index_name(bench))
            with_ = "; ".join(o.title for o in ov[:2])
            moves.append((abs(m.abnormal), SeriesMarker(
                date=m.date, kind="move", title=f"{t} {m.stock_return * 100:+.1f}%",
                detail=(f"vs {index_name(bench)} {m.index_return * 100:+.1f}% · unusual ({m.sigmas:.1f}x normal)"
                        + (f" · happened at the same time: {with_}" if with_ else "")),
                source=f"{bars[-1].source} closes, fetched {bars[-1].fetched_at:%Y-%m-%d %H:%M} UTC")))
    out += [m for _, m in sorted(moves, key=lambda x: -x[0])[:MAX_MARKERS]]
    out = sorted(out, key=lambda m: m.date)[-MAX_MARKERS:]
    for i, m in enumerate(out, 1):
        m.n = i
    return out
