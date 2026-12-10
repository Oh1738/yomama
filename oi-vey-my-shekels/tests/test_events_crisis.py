"""Step 5 offline: events file, abnormal moves, crisis report card, explain a move, chart data."""

import datetime as dt
import random

import pandas as pd
import pytest

from conftest import NOW, FakeYfTicker
from helpers import bars
from oivey.analysis import events as ev
from oivey.analysis.abnormal import find_abnormal_moves, move_on
from oivey.analysis.crisis import crisis_card, measure
from oivey.analysis.events import CrisisWindow, EventsFileError, WorldEvent
from oivey.analysis.explain import OVERLAP_LABEL, chart_data, explain_move, match_events
from oivey.data.providers.base import CompanyEvent, NewsItem, PriceProvider, ProviderError, Quote, RateLimitError
from oivey.data.providers.yahoo import YahooProvider
from oivey.data.service import MarketData

TODAY = NOW.date()


def weekdays(start, end):
    d, out = start, []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def noisy(days, seed, swing=0.01, shocks=None):
    """Closes with ~1% daily noise; shocks = {date: extra return}."""
    rnd, p, out = random.Random(seed), 100.0, []
    for d in days:
        p *= 1 + rnd.gauss(0, swing) + (shocks or {}).get(d, 0.0)
        out.append((d, p))
    return out


# ------------------------------------------------------------------ events file
def test_events_file_is_sourced_and_valid():
    events = ev.load_world_events()
    assert len(events) >= 20
    assert all(e.source.startswith("https://") for e in events)
    crises = [e for e in events if e.crisis]
    assert {"2008 financial crisis", "COVID crash 2020", "2022 rate hikes", "Oct 7 war 2023"} <= {e.crisis.name for e in crises}
    assert [e.date for e in events] == sorted(e.date for e in events)


def test_region_filter():
    il = {e.title for e in ev.world_events_for("TEVA.TA")}
    us = {e.title for e in ev.world_events_for("AAPL")}
    assert "October 7 attack on Israel; war begins" in il and "October 7 attack on Israel; war begins" not in us
    assert "US presidential election" in us and "US presidential election" not in il
    assert "Lehman Brothers files for bankruptcy" in il & us  # global


def test_bad_events_file_gives_clear_error(tmp_path):
    bad = tmp_path / "events.yaml"
    bad.write_text("events:\n  - date: 2020-01-01\n    title: x\n    category: war\n    region: Mars\n    source: https://x.y\n")
    with pytest.raises(EventsFileError, match="mistake"):
        ev.load_world_events(bad)
    with pytest.raises(EventsFileError, match="not found"):
        ev.load_world_events(tmp_path / "nope.yaml")
    with pytest.raises(ValueError):
        CrisisWindow(name="x", start=dt.date(2020, 2, 1), end=dt.date(2020, 1, 1))


def test_sync_world_events_only_writes_on_change(store):
    assert ev.sync_world_events(store, now=NOW) is True
    n = store.conn.execute("SELECT COUNT(*) FROM events WHERE scope='world'").fetchone()[0]
    assert n == len(ev.load_world_events())
    assert ev.sync_world_events(store, now=NOW) is False
    assert store.conn.execute("SELECT COUNT(*) FROM events WHERE scope='world'").fetchone()[0] == n


# --------------------------------------------------------------- abnormal moves
DAYS = weekdays(dt.date(2025, 1, 1), dt.date(2026, 6, 30))
SPIKE = dt.date(2026, 3, 4)


def test_spike_vs_index_is_flagged_but_market_wide_move_is_not():
    idx = noisy(DAYS, 1, swing=0.008)
    stock = noisy(DAYS, 2, shocks={SPIKE: 0.12})
    flagged = find_abnormal_moves(bars("S", stock), bars("I", idx))
    days = [m for m in flagged if m.period == "day"]
    assert SPIKE in {m.date for m in days}
    spike = next(m for m in days if m.date == SPIKE)
    assert spike.direction == "up" and spike.sigmas >= 3
    assert spike.abnormal == pytest.approx(spike.stock_return - spike.index_return)
    # same shock in the index too -> abnormal ~0 -> not flagged, but "market moved too"
    idx2 = noisy(DAYS, 1, swing=0.008, shocks={SPIKE: 0.12})
    m = move_on(bars("S", noisy(DAYS, 2, shocks={SPIKE: 0.12})), bars("I", idx2), SPIKE)
    assert m.market_moved_too and abs(m.abnormal) < 0.05


