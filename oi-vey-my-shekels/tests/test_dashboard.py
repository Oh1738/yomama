"""Step 7 dashboard, offline: the API on made-up SAMPLE data, the safety checks around the one
write (a decision), the behavior guard through the page, and the portfolio-vs-index math on
numbers small enough to check by hand."""

import datetime as dt
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import NOW
from helpers import pass_gate
from oivey.analysis.snapshot import SP500, TA125
from oivey.dashboard import app as dash_app
from oivey.dashboard import data, sample
from oivey.dashboard.series import FX_PAIR, portfolio_series
from oivey.data.providers.base import PriceBar, PriceProvider, Quote
from oivey.data.service import MarketData
from oivey.data.store import Store
from oivey.journal import set_user_setting
from oivey.money_health.gate import save_answers
from oivey.portfolio import log_trade, portfolio_view
from oivey.watcher import LAST_RUN_MARK

STATIC = Path(dash_app.__file__).parent / "static"
JSON_POST = {"Content-Type": "application/json", "X-Oivey": "1"}


@pytest.fixture
def sample_md(tmp_path):
    return sample.build_sample_market_data(tmp_path / "s.db", now=NOW)


@pytest.fixture
def client(sample_md):
    app = dash_app.create_app(lambda: sample_md, sample=True, allowed_hosts=["localhost"], clock=lambda: NOW)
    return TestClient(app, base_url="http://localhost")


def open_pick(client, ticker):
    picks = client.get("/api/dash").json()["approval"]["picks"]
    return next(p for p in picks if p["ticker"] == ticker)


# ------------------------------------------------------------------ the page
def test_page_and_no_buy_button_anywhere(client):
    r = client.get("/")
    assert r.status_code == 200 and "OI VEY MY SHEKELS_" in r.text and "not financial advice" in r.text
    js = (STATIC / "app.js").read_text()
    # hard rule 1: no buy/sell/order button - the only POST is the decision journal
    labels = {x for x in re.findall(r'["`]([^"`\n]{2,40})["`]', js) if x.upper() == x and re.search("[A-Z]", x)}
    assert {"APPROVE", "REJECT", "WAIT 24H"} <= labels  # the three decision buttons, and nothing that trades:
    assert not any(re.search(r"\b(BUY|SELL|ORDER|TRADE)\b", lbl) for lbl in labels), labels
    assert re.findall(r'method: "(\w+)"', js) == ["POST"] and "/decision" in js
    assert ".innerHTML" not in js and "insertAdjacentHTML" not in js  # data is never parsed as HTML
    assert client.get("/static/style.css").status_code == 200


def test_dash_payload_on_sample_data(client):
    d = client.get("/api/dash").json()
    assert d["sample"] is True and d["problems"] == []
    assert {m["label"] for m in d["header"]["markets"]} == {"TASE", "NYSE"}
    assert d["header"]["watcher_last"] is not None
    mh = d["money_health"]
    assert mh["passed"] and mh["chips"][0] == {**mh["chips"][0], "label": "MONEY HEALTH", "value": "PASS"}
    assert any(c["label"] == "CORE / SATELLITE" for c in mh["chips"])
    rows = {r["ticker"]: r for r in d["holdings"]["rows"]}
    assert rows["DEMOTA125.TA"]["core"] and not rows["DEMOTA125.TA"]["over_cap"]  # core funds: no per-stock cap
    assert [r["core"] for r in d["holdings"]["rows"]] == sorted(r["core"] for r in d["holdings"]["rows"])  # core last
    assert all(r["price_source"].startswith("sample (made-up)") for r in d["holdings"]["rows"])  # source on every price
    assert rows["DEMOA.TA"]["score"] == 81 and rows["DEMOA.TA"]["strategy"]
    picks = d["approval"]["picks"]
    assert [p["ticker"] for p in picks] == ["DEMOE.TA", "DEMOF"]
    e, f = picks
    assert e["can_approve"] and e["crisis"]["lines"] and e["flags"][0]["severity"] == "medium"
    assert e["suggested_ils"] > 0
    assert f["status"] == "waiting" and not f["can_approve"] and f["can_decide"]
    s = d["series"]
    assert s["points"] and s["summary"]["excess"] == pytest.approx(s["summary"]["you"] - s["summary"]["blend"])
    assert any(m["kind"] == "move" and "DEMOA.TA" in m["title"] for m in s["markers"])
    assert all(m["label"] == "overlapped" for m in s["markers"])
    assert not any("caused" in (m["detail"] + m["title"]).lower() for m in s["markers"])  # hard rule 4
    assert d["alerts"] and d["scoreboard"]["line"].startswith("Scoreboard:")


