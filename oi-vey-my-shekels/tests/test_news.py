"""News for US and TASE stocks: Yahoo parsing, relevance filter, source fallback."""

import datetime as dt

import pytest

from conftest import NOW, FakeProvider, FakeYfTicker, make_df
from oivey.data.providers.base import NewsItem, ProviderError
from oivey.data.providers.yahoo import YahooProvider, _name_keywords
from oivey.data.service import MarketData
from oivey.strategies.analyze import fetch_news


def story(title, when="2026-12-08T10:00:00Z", summary=None, provider="Globes", ticker="POLI.TA"):
    return {
        "id": title,
        "content": {
            "title": title,
            "summary": summary,
            "pubDate": when,
            "provider": {"displayName": provider},
            "canonicalUrl": {"url": f"https://finance.yahoo.com/{len(title)}"},
            "finance": {"stockTickers": [{"symbol": ticker}]},
        },
    }


class NewsDown(FakeYfTicker):
    @property
    def news(self):
        raise ConnectionError("403")


class InfoDown(FakeYfTicker):
    @property
    def info(self):
        raise RuntimeError("boom")

    @info.setter
    def info(self, value):
        pass


def yahoo_with(news, info=None):
    fake = FakeYfTicker(make_df([]), "ILA", info=info if info is not None else {"shortName": "BANK HAPOALIM B.M."})
    fake.news = news
    return YahooProvider(lambda t: fake)


def test_name_keywords_drop_generic_words():
    assert _name_keywords("POLI.TA", {"shortName": "BANK HAPOALIM B.M."}) == {"poli", "hapoalim"}
    assert _name_keywords("TEVA.TA", {"longName": "Teva Pharmaceutical Industries Limited"}) == {"teva"}
    assert "elbit" in _name_keywords("ESLT.TA", {"shortName": "Elbit Systems Ltd"})


def test_yahoo_news_for_tase_keeps_relevant_and_drops_the_rest():
    p = yahoo_with([
        story("Bank Hapoalim profit jumps on credit demand"),
        story("Miami condo developers repay loan", summary="...financing from Bank Hapoalim to fund..."),
        story("3 Cybersecurity Stocks for Safer Payment Systems"),            # off-topic tag
        story("Hapoalim old story", when="2026-11-01T10:00:00Z"),             # outside window
        story("Hapoalim bad date", when="not-a-date"),
        {"content": {"title": None}},
        "garbage",
    ])
    items = p.get_company_news("POLI.TA", dt.date(2026, 12, 3), dt.date(2026, 12, 10))
    assert [i.headline for i in items] == [
        "Bank Hapoalim profit jumps on credit demand",
        "Miami condo developers repay loan",
    ]
    first = items[0]
    assert first.source == "yahoo" and first.news_source == "Globes"
    assert first.published_at == dt.datetime(2026, 12, 8, 10, tzinfo=dt.timezone.utc)
    assert first.url.startswith("https://finance.yahoo.com/")


def test_yahoo_news_word_boundaries():
    p = yahoo_with([story("NICE launches AI agent"), story("Nicer weather lifts retail")],
                   info={"shortName": "NICE Ltd"})
    items = p.get_company_news("NICE.TA", dt.date(2026, 12, 1), dt.date(2026, 12, 10))
    assert [i.headline for i in items] == ["NICE launches AI agent"]


def test_yahoo_news_info_failure_falls_back_to_symbol():
    fake = InfoDown(make_df([]), "USD")
    fake.news = [story("TEVA shares rise", ticker="TEVA.TA"), story("Unrelated thing")]
    items = YahooProvider(lambda t: fake).get_company_news("TEVA.TA", dt.date(2026, 12, 1), dt.date(2026, 12, 10))
    assert [i.headline for i in items] == ["TEVA shares rise"]


def test_yahoo_news_network_error_is_provider_error():
    fake = NewsDown(make_df([]), "ILA")
    p = YahooProvider(lambda t: fake)
    with pytest.raises(ProviderError, match="Yahoo news failed for POLI.TA"):
        p.get_company_news("POLI.TA", dt.date(2026, 12, 1), dt.date(2026, 12, 10))


class NewsSource(FakeProvider):
    def __init__(self, name, result=None, error=None, us_only=False):
        super().__init__()
        self.name, self.result, self.error, self.us_only = name, result or [], error, us_only
        self.asked = []

    def supports(self, ticker):
        return not (self.us_only and "." in ticker)

    def get_company_news(self, ticker, start, end):
        self.asked.append((ticker, start, end))
        if self.error:
            raise self.error
        return self.result


def item(src):
    return NewsItem(ticker="X", headline=f"from {src}", published_at=NOW, source=src, fetched_at=NOW)


def test_tase_ticker_goes_to_yahoo_us_ticker_to_finnhub(store):
    finnhub = NewsSource("finnhub", [item("finnhub")], us_only=True)
    yahoo = NewsSource("yahoo", [item("yahoo")])
    md = MarketData(store, FakeProvider(), [finnhub, yahoo])
    assert md.get_company_news("teva.ta", now=NOW)[0].source == "yahoo"
    assert finnhub.asked == []
    assert md.get_company_news("AAPL", now=NOW)[0].source == "finnhub"
    assert yahoo.asked[0][1:] == (dt.date(2026, 12, 3), dt.date(2026, 12, 10))


def test_news_falls_back_when_first_source_fails(store):
    finnhub = NewsSource("finnhub", error=ProviderError("rate limited"))
    yahoo = NewsSource("yahoo", [item("yahoo")])
    md = MarketData(store, FakeProvider(), [finnhub, yahoo])
    assert md.get_company_news("AAPL", now=NOW)[0].source == "yahoo"


def test_news_all_sources_fail_is_reported_not_fatal(store):
    md = MarketData(store, FakeProvider(), [NewsSource("yahoo", error=ProviderError("down"))])
    with pytest.raises(ProviderError, match="down"):
        md.get_company_news("POLI.TA", now=NOW)
    news, note = fetch_news(md, "POLI.TA")
    assert news is None and "every news source failed" in note and "down" in note


def test_no_news_source_note(store):
    md = MarketData(store, FakeProvider(), [NewsSource("finnhub", us_only=True)])
    assert fetch_news(md, "POLI.TA") == (None, "news (no news source covers this ticker)")


def test_empty_news_is_said_out_loud():
    from helpers import healthy_financials, snapshot
    from oivey.analysis.metrics import compute_metrics
    from oivey.analysis.red_flags import scan
    snap = snapshot(fin=healthy_financials())
    md_text = scan(snap, compute_metrics(snap), []).to_markdown()
    assert "no stories about this company in the last 7 days" in md_text
    assert "no stories" not in scan(snap, compute_metrics(snap), None).to_markdown()