def test_no_flags_before_there_is_a_normal_to_compare_with():
    early = DAYS[:50]
    stock = noisy(early, 2, shocks={early[30]: 0.3})
    assert find_abnormal_moves(bars("S", stock), bars("I", noisy(early, 1))) == []


def test_slow_slide_flagged_as_a_week():
    week = [d for d in DAYS if dt.date(2026, 4, 6) <= d <= dt.date(2026, 4, 10)]
    shocks = {d: -0.022 for d in week}  # ~2 sigma a day: no single day flagged, the week is
    flagged = find_abnormal_moves(bars("S", noisy(DAYS, 2, shocks=shocks)), bars("I", noisy(DAYS, 1, swing=0.008)),
                                  start=dt.date(2026, 4, 1), end=dt.date(2026, 4, 30))
    weeks = [m for m in flagged if m.period == "week"]
    assert any(m.date == dt.date(2026, 4, 10) and m.abnormal < 0 for m in weeks)


# ---------------------------------------------------------------- crisis card
CRISIS = WorldEvent(date=dt.date(2020, 2, 20), title="crash", category="crisis", region="global",
                    source="https://example.org/crash",
                    crisis=CrisisWindow(name="Test crash", start=dt.date(2020, 2, 19), end=dt.date(2020, 4, 30)))


def path(points):
    """Piecewise-linear closes through (date, price) points, every weekday."""
    out = []
    for (d0, p0), (d1, p1) in zip(points, points[1:]):
        span = (d1 - d0).days
        for d in weekdays(d0, d1 - dt.timedelta(days=1)):
            out.append((d, p0 + (p1 - p0) * (d - d0).days / span))
    out.append(points[-1])
    return out


D = dt.date
INDEX = path([(D(2019, 6, 3), 100), (D(2020, 2, 19), 100), (D(2020, 3, 23), 70), (D(2020, 9, 1), 100), (D(2022, 1, 3), 130)])


def test_crisis_numbers_by_hand():
    # Stock falls 40% (index 30%), back at 100 on 2020-06-01, then outruns the index.
    stock = path([(D(2019, 6, 3), 100), (D(2020, 2, 19), 100), (D(2020, 3, 23), 60), (D(2020, 6, 1), 100), (D(2022, 1, 3), 180)])
    r = measure(CRISIS, bars("S", stock), bars("I", INDEX), today=D(2022, 1, 3))
    assert r.stock.drop == pytest.approx(-0.40) and r.index.drop == pytest.approx(-0.30)
    assert r.vs_index == pytest.approx(-0.10)
    assert r.stock.low_date == D(2020, 3, 23) and r.stock.recovered_on == D(2020, 6, 1)
    assert r.stock.days_to_recover == (D(2020, 6, 1) - D(2020, 3, 23)).days
    assert r.verdict == "came back stronger"
    assert r.score == pytest.approx(25 - 10 * 1.25 + 50)


def test_stayed_broken_not_listed_and_held_up():
    broken = path([(D(2019, 6, 3), 100), (D(2020, 2, 19), 100), (D(2020, 3, 23), 50), (D(2023, 1, 2), 70)])
    r = measure(CRISIS, bars("S", broken), bars("I", INDEX), today=D(2023, 1, 2))
    assert r.verdict == "stayed broken" and r.stock.recovered_on is None and r.score == pytest.approx(25 - 20 * 1.25)
    recent = measure(CRISIS, bars("S", broken), bars("I", INDEX), today=D(2021, 1, 4))
    assert recent.verdict == "not recovered yet"
    late = path([(D(2020, 6, 1), 10), (D(2021, 1, 4), 12)])
    assert measure(CRISIS, bars("S", late), bars("I", INDEX), today=D(2021, 1, 4)).verdict == "not listed yet"
    calm = path([(D(2019, 6, 3), 100), (D(2020, 2, 19), 100), (D(2020, 3, 23), 97), (D(2021, 1, 4), 110)])
    assert measure(CRISIS, bars("S", calm), bars("I", INDEX), today=D(2021, 1, 4)).verdict == "held up"


def test_card_average_and_minimum_for_overall():
    stock = path([(D(2019, 6, 3), 100), (D(2020, 2, 19), 100), (D(2020, 3, 23), 60), (D(2020, 6, 1), 100), (D(2022, 1, 3), 180)])
    one = crisis_card("S", bars("S", stock), "I", bars("I", INDEX), [CRISIS], today=D(2022, 1, 3))
    assert one.score == pytest.approx(62.5) and not one.counts_in_overall
    assert "not counted" in one.explanation
    md = one.to_markdown()
    assert "Test crash" in md and "-40%" in md and "source:" in md


