import datetime as dt
import math

import pytest

from conftest import NOW
from helpers import AS_OF, bars, daily_series, healthy_financials, snapshot
from oivey.analysis.benchmark import compare
from oivey.analysis.metrics import compute_metrics
from oivey.data.providers.base import StatementPeriod


def last_price(snap):
    return snap.bars[-1].close


def test_valuation_math_by_hand():
    fin = healthy_financials()
    snap = snapshot(fin)
    m = compute_metrics(snap)
    mcap = last_price(snap) * 10
    assert m["pe_ttm"].value == pytest.approx(mcap / 100)            # no quarters -> last FY
    assert m["pb"].value == pytest.approx(mcap / 600)
    assert m["earnings_yield"].value == pytest.approx(150 / (mcap + 150 - 50))
    assert m["roc"].value == pytest.approx(150 / (300 + 200))
    assert m["roe"].value == pytest.approx(100 / 600)
    assert m["debt_to_equity"].value == pytest.approx(0.25)
    assert m["current_ratio"].value == pytest.approx(2.5)
    assert m["ltd_to_nca"].value == pytest.approx(100 / 300)
    assert m["gross_profitability"].value == pytest.approx(0.4)
    assert m["earnings_growth_cagr"].value == pytest.approx(0.10, rel=1e-3)
    assert m["peg"].value == pytest.approx(m["pe_ttm"].value / 10, rel=1e-3)
    assert m["net_payout_yield"].value == pytest.approx(60 / mcap)
    assert m["payout_ratio"].value == pytest.approx(0.40)


def test_fx_conversion_teva_case():
    """Trades in ILS, reports in USD: market cap must be converted before P/E."""
    fin = healthy_financials()
    fin.price_currency = "ILS"
    snap = snapshot(fin, fx_price=3.28, fx_usd=1.0)
    m = compute_metrics(snap)
    mcap_usd = last_price(snap) * 10 / 3.28
    assert m["pe_ttm"].value == pytest.approx(mcap_usd / 100)
    assert m["market_cap_usd"].value == pytest.approx(mcap_usd)
    assert "FX USD->ILS 3.2800" in m["pe_ttm"].source


def test_losses_are_not_meaningful_and_fail():
    fin = healthy_financials(net_income=-50.0)
    m = compute_metrics(snapshot(fin))
    assert m["pe_ttm"].value is None and m["pe_ttm"].not_meaningful
    assert m["peg"].not_meaningful
    assert m["positive_earnings_fraction"].value == 0.0
    assert "n/a (" in m["pe_ttm"].display()


def test_ttm_uses_quarters_when_consecutive():
    fin = healthy_financials()
    fin.quarterly = [StatementPeriod(period_end=d, values={"net_income": 30.0, "ebit": 40.0})
                     for d in (dt.date(2026, 9, 30), dt.date(2026, 6, 30), dt.date(2026, 3, 31), dt.date(2025, 12, 31))]
    m = compute_metrics(snapshot(fin))
    mcap = m["pe_ttm"].value * 120
    assert "TTM to 2026-09-30" in m["pe_ttm"].note
    assert mcap == pytest.approx(snapshot(fin).bars[-1].close * 10)


def test_ttm_falls_back_when_quarters_have_gap():
    fin = healthy_financials()
    fin.quarterly = [StatementPeriod(period_end=d, values={"net_income": 30.0})
                     for d in (dt.date(2026, 9, 30), dt.date(2026, 6, 30), dt.date(2025, 6, 30), dt.date(2025, 3, 31))]
    assert "FY to" in compute_metrics(snapshot(fin))["pe_ttm"].note


def test_quarterly_growth_yoy():
    fin = healthy_financials()
    fin.quarterly = [StatementPeriod(period_end=dt.date(2026, 9, 30), values={"net_income": 30.0}),
                     StatementPeriod(period_end=dt.date(2025, 9, 30), values={"net_income": 20.0})]
    assert compute_metrics(snapshot(fin))["q_eps_growth_yoy"].value == pytest.approx(0.5)


def test_dividend_metrics():
    m = compute_metrics(snapshot(healthy_financials()))
    # one payment per year 2010..2026, rising each year; last full year = 2025
    assert m["dividend_years_paid"].value == 16
    assert m["dividend_increase_streak"].value == 15
    assert m["dividend_cagr_5y"].value == pytest.approx((2.5 / 2.0) ** (1 / 5) - 1)
    assert m["pays_no_dividend"].value == 0.0
    assert m["dividend_yield"].value == pytest.approx(2.6 / snapshot(healthy_financials()).bars[-1].close)


