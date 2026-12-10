"""Scoreboard: every pick you APPROVED and every pick you REJECTED, and how each did vs the
index since the day you decided. Shows whether the app's picks - and your gut - add value.
Small samples are mostly luck: the board says so until there are enough decisions.
"""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel, Field

from oivey.analysis.prices import bar_on_or_before
from oivey.analysis.snapshot import benchmark_for
from oivey.data.providers.base import ProviderError, utcnow
from oivey.data.service import MarketData
from oivey.journal import list_picks

MIN_FOR_VERDICT = 10  # fewer decided picks than this -> "too early to tell"


class ScoreRow(BaseModel):
    pick_id: int
    ticker: str
    status: str
    decided_on: dt.date
    stock_return: float | None
    benchmark: str
    benchmark_return: float | None
    excess: float | None
    cards_passed: list[str] = Field(default_factory=list)
    source: str | None = None


class Scoreboard(BaseModel):
    rows: list[ScoreRow]
    approved_avg_excess: float | None
    rejected_avg_excess: float | None
    all_avg_excess: float | None
    gut_edge: float | None = Field(None, description="approved avg excess - rejected avg excess")
    per_card: dict[str, tuple[int, float]] = Field(default_factory=dict)
    as_of: dt.date
    notes: list[str] = Field(default_factory=list)

    def line(self) -> str:
        if not self.rows:
            return "Scoreboard: no decided picks yet."
        f = lambda v: "n/a" if v is None else f"{v * 100:+.1f} pts"  # noqa: E731
        n_a = sum(1 for r in self.rows if r.status == "approved")
        return (f"Scoreboard: approved {n_a} avg {f(self.approved_avg_excess)} vs index, "
                f"rejected {len(self.rows) - n_a} avg {f(self.rejected_avg_excess)}, your gut {f(self.gut_edge)}")

    def to_markdown(self) -> str:
        if not self.rows:
            return "# Scoreboard\nNo decided picks yet. Approve or reject a pick (with a reason) and it gets tracked from that day."
        f = lambda v: "n/a" if v is None else f"{v * 100:+.1f}%"  # noqa: E731
        lines = ["# Scoreboard (since the day you decided, price return, vs the index)", "",
                 "| # | stock | decision | since | stock | index | vs index |", "|---|---|---|---|---|---|---|"]
        for r in self.rows:
            lines.append(f"| {r.pick_id} | {r.ticker} | {r.status} | {r.decided_on} | {f(r.stock_return)} | "
                         f"{r.benchmark} {f(r.benchmark_return)} | {f(r.excess)} |")
        lines += ["", self.line()]
        lines.append(f"- Average of ALL picks vs index (does the app add value?): {f(self.all_avg_excess)}")
        lines.append("- Your gut = approved minus rejected. Positive means your rejections were the weaker stocks.")
        if self.per_card:
            lines.append("- Live record per strategy card (picks that passed it): "
                         + "; ".join(f"{c} {n} pick(s) {f(x)}" for c, (n, x) in sorted(self.per_card.items())))
        lines += [f"- {n}" for n in self.notes]
        return "\n".join(lines)


def _avg(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def scoreboard(md: MarketData, now: dt.datetime | None = None) -> Scoreboard:
    now = now or utcnow()
    today = now.date()
    rows: list[ScoreRow] = []
    notes: list[str] = []
    for p in sorted(list_picks(md.store, "approved") + list_picks(md.store, "rejected"), key=lambda p: p.id):
        if p.decided_at is None:
            continue
        day = p.decided_at.date()
        bench = benchmark_for(p.ticker)
        s = b = None
        src = None
        try:
            bars = md.get_history(p.ticker, day - dt.timedelta(days=10), today, now=now).bars
            bbars = md.get_history(bench, day - dt.timedelta(days=10), today, now=now).bars
            a0, a1 = bar_on_or_before(bars, day), (bars[-1] if bars else None)
            b0, b1 = bar_on_or_before(bbars, day), (bbars[-1] if bbars else None)
            if a0 and a1 and a1.date > a0.date:
                s = a1.close / a0.close - 1
                src = f"{a1.source} closes {a0.date}..{a1.date}, fetched {a1.fetched_at:%Y-%m-%d %H:%M} UTC"
            if b0 and b1 and b1.date > b0.date:
                b = b1.close / b0.close - 1
        except ProviderError as exc:
            notes.append(f"#{p.id} {p.ticker}: no prices ({exc})")
        rows.append(ScoreRow(
            pick_id=p.id, ticker=p.ticker, status=p.status, decided_on=day, stock_return=s, benchmark=bench,
            benchmark_return=b, excess=(s - b) if s is not None and b is not None else None,
            cards_passed=list(p.details.get("passes", [])), source=src,
        ))
    ex = [r for r in rows if r.excess is not None]
    appr = _avg([r.excess for r in ex if r.status == "approved"])
    rej = _avg([r.excess for r in ex if r.status == "rejected"])
    per: dict[str, list[float]] = {}
    for r in ex:
        for c in r.cards_passed:
            per.setdefault(c, []).append(r.excess)
    if rows and len(rows) < MIN_FOR_VERDICT:
        notes.append(f"Only {len(rows)} decided pick(s): too early to tell skill from luck (aim for {MIN_FOR_VERDICT}+).")
    if rows:
        notes.append("Price return on both sides (dividends excluded); measured from the close on the decision day.")
    return Scoreboard(
        rows=rows, approved_avg_excess=appr, rejected_avg_excess=rej, all_avg_excess=_avg([r.excess for r in ex]),
        gut_edge=(appr - rej) if appr is not None and rej is not None else None,
        per_card={c: (len(v), sum(v) / len(v)) for c, v in per.items()}, as_of=today, notes=notes,
    )