def test_overall_blends_crisis_only_when_it_counts():
    from helpers import healthy_financials, snapshot
    from oivey.strategies.analyze import METHOD_BLEND, METHOD_CARDS, analyze_snapshot

    snap = snapshot(fin=healthy_financials())
    stock = path([(D(2019, 6, 3), 100), (D(2020, 2, 19), 100), (D(2020, 3, 23), 60), (D(2020, 6, 1), 100), (D(2022, 1, 3), 180)])
    two = CRISIS.model_copy(update={"crisis": CRISIS.crisis.model_copy(update={"name": "Again"})})
    card = crisis_card("S", bars("S", stock), "I", bars("I", INDEX), [CRISIS, two], today=D(2022, 1, 3))
    assert card.counts_in_overall
    plain = analyze_snapshot(snap)
    blended = analyze_snapshot(snap, crisis=card)
    assert plain.score_method == METHOD_CARDS and blended.score_method == METHOD_BLEND
    assert blended.overall_score == pytest.approx(round(0.85 * plain.overall_score + 0.15 * card.score, 1))
    assert "Crisis report card" in blended.to_markdown() and "coming in build step" not in blended.to_markdown()


# ------------------------------------------------------------------ explain
def ce(day, kind="earnings", title="Earnings report: EPS 1 vs 0.8 expected (+25.0% surprise)"):
    return CompanyEvent(ticker="S", date=day, kind=kind, title=title, source="yahoo:earnings_dates", fetched_at=NOW)


def test_match_order_and_overlap_wording():
    idx = noisy(DAYS, 1, swing=0.008, shocks={SPIKE: -0.06})
    stock = noisy(DAYS, 2, shocks={SPIKE: -0.2})
    m = move_on(bars("S", stock), bars("I", idx), SPIKE)
    assert m.flagged and m.market_moved_too
    world = [WorldEvent(date=SPIKE - dt.timedelta(days=1), title="War starts", category="war", region="IL",
                        source="https://example.org/war"),
             WorldEvent(date=dt.date(2026, 1, 1), title="Long crisis", category="crisis", region="global",
                        source="https://example.org/c",
                        crisis=CrisisWindow(name="Long", start=dt.date(2026, 1, 1), end=dt.date(2026, 12, 1))),
             WorldEvent(date=dt.date(2025, 1, 5), title="Unrelated", category="election", region="IL",
                        source="https://example.org/e")]
    company = [ce(SPIKE - dt.timedelta(days=1)), ce(SPIKE - dt.timedelta(days=30)), ce(SPIKE, "dividend", "Dividend 1")]
    o = match_events(m, company, world, "TA-125")
    assert [x.kind for x in o] == ["company", "company", "market", "world", "crisis"]
    assert all(x.label == OVERLAP_LABEL for x in o)
    assert "Unrelated" not in " ".join(x.title for x in o)


class EventsMarket(PriceProvider):
    """Prices with one spike on SPIKE, company events, a name - all offline."""

    name = "fake"

    def __init__(self, fail_events=False):
        self.fail_events = fail_events
        self.event_calls = 0

    def get_history(self, ticker, start, end):
        days = weekdays(dt.date(2024, 1, 1), TODAY)
        series = noisy(days, 1, 0.008) if ticker.startswith("^") else noisy(days, 2, shocks={SPIKE: 0.15})
        return [b for b in bars(ticker, series) if start <= b.date <= end]

    def get_quote(self, ticker):
        return Quote(ticker=ticker, price=1.0, source="fake", fetched_at=NOW)

    def get_company_events(self, ticker):
        self.event_calls += 1
        if self.fail_events:
            raise ProviderError("yahoo down")
        return [ce(SPIKE).model_copy(update={"ticker": ticker})]

    def get_company_name(self, ticker):
        return "Acme Widgets"


class FakeNews:
    def __init__(self, limited=False):
        self.limited, self.calls = limited, []

    def search(self, query, start, end, ticker="", max_records=8, today=None):
        self.calls.append((query, start, end))
        if self.limited:
            raise RateLimitError("GDELT is rate-limiting")
        at = dt.datetime.combine(end, dt.time(9), dt.timezone.utc)
        return [NewsItem(ticker=ticker, headline=h, url="https://news.example/acme", published_at=at,
                         news_source="news.example", source="gdelt", fetched_at=NOW)
                for h in ("Acme beats estimates", "Partner of a big firm rises", "אקמי מזנקת")]


