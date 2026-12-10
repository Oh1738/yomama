"""Everything needed to judge one stock, gathered once. Metrics are pure functions of this,
so tests can build a snapshot from fixture data and run fully offline."""

from __future__ import annotations

import datetime as dt
import logging

from pydantic import BaseModel, Field

from oivey.data.providers.base import Financials, PriceBar, ProviderError
from oivey.data.service import FxRate, MarketData, normalize_ticker

log = logging.getLogger(__name__)

SP500 = "^GSPC"
TA125 = "^TA125.TA"


def benchmark_for(ticker: str) -> str:
    """Hard rule 7: TASE stocks vs TA-125, everything else vs S&P 500."""
    return TA125 if ticker.upper().endswith(".TA") else SP500


class StockSnapshot(BaseModel):
    ticker: str
    as_of: dt.date
    bars: list[PriceBar]
    benchmark_ticker: str
    benchmark_bars: list[PriceBar]
    financials: Financials | None = None
    fx_fin_to_price: FxRate | None = Field(None, description="statement currency -> price currency")
    fx_fin_to_usd: FxRate | None = None
    notes: list[str] = Field(default_factory=list)


def load_snapshot(
    md: MarketData, ticker: str, as_of: dt.date | None = None, years: int = 5
) -> StockSnapshot:
    ticker = normalize_ticker(ticker)
    as_of = as_of or dt.date.today()
    start = as_of - dt.timedelta(days=365 * years + 30)
    notes: list[str] = []

    bars = md.get_history(ticker, start, as_of).bars
    bench = benchmark_for(ticker)
    bench_bars = md.get_history(bench, start, as_of).bars

    fin: Financials | None = None
    fx_price = fx_usd = None
    try:
        fin = md.get_financials(ticker)
    except ProviderError as exc:
        notes.append(f"No financial statements: {exc}")
    if fin and fin.financial_currency and fin.price_currency:
        try:
            fx_price = md.get_fx_rate(fin.financial_currency, fin.price_currency, on=as_of)
        except ProviderError as exc:
            notes.append(f"FX rate missing, valuation ratios skipped: {exc}")
        try:
            fx_usd = md.get_fx_rate(fin.financial_currency, "USD", on=as_of)
        except ProviderError as exc:
            notes.append(f"No USD rate, size in USD unknown: {exc}")
        if fin.financial_currency != fin.price_currency:
            notes.append(
                f"Trades in {fin.price_currency} but reports in {fin.financial_currency}: "
                "valuation ratios converted with the FX rate shown."
            )
    return StockSnapshot(
        ticker=ticker, as_of=as_of, bars=bars, benchmark_ticker=bench, benchmark_bars=bench_bars,
        financials=fin, fx_fin_to_price=fx_price, fx_fin_to_usd=fx_usd, notes=notes,
    )
