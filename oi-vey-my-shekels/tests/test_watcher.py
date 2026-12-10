"""The watcher, offline: triggers, dedupe, silence outside market hours, delivery + retry,
and a forced trigger reaching a (local, fake) Telegram server over real HTTP."""

import datetime as dt
import http.server
import json
import threading
from types import SimpleNamespace

import pytest
import requests

from conftest import NOW, FakeProvider
from oivey import watcher
from oivey.analysis.red_flags import RedFlag
from oivey.data.providers.base import NewsItem, ProviderError, Quote
from oivey.data.service import MarketData
from oivey.journal import set_user_setting, watch_add
from oivey.notify import NotifyError, TelegramNotifier
from oivey.portfolio import log_trade

# NOW = Thu 2026-12-10 12:00 UTC = 14:00 Israel: TASE open, US not yet.
SATURDAY = dt.datetime(2026, 12, 12, 12, 0, tzinfo=dt.timezone.utc)
BOUGHT = dt.datetime(2026, 6, 1, 12, tzinfo=dt.timezone.utc)


class Market(FakeProvider):
    """Controllable fake: quotes, holidays, news, earnings. Records every call."""

    def __init__(self):
        super().__init__()
        self.quotes: dict[str, tuple[float, float]] = {}
        self.no_bar_today: set[str] = set()
        self.news: dict[str, list[NewsItem]] = {}
        self.earnings: dict[str, list[dt.date]] = {}

    def get_history(self, ticker, start, end):
        self.calls.append(("history", ticker))
        out = super().get_history(ticker, start, end)
        self.calls.pop(-2)  # parent appended (start, end)
        return [b for b in out if not (ticker in self.no_bar_today and b.date == end)]

    def get_quote(self, ticker):
        self.calls.append(("quote", ticker))
        price, prev = self.quotes.get(ticker, (100.0, 100.0))
        cur = "ILS" if ticker.endswith(".TA") else "USD"
        return Quote(ticker=ticker, price=price, previous_close=prev, change_pct=(price / prev - 1) * 100,
                     currency=cur, quote_time=NOW - dt.timedelta(minutes=15), source="fake", fetched_at=NOW)

    def get_company_news(self, ticker, start, end):
        self.calls.append(("news", ticker))
        return self.news.get(ticker, [])

    def get_earnings_dates(self, ticker):
        return self.earnings.get(ticker, [])


class Inbox:
    name = "fake"

    def __init__(self, fail=False):
        self.sent: list[str] = []
        self.fail = fail

    def send(self, text):
        if self.fail:
            raise NotifyError("fake channel down")
        self.sent.append(text)


def fake_analysis(score=70.0, flags=()):
    return SimpleNamespace(overall_score=score, passes=["Quality"], price_source="fake closes",
                           red_flags=SimpleNamespace(flags=list(flags)))


@pytest.fixture
def setup(store, monkeypatch):
    mk = Market()
    md = MarketData(store, mk, [mk])
    calls = []
    monkeypatch.setattr(watcher, "analyze_stock", lambda md_, t, save=True: calls.append(t) or fake_analysis())
    return md, mk, calls


def test_silent_outside_market_hours(setup):
    md, mk, analyses = setup
    watch_add(md.store, "TEVA.TA")
    mk.quotes["TEVA.TA"] = (80.0, 100.0)  # -20%: would alert if anyone looked
    inbox = Inbox()
    r = watcher.run_once(md, [inbox], now=SATURDAY)
    assert r.markets == [] and r.checked == [] and r.new_alerts == []
    assert inbox.sent == [] and mk.calls == [] and analyses == []  # not one network call
    assert "silent by design" in r.to_text()


def test_us_stock_quiet_while_only_tase_is_open(setup):
    md, mk, _ = setup
    watch_add(md.store, "KO")
    mk.quotes["KO"] = (80.0, 100.0)
    r = watcher.run_once(md, [Inbox()], now=NOW)
    assert r.checked == [] and r.new_alerts == []
    assert not any(c == ("quote", "KO") for c in mk.calls)