def test_explain_move_end_to_end(store):
    news = FakeNews()
    md = MarketData(store, EventsMarket(), news_search=news)
    r = explain_move(md, "ACME", SPIKE, now=NOW)
    assert len(r.moves) == 1 and r.moves[0].move.flagged
    kinds = [o.kind for o in r.moves[0].overlaps]
    assert kinds[0] == "company" and "news" in kinds
    assert news.calls[0][0] == '"Acme Widgets"'
    titles = [o.title for o in r.moves[0].overlaps if o.kind == "news"]
    assert titles == ["Acme beats estimates", "אקמי מזנקת"] and "1 that didn't name" in r.moves[0].news_note
    text = r.to_markdown()
    assert "happened at the same time" in text.lower() and "caused" not in text.lower()
    assert "not financial advice" in text.lower() and "fetched" in text


def test_explain_survives_rate_limit_and_missing_events(store):
    news = FakeNews(limited=True)
    md = MarketData(store, EventsMarket(fail_events=True), news_search=news)
    r = explain_move(md, "ACME", now=NOW)  # no date: biggest unusual moves of the year
    assert r.moves and SPIKE in {m.move.date for m in r.moves}
    assert len(news.calls) == 1  # stopped asking after the first 429
    assert any("rate-limiting" in (m.news_note or "") for m in r.moves)
    assert any("company events unavailable" in n for n in r.notes)


def test_company_events_cached_and_stale_cache_used_on_failure(store):
    prov = EventsMarket()
    md = MarketData(store, prov)
    assert len(md.get_company_events("ACME", now=NOW)) == 1
    md.get_company_events("ACME", now=NOW + dt.timedelta(hours=5))
    assert prov.event_calls == 1
    prov.fail_events = True
    got = md.get_company_events("ACME", now=NOW + dt.timedelta(days=10))
    assert prov.event_calls == 2 and len(got) == 1 and got[0].source == "yahoo:earnings_dates"


def test_chart_data_has_abnormal_moves_with_overlaps(store):
    """Step 5 'done' check: chart data includes abnormal moves with overlapping events."""
    md = MarketData(store, EventsMarket())
    c = chart_data(md, "ACME", years=1, now=NOW)
    assert c.points and c.points[0].index_rebased == pytest.approx(c.points[0].close)
    spike = next(m for m in c.abnormal_moves if m.move.date == SPIKE)
    assert spike.overlaps and spike.overlaps[0].kind == "company"
    assert any(mk.kind == "company" and mk.label == "overlapped" for mk in c.markers)
    assert "fetched" in c.source


# --------------------------------------------------------------- yahoo events
class EventsTicker(FakeYfTicker):
    def __init__(self, info, earnings=None, splits=None, dividends=None):
        super().__init__(pd.DataFrame(), None, info=info)
        self._earn, self.splits, self.dividends = earnings, splits, dividends

    def get_earnings_dates(self, limit=12):
        return self._earn


def earn_df(rows):
    idx = pd.DatetimeIndex([pd.Timestamp(d) for d, *_ in rows]).tz_localize("America/New_York")
    return pd.DataFrame({"EPS Estimate": [r[1] for r in rows], "Reported EPS": [r[2] for r in rows],
                         "Surprise(%)": [r[3] for r in rows]}, index=idx)


def test_yahoo_company_events_parsing_and_agorot():
    t = EventsTicker(
        {"longName": "Acme Ltd"},
        earnings=earn_df([("2026-11-03 07:00", 0.72, 0.86, 19.3), ("2026-11-03 07:00", 0.72, 0.86, 19.3),
                          ("2027-01-27 07:00", 0.66, float("nan"), float("nan"))]),
        splits=pd.Series([2.0, 0.1], index=pd.to_datetime(["2020-08-31", "2022-01-03"])),
        dividends=pd.Series([150.0], index=pd.to_datetime(["2026-05-01"])),
    )
    y = YahooProvider(ticker_factory=lambda s: t)
    out = y.get_company_events("ACME.TA")
    by = {(e.kind, e.date): e.title for e in out}
    assert by[("earnings", dt.date(2026, 11, 3))] == "Earnings report: EPS 0.86 vs 0.72 expected (+19.3% surprise)"
    assert sum(1 for e in out if e.kind == "earnings") == 2  # duplicate row dropped, future one kept
    assert by[("split", dt.date(2020, 8, 31))] == "2-for-1 stock split"
    assert by[("split", dt.date(2022, 1, 3))] == "1-for-10 reverse split"
    assert by[("dividend", dt.date(2026, 5, 1))].startswith("Dividend 1.5 ")  # 150 agorot = 1.5 ILS


