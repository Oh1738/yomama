import datetime as dt

import pytest

from conftest import NOW, FakeProvider
from oivey.data.providers.base import ProviderError, Quote
from oivey.data.service import MarketData
from oivey.data.store import Store


def test_schema_has_all_tables(store):
    names = {r[0] for r in store.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ["prices", "price_fetches", "fundamentals", "strategies", "scores", "picks",
              "positions", "alerts", "events", "settings"]:
        assert t in names


def test_second_call_served_from_cache(store):
    p = FakeProvider()
    md = MarketData(store, p)
    start, end = dt.date(2026, 11, 2), dt.date(2026, 11, 30)
    first = md.get_history("aapl", start, end, now=NOW)
    second = md.get_history("AAPL", start, end, now=NOW)
    assert not first.from_cache and second.from_cache
    assert len(p.calls) == 1
    assert [b.close for b in first.bars] == [b.close for b in second.bars]
    assert second.bars[0].source == "fake" and second.bars[0].fetched_at == NOW


def test_weekend_only_range_cached_too(store):
    p = FakeProvider()
    md = MarketData(store, p)
    sat, sun = dt.date(2026, 11, 28), dt.date(2026, 11, 29)
    assert md.get_history("AAPL", sat, sun, now=NOW).bars == []
    assert md.get_history("AAPL", sat, sun, now=NOW).from_cache
    assert len(p.calls) == 1


def test_extending_range_fetches_only_new_part(store):
    p = FakeProvider()
    md = MarketData(store, p)
    md.get_history("AAPL", dt.date(2026, 11, 2), dt.date(2026, 11, 20), now=NOW)
    r = md.get_history("AAPL", dt.date(2026, 11, 2), dt.date(2026, 11, 30), now=NOW)
    assert not r.from_cache
    assert r.fetched_range == (dt.date(2026, 11, 21), dt.date(2026, 11, 30))
    # overlap: provider was asked from the last cached bar (Fri 20th) to verify adjustments
    assert p.calls[1] == (dt.date(2026, 11, 20), dt.date(2026, 11, 30))
    assert len(r.bars) == 21


def test_today_bar_refetched_after_ttl(store):
    p = FakeProvider()
    md = MarketData(store, p)
    today = NOW.date()
    md.get_history("AAPL", today - dt.timedelta(days=5), now=NOW)
    # 5 min later -> cache ok
    assert md.get_history("AAPL", today - dt.timedelta(days=5), now=NOW + dt.timedelta(minutes=5)).from_cache
    # 30 min later -> today may have changed, refetch only today (plus overlap anchor)
    later = NOW + dt.timedelta(minutes=30)
    p.fetched_at = later
    r = md.get_history("AAPL", today - dt.timedelta(days=5), now=later)
    assert not r.from_cache and r.fetched_range == (today, today)


def test_end_in_future_clamped(store):
    md = MarketData(store, FakeProvider())
    r = md.get_history("AAPL", dt.date(2026, 12, 7), dt.date(2027, 1, 1), now=NOW)
    assert r.bars[-1].date == NOW.date()


def test_split_readjustment_wipes_and_refetches(store):
    p = FakeProvider()
    md = MarketData(store, p)
    md.get_history("AAPL", dt.date(2026, 11, 2), dt.date(2026, 11, 20), now=NOW)
    p.factor = 0.5  # a 2:1 split: Yahoo now reports all history halved
    r = md.get_history("AAPL", dt.date(2026, 11, 2), dt.date(2026, 11, 30), now=NOW)
    assert r.refreshed_for_adjustment
    assert r.fetched_range == (dt.date(2026, 11, 2), dt.date(2026, 11, 30))
    expected_first = (100 + dt.date(2026, 11, 2).timetuple().tm_yday) * 0.5
    assert r.bars[0].close == expected_first
    assert md.get_history("AAPL", dt.date(2026, 11, 2), dt.date(2026, 11, 30), now=NOW).from_cache


def test_quote_cache_and_fallback(store):
    class Broken(FakeProvider):
        name = "broken"

        def get_quote(self, ticker):
            raise ProviderError("down")

    good = FakeProvider()
    md = MarketData(store, good, quote_providers=[Broken(), good])
    q = md.get_quote("aapl", now=NOW)
    assert q.source == "fake"
    md.get_quote("AAPL", now=NOW + dt.timedelta(seconds=30))
    assert good.calls.count(("quote", "AAPL")) == 1


def test_quote_all_fail_message(store):
    class Broken(FakeProvider):
        name = "broken"

        def get_quote(self, ticker):
            raise ProviderError("down")

    md = MarketData(store, Broken(), quote_providers=[Broken()])
    with pytest.raises(ProviderError, match="broken: down"):
        md.get_quote("AAPL", now=NOW)


def test_store_persists_to_file(tmp_path):
    path = tmp_path / "sub" / "oivey.db"
    with Store(path) as s:
        MarketData(s, FakeProvider()).get_history("AAPL", dt.date(2026, 11, 2), dt.date(2026, 11, 6), now=NOW)
    with Store(path) as s:
        p = FakeProvider()
        r = MarketData(s, p).get_history("AAPL", dt.date(2026, 11, 2), dt.date(2026, 11, 6), now=NOW)
        assert r.from_cache and len(r.bars) == 5 and p.calls == []


def test_settings_roundtrip(store):
    store.set_setting("max_position_pct", "8")
    store.set_setting("max_position_pct", "6")
    assert store.get_setting("max_position_pct") == "6"
    assert store.get_setting("nope", "x") == "x"


def test_fundamentals_cached_and_vanished_fields_dropped(store):
    from oivey.data.providers.base import FundamentalValue

    class FP(FakeProvider):
        def __init__(self):
            super().__init__()
            self.fields = {"trailingPE": 20.0, "beta": 1.1}
            self.fcalls = 0

        def get_fundamentals(self, ticker):
            self.fcalls += 1
            return [FundamentalValue(ticker=ticker, field=k, value=v, as_of=self.fetched_at, source="fake")
                    for k, v in self.fields.items()]

    p = FP()
    md = MarketData(store, p)
    assert len(md.get_fundamentals("AAPL", now=NOW)) == 2
    md.get_fundamentals("AAPL", now=NOW + dt.timedelta(hours=1))
    assert p.fcalls == 1
    p.fields = {"trailingPE": 22.0}
    later = NOW + dt.timedelta(days=2)
    p.fetched_at = later
    vals = md.get_fundamentals("AAPL", now=later)
    assert [(v.field, v.value) for v in vals] == [("trailingPE", 22.0)]
    md.get_fundamentals("AAPL", now=later + dt.timedelta(hours=1))
    assert p.fcalls == 2  # no endless refetch from a stale leftover row


def test_fetch_log_compacts(store):
    p = FakeProvider()
    md = MarketData(store, p)
    today = NOW.date()
    for i in range(10):
        t = NOW + dt.timedelta(minutes=20 * i)
        p.fetched_at = t
        md.get_history("AAPL", today - dt.timedelta(days=5), now=t)
    assert len(store.get_fetches("AAPL")) <= 2


def test_financials_cache_and_fx(store):
    from oivey.data.providers.base import Financials, StatementPeriod

    class FP(FakeProvider):
        def __init__(self):
            super().__init__()
            self.fcalls = 0

        def get_financials(self, ticker):
            self.fcalls += 1
            return Financials(ticker=ticker, financial_currency="USD", price_currency="ILS",
                              annual=[StatementPeriod(period_end=dt.date(2025, 12, 31), values={"net_income": 1.0})],
                              dividends=[(dt.date(2025, 1, 1), 0.5)], source="fake", fetched_at=self.fetched_at)

    p = FP()
    md = MarketData(store, p)
    f1 = md.get_financials("teva.ta", now=NOW)
    f2 = md.get_financials("TEVA.TA", now=NOW + dt.timedelta(hours=2))
    assert p.fcalls == 1 and f2 == f1 and f2.dividends == [(dt.date(2025, 1, 1), 0.5)]
    md.get_financials("TEVA.TA", now=NOW + dt.timedelta(days=2))
    assert p.fcalls == 2
    assert md.get_fx_rate("USD", "USD", now=NOW).rate == 1.0
    fx = md.get_fx_rate("USD", "ILS", now=NOW)
    assert fx.source == "fake:USDILS=X" and fx.on <= NOW.date()
