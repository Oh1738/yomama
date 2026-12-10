"""Builders for synthetic snapshots with hand-checkable numbers."""

import datetime as dt
import math

from conftest import NOW
from oivey.analysis.snapshot import StockSnapshot
from oivey.data.providers.base import Financials, PriceBar, StatementPeriod
from oivey.data.service import FxRate

AS_OF = dt.date(2026, 12, 10)


def bars(ticker, closes_by_date, currency="USD", volume=1000):
    return [
        PriceBar(ticker=ticker, date=d, open=c, high=c, low=c, close=c, adj_close=c, volume=volume,
                 currency=currency, source="test", fetched_at=NOW)
        for d, c in closes_by_date
    ]


def daily_series(start_price, daily_growth, days=420, end=AS_OF, wiggle=None):
    """Weekday closes ending on `end`. wiggle(i) adds a multiplicative factor per day."""
    out, d, i = [], end - dt.timedelta(days=days), 0
    while d <= end:
        if d.weekday() < 5:
            p = start_price * math.exp(daily_growth * i)
            if wiggle:
                p *= wiggle(i)
            out.append((d, p))
            i += 1
        d += dt.timedelta(days=1)
    return out


def period(y, **values):
    return StatementPeriod(period_end=dt.date(y, 12, 31), values=values)


def fx(base, quote, rate):
    return FxRate(base=base, quote=quote, rate=rate, on=AS_OF, source="test", fetched_at=NOW)


def snapshot(fin=None, stock=None, bench=None, fx_price=1.0, fx_usd=1.0, ticker="TEST"):
    stock = stock or daily_series(100, 0.001)
    bench = bench or daily_series(100, 0.0004)
    cur = fin.price_currency if fin else "USD"
    return StockSnapshot(
        ticker=ticker, as_of=AS_OF, bars=bars(ticker, stock, currency=cur), benchmark_ticker="^BENCH",
        benchmark_bars=bars("^BENCH", bench),
        financials=fin,
        fx_fin_to_price=fx(fin.financial_currency, fin.price_currency, fx_price) if fin else None,
        fx_fin_to_usd=fx(fin.financial_currency, "USD", fx_usd) if fin else None,
    )


def healthy_financials(**overrides):
    """A boring, healthy company: numbers chosen so ratios are easy to check by hand."""
    base = dict(revenue=1000.0, gross_profit=400.0, ebit=150.0, net_income=100.0, total_assets=1000.0,
                current_assets=500.0, current_liabilities=200.0, long_term_debt=100.0, total_debt=150.0,
                cash=50.0, equity=600.0, net_ppe=200.0, shares_outstanding=10.0, operating_cash_flow=130.0,
                capex=-30.0, free_cash_flow=100.0, dividends_paid=-40.0, buybacks=-20.0)
    base.update(overrides)
    years = [2025, 2024, 2023, 2022]
    annual = []
    for i, y in enumerate(years):
        v = dict(base)
        f = 1 / (1.1 ** i)  # 10%/yr growth going back
        for k in ("revenue", "gross_profit", "ebit", "net_income", "operating_cash_flow", "free_cash_flow"):
            v[k] = base[k] * f
        annual.append(StatementPeriod(period_end=dt.date(y, 12, 31), values=v))
    divs = [(dt.date(y, 6, 1), 1.0 + 0.1 * (y - 2010)) for y in range(2010, 2027)]
    return Financials(ticker="TEST", financial_currency="USD", price_currency="USD", annual=annual,
                      quarterly=[], dividends=divs, shares_outstanding=10.0, held_pct_institutions=0.5,
                      sector="Industrials", quote_type="EQUITY", source="test", fetched_at=NOW)


def pass_gate(store):
    """Answer the Money Health gate with healthy numbers so picks are allowed."""
    from oivey.money_health.gate import save_answers

    save_answers(store, monthly_expenses=10_000, emergency_fund=60_000, high_interest_debt=0,
                 needed_within_5y=0, core_elsewhere=200_000, quiz=[3, 3, 3, 3, 3])
    return store
