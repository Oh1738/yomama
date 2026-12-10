import datetime as dt

import pytest

from oivey.data.providers.base import NoDataError, ProviderError, RateLimitError
from oivey.data.providers.finnhub import FinnhubProvider, RateLimiter


class FakeResp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, resp):
        self.resp = resp
        self.headers = {}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        return self.resp


def provider(status=200, payload=None):
    session = FakeSession(FakeResp(status, payload))
    return FinnhubProvider("secret-key", session=session), session


def test_key_in_header_not_url():
    p, s = provider(payload={"c": 10.0, "pc": 9.0, "dp": 11.1, "t": 1765000000})
    q = p.get_quote("AAPL")
    url, params = s.calls[0]
    assert "secret-key" not in url and "secret-key" not in str(params)
    assert s.headers["X-Finnhub-Token"] == "secret-key"
    assert q.price == 10.0 and q.currency == "USD" and q.source == "finnhub"
    assert q.quote_time == dt.datetime.fromtimestamp(1765000000, dt.timezone.utc)


def test_missing_key_is_actionable():
    with pytest.raises(ProviderError, match="FINNHUB_API_KEY"):
        FinnhubProvider("")


def test_unknown_symbol_zero_quote_is_no_data():
    p, _ = provider(payload={"c": 0, "d": None, "dp": None, "pc": 0, "t": 0})
    with pytest.raises(NoDataError):
        p.get_quote("ZZZZ")


def test_rate_limit_and_auth_errors():
    with pytest.raises(RateLimitError):
        provider(status=429, payload={})[0].get_quote("AAPL")
    with pytest.raises(ProviderError, match="FINNHUB_API_KEY"):
        provider(status=401, payload={})[0].get_quote("AAPL")


def test_tase_not_supported():
    p, s = provider(payload={})
    assert not p.supports("TEVA.TA") and p.supports("AAPL")
    with pytest.raises(ProviderError):
        p.get_quote("TEVA.TA")
    assert s.calls == []


def test_news_parsing_skips_bad_rows():
    p, _ = provider(payload=[
        {"headline": "Big news", "datetime": 1765000000, "url": "http://x", "source": "Reuters"},
        {"headline": "", "datetime": 1765000000},
        "garbage",
    ])
    items = p.get_company_news("AAPL", dt.date(2026, 12, 1), dt.date(2026, 12, 8))
    assert len(items) == 1 and items[0].news_source == "Reuters" and items[0].source == "finnhub"


def test_rate_limiter_sleeps_when_window_full():
    t = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        t[0] += s

    rl = RateLimiter(2, 60.0, clock=lambda: t[0], sleep=sleep)
    rl.acquire(); rl.acquire()
    t[0] = 10.0
    rl.acquire()
    assert slept == [50.0]
