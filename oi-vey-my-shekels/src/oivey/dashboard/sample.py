"""SAMPLE mode: made-up companies with made-up prices in a throwaway database.

For looking around the dashboard before you have logged anything. Every ticker starts with DEMO
so nobody mistakes it for a real stock; every price says source "sample (made-up)"; the page
shows a SAMPLE DATA badge. Nothing here is fetched from the internet.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
import tempfile
import zlib
from pathlib import Path

from oivey.analysis.crisis import load_crisis_card
from oivey.analysis.snapshot import SP500, TA125
from oivey.data.providers.base import CompanyEvent, NoDataError, PriceBar, PriceProvider, ProviderError, Quote, utcnow
from oivey.data.service import MarketData
from oivey.data.store import Store, _iso
from oivey.journal import set_user_setting, watch_add
from oivey.money_health.gate import save_answers
from oivey.portfolio import log_trade
from oivey.strategies.cards import ALL_CARDS
from oivey.watcher import LAST_RUN_MARK

SOURCE = "sample (made-up)"
FX = "USDILS=X"
FIRST_DAY = dt.date(2006, 1, 2)

# Market-wide falls loosely shaped like real crisis windows, so crisis cards have something to measure.
# (start, days falling, total fall, days recovering)
SHOCKS = {
    TA125: [(dt.date(2008, 5, 20), 200, -0.48, 400), (dt.date(2020, 2, 21), 22, -0.30, 260),
            (dt.date(2022, 4, 5), 120, -0.12, 200), (dt.date(2023, 10, 6), 18, -0.11, 90),
            (dt.date(2025, 6, 12), 4, -0.04, 15)],
    SP500: [(dt.date(2007, 10, 9), 360, -0.55, 900), (dt.date(2020, 2, 19), 23, -0.34, 150),
            (dt.date(2022, 1, 3), 200, -0.25, 300), (dt.date(2018, 9, 21), 64, -0.19, 80),
            (dt.date(2025, 2, 19), 35, -0.19, 60)],
}

# ticker: (currency, base index, beta, yearly alpha, daily noise, start price, name)
STOCKS = {
    "DEMOTA125.TA": ("ILS", TA125, 1.0, 0.0, 0.0005, 30.0, "Demo TA-125 index fund (core)"),
    "DEMOSPX": ("USD", SP500, 1.0, 0.0, 0.0005, 120.0, "Demo S&P 500 index fund (core)"),
    "DEMOA.TA": ("ILS", TA125, 1.1, 0.04, 0.014, 18.0, "Demo Alpha Industries"),
    "DEMOB.TA": ("ILS", TA125, 0.8, 0.01, 0.012, 9.0, "Demo Beta Bank"),
    "DEMOC": ("USD", SP500, 1.2, 0.06, 0.016, 25.0, "Demo Charlie Software"),
    "DEMOD": ("USD", SP500, 1.3, -0.05, 0.020, 60.0, "Demo Delta Retail"),
    "DEMOE.TA": ("ILS", TA125, 0.9, 0.03, 0.013, 14.0, "Demo Echo Systems"),
    "DEMOF": ("USD", SP500, 1.0, 0.03, 0.015, 40.0, "Demo Foxtrot Foods"),
    "DEMOG.TA": ("ILS", TA125, 1.0, 0.02, 0.015, 22.0, "Demo Golf Energy"),
    "DEMOH": ("USD", SP500, 1.4, -0.02, 0.022, 33.0, "Demo Hotel Travel"),
}
# Hand-placed jumps so the chart has unusual moves to show: (ticker, days before today, move)
JUMPS = [("DEMOA.TA", 75, 0.11), ("DEMOD", 40, -0.13), ("DEMOB.TA", 160, -0.09), ("DEMOC", 220, 0.12)]


def _rng(name: str) -> random.Random:
    return random.Random(zlib.crc32(name.encode()))


def _weekdays(end: dt.date) -> list[dt.date]:
    days, d = [], FIRST_DAY
    while d <= end:
        if d.weekday() < 5:
            days.append(d)
        d += dt.timedelta(days=1)
    return days


def _shock(index: str, d: dt.date, days: dict[dt.date, int]) -> float:
    """Extra daily log-return from the crisis shapes."""
    i = days[d]
    extra = 0.0
    for start, fall_n, fall, rec_n in SHOCKS.get(index, []):
        s = days.get(start) or days[min(days, key=lambda x: abs((x - start).days))]
        if s <= i < s + fall_n:
            extra += math.log(1 + fall) / fall_n
        elif s + fall_n <= i < s + fall_n + rec_n:
            extra += -math.log(1 + fall) / rec_n * 0.9
    return extra


class SampleProvider(PriceProvider):
    name = "sample"

    def __init__(self, today: dt.date | None = None, now: dt.datetime | None = None) -> None:
        self.now = now or utcnow()
        self.today = today or self.now.date()
        self.days = _weekdays(self.today)
        self._pos = {d: i for i, d in enumerate(self.days)}
        self._paths: dict[str, list[float]] = {}

    def _index_returns(self, index: str) -> list[float]:
        r = _rng(index)
        out = [0.0]
        for d in self.days[1:]:
            out.append(0.07 / 252 + r.gauss(0, 0.0095) + _shock(index, d, self._pos))
        return out

    def path(self, ticker: str) -> list[float]:
        if ticker in self._paths:
            return self._paths[ticker]
        if ticker in (TA125, SP500):
            rets, start = self._index_returns(ticker), (1500.0 if ticker == TA125 else 1400.0)
        elif ticker == FX:
            r = _rng(FX)
            rets, start = [0.0] + [r.gauss(0, 0.004) - 0.000002 for _ in self.days[1:]], 3.7
        elif ticker in STOCKS:
            _, index, beta, alpha, noise, start, _ = STOCKS[ticker]
            base = self._index_returns(index)
            r = _rng(ticker)
            rets = [0.0] + [beta * base[i] + alpha / 252 + r.gauss(0, noise) for i in range(1, len(self.days))]
            for t, back, move in JUMPS:
                if t == ticker and back < len(self.days):
                    rets[-1 - back] += math.log(1 + move)
        else:
            raise NoDataError(f"{ticker} is not in the sample data (sample tickers start with DEMO).")
        prices, p = [], start
        for x in rets:
            p *= math.exp(x)
            prices.append(round(p, 4))
        self._paths[ticker] = prices
        return prices

    def get_history(self, ticker: str, start: dt.date, end: dt.date) -> list[PriceBar]:
        prices = self.path(ticker)
        cur = "USD" if ticker == SP500 else "ILS" if ticker in (TA125, FX) else STOCKS[ticker][0]
        return [PriceBar(ticker=ticker, date=d, open=c, high=c, low=c, close=c, adj_close=c, volume=100_000,
                         currency=cur, source=SOURCE, fetched_at=self.now)
                for d, c in zip(self.days, prices) if start <= d <= end]

    def get_quote(self, ticker: str) -> Quote:
        prices = self.path(ticker)
        return Quote(ticker=ticker, price=prices[-1], previous_close=prices[-2],
                     change_pct=100 * (prices[-1] / prices[-2] - 1), currency=STOCKS.get(ticker, ("ILS",))[0],
                     quote_time=self.now, source=SOURCE, fetched_at=self.now)

    def get_company_events(self, ticker: str) -> list[CompanyEvent]:
        if ticker not in STOCKS or "TA125" in ticker or ticker == "DEMOSPX":
            return []
        out, d = [], dt.date(2015, 2, 10) + dt.timedelta(days=zlib.crc32(ticker.encode()) % 20)
        while d <= self.today:
            out.append(CompanyEvent(ticker=ticker, date=d, kind="earnings", title="Quarterly results (made-up)",
                                    source=SOURCE, fetched_at=self.now))
            d += dt.timedelta(days=91)
        back = [b for t, b, _ in JUMPS if t == ticker]
        for b in back:  # the made-up jumps "happen at the same time" as made-up earnings
            day = self.days[-1 - b]
            out.append(CompanyEvent(ticker=ticker, date=day, kind="earnings", title="Quarterly results (made-up)",
                                    source=SOURCE, fetched_at=self.now))
        return out

    def get_company_name(self, ticker: str) -> str | None:
        return STOCKS[ticker][6] if ticker in STOCKS else None


def _close_on(p: SampleProvider, ticker: str, d: dt.date) -> tuple[dt.date, float]:
    bars = p.get_history(ticker, d - dt.timedelta(days=7), d)
    return bars[-1].date, bars[-1].close


def _insert_pick(store: Store, md: MarketData, ticker: str, score: float, cards: list[tuple[int, str, float | None]],
                 flags: list[dict], created: dt.datetime, status: str = "pending", reason: str | None = None,
                 decided: dt.datetime | None = None, wait_until: dt.datetime | None = None) -> int:
    p: SampleProvider = md.history_provider  # type: ignore[assignment]
    _, price = _close_on(p, ticker, created.date())
    try:
        cc = load_crisis_card(md, ticker, as_of=created.date())
        crisis = {"score": cc.score, "benchmark": cc.benchmark, "lines": cc.short_lines(), "source": cc.source}
    except ProviderError:
        crisis = None
    card_rows = [{"id": ALL_CARDS[i].id, "name": ALL_CARDS[i].name, "status": st, "score": sc} for i, st, sc in cards]
    details = {"passes": [c["name"] for c in card_rows if c["status"] == "pass"], "cards": card_rows,
               "price": price, "currency": STOCKS[ticker][0], "price_source": f"{SOURCE} close {created.date()}",
               "verdict": "passes both layers (sample)", "as_of": created.date().isoformat(), "crisis": crisis,
               "max_position_pct": 8.0}
    red = {"ticker": ticker, "flags": flags, "checked": ["debt", "earnings", "dilution", "news"], "not_checked": []}
    with store.conn:
        cur = store.conn.execute(
            "INSERT INTO picks (ticker, score, red_flags_json, created_at, status, user_reason, decided_at, wait_until, "
            "details_json) VALUES (?,?,?,?,?,?,?,?,?)",
            (ticker, score, json.dumps(red), _iso(created), status, reason, _iso(decided) if decided else None,
             _iso(wait_until) if wait_until else None, json.dumps(details)))
        pid = cur.lastrowid
        if reason:
            kind = {"approved": "approve", "rejected": "reject", "waiting": "wait"}[status]
            store.conn.execute("INSERT INTO decisions (pick_id, decision, reason, decided_at) VALUES (?,?,?,?)",
                               (pid, kind, reason, _iso(decided or created)))
    return pid


def seed(md: MarketData, now: dt.datetime) -> None:
    store, p = md.store, md.history_provider
    assert isinstance(p, SampleProvider)
    save_answers(store, now=now, monthly_expenses=12_000, emergency_fund=80_000, high_interest_debt=0,
                 needed_within_5y=0, core_elsewhere=150_000, quiz=[3, 3, 3, 2, 3])
    set_user_setting(store, "core_tickers", "DEMOTA125.TA, DEMOSPX")
    day = now.date()
    usd = p.path(FX)
    held: dict[str, float] = {}
    # (ticker, side, ILS amount when bought / fraction of the holding sold, days ago)
    for t, side, amount, back in [("DEMOTA125.TA", "buy", 110_000, 340), ("DEMOSPX", "buy", 70_000, 340),
                                  ("DEMOA.TA", "buy", 15_000, 300), ("DEMOC", "buy", 16_000, 250),
                                  ("DEMOB.TA", "buy", 12_000, 200), ("DEMOD", "buy", 9_000, 150),
                                  ("DEMOC", "sell", 0.25, 60)]:
        d, price = _close_on(p, t, day - dt.timedelta(days=back))
        rate = usd[p.days.index(d)] if STOCKS[t][0] == "USD" else 1.0
        shares = (round(amount / (price * rate)) if side == "buy" else round(held[t] * amount))
        held[t] = held.get(t, 0) + (shares if side == "buy" else -shares)
        log_trade(store, t, side, shares, round(price, 2),
                  traded_at=dt.datetime.combine(d, dt.time(12), dt.timezone.utc), note="sample")
    names = [c.name for c in ALL_CARDS]
    with store.conn:
        for t, sc, passes in [("DEMOA.TA", 81, names[:2]), ("DEMOB.TA", 70, names[2:3]),
                              ("DEMOC", 76, names[3:5]), ("DEMOD", 52, [])]:
            store.conn.execute(
                "INSERT INTO scores (ticker, strategy_id, score, details_json, computed_at) VALUES (?,?,?,?,?)",
                (t, "overall", sc, json.dumps({"passes": passes, "method": "cards+crisis-v1"}),
                 _iso(now - dt.timedelta(hours=3))))
    h = dt.timedelta(hours=1)
    _insert_pick(store, md, "DEMOG.TA", 74, [(0, "pass", 82), (1, "pass", 75), (2, "fail", 55)], [],
                 now - 140 * 24 * h, "approved", "Cheap vs its earnings, boring business - fits the satellite.",
                 now - 139 * 24 * h)
    _insert_pick(store, md, "DEMOH", 66, [(3, "pass", 72), (4, "fail", 48), (5, "fail", 40)],
                 [{"id": "debt", "severity": "medium", "title": "Debt up a lot", "detail": "+35% in a year (made-up)",
                   "source": SOURCE}],
                 now - 100 * 24 * h, "rejected", "Too much debt for a travel company. Pass.", now - 99 * 24 * h)
    _insert_pick(store, md, "DEMOF", 71, [(1, "pass", 77), (6, "pass", 72), (2, "fail", 58)], [],
                 now - 30 * h, "waiting", "Want to see next week's results first.", now - 14 * h,
                 wait_until=now + 10 * h)
    _insert_pick(store, md, "DEMOE.TA", 78,
                 [(0, "pass", 84), (2, "pass", 79), (1, "fail", 51), (4, "insufficient data", None)],
                 [{"id": "debt_rising", "severity": "medium", "title": "Debt up 18% in a year",
                   "detail": "watch it (made-up)", "source": SOURCE}],
                 now - 3 * h)
    for t in ("DEMOE.TA", "DEMOF"):
        watch_add(store, t, note="sample", now=now)
    for key, t, trig, text, ago, via in [
        ("s1", "DEMOD", "move", "DEMOD -6.1% today (made-up). Stop-loss at -15% not hit.", 25, "telegram"),
        ("s2", "DEMOB.TA", "red_flag", "DEMOB.TA red flag: shares outstanding up 6% in a year (made-up).", 80, "telegram"),
        ("s3", "DEMOE.TA", "earnings", "DEMOE.TA reports results tomorrow - expect a bigger move.", 300, "desktop"),
        ("s4", "DEMOD", "score_drop", "DEMOD overall score 63 -> 52 (cards+crisis-v1).", 26 * 60, "telegram"),
    ]:
        store.add_alert(key, t, trig, text, now - dt.timedelta(minutes=ago))
    for a in store.pending_alerts():
        store.mark_alert(a["id"], "telegram", now)
    store.set_mark(LAST_RUN_MARK, now - dt.timedelta(minutes=2))


def build_sample_market_data(path: Path | None = None, now: dt.datetime | None = None) -> MarketData:
    now = now or utcnow()
    path = path or Path(tempfile.mkdtemp(prefix="oivey-sample-")) / "sample.db"
    provider = SampleProvider(now=now)
    md = MarketData(Store(path), provider, [provider])
    seed(md, now)
    return md
