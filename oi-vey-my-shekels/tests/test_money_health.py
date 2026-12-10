"""Step 6 offline: Money Health gate, guardrails (cost, cap, core/satellite), behavior guard, scoreboard."""

import datetime as dt
import json

import pytest

from conftest import NOW
from helpers import bars, pass_gate
from oivey.data.providers.base import PriceProvider, Quote
from oivey.data.service import MarketData
from oivey.journal import JournalError, create_pick, decide, list_picks, set_user_setting
from oivey.money_health import behavior
from oivey.money_health.gate import evaluate, gate_status, load_answers, parse_quiz, save_answers, Answers
from oivey.money_health.guardrails import limit_check, trade_cost
from oivey.money_health.knowledge import FACTS
from oivey.money_health.scoreboard import scoreboard
from oivey.portfolio import log_trade

TODAY = NOW.date()


def weekdays(start, end):
    d, out = start, []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


class PriceBook(PriceProvider):
    """Flat 100 for everything unless a ticker gets its own path; USD/ILS flat 3.5."""

    name = "book"

    def __init__(self):
        self.paths: dict[str, dict[dt.date, float]] = {}

    def set(self, ticker, fn):
        self.paths[ticker] = {d: fn(d) for d in weekdays(dt.date(2025, 1, 1), TODAY)}

    def get_history(self, ticker, start, end):
        days = weekdays(max(start, dt.date(2025, 1, 1)), end)
        base = 3.5 if ticker == "USDILS=X" else 100.0
        path = self.paths.get(ticker, {})
        return bars(ticker, [(d, path.get(d, base)) for d in days])

    def get_quote(self, ticker):
        return Quote(ticker=ticker, price=100.0, source="book", fetched_at=NOW)


@pytest.fixture
def mk(store):
    book = PriceBook()
    return MarketData(store, book), book


# ----------------------------------------------------------------------- gate
def test_gate_incomplete_then_pass(store):
    g = gate_status(store)
    assert g.status == "INCOMPLETE" and not g.passed and len(g.fixes()) == 4
    pass_gate(store)
    g = gate_status(store)
    assert g.status == "PASS" and g.risk_profile == "medium"
    assert [c["status"] for c in g.chips()] == ["ok", "ok", "ok", "ok"]


def test_gate_failures_say_what_to_fix(store):
    g = evaluate(Answers(monthly_expenses=10_000, emergency_fund=20_000, high_interest_debt=5_000,
                         needed_within_5y=50_000, quiz=[1, 1, 2, 2, 1]))
    assert g.status == "FAIL"
    fixes = " ".join(g.fixes())
    assert "10,000 ILS more" in fixes          # 3 months = 30k, has 20k
    assert "5,000 ILS high-interest debt" in fixes
    assert "50,000 ILS out of stocks" in fixes
    risk = next(c for c in g.checks if c.id == "risk")
    assert risk.status == "warn" and "5%" in risk.fix  # low tolerance warns, doesn't block
    assert all(c.source.startswith("https://") for c in g.checks)


def test_answers_merge_validate_and_survive_garbage(store):
    save_answers(store, monthly_expenses=8000)
    save_answers(store, emergency_fund=30000)
    a = load_answers(store)
    assert a.monthly_expenses == 8000 and a.emergency_fund == 30000
    with pytest.raises(ValueError):
        save_answers(store, quiz=[1, 2, 3])
    with pytest.raises(ValueError, match="3,2,3,3,3"):
        parse_quiz("a,b")
    store.set_setting("money_health", "{not json")
    assert load_answers(store) == Answers()


def test_picks_blocked_until_gate_passes(store):
    from helpers import healthy_financials, snapshot
    from oivey.strategies.analyze import analyze_snapshot

    a = analyze_snapshot(snapshot(healthy_financials()))
    with pytest.raises(JournalError, match="Money Health gate is INCOMPLETE"):
        create_pick(store, a, now=NOW)
    pass_gate(store)
    p, _ = create_pick(store, a, now=NOW)
    save_answers(store, high_interest_debt=12_000)  # life happened
    with pytest.raises(JournalError, match="Pay off the 12,000 ILS"):
        decide(store, p.id, "approve", "looks good", now=NOW)
    decide(store, p.id, "reject", "not now", now=NOW)  # rejecting is always allowed