def test_other_pages(client):
    p = client.get("/api/picks").json()
    assert {x["ticker"] for x in p["decided"]} == {"DEMOG.TA", "DEMOH"} and p["decided"][0]["history"]
    assert "header" in p
    w = client.get("/api/watcher").json()
    assert {s["key"] for s in w["settings"]} >= {"max_position_pct", "spike_pct"} and w["core_tickers"]
    st = client.get("/api/strategies").json()
    assert len(st["cards"]) >= 10 and all(c["evidence"] for c in st["cards"])
    sb = client.get("/api/scoreboard").json()
    assert {r["status"] for r in sb["rows"]} == {"approved", "rejected"}


def test_stock_chart_and_errors(client):
    c = client.get("/api/chart/DEMOA.TA").json()
    assert c["points"] and c["benchmark"] == TA125
    jump = [m for m in c["moves"] if m["stock_return"] > 0.1]
    assert jump and any(o["kind"] == "company" for o in jump[0]["overlaps"])
    assert all(o["label"].startswith("happened at the same time") for m in c["moves"] for o in m["overlaps"])
    assert client.get("/api/chart/NOPE").status_code == 502  # not in the sample -> data-source error, as JSON
    assert "error" in client.get("/api/chart/NOPE").json()
    assert client.get("/api/chart/bad$ticker").status_code == 422


# ------------------------------------------------------------- the one write
def test_decision_needs_page_header_same_origin_and_json(client):
    pid = open_pick(client, "DEMOE.TA")["id"]
    body = {"decision": "reject", "reason": "too expensive"}
    url = f"/api/picks/{pid}/decision"
    assert client.post(url, json=body).status_code == 403  # no X-Oivey header (a form on another site can't add it)
    assert client.post(url, json=body, headers={**JSON_POST, "Origin": "http://evil.example"}).status_code == 403
    assert client.post(url, content='{"decision":"reject","reason":"too expensive"}',
                       headers={"Content-Type": "text/plain", "X-Oivey": "1"}).status_code in (415, 422)
    assert client.post(url, json={"decision": "reject", "reason": "x"}, headers=JSON_POST).status_code == 422
    assert client.post(url, json={"decision": "buy", "reason": "go go go"}, headers=JSON_POST).status_code == 422
    assert open_pick(client, "DEMOE.TA")["status"] == "pending"  # nothing above changed anything
    ok = client.post(url, json=body, headers={**JSON_POST, "Origin": "http://localhost"})
    assert ok.status_code == 200 and ok.json()["pick"]["status"] == "rejected"
    again = client.post(url, json=body, headers=JSON_POST)
    assert again.status_code == 400 and "already rejected" in again.json()["error"]


def test_dns_rebinding_host_is_refused(client):
    assert client.get("/api/dash", headers={"Host": "evil.example"}).status_code == 400


def test_approve_logs_but_buys_nothing(client, sample_md):
    pid = open_pick(client, "DEMOE.TA")["id"]
    trades_before = sample_md.store.conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
    r = client.post(f"/api/picks/{pid}/decision", json={"decision": "approve", "reason": "fits the satellite"},
                    headers=JSON_POST).json()
    assert r["pick"]["status"] == "approved" and not r["auto_waited"] and "Nothing was bought" in r["message"]
    assert sample_md.store.conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == trades_before
    reasons = [x["reason"] for x in sample_md.store.conn.execute("SELECT reason FROM decisions WHERE pick_id=?", (pid,))]
    assert reasons == ["fits the satellite"]