def test_big_move_alert_once_then_escalates(setup):
    md, mk, _ = setup
    watch_add(md.store, "TEVA.TA")
    mk.quotes["TEVA.TA"] = (93.0, 100.0)  # -7%
    mk.quotes["^TA125.TA"] = (99.5, 100.0)
    inbox = Inbox()
    r = watcher.run_once(md, [inbox], now=NOW)
    assert [a.trigger for a in r.new_alerts] == ["move"] and r.sent == 1
    msg = inbox.sent[0]
    assert "TEVA.TA -7.0% today: 93.00 ILS (prev close 100.00)" in msg
    assert "TA-125 -0.5% today" in msg and "-6.5 pts" in msg
    assert "source: fake, price time 2026-12-10 13:45 Israel time" in msg and "delayed" in msg
    # 5 minutes later, same situation: silent
    assert watcher.run_once(md, [inbox], now=NOW + dt.timedelta(minutes=5)).new_alerts == []
    # it keeps falling past 2x the threshold: one more alert
    mk.quotes["TEVA.TA"] = (89.0, 100.0)
    r = watcher.run_once(md, [inbox], now=NOW + dt.timedelta(minutes=10))
    assert len(r.new_alerts) == 1 and "Alert level -10%" in r.new_alerts[0].text
    assert len(inbox.sent) == 2


def test_holiday_detected_from_missing_index_bar(setup):
    md, mk, _ = setup
    watch_add(md.store, "TEVA.TA")
    mk.quotes["TEVA.TA"] = (80.0, 100.0)
    mk.no_bar_today.add("^TA125.TA")
    r = watcher.run_once(md, [Inbox()], now=NOW)
    assert r.markets == [] and r.new_alerts == []
    assert any("holiday" in n for n in r.notes)


def test_stop_loss_default_and_explicit(setup):
    md, mk, _ = setup
    log_trade(md.store, "TEVA.TA", "buy", 10, 160.0, traded_at=BOUGHT)
    mk.quotes["TEVA.TA"] = (130.0, 131.0)  # 18.75% below cost, small move today
    r = watcher.run_once(md, [Inbox()], now=NOW)
    stop = [a for a in r.new_alerts if a.trigger == "stop_loss"]
    assert len(stop) == 1 and "130.00 ILS <= 136.00 (15% below your average cost 160.00)" in stop[0].text
    assert "never sells" in stop[0].text
    # explicit stop price wins over the default %
    set_user_setting(md.store, "stop_loss:TEVA.TA", "125")
    mk.quotes["TEVA.TA"] = (126.0, 131.0)
    r = watcher.run_once(md, [Inbox()], now=NOW + dt.timedelta(days=1))  # Friday
    assert not [a for a in r.new_alerts if a.trigger == "stop_loss"]
    mk.quotes["TEVA.TA"] = (124.0, 131.0)
    r = watcher.run_once(md, [Inbox()], now=NOW + dt.timedelta(days=1, minutes=5))
    assert [a.text for a in r.new_alerts if a.trigger == "stop_loss"][0].count("your stop price") == 1


def test_cap_alerts(setup):
    md, mk, _ = setup
    log_trade(md.store, "TEVA.TA", "buy", 10, 100.0, traded_at=BOUGHT)
    r = watcher.run_once(md, [Inbox()], now=NOW)
    cap = [a for a in r.new_alerts if a.trigger == "cap"]
    assert len(cap) == 1 and "100.0% of your portfolio - OVER your 8% cap" in cap[0].text


def test_core_index_fund_is_exempt_from_cap(setup):
    """An index fund marked core can be 100% of what's logged without 'OVER your cap' alerts."""
    md, mk, _ = setup
    log_trade(md.store, "TEVA.TA", "buy", 10, 100.0, traded_at=BOUGHT)
    set_user_setting(md.store, "core_tickers", "TEVA.TA")
    r = watcher.run_once(md, [Inbox()], now=NOW)
    assert not [a for a in r.new_alerts if a.trigger == "cap"]
    assert md.store.get_mark(watcher.LAST_RUN_MARK) == NOW  # the dashboard's "last check"


def test_daily_checks_score_drop_red_flag_earnings(setup, monkeypatch):
    md, mk, calls = setup
    watch_add(md.store, "TEVA.TA")
    md.store.conn.execute(
        "INSERT INTO scores (ticker, strategy_id, score, details_json, computed_at) VALUES (?,?,?,?,?)",
        ("TEVA.TA", "overall", 75.0, "{}", "2026-12-09T12:00:00+00:00"))
    flag = RedFlag(id="negative_cash_flow", severity="high", title="Burning cash", detail="FCF -5% of revenue",
                   source="fake statements")
    monkeypatch.setattr(watcher, "analyze_stock",
                        lambda md_, t, save=True: calls.append(t) or fake_analysis(60.0, [flag]))
    mk.earnings["TEVA.TA"] = [dt.date(2026, 12, 10), dt.date(2026, 12, 11)]  # Yahoo's 2-day estimate range
    r = watcher.run_once(md, [Inbox()], now=NOW)
    by = {a.trigger: a.text for a in r.new_alerts}
    assert "75 -> 60 (-15) since 2026-12-09" in by["score_drop"]
    assert "Burning cash" in by["red_flag"] and "Layer 2 FAILS" in by["red_flag"]
    assert "reports earnings TODAY" in by["earnings"]
    assert sum(a.trigger == "earnings" for a in r.new_alerts) == 1
    # daily = once a day: the next run doesn't re-analyze
    watcher.run_once(md, [Inbox()], now=NOW + dt.timedelta(minutes=5))
    assert calls == ["TEVA.TA"]


