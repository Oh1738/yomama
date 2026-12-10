import datetime as dt

import pytest

from conftest import NOW, FakeProvider
from helpers import pass_gate, healthy_financials, snapshot
from oivey.analysis.metrics import compute_metrics
from oivey.analysis.red_flags import scan
from oivey.data.providers.base import NewsItem, StatementPeriod
from oivey.data.service import MarketData
from oivey.journal import JournalError, create_pick, decide, decision_history, list_picks, watch_add, watch_remove, watchlist
from oivey.portfolio import log_trade, portfolio_view, positions
from oivey.strategies.analyze import analyze_snapshot


# ---------------------------------------------------------------- red flags
def flags_for(fin, news=None):
    snap = snapshot(fin)
    return scan(snap, compute_metrics(snap), news)


def test_healthy_company_has_no_flags_and_news_marked_unchecked():
    r = flags_for(healthy_financials())
    assert r.flags == [] and r.passed
    assert any("news" in n for n in r.not_checked)


def test_turned_to_loss_and_cash_burn_are_high():
    fin = healthy_financials()
    fin.annual[0].values.update(net_income=-20.0, operating_cash_flow=-5.0)
    r = flags_for(fin)
    ids = {f.id: f.severity for f in r.flags}
    assert ids["turned_to_loss"] == "high" and ids["negative_cash_flow"] == "high" and not r.passed


def test_debt_dilution_revenue_flags():
    fin = healthy_financials()
    fin.annual[0].values.update(total_debt=400.0, shares_outstanding=12.0, revenue=700.0)
    ids = {f.id: f.severity for f in flags_for(fin).flags}
    assert ids["rising_debt"] == "medium"         # debt/equity 0.67 -> medium
    assert ids["dilution"] == "high"              # +20% shares
    assert ids["falling_revenue"] == "medium"


def test_one_off_profit_googl_pattern():
    fin = healthy_financials()
    fin.quarterly = [StatementPeriod(period_end=d, values={"net_income": v}) for d, v in [
        (dt.date(2026, 9, 30), 26.2), (dt.date(2026, 6, 30), 112.1), (dt.date(2026, 3, 31), 62.6), (dt.date(2025, 12, 31), 34.5)]]
    f = {x.id: x for x in flags_for(fin).flags}
    assert "one_off_profit" in f and "2026-06-30" in f["one_off_profit"].detail


def test_negative_news_keyword_flag():
    news = [NewsItem(ticker="T", headline="Company faces SEC probe over accounting", published_at=NOW, source="finnhub", fetched_at=NOW),
            NewsItem(ticker="T", headline="New product launched", published_at=NOW, source="finnhub", fetched_at=NOW)]
    r = flags_for(healthy_financials(), news)
    f = [x for x in r.flags if x.id == "negative_news"][0]
    assert f.severity == "medium" and "1 of 2" in f.detail and "news headlines" in r.checked


# ------------------------------------------------------------------- picks
def eligible_analysis():
    a = analyze_snapshot(snapshot(healthy_financials()))
    assert a.eligible_for_pick, a.verdict()
    return a


def test_pick_lifecycle_wait_blocks_approve_then_reject(store):
    pass_gate(store)
    a = eligible_analysis()
    p, created = create_pick(store, a, now=NOW)
    assert created and p.status == "pending"
    assert create_pick(store, a, now=NOW)[1] is False  # no duplicate open pick
    with pytest.raises(JournalError, match="WHY"):
        decide(store, p.id, "approve", " ", now=NOW)
    p = decide(store, p.id, "wait", "price just spiked", now=NOW)
    assert p.status == "waiting" and p.wait_until == NOW + dt.timedelta(hours=24)
    with pytest.raises(JournalError, match="cooling off"):
        decide(store, p.id, "approve", "fine now", now=NOW + dt.timedelta(hours=5))
    p = decide(store, p.id, "approve", "still like it", now=NOW + dt.timedelta(hours=25))
    assert p.status == "approved" and p.user_reason == "still like it"
    assert [h["decision"] for h in decision_history(store, p.id)] == ["wait", "approve"]
    with pytest.raises(JournalError, match="already approved"):
        decide(store, p.id, "reject", "changed mind", now=NOW + dt.timedelta(hours=26))
    md = p.to_markdown(now=NOW)
    assert "does NOT buy" not in md  # decided picks don't show the decide prompt
    assert list_picks(store, "open") == [] and len(list_picks(store, "all")) == 1