def test_cooling_off_pick_cannot_be_approved_yet(client):
    pid = open_pick(client, "DEMOF")["id"]
    r = client.post(f"/api/picks/{pid}/decision", json={"decision": "approve", "reason": "ok now"}, headers=JSON_POST)
    assert r.status_code == 400 and "cooling off" in r.json()["error"]


def test_behavior_guard_through_the_page(tmp_path, monkeypatch):
    """Approving right after a +15% day turns into a forced 24h wait and shows the crisis card."""
    monkeypatch.setattr(sample, "JUMPS", sample.JUMPS + [("DEMOE.TA", 1, 0.15)])
    md = sample.build_sample_market_data(tmp_path / "g.db", now=NOW)
    c = TestClient(dash_app.create_app(lambda: md, sample=True, allowed_hosts=["localhost"], clock=lambda: NOW),
                   base_url="http://localhost")
    pid = open_pick(c, "DEMOE.TA")["id"]
    r = c.post(f"/api/picks/{pid}/decision", json={"decision": "approve", "reason": "it is flying"}, headers=JSON_POST).json()
    assert r["auto_waited"] and r["pick"]["status"] == "waiting" and r["guard"]["triggered"]
    assert "NOT approved yet" in r["message"] and r["crisis_lines"]


def test_gate_failing_hides_picks(client, sample_md):
    save_answers(sample_md.store, high_interest_debt=5000)
    d = client.get("/api/dash").json()
    assert not d["money_health"]["passed"] and d["approval"]["hidden"] and d["approval"]["picks"] == []
    assert any("debt" in f.lower() for f in d["approval"]["fixes"])
    assert client.get("/api/picks").json()["open"]["hidden"]


# -------------------------------------------------------------- header times
def test_header_watcher_times(tmp_path):
    store = Store(tmp_path / "h.db")  # NOW: TASE open, US not yet
    h = data.header(store, NOW)
    assert h["watcher_last"] is None and "not running" in h["watcher_next_text"]
    store.set_mark(LAST_RUN_MARK, NOW - dt.timedelta(minutes=2))
    h = data.header(store, NOW)
    assert h["watcher_next"] == "2026-12-10T12:03:00Z" and h["watcher_next_text"] is None
    sat = dt.datetime(2026, 12, 12, 12, 0, tzinfo=dt.timezone.utc)  # Saturday: both closed
    h = data.header(store, sat)
    assert all(m["state"] == "closed" for m in h["markets"]) and h["watcher_next_text"] == "at the next market open"


# --------------------------------------------------- portfolio vs index math
D0, D1, D2 = dt.date(2026, 12, 7), dt.date(2026, 12, 8), dt.date(2026, 12, 9)


class Book(PriceProvider):
    name = "book"

    def __init__(self, closes):
        self.closes = closes

    def get_history(self, ticker, start, end):
        return [PriceBar(ticker=ticker, date=d, open=c, high=c, low=c, close=c, adj_close=c, volume=1,
                         currency="USD", source="book", fetched_at=NOW)
                for d, c in zip((D0, D1, D2), self.closes.get(ticker, [])) if start <= d <= end]

    def get_quote(self, ticker):
        c = self.closes[ticker][-1]
        return Quote(ticker=ticker, price=c, source="book", fetched_at=NOW)


def at(d):
    return dt.datetime.combine(d, dt.time(10), dt.timezone.utc)


def series_for(tmp_path, closes, trades):
    md = MarketData(Store(tmp_path / "p.db"), Book(closes))
    for t, side, n, price, d in trades:
        log_trade(md.store, t, side, n, price, traded_at=at(d))
    return portfolio_series(md, md.store, now=NOW, days=30)