# ----------------------------------------------------------------- trade cost
def test_tase_buy_cost_by_hand(mk):
    md, _ = mk
    set_user_setting(md.store, "fee_pct_tase", "0.1")
    set_user_setting(md.store, "fee_min_tase", "15")
    c = trade_cost(md, md.store, "LUMI.TA", "buy", 100, 50.0, now=NOW)  # 5,000 ILS -> 0.1% = 5 < min 15
    assert c.broker_fee == 15 and c.total_cost_ils == pytest.approx(15) and c.cost_pct == pytest.approx(0.3)
    assert not any("PLACEHOLDER" in n for n in c.notes)


def test_us_buy_includes_fx_and_dividend_note(mk):
    md, _ = mk
    c = trade_cost(md, md.store, "AAPL", "buy", 10, 200.0, now=NOW)  # 2,000 USD = 7,000 ILS at 3.5
    assert c.value_ils == pytest.approx(7000)
    assert c.broker_fee == pytest.approx(2.0)          # default 0.1%, min 0
    assert c.fx_cost_ils == pytest.approx(7000 * 0.003)
    assert c.total_cost_ils == pytest.approx(2.0 * 3.5 + 21.0)
    assert any("W-8BEN" in n for n in c.notes) and any("PLACEHOLDER" in n for n in c.notes)
    assert "USD/ILS 3.5000" in c.to_markdown()


def test_sell_tax_estimate_gain_and_loss(mk):
    md, _ = mk
    log_trade(md.store, "LUMI.TA", "buy", 100, 40.0, traded_at=NOW - dt.timedelta(days=400))
    gain = trade_cost(md, md.store, "LUMI.TA", "sell", 100, 50.0, now=NOW)
    assert gain.gain_ils == pytest.approx(100 * 10 - 5.0)   # minus 0.1% fee on 5,000
    assert gain.tax_estimate_ils == pytest.approx(0.25 * 995)
    assert FACTS["cg_tax"].source in " ".join(gain.notes)
    loss = trade_cost(md, md.store, "LUMI.TA", "sell", 100, 30.0, now=NOW)
    assert loss.tax_estimate_ils == 0 and loss.gain_ils < 0
    none = trade_cost(md, md.store, "TEVA.TA", "sell", 1, 30.0, now=NOW)
    assert any("no logged TEVA.TA position" in n for n in none.notes)


# --------------------------------------------------------------------- limits
def test_cap_and_satellite_limits(mk):
    md, _ = mk
    save_answers(md.store, core_elsewhere=90_000)
    log_trade(md.store, "LUMI.TA", "buy", 50, 100.0, traded_at=NOW - dt.timedelta(days=30))  # 5,000 ILS
    ok = limit_check(md, md.store, "POLI.TA", "buy", 3_000, now=NOW)  # total 98,000
    assert ok.breaches == [] and ok.weight_after_pct == pytest.approx(100 * 3000 / 98000)
    big = limit_check(md, md.store, "POLI.TA", "buy", 20_000, now=NOW)
    assert any("per-stock cap" in b for b in big.breaches) and any("satellite" in b for b in big.breaches)
    set_user_setting(md.store, "core_tickers", "poli.ta, SPY")
    core = limit_check(md, md.store, "POLI.TA", "buy", 20_000, now=NOW)
    assert core.breaches == []  # an index fund you marked as core isn't capped


def test_low_risk_quiz_tightens_satellite(mk):
    md, _ = mk
    pass_gate(md.store)
    save_answers(md.store, quiz=[1, 2, 2, 2, 1], core_elsewhere=100_000)
    r = limit_check(md, md.store, "POLI.TA", "buy", 6_000, now=NOW)
    assert r.satellite_max_pct == 5 and any("satellite" in b for b in r.breaches)


# ------------------------------------------------------------- behavior guard
def spike(d):
    return 100.0 if d < TODAY - dt.timedelta(days=5) else 125.0


