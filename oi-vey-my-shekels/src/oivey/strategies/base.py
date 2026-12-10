"""Strategy card = rules the code can check + the evidence it ever worked + when it fails.

Scoring is deliberately simple so every number is explainable:
  rule credit  = 1 if the threshold is met; partial (linear) between `soft` and threshold; else 0
  card score   = weighted average rule credit x 100, over rules that HAVE data
  coverage     = share of rule weight that had data; below min_coverage -> "insufficient data"
  card passes  = score >= pass_score AND every `required` (core) rule is fully met
                 (partial credit elsewhere must never hide a broken core idea)
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from oivey.analysis.metrics import Metric


class Evidence(BaseModel):
    claim: str
    source: str
    url: str
    kind: Literal["track_record", "academic", "backtest", "index_provider"]


class RuleResult(BaseModel):
    rule_id: str
    label: str
    metric: str
    value: float | None
    value_display: str
    threshold_display: str
    credit: float | None  # 0..1, None = no data
    weight: float
    verdict: Literal["pass", "partial", "fail", "no data"]
    required: bool = False
    source: str | None = None

    def line(self) -> str:
        icon = {"pass": "PASS", "partial": "PART", "fail": "FAIL", "no data": "N/A "}[self.verdict]
        core = " [core]" if self.required else ""
        return f"[{icon}] {self.label}{core}: {self.value_display} (needs {self.threshold_display})"


class Rule(BaseModel):
    id: str
    label: str = Field(description="plain-words description shown to the user")
    metric: str
    op: Literal[">=", "<="]
    threshold: float
    soft: float | None = Field(None, description="value where partial credit reaches 0")
    weight: float = 1.0
    required: bool = Field(False, description="core rule: card can't pass unless fully met")

    def _fmt(self, value: float, unit: str) -> str:
        return Metric(name=self.metric, value=value, unit=unit, source="").display()

    def evaluate(self, metrics: dict[str, Metric]) -> RuleResult:
        m = metrics.get(self.metric)
        unit = m.unit if m else "ratio"
        thr = f"{self.op} {self._fmt(self.threshold, unit)}"
        value = m.value if m else None
        if m is not None and m.not_meaningful:
            credit, verdict = 0.0, "fail"  # losses / no growth / negative equity: never a pass
        elif value is None:
            credit, verdict = None, "no data"
        else:
            met = value >= self.threshold if self.op == ">=" else value <= self.threshold
            if met:
                credit = 1.0
            elif self.soft is not None and self.soft != self.threshold:
                credit = (value - self.soft) / (self.threshold - self.soft)
                credit = max(0.0, min(1.0, credit))
            else:
                credit = 0.0
            verdict = "pass" if credit == 1.0 else ("partial" if credit > 0 else "fail")
        return RuleResult(
            rule_id=self.id, label=self.label, metric=self.metric, value=value,
            value_display=m.display() if m else "n/a", threshold_display=thr, credit=credit,
            weight=self.weight, verdict=verdict, required=self.required, source=m.source if m else None,
        )


class CardResult(BaseModel):
    card_id: str
    name: str
    status: Literal["pass", "fail", "insufficient data", "not applicable"]
    score: float | None
    coverage: float
    evidence_strength: str
    rules: list[RuleResult]
    summary: str


class StrategyCard(BaseModel):
    id: str
    name: str
    source_book: str
    core_idea: str
    rules: list[Rule]
    evidence: list[Evidence]
    evidence_strength: Literal["strong", "moderate"]
    when_it_fails: str
    adaptations: list[str] = Field(default_factory=list, description="where we differ from the original")
    not_for_flag: str | None = Field(None, description="metric flag that makes the card not apply (=1)")
    not_for_reason: str | None = None
    pass_score: float = 70.0
    min_coverage: float = 0.7

    def score_fn(self, metrics: dict[str, Metric]) -> CardResult:
        if self.not_for_flag:
            flag = metrics.get(self.not_for_flag)
            if flag and flag.value == 1.0:
                return CardResult(
                    card_id=self.id, name=self.name, status="not applicable", score=None, coverage=0.0,
                    evidence_strength=self.evidence_strength, rules=[],
                    summary=f"Not applicable: {self.not_for_reason}",
                )
        results = [r.evaluate(metrics) for r in self.rules]
        total_w = sum(r.weight for r in results)
        known = [r for r in results if r.credit is not None]
        known_w = sum(r.weight for r in known)
        coverage = known_w / total_w if total_w else 0.0
        score = 100 * sum(r.credit * r.weight for r in known) / known_w if known_w else None
        n_pass = sum(1 for r in results if r.verdict == "pass")
        core_missed = [r.label + (" (no data)" if r.verdict == "no data" else "")
                       for r in results if r.required and r.verdict != "pass"]
        if score is None or coverage < self.min_coverage:
            status = "insufficient data"
            summary = f"Only {coverage:.0%} of the rules had data (needs {self.min_coverage:.0%}); not scored."
            score = None
        else:
            status = "pass" if score >= self.pass_score and not core_missed else "fail"
            summary = (
                f"Score {score:.0f}/100 ({n_pass}/{len(results)} rules fully met, "
                f"data for {coverage:.0%}); needs {self.pass_score:.0f} to pass."
            )
            if core_missed:
                summary += " Core rule not met: " + "; ".join(core_missed) + "."
        return CardResult(
            card_id=self.id, name=self.name, status=status,
            score=round(score, 1) if score is not None else None, coverage=round(coverage, 3),
            evidence_strength=self.evidence_strength, rules=results, summary=summary,
        )
