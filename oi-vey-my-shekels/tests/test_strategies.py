import datetime as dt
import json
from pathlib import Path

import pytest

from conftest import NOW
from helpers import healthy_financials, snapshot
from oivey.analysis.metrics import Metric, compute_metrics
from oivey.analysis.snapshot import StockSnapshot, benchmark_for
from oivey.strategies.analyze import analyze_snapshot, overall, save_scores, sync_cards
from oivey.strategies.base import CardResult, Evidence, Rule, StrategyCard
from oivey.strategies.cards import ALL_CARDS, CARDS_BY_ID

FIXTURES = Path(__file__).parent / "fixtures"


def met(name, value, unit="x", nm=None):
    return {name: Metric(name=name, value=value, unit=unit, source="t", not_meaningful=nm)}


# ------------------------------------------------------------------ rules
@pytest.mark.parametrize("value,credit,verdict", [
    (15, 1.0, "pass"), (20, 1.0, "pass"), (12.5, 0.5, "partial"), (10, 0.0, "fail"), (5, 0.0, "fail"),
])
def test_rule_ge_with_soft_ramp(value, credit, verdict):
    r = Rule(id="r", label="x", metric="m", op=">=", threshold=15, soft=10).evaluate(met("m", value))
    assert r.credit == pytest.approx(credit) and r.verdict == verdict


def test_rule_le_with_soft_ramp():
    rule = Rule(id="r", label="P/E low", metric="pe", op="<=", threshold=15, soft=25)
    assert rule.evaluate(met("pe", 20)).credit == pytest.approx(0.5)
    assert rule.evaluate(met("pe", 30)).verdict == "fail"


def test_rule_missing_vs_not_meaningful():
    rule = Rule(id="r", label="P/E low", metric="pe", op="<=", threshold=15)
    assert rule.evaluate({}).verdict == "no data" and rule.evaluate({}).credit is None
    r = rule.evaluate(met("pe", None, nm="losing money"))
    assert r.verdict == "fail" and r.credit == 0.0 and "losing money" in r.line()


def test_rule_line_is_readable():
    r = Rule(id="r", label="ROE high", metric="roe", op=">=", threshold=0.15, required=True).evaluate(met("roe", 0.2, "pct"))
    assert r.line() == "[PASS] ROE high [core]: 20.0% (needs >= 15.0%)"


# ------------------------------------------------------------------ cards
def card(**kw):
    base = dict(id="c", name="Card", source_book="b", core_idea="i", evidence=[], evidence_strength="strong",
                when_it_fails="w", rules=[
                    Rule(id="a", label="a", metric="a", op=">=", threshold=1, required=True),
                    Rule(id="b", label="b", metric="b", op=">=", threshold=1, soft=0),
                    Rule(id="c", label="c", metric="c", op=">=", threshold=1, soft=0)])
    base.update(kw)
    return StrategyCard(**base)


def test_card_score_and_pass():
    res = card().score_fn({**met("a", 1), **met("b", 1), **met("c", 0.5)})
    assert res.score == pytest.approx(100 * 2.5 / 3, abs=0.1) and res.status == "pass"


def test_core_rule_blocks_pass_even_with_high_score():
    res = card(pass_score=50).score_fn({**met("a", 0.9), **met("b", 1), **met("c", 1)})
    assert res.score == pytest.approx(66.7, abs=0.1)
    assert res.status == "fail" and "Core rule not met: a" in res.summary


def test_low_coverage_is_insufficient_not_zero():
    res = card().score_fn(met("a", 1))
    assert res.status == "insufficient data" and res.score is None and res.coverage == pytest.approx(1 / 3, abs=0.01)


def test_not_applicable_flag():
    res = card(not_for_flag="is_bank", not_for_reason="banks").score_fn({**met("is_bank", 1.0, "flag")})
    assert res.status == "not applicable" and "banks" in res.summary


def test_overall_weights_evidence_and_skips_unscored():
    mk = lambda s, st, ev: CardResult(card_id="x", name="x", status=st, score=s, coverage=1,  # noqa: E731
                                      evidence_strength=ev, rules=[], summary="")
    score, why = overall([mk(100, "pass", "strong"), mk(50, "fail", "moderate"), mk(None, "not applicable", "strong")])
    assert score == pytest.approx((100 * 1 + 50 * 0.6) / 1.6, abs=0.1)
    assert "1 card(s) skipped" in why
    assert overall([])[0] is None


