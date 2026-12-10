"""GDELT client offline: rate limit pacing, 429 handling, parsing, 12-month window."""

import datetime as dt

import pytest

from conftest import NOW
from oivey.data.providers.base import NoDataError, ProviderError, RateLimitError
from oivey.data.providers.gdelt import MIN_INTERVAL, GdeltClient, company_query

TODAY = NOW.date()


class Resp:
    def __init__(self, status=200, text="", data=None):
        self.status_code, self.text, self._data = status, text, data

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data


class Session:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, params=None, timeout=None):
        self.calls.append(params)
        return self.responses.pop(0)


class Clock:
    def __init__(self):
        self.t, self.slept = 1000.0, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


@pytest.fixture(autouse=True)
def reset_limiter():
    GdeltClient._last_call = 0.0


ARTICLES = {"articles": [
    {"url": "https://a.example/1", "title": "Teva shares jump", "seendate": "20261103T141500Z", "domain": "a.example", "language": "English"},
    {"url": "https://b.example/2", "title": "טבע מזנקת", "seendate": "20261103T150000Z", "domain": "b.example", "language": "Hebrew"},
    {"url": "https://c.example/3", "title": "", "seendate": "20261103T150000Z"},
]}


def test_parses_articles_and_paces_requests():
    clock = Clock()
    s = Session(Resp(text="{...}", data=ARTICLES), Resp(text="", data=None))
    g = GdeltClient(session=s, clock=clock, sleep=clock.sleep)
    items = g.search('"Teva"', dt.date(2026, 11, 2), dt.date(2026, 11, 4), ticker="TEVA.TA", today=TODAY)
    assert [i.headline for i in items] == ["Teva shares jump", "טבע מזנקת"]
    assert items[1].news_source == "b.example (Hebrew)" and items[0].source == "gdelt"
    assert items[0].published_at == dt.datetime(2026, 11, 3, 14, 15, tzinfo=dt.timezone.utc)
    assert s.calls[0]["startdatetime"] == "20261102000000" and s.calls[0]["enddatetime"] == "20261104235959"
    assert g.search("x", dt.date(2026, 11, 2), dt.date(2026, 11, 4), today=TODAY) == []  # empty body = no matches
    assert clock.slept and clock.slept[0] == pytest.approx(MIN_INTERVAL)


def test_rate_limit_and_errors_are_friendly():
    g = GdeltClient(session=Session(Resp(429, "Please limit requests to one every 5 seconds")), sleep=lambda s: None)
    with pytest.raises(RateLimitError, match="rate-limiting"):
        g.search("x", TODAY, TODAY, today=TODAY)
    g = GdeltClient(session=Session(Resp(200, "Your search contained a phrase that is too short")), sleep=lambda s: None)
    with pytest.raises(ProviderError, match="too short"):
        g.search("x", TODAY, TODAY, today=TODAY)
    with pytest.raises(NoDataError, match="12 months"):
        g.search("x", dt.date(2020, 1, 1), dt.date(2020, 1, 3), today=TODAY)


def test_company_query_quotes_phrases():
    assert company_query("Teva") == "Teva"
    assert company_query('Leumi le-Israel') == '"Leumi le-Israel"'