def test_daily_check_failure_is_retried(setup, monkeypatch):
    md, mk, _ = setup
    watch_add(md.store, "TEVA.TA")
    attempts = []

    def flaky(md_, t, save=True):
        attempts.append(t)
        if len(attempts) == 1:
            raise ProviderError("Yahoo hiccup")
        return fake_analysis()
    monkeypatch.setattr(watcher, "analyze_stock", flaky)
    r = watcher.run_once(md, [Inbox()], now=NOW)
    assert any("Yahoo hiccup" in e for e in r.errors)
    watcher.run_once(md, [Inbox()], now=NOW + dt.timedelta(minutes=5))
    watcher.run_once(md, [Inbox()], now=NOW + dt.timedelta(minutes=10))
    assert len(attempts) == 2


def test_negative_news_alert_once(setup):
    md, mk, _ = setup
    watch_add(md.store, "TEVA.TA")
    h = NewsItem(ticker="TEVA.TA", headline="Teva faces DOJ probe over pricing", url="https://x/1",
                 published_at=NOW - dt.timedelta(hours=2), news_source="Globes", source="yahoo", fetched_at=NOW)
    old = NewsItem(ticker="TEVA.TA", headline="Teva lawsuit settled", published_at=NOW - dt.timedelta(days=3),
                   source="yahoo", fetched_at=NOW)
    fine = NewsItem(ticker="TEVA.TA", headline="Teva launches generic", published_at=NOW, source="yahoo", fetched_at=NOW)
    mk.news["TEVA.TA"] = [h, old, fine]
    r = watcher.run_once(md, [Inbox()], now=NOW)
    news = [a for a in r.new_alerts if a.trigger == "news"]
    assert len(news) == 1 and "matches 'probe'" in news[0].text and "Keyword match only" in news[0].text
    # an hour later the same headline is still there: no repeat
    r = watcher.run_once(md, [Inbox()], now=NOW + dt.timedelta(hours=1))
    assert not [a for a in r.new_alerts if a.trigger == "news"]
    assert sum(1 for c in mk.calls if c == ("news", "TEVA.TA")) == 2  # hourly, not every 5 min


def test_failed_delivery_retried_then_expires(setup):
    md, mk, _ = setup
    watch_add(md.store, "TEVA.TA")
    mk.quotes["TEVA.TA"] = (90.0, 100.0)
    down = Inbox(fail=True)
    r = watcher.run_once(md, [down], now=NOW)
    assert r.failed == 1 and any("fake channel down" in e for e in r.errors)
    up = Inbox()
    r = watcher.run_once(md, [up], now=NOW + dt.timedelta(minutes=5))
    assert r.sent == 1 and "TEVA.TA -10.0%" in up.sent[0]
    # a new alert that can't be sent for 6+ hours is dropped, not delivered stale
    mk.quotes["TEVA.TA"] = (84.0, 100.0)
    watcher.run_once(md, [down], now=NOW + dt.timedelta(minutes=10))
    late = Inbox()
    watcher.deliver(md.store, [late], NOW + dt.timedelta(hours=7))
    assert late.sent == []
    assert md.store.recent_alerts(1)[0]["sent_via"] == "expired"


def test_dry_run_stores_and_sends_nothing(setup):
    md, mk, calls = setup
    watch_add(md.store, "TEVA.TA")
    mk.quotes["TEVA.TA"] = (90.0, 100.0)
    inbox = Inbox()
    r = watcher.run_once(md, [inbox], now=NOW, dry_run=True)
    assert len(r.new_alerts) == 1 and inbox.sent == []
    assert md.store.recent_alerts() == [] and not md.store.has_mark("daily:TEVA.TA:2026-12-10")