def test_dividend_cut_breaks_streak_and_stopping_is_minus_100():
    fin = healthy_financials()
    fin.dividends = [(dt.date(y, 6, 1), 1.0 + 0.1 * (y - 2015)) for y in range(2015, 2021)] + [(dt.date(2021, 6, 1), 0.5)]
    m = compute_metrics(snapshot(fin))
    assert m["dividend_increase_streak"].value == 0
    assert m["dividend_years_paid"].value == 0  # nothing paid 2022-2025
    assert m["dividend_cagr_5y"].value == -1.0  # paid in 2020, nothing in 2025
    fin.dividends = []
    fin.annual[0].values.pop("dividends_paid")
    assert compute_metrics(snapshot(fin))["pays_no_dividend"].value == 1.0


def test_piotroski_all_improving():
    fin = healthy_financials()
    c, p = fin.annual[0].values, fin.annual[1].values
    c.update(net_income=120, operating_cash_flow=150, long_term_debt=80, current_assets=520,
             gross_profit=450, revenue=1100, shares_outstanding=10)
    p.update(net_income=90, long_term_debt=100, current_assets=500, gross_profit=400, revenue=1000, shares_outstanding=10.5)
    m = compute_metrics(snapshot(fin))
    flags = {k: m[k].value for k in ["f_roa", "f_cfo", "f_droa", "f_accrual", "f_dlever", "f_dliquid", "f_eq_offer", "f_dmargin", "f_dturn"]}
    assert all(v == 1.0 for v in flags.values()), flags


def test_piotroski_deteriorating():
    fin = healthy_financials()
    c, p = fin.annual[0].values, fin.annual[1].values
    c.update(net_income=-10, operating_cash_flow=-5, long_term_debt=200, current_assets=300,
             gross_profit=300, revenue=900, shares_outstanding=12)
    p.update(net_income=90, long_term_debt=100, current_assets=500, gross_profit=400, revenue=1000, shares_outstanding=10)
    m = compute_metrics(snapshot(fin))
    assert sum(m[k].value for k in ["f_roa", "f_cfo", "f_droa", "f_dlever", "f_dliquid", "f_eq_offer", "f_dmargin", "f_dturn"]) == 0


def test_price_metrics_momentum_and_beta():
    stock = daily_series(100, 0.002, wiggle=lambda i: 1 + 0.02 * math.sin(i))
    bench = daily_series(100, 0.0005, wiggle=lambda i: 1 + 0.01 * math.sin(i))
    m = compute_metrics(snapshot(None, stock=stock, bench=bench))
    assert m["ret_12_1"].value > m["bench_ret_12_1"].value > 0
    assert m["rs_12_1"].value == pytest.approx(m["ret_12_1"].value - m["bench_ret_12_1"].value)
    assert m["above_200dma"].value > 0
    assert m["beta_1y"].value == pytest.approx(2.0, rel=0.05)  # stock wiggles 2x the index
    assert -0.05 < m["pct_from_52w_high"].value <= 0


def test_short_history_gives_none_not_garbage():
    stock = daily_series(100, 0.001, days=100)
    m = compute_metrics(snapshot(None, stock=stock, bench=stock))
    assert m["ret_12_1"].value is None and m["pct_from_52w_high"].value is None
    assert m["vol_1y"].value is not None  # 70 trading days is enough for vol


def test_benchmark_compare():
    stock = daily_series(100, 0.001, days=800)
    bench = daily_series(100, 0.0, days=800)
    cmp = compare("T", bars("T", stock), "^B", bars("^B", bench))
    one_year = next(p for p in cmp.periods if p.period == "1y")
    assert one_year.benchmark_return == pytest.approx(0.0)
    assert one_year.excess == pytest.approx(one_year.stock_return) and one_year.excess > 0.25
    assert next(p for p in cmp.periods if p.period == "5y").stock_return is None
    assert cmp.beat_count() == (3, 3)  # 1m, 3m, 1y known; 3y/5y need more history
    assert "dividends excluded" in cmp.basis


def test_growth_never_mixes_per_share_and_totals():
    fin = healthy_financials()
    fin.annual[-1].values.pop("shares_outstanding")  # oldest year lacks share count
    fin.annual[0].values["shares_outstanding"] = 5.0  # big buyback would inflate per-share growth
    g = compute_metrics(snapshot(fin))["earnings_growth_cagr"].value
    assert g == pytest.approx(0.10, rel=1e-3)  # falls back to total net income growth