def crash(d):
    return 100.0 if d < TODAY - dt.timedelta(days=5) else 80.0


def test_guard_spike_blocks_buy_not_sell(mk):
    md, book = mk
    book.set("SPIK.TA", spike)
    buy = behavior.check_move(md, "SPIK.TA", "buy", now=NOW)
    sell = behavior.check_move(md, "SPIK.TA", "sell", now=NOW)
    assert buy.triggered and "jumped +25.0%" in buy.reason and "FOMO" in buy.reason
    assert not sell.triggered
    book.set("CRSH.TA", crash)
    assert behavior.check_move(md, "CRSH.TA", "sell", now=NOW).triggered
    assert not behavior.check_move(md, "FLAT.TA", "buy", now=NOW).triggered


def test_approve_after_spike_becomes_24h_wait_then_allowed(mk):
    from helpers import healthy_financials, snapshot
    from oivey.strategies.analyze import analyze_snapshot

    md, book = mk
    pass_gate(md.store)
    book.set("TEST", spike)
    p, _ = create_pick(md.store, analyze_snapshot(snapshot(healthy_financials())), now=NOW)
    g = behavior.check_move(md, "TEST", "buy", now=NOW)
    waited = decide(md.store, p.id, "approve", "great company", now=NOW, guard=g)
    assert waited.status == "waiting" and waited.wait_until == NOW + dt.timedelta(hours=24)
    assert "auto 24h cooling-off" in waited.user_reason
    with pytest.raises(JournalError, match="cooling off"):
        decide(md.store, p.id, "approve", "still want it", now=NOW + dt.timedelta(hours=2), guard=g)
    done = decide(md.store, p.id, "approve", "slept on it", now=NOW + dt.timedelta(hours=25), guard=g)
    assert done.status == "approved"


def test_cooloff_timer(store):
    assert behavior.cooloff_until(store, "X.TA", "sell", NOW) is None
    until = behavior.start_cooloff(store, "X.TA", "sell", NOW)
    assert until == NOW + dt.timedelta(hours=24)
    assert behavior.start_cooloff(store, "X.TA", "sell", NOW + dt.timedelta(hours=3)) == until  # no restart
    assert behavior.cooloff_until(store, "X.TA", "buy", NOW) is None                         # per side
    later = NOW + dt.timedelta(hours=30)
    assert behavior.cooloff_until(store, "X.TA", "sell", later) is None
    assert behavior.cooled_off_recently(store, "X.TA", "sell", later)


# ----------------------------------------------------------------- scoreboard
def test_scoreboard_approved_vs_rejected(mk):
    from helpers import healthy_financials, snapshot
    from oivey.strategies.analyze import analyze_snapshot

    md, book = mk
    pass_gate(md.store)
    decided = NOW - dt.timedelta(days=60)
    after = lambda up: (lambda d: 100.0 if d <= decided.date() else up)  # noqa: E731
    book.set("WIN.TA", after(130.0))
    book.set("LOSE.TA", after(90.0))
    book.set("^TA125.TA", after(110.0))
    a = analyze_snapshot(snapshot(healthy_financials()))
    ids = {}
    for t, verdict in (("WIN.TA", "approve"), ("LOSE.TA", "reject")):
        a.ticker = t
        p, _ = create_pick(md.store, a, now=decided - dt.timedelta(days=1))
        decide(md.store, p.id, verdict, "my gut says so", now=decided)
        ids[t] = p.id
    sb = scoreboard(md, now=NOW)
    rows = {r.ticker: r for r in sb.rows}
    assert rows["WIN.TA"].excess == pytest.approx(0.30 - 0.10)
    assert rows["LOSE.TA"].excess == pytest.approx(-0.10 - 0.10)
    assert sb.gut_edge == pytest.approx(0.40)
    assert sb.all_avg_excess == pytest.approx(0.0)
    assert any("too early" in n for n in sb.notes)
    assert "your gut +40.0 pts" in sb.line()
    assert set(sb.per_card) == set(a.passes)


def test_empty_scoreboard(mk):
    md, _ = mk
    assert "No decided picks" in scoreboard(md, now=NOW).to_markdown()