# ---------------------------------------------------------------- library
def test_library_meets_the_brief():
    assert 10 <= len(ALL_CARDS) <= 15
    assert len(CARDS_BY_ID) == len(ALL_CARDS)  # unique ids
    for c in ALL_CARDS:
        assert c.evidence, c.id
        assert all(e.url.startswith("https://") for e in c.evidence), c.id
        assert c.when_it_fails and c.core_idea and c.source_book
        assert sum(1 for r in c.rules if r.required) >= (0 if c.id == "piotroski_f" else 1), c.id
        assert len({r.id for r in c.rules}) == len(c.rules), c.id


def test_every_rule_metric_is_actually_computed():
    """Catches typos: a misspelled metric would silently become 'no data' forever."""
    names = set(compute_metrics(snapshot(healthy_financials())))
    for c in ALL_CARDS:
        for r in c.rules:
            assert r.metric in names, f"{c.id}.{r.id} uses unknown metric {r.metric}"
        if c.not_for_flag:
            assert c.not_for_flag in names


def test_benchmark_choice():
    assert benchmark_for("TEVA.TA") == "^TA125.TA"
    assert benchmark_for("AAPL") == "^GSPC"


# ---------------------------------------------------- frozen real data (offline)
def load(name):
    return StockSnapshot.model_validate_json((FIXTURES / name).read_text())


def test_every_card_scores_aapl_with_explainable_breakdown():
    """Step-2 'done when': every card scores a real stock and every number explains itself."""
    a = analyze_snapshot(load("snapshot_aapl.json"))
    assert len(a.cards) == len(ALL_CARDS)
    for c in a.cards:
        assert c.status in ("pass", "fail"), (c.card_id, c.summary)
        assert c.score is not None and 0 <= c.score <= 100
        for r in c.rules:
            assert r.verdict in ("pass", "partial", "fail"), (c.card_id, r.rule_id)
            assert r.source  # every number says where it came from
    assert 0 <= a.overall_score <= 100
    by = {c.card_id: c for c in a.cards}
    assert by["momentum_12_1"].status == "pass"
    assert by["graham_defensive"].status == "fail"     # P/E ~45 on 3y earnings is not Graham
    md = a.to_markdown()
    assert "^GSPC" in md and "not financial advice" in md and "[core]" in md


def test_teva_cross_currency_and_non_payer():
    a = analyze_snapshot(load("snapshot_teva_ta.json"))
    m = a.metrics
    assert m["market_cap_usd"].value == pytest.approx(45e9, rel=0.05)   # ILS price / USD->ILS
    assert 60 < m["pe_ttm"].value < 120   # GAAP TTM profit is small after a Q2-2026 loss
    by = {c.card_id: c for c in a.cards}
    assert by["dividend_growth"].status == "not applicable"
    assert a.benchmark.benchmark == "^TA125.TA"
    assert any("reports in USD" in n for n in a.notes)


# -------------------------------------------------------------- persistence
def test_sync_cards_keeps_added_at_and_scores_logged(store):
    sync_cards(store)
    first = dict(store.conn.execute("SELECT id, added_at FROM strategies").fetchall())
    store.conn.execute("UPDATE strategies SET added_at='2020-01-01T00:00:00+00:00'")
    sync_cards(store)
    assert set(r[0] for r in store.conn.execute("SELECT added_at FROM strategies")) == {"2020-01-01T00:00:00+00:00"}
    assert len(first) == len(ALL_CARDS)
    a = analyze_snapshot(load("snapshot_aapl.json"))
    save_scores(store, a)
    rows = store.conn.execute("SELECT strategy_id, score FROM scores WHERE ticker='AAPL'").fetchall()
    assert len(rows) == len(ALL_CARDS) + 1 and ("overall", a.overall_score) in [tuple(r) for r in rows]


def test_analysis_serializes_to_json_without_infinities():
    a = analyze_snapshot(load("snapshot_teva_ta.json"))  # has loss years -> not-meaningful metrics
    data = json.loads(a.model_dump_json())
    assert data["metrics"]["pe_3y_avg"]["value"] is None and data["metrics"]["pe_3y_avg"]["not_meaningful"]


def test_core_rule_without_data_says_so():
    res = card().score_fn({**met("b", 1), **met("c", 1), **met("x", 1)})
    res = card(min_coverage=0.5).score_fn({**met("b", 1), **met("c", 1)})
    assert res.status == "fail" and "a (no data)" in res.summary