def test_series_by_hand(tmp_path):
    s = series_for(tmp_path, {"X.TA": [100, 110, 121], TA125: [1000, 1000, 1100], SP500: [10, 10, 10],
                              FX_PAIR: [3.5, 3.5, 3.5]}, [("X.TA", "buy", 10, 100, D0)])
    p = s.points
    assert [q.date for q in p] == [D0, D1, D2]
    assert [round(q.you, 4) for q in p] == [1, 1.1, 1.21]
    assert [round(q.blend, 4) for q in p] == [1, 1, 1.1]  # TA-125: flat, then +10%
    assert [q.value_ils for q in p] == [1000, 1100, 1210]
    assert s.summary()["excess"] == pytest.approx(0.11)
    assert all("X.TA" in src or src.split(":")[0] in (TA125, SP500, FX_PAIR) for src in s.sources)


def test_series_ignores_money_added(tmp_path):
    """Buying more isn't 'performance': time-weighted return stays the stock's return."""
    s = series_for(tmp_path, {"X.TA": [100, 110, 121], TA125: [1000, 1000, 1000], SP500: [10, 10, 10],
                              FX_PAIR: [3.5, 3.5, 3.5]},
                   [("X.TA", "buy", 10, 100, D0), ("X.TA", "buy", 90, 110, D1)])
    assert round(s.points[-1].you, 4) == 1.21 and s.points[-1].value_ils == 100 * 121


def test_series_usd_holding_in_shekels(tmp_path):
    """A US stock flat in dollars while the dollar gains 10%: +10% for you in ILS, and the S&P 500
    in ILS gains the same, so 'vs your index mix' is 0 - the currency isn't stock-picking skill."""
    s = series_for(tmp_path, {"Y": [50, 50, 50], SP500: [10, 10, 10], TA125: [1000, 1000, 1000],
                              FX_PAIR: [3.5, 3.85, 3.85]}, [("Y", "buy", 10, 50, D0)])
    assert round(s.points[-1].you, 4) == 1.1 and round(s.points[-1].blend, 4) == 1.1
    assert round(s.points[-1].sp500, 4) == 1.1 and s.summary()["excess"] == pytest.approx(0)


def test_series_empty_without_trades(tmp_path):
    md = MarketData(Store(tmp_path / "e.db"), Book({}))
    s = portfolio_series(md, md.store, now=NOW)
    assert s.points == [] and "first logged buy" in s.notes[0]


def test_empty_dashboard_has_no_problems(tmp_path):
    """A brand-new user: gate unanswered, nothing logged - the page explains, nothing crashes."""
    md = MarketData(Store(tmp_path / "n.db"), Book({TA125: [1000] * 3, SP500: [10] * 3}))
    d = data.dash(md, now=NOW)
    assert d["problems"] == [] and d["approval"]["hidden"] and d["money_health"]["status"] == "INCOMPLETE"
    assert d["holdings"]["rows"] == [] and d["series"]["points"] == [] and d["alerts"] == []


def test_core_fund_not_over_cap_in_portfolio(tmp_path):
    md = MarketData(Store(tmp_path / "c.db"), Book({"FUND.TA": [10, 10, 10], "X.TA": [5, 5, 5]}))
    pass_gate(md.store)
    log_trade(md.store, "FUND.TA", "buy", 100, 10, traded_at=at(D0))
    log_trade(md.store, "X.TA", "buy", 100, 5, traded_at=at(D0))
    set_user_setting(md.store, "core_tickers", "FUND.TA")
    v = {h.ticker: h for h in portfolio_view(md, md.store, now=NOW).holdings}
    assert v["FUND.TA"].core and not v["FUND.TA"].over_cap  # 67% but core
    assert v["X.TA"].over_cap  # 33% > 8%: a single stock over the cap still shows


# ------------------------------------------------------------------- startup
def test_only_listens_on_this_pc():
    with pytest.raises(SystemExit):
        dash_app.main(["--host", "0.0.0.0", "--no-browser"])