def test_no_channel_keeps_alert_in_journal(setup):
    md, mk, _ = setup
    watch_add(md.store, "TEVA.TA")
    mk.quotes["TEVA.TA"] = (90.0, 100.0)
    watcher.run_once(md, [], now=NOW)
    assert md.store.recent_alerts(1)[0]["sent_via"] == "none"


def test_daily_summary_once_after_close(setup):
    md, mk, _ = setup
    watch_add(md.store, "TEVA.TA")
    log_trade(md.store, "KO", "buy", 5, 90.0, traded_at=BOUGHT)
    mk.quotes.update({"TEVA.TA": (102.0, 100.0), "KO": (99.0, 100.0), "^TA125.TA": (100.5, 100.0), "^GSPC": (101.0, 100.0)})
    after_us_close = dt.datetime(2026, 12, 10, 21, 25, tzinfo=dt.timezone.utc)  # 23:25 Israel
    inbox = Inbox()
    r = watcher.run_once(md, [inbox], now=after_us_close)
    assert [a.trigger for a in r.new_alerts] == ["summary"]
    text = inbox.sent[0]
    assert "Daily summary · Thu 10 Dec 2026" in text and "TA-125 +0.5% · S&P 500 +1.0%" in text
    assert "KO -1.0% (-2.0 vs S&P 500) · 100.0% of portfolio" in text and "TEVA.TA +2.0% (+1.5 vs TA-125)" in text
    assert "not financial advice" in text
    assert watcher.run_once(md, [inbox], now=after_us_close + dt.timedelta(minutes=5)).new_alerts == []


def test_test_alert_goes_through_queue(setup):
    md, _, _ = setup
    inbox = Inbox()
    r = watcher.send_test_alert(md, [inbox], now=NOW)
    assert r.sent == 1 and "forced trigger" in inbox.sent[0]
    assert md.store.recent_alerts(1)[0]["trigger"] == "test"


# ------------------------------------------------- Telegram over real HTTP
class FakeTelegram(http.server.BaseHTTPRequestHandler):
    received: list = []
    status = 200

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeTelegram.received.append((self.path, body))
        if FakeTelegram.status == 200:
            out = {"ok": True, "result": {"message_id": len(FakeTelegram.received)}}
        else:
            out = {"ok": False, "error_code": FakeTelegram.status, "description": "Bad Request: chat not found"}
        data = json.dumps(out).encode()
        self.send_response(FakeTelegram.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def telegram_server():
    FakeTelegram.received, FakeTelegram.status = [], 200
    srv = http.server.HTTPServer(("127.0.0.1", 0), FakeTelegram)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def local_session():
    s = requests.Session()
    s.trust_env = False  # don't route 127.0.0.1 through any proxy
    return s


def test_forced_trigger_reaches_telegram(setup, telegram_server):
    """Step 4 'done': a forced trigger sends a Telegram message (here: a local fake Telegram)."""
    md, mk, _ = setup
    tg = TelegramNotifier("123:SECRET", "42", session=local_session(), api_base=telegram_server)
    watch_add(md.store, "TEVA.TA")
    mk.quotes["TEVA.TA"] = (90.0, 100.0)
    r = watcher.run_once(md, [tg], now=NOW)
    assert r.sent == 1
    path, body = FakeTelegram.received[0]
    assert path == "/bot123:SECRET/sendMessage" and body["chat_id"] == "42"
    assert "TEVA.TA -10.0% today" in body["text"] and body["disable_web_page_preview"] is True
    # and silent on Saturday, even with the same move
    assert watcher.run_once(md, [tg], now=SATURDAY).new_alerts == [] and len(FakeTelegram.received) == 1


def test_telegram_error_is_actionable_and_hides_token(setup, telegram_server):
    FakeTelegram.status = 400
    tg = TelegramNotifier("123:SECRET", "42", session=local_session(), api_base=telegram_server)
    with pytest.raises(NotifyError) as e:
        tg.send("hi")
    assert "chat not found" in str(e.value) and "--find-chat-id" in str(e.value)
    assert "SECRET" not in str(e.value)


def test_holiday_evening_summary_checked_once(setup):
    md, mk, _ = setup
    watch_add(md.store, "TEVA.TA")
    mk.no_bar_today.update({"^TA125.TA", "^GSPC"})
    evening = dt.datetime(2026, 12, 10, 21, 25, tzinfo=dt.timezone.utc)
    assert watcher.run_once(md, [Inbox()], now=evening).new_alerts == []
    n = len(mk.calls)
    watcher.run_once(md, [Inbox()], now=evening + dt.timedelta(minutes=5))
    assert len(mk.calls) == n  # no more network calls that evening