def test_pick_refused_when_layers_fail(store):
    pass_gate(store)
    fin = healthy_financials()
    fin.annual[0].values.update(net_income=-20.0)
    a = analyze_snapshot(snapshot(fin))
    with pytest.raises(JournalError, match="can't be a pick"):
        create_pick(store, a)


def test_approval_card_content(store):
    pass_gate(store)
    p, _ = create_pick(store, eligible_analysis(), now=NOW)
    text = p.to_markdown(now=NOW)
    assert "APPROVE / REJECT / WAIT 24H" in text and "Approving does NOT buy" in text
    assert "at most 8.0% of your portfolio" in text and "Red flags: none" in text


# -------------------------------------------------------------- portfolio
def test_average_cost_positions_and_realized(store):
    log_trade(store, "AAPL", "buy", 10, 100, fees=10, traded_at=NOW)
    log_trade(store, "AAPL", "buy", 10, 200, traded_at=NOW + dt.timedelta(days=1))
    log_trade(store, "AAPL", "sell", 5, 300, traded_at=NOW + dt.timedelta(days=2))
    (p,) = positions(store)
    assert p.shares == 15 and p.avg_cost == pytest.approx(150.5) and p.currency == "USD"
    assert p.realized_pnl == pytest.approx(5 * (300 - 150.5))
    later = NOW + dt.timedelta(days=3)
    with pytest.raises(JournalError, match="hold 15"):
        log_trade(store, "AAPL", "sell", 16, 300, traded_at=later)
    # back-dated sell before the buys existed -> refused, not silently corrupting positions
    with pytest.raises(JournalError, match="only hold 0"):
        log_trade(store, "AAPL", "sell", 1, 300, traded_at=NOW - dt.timedelta(days=1))
    log_trade(store, "AAPL", "sell", 15, 300, traded_at=later)
    assert positions(store) == []


def test_agorot_guard_and_currency_default(store):
    with pytest.raises(JournalError, match="agorot"):
        log_trade(store, "TEVA.TA", "buy", 10, 12650, last_close=126.5)
    log_trade(store, "teva.ta", "buy", 10, 126.5, last_close=126.5)
    assert positions(store)[0].currency == "ILS" and positions(store)[0].ticker == "TEVA.TA"
    with pytest.raises(JournalError, match="ILS"):
        log_trade(store, "TEVA.TA", "buy", 1, 1.0, currency="ILA")


def test_portfolio_view_weights_cap_and_fx(store):
    md = MarketData(store, FakeProvider())
    log_trade(store, "AAPL", "buy", 1, 100, traded_at=NOW - dt.timedelta(days=30))
    log_trade(store, "TEVA.TA", "buy", 10, 100, traded_at=NOW - dt.timedelta(days=30))
    v = portfolio_view(md, store, now=NOW)
    by = {h.ticker: h for h in v.holdings}
    assert v.usd_ils is not None and v.fx_source.startswith("fake:USDILS=X")
    assert by["AAPL"].value_ils == pytest.approx(by["AAPL"].value * v.usd_ils)
    assert sum(h.weight_pct for h in v.holdings) == pytest.approx(100)
    big = max(v.holdings, key=lambda h: h.weight_pct)
    assert big.over_cap and big.weight_pct > 8
    assert by["AAPL"].benchmark == "^GSPC" and by["TEVA.TA"].benchmark == "^TA125.TA"
    assert "OVER CAP" in v.to_markdown()


def test_watchlist(store):
    assert watch_add(store, "AAPL", "waiting for a dip") and not watch_add(store, "AAPL")
    assert watchlist(store)[0]["note"] == "waiting for a dip"
    assert watch_remove(store, "AAPL") and not watch_remove(store, "AAPL")