def test_tase_borrows_earnings_from_same_company_us_listing_only():
    old = earn_df([("2013-08-01 07:00", 1.21, 1.2, -0.8)])
    new = earn_df([("2026-11-03 07:00", 0.72, 0.86, 19.3)])
    tickers = {"TEVA.TA": EventsTicker({"shortName": "TEVA PHARMA IND"}, earnings=old),
               "TEVA": EventsTicker({"longName": "Teva Pharmaceutical Industries Limited", "quoteType": "EQUITY"}, earnings=new)}
    out = YahooProvider(ticker_factory=tickers.__getitem__).get_company_events("TEVA.TA")
    assert [e.date for e in out if e.kind == "earnings"] == [dt.date(2026, 11, 3)]
    assert "US listing TEVA" in out[0].source
    # different company behind the same letters -> keep the stale TASE data
    tickers["TEVA"] = EventsTicker({"longName": "Other Corp", "quoteType": "EQUITY"}, earnings=new)
    out = YahooProvider(ticker_factory=tickers.__getitem__).get_company_events("TEVA.TA")
    assert [e.date for e in out if e.kind == "earnings"] == [dt.date(2013, 8, 1)]


def test_yahoo_events_all_parts_failing_raises():
    class Broken(EventsTicker):
        def get_earnings_dates(self, limit=12):
            raise RuntimeError("boom")

        @property
        def splits(self):
            raise RuntimeError("boom")

        @splits.setter
        def splits(self, v):
            pass

        @property
        def dividends(self):
            raise RuntimeError("boom")

        @dividends.setter
        def dividends(self, v):
            pass

    with pytest.raises(ProviderError, match="company events failed for X"):
        YahooProvider(ticker_factory=lambda s: Broken({})).get_company_events("X")


# ------------------------------------------------------- watcher + pick card
def test_previous_score_compares_same_method_only(store):
    from oivey.watcher import _previous_score

    def put(score, method, when):
        import json
        store.conn.execute("INSERT INTO scores (ticker, strategy_id, score, details_json, computed_at) VALUES (?,?,?,?,?)",
                           ("S", "overall", score, json.dumps({"method": method} if method else {}), when.isoformat()))
    put(80.0, None, NOW - dt.timedelta(days=3))            # old row from before step 5
    put(60.0, "cards+crisis-v1", NOW - dt.timedelta(days=2))
    assert _previous_score(store, "S", NOW)[0] == 80.0
    assert _previous_score(store, "S", NOW, method="cards+crisis-v1")[0] == 60.0


def test_pick_card_shows_crisis_lines(store):
    from types import SimpleNamespace
    from oivey.journal import create_pick

    card = crisis_card("S", bars("S", path([(D(2019, 6, 3), 100), (D(2020, 2, 19), 100), (D(2020, 3, 23), 60),
                                            (D(2020, 6, 1), 100), (D(2022, 1, 3), 180)])),
                       "I", bars("I", INDEX), [CRISIS], today=D(2022, 1, 3))
    a = SimpleNamespace(eligible_for_pick=True, ticker="S", passes=["Quality"], cards=[], price=10.0, currency="USD",
                        price_source="test", verdict=lambda: "ok", as_of=TODAY, overall_score=70.0,
                        red_flags=SimpleNamespace(model_dump_json=lambda exclude=None: '{"flags": []}'), crisis=card)
    from helpers import pass_gate
    pick, _ = create_pick(pass_gate(store), a, now=NOW)
    text = pick.to_markdown(now=NOW)
    assert "Crisis report card vs I (62/100)" in text and "Test crash: -40%, -10 pts vs index, came back stronger" in text


def test_partial_yahoo_answer_keeps_old_parts_and_retries_soon(store):
    from oivey.data.providers.base import PartialDataError

    prov = EventsMarket()
    md = MarketData(store, prov)
    md.get_company_events("ACME", now=NOW)  # cached: one earnings row

    def partial(ticker):
        prov.event_calls += 1
        raise PartialDataError("earnings: 401", [ce(D(2026, 5, 1), "dividend", "Dividend 1").model_copy(update={"ticker": ticker})])
    prov.get_company_events = partial
    got = md.get_company_events("ACME", now=NOW + dt.timedelta(days=4))
    assert sorted(e.kind for e in got) == ["dividend", "earnings"]  # old earnings kept
    md.get_company_events("ACME", now=NOW + dt.timedelta(days=4, minutes=30))
    assert prov.event_calls == 2  # within the hour: cache
    md.get_company_events("ACME", now=NOW + dt.timedelta(days=4, hours=2))
    assert prov.event_calls == 3  # retried after an hour, not 3 days
