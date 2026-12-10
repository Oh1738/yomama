"""Money Health gate: the first screen, before any picks.

Four checks (sources in knowledge.py):
  EMERGENCY FUND  >= 3 months of expenses set aside          (Investor.gov)
  DEBT            no high-interest debt (~8%+/yr)              (Investor.gov)
  5-YEAR MONEY    nothing you'll need within ~5 years in stocks (Investor.gov + brief)
  RISK            a short quiz; low tolerance = warning, not a block (ISA "first steps")
If any check fails or is unanswered, the app shows what to fix first instead of picks.
Answers are stored locally (settings table), never sent anywhere.
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from oivey.data.providers.base import utcnow
from oivey.data.store import Store
from oivey.money_health.knowledge import FACTS

ANSWERS_KEY = "money_health"
MIN_MONTHS = 3
GOOD_MONTHS = 6
LOW_RISK_SATELLITE_PCT = 5.0

QUIZ: list[tuple[str, list[str]]] = [
    ("Your stocks drop 20% in a month. You...", ["sell everything", "sell some", "hold and wait", "buy more"]),
    ("Years you've invested in stocks yourself:", ["none", "under 2", "2-5", "over 5"]),
    ("Biggest loss in a year you could live with:", ["5%", "10%", "20%", "35% or more"]),
    ("How steady is your income?", ["unstable", "somewhat", "steady", "very steady + savings"]),
    ("Main goal for this money:", ["don't lose it", "some income", "balanced growth", "maximum growth"]),
]

Status = Literal["ok", "warn", "fail", "missing"]


class Answers(BaseModel):
    monthly_expenses: float | None = Field(None, ge=0, description="ILS per month")
    emergency_fund: float | None = Field(None, ge=0, description="ILS set aside, easy to reach, NOT invested in stocks")
    high_interest_debt: float | None = Field(None, ge=0, description="ILS of credit card / overdraft (minus) / non-bank loans at ~8%+/yr")
    needed_within_5y: float | None = Field(None, ge=0, description="ILS of the money you'd invest that you may need within 5 years")
    core_elsewhere: float | None = Field(None, ge=0, description="ILS in index funds / kupat gemel lehashkaa / hishtalmut held outside this app's log")
    quiz: list[int] | None = Field(None, description="5 answers, each 1-4")
    updated_at: dt.datetime | None = None

    @field_validator("quiz")
    @classmethod
    def _quiz(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and (len(v) != len(QUIZ) or any(not 1 <= x <= 4 for x in v)):
            raise ValueError(f"quiz needs {len(QUIZ)} answers, each 1-4 (e.g. '3,2,3,3,3').")
        return v


class Check(BaseModel):
    id: str
    label: str
    status: Status
    detail: str
    fix: str | None = None
    source: str


class GateResult(BaseModel):
    checks: list[Check]
    risk_profile: Literal["low", "medium", "high"] | None
    answers_updated: dt.datetime | None

    @property
    def passed(self) -> bool:
        return all(c.status in ("ok", "warn") for c in self.checks)

    @property
    def status(self) -> str:
        if self.passed:
            return "PASS"
        return "INCOMPLETE" if all(c.status != "fail" for c in self.checks) else "FAIL"

    def fixes(self) -> list[str]:
        return [c.fix for c in self.checks if c.status in ("fail", "missing") and c.fix]

    def chips(self) -> list[dict]:
        return [{"id": c.id, "label": c.label, "status": c.status, "detail": c.detail} for c in self.checks]

    def to_markdown(self) -> str:
        icon = {"ok": "OK", "warn": "WARN", "fail": "FAIL", "missing": "?"}
        lines = [f"# Money Health: {self.status}"]
        lines += [f"- [{icon[c.status]}] **{c.label}**: {c.detail}" + (f" -> {c.fix}" if c.fix and c.status != "ok" else "")
                  for c in self.checks]
        if not self.passed:
            lines += ["", "**Fix these first - picks stay hidden until then:**"] + [f"{i}. {f}" for i, f in enumerate(self.fixes(), 1)]
        if self.answers_updated:
            lines.append(f"\n_Your answers from {self.answers_updated:%Y-%m-%d}. Update them when life changes._")
        lines += ["", "Sources:"] + [f"- {c.label}: {c.source}" for c in self.checks]
        lines.append("_Not financial advice - a checklist so single stocks only get money that can take the hit._")
        return "\n".join(lines)


def load_answers(store: Store) -> Answers:
    raw = store.get_setting(ANSWERS_KEY)
    if not raw:
        return Answers()
    try:
        return Answers.model_validate_json(raw)
    except ValueError:
        return Answers()  # hand-edited garbage: start over rather than crash


def save_answers(store: Store, now: dt.datetime | None = None, **updates: object) -> Answers:
    """Merge new answers into the stored ones (only the fields given)."""
    cur = load_answers(store).model_dump()
    cur.update({k: v for k, v in updates.items() if v is not None})
    cur["updated_at"] = now or utcnow()
    ans = Answers.model_validate(cur)
    store.set_setting(ANSWERS_KEY, ans.model_dump_json())
    return ans


def parse_quiz(text: str) -> list[int]:
    try:
        return [int(x) for x in text.replace(" ", "").split(",") if x]
    except ValueError:
        raise ValueError("quiz answers look like '3,2,3,3,3' (one number 1-4 per question).") from None


def quiz_markdown() -> str:
    lines = ["Risk quiz - answer with 5 numbers, e.g. '3,2,3,3,3':"]
    for i, (q, opts) in enumerate(QUIZ, 1):
        lines.append(f"{i}. {q} " + " / ".join(f"({n}) {o}" for n, o in enumerate(opts, 1)))
    return "\n".join(lines)


def risk_profile(quiz: list[int] | None) -> Literal["low", "medium", "high"] | None:
    if not quiz:
        return None
    total = sum(quiz)  # 5..20
    return "low" if total <= 9 else "medium" if total <= 15 else "high"


def _ils(v: float) -> str:
    return f"{v:,.0f} ILS"


def evaluate(a: Answers) -> GateResult:
    checks: list[Check] = []
    src = lambda fid: FACTS[fid].source  # noqa: E731

    if a.monthly_expenses is None or a.emergency_fund is None:
        checks.append(Check(id="emergency", label="EMERGENCY FUND", status="missing", detail="not answered",
                            fix="Tell me your monthly expenses and how much you keep aside for emergencies.",
                            source=src("emergency_fund")))
    elif a.monthly_expenses == 0:
        checks.append(Check(id="emergency", label="EMERGENCY FUND", status="missing", detail="monthly expenses = 0?",
                            fix="Enter your real monthly expenses (rent, food, bills...).", source=src("emergency_fund")))
    else:
        months = a.emergency_fund / a.monthly_expenses
        if months >= MIN_MONTHS:
            checks.append(Check(id="emergency", label="EMERGENCY FUND", status="ok" if months >= GOOD_MONTHS else "warn",
                                detail=f"{months:.1f} months of expenses" + ("" if months >= GOOD_MONTHS else " (3-6 is the range; 6 is safer)"),
                                source=src("emergency_fund")))
        else:
            gap = MIN_MONTHS * a.monthly_expenses - a.emergency_fund
            checks.append(Check(id="emergency", label="EMERGENCY FUND", status="fail", detail=f"{months:.1f} months",
                                fix=f"Build the emergency fund to 3 months: {_ils(gap)} more, in a deposit or money-market fund, not stocks.",
                                source=src("emergency_fund")))

    if a.high_interest_debt is None:
        checks.append(Check(id="debt", label="DEBT", status="missing", detail="not answered",
                            fix="Tell me how much credit-card / overdraft (minus) / non-bank loan debt you have (0 if none).",
                            source=src("high_interest_debt")))
    elif a.high_interest_debt > 0:
        checks.append(Check(id="debt", label="DEBT", status="fail", detail=f"{_ils(a.high_interest_debt)} at high interest",
                            fix=f"Pay off the {_ils(a.high_interest_debt)} high-interest debt first - its interest is a sure loss no stock reliably beats.",
                            source=src("high_interest_debt")))
    else:
        checks.append(Check(id="debt", label="DEBT", status="ok", detail="no high-interest debt", source=src("high_interest_debt")))

    if a.needed_within_5y is None:
        checks.append(Check(id="horizon", label="5-YEAR MONEY", status="missing", detail="not answered",
                            fix="Tell me how much of the money you'd invest you might need within 5 years (0 if none).",
                            source=src("time_horizon")))
    elif a.needed_within_5y > 0:
        checks.append(Check(id="horizon", label="5-YEAR MONEY", status="fail", detail=f"{_ils(a.needed_within_5y)} needed within 5 years",
                            fix=f"Keep that {_ils(a.needed_within_5y)} out of stocks (deposit, money-market, short bonds) and invest only the rest, then answer 0.",
                            source=src("time_horizon")))
    else:
        checks.append(Check(id="horizon", label="5-YEAR MONEY", status="ok", detail="invested money can stay 5+ years", source=src("time_horizon")))

    profile = risk_profile(a.quiz)
    if profile is None:
        checks.append(Check(id="risk", label="RISK", status="missing", detail="quiz not taken",
                            fix="Take the 5-question risk quiz.", source=src("isa_first_steps")))
    elif profile == "low":
        checks.append(Check(id="risk", label="RISK", status="warn", detail=f"low tolerance (quiz {sum(a.quiz)}/20)",
                            fix=f"Single stocks swing hard. Keep app picks to {LOW_RISK_SATELLITE_PCT:g}% at most; index funds suit you better.",
                            source=src("isa_first_steps")))
    else:
        checks.append(Check(id="risk", label="RISK", status="ok", detail=f"{profile} tolerance (quiz {sum(a.quiz)}/20)",
                            source=src("isa_first_steps")))
    return GateResult(checks=checks, risk_profile=profile, answers_updated=a.updated_at)


def gate_status(store: Store) -> GateResult:
    return evaluate(load_answers(store))


def gate_block_message(result: GateResult) -> str:
    return ("Money Health gate is " + result.status + " - fix these before picks:\n"
            + "\n".join(f"{i}. {f}" for i, f in enumerate(result.fixes(), 1))
            + "\nUpdate your answers with oivey_money_health (action 'answer').")
