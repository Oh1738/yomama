"""Layer 1 - strategy match: every card's score for one stock, an overall 0-100, and the
benchmark comparison. Research tool only - not financial advice; it never trades."""

from __future__ import annotations

import datetime as dt
import json

from pydantic import BaseModel, Field

from oivey.analysis.benchmark import BenchmarkComparison, compare
from oivey.analysis.metrics import Metric, compute_metrics
from oivey.analysis.red_flags import RedFlagReport, scan
from oivey.analysis.snapshot import StockSnapshot, load_snapshot
from oivey.data.providers.base import NewsItem, ProviderError, utcnow
from oivey.data.service import MarketData
from oivey.data.store import Store
from oivey.strategies.base import CardResult, StrategyCard
from oivey.strategies.cards import ALL_CARDS

DISCLAIMER = "Research/discipline tool, not financial advice. Free data can be delayed or wrong. It never trades."

# Peer-reviewed + replicated evidence counts fully; author records / practitioner backtests less.
EVIDENCE_WEIGHT = {"strong": 1.0, "moderate": 0.6}


class StockAnalysis(BaseModel):
    ticker: str
    as_of: dt.date
    computed_at: dt.datetime
    price: float | None
    currency: str | None
    price_source: str | None
    overall_score: float | None
    overall_explanation: str
    passes: list[str]
    cards: list[CardResult]
    benchmark: BenchmarkComparison | None
    red_flags: RedFlagReport
    metrics: dict[str, Metric]
    notes: list[str] = Field(default_factory=list)
    disclaimer: str = DISCLAIMER

    @property
    def layer1_passed(self) -> bool:
        return bool(self.passes)

    @property
    def layer2_passed(self) -> bool:
        return self.red_flags.passed

    @property
    def eligible_for_pick(self) -> bool:
        """A pick reaches the user only if BOTH layers pass."""
        return self.layer1_passed and self.layer2_passed

    def verdict(self) -> str:
        l1 = "PASS" if self.layer1_passed else "FAIL (no strategy card passed)"
        l2 = "PASS" if self.layer2_passed else "FAIL (high-severity red flag)"
        both = "can be proposed as a pick" if self.eligible_for_pick else "NOT eligible as a pick"
        return f"Layer 1 strategy match: {l1} | Layer 2 red flags: {l2} -> {both}"

    def to_markdown(self) -> str:
        lines = [f"# {self.ticker} - strategy check ({self.as_of})", ""]
        if self.price is not None:
            lines.append(f"Price **{self.price:.2f} {self.currency}** - {self.price_source}")
        lines.append(f"**Overall: {self.overall_score:.0f}/100**" if self.overall_score is not None else "**Overall: n/a**")
        lines.append(self.overall_explanation)
        lines.append(f"Passes: {', '.join(self.passes) or 'none'}")
        lines.append(f"**{self.verdict()}**")
        lines += ["", self.red_flags.to_markdown()]
        lines += ["", "_Crisis report card: coming in build step 5 (events)._"]
        if self.benchmark:
            b = self.benchmark
            lines += ["", f"## vs {b.benchmark} ({b.basis})", "| period | stock | index | difference |", "|---|---|---|---|"]
            for p in b.periods:
                f = lambda v: "n/a" if v is None else f"{v * 100:+.1f}%"  # noqa: E731
                lines.append(f"| {p.period} | {f(p.stock_return)} | {f(p.benchmark_return)} | {f(p.excess)} |")
            lines.append(f"_source: {b.source}_")
        for c in self.cards:
            score = f"{c.score:.0f}" if c.score is not None else "-"
            lines += ["", f"## {c.name} - {c.status.upper()} ({score}) [evidence: {c.evidence_strength}]", c.summary]
            lines += [f"- {r.line()}" for r in c.rules]
        if self.notes:
            lines += ["", "## Data notes"] + [f"- {n}" for n in self.notes]
        lines += ["", f"_{self.disclaimer}_"]
        return "\n".join(lines)


def overall(results: list[CardResult]) -> tuple[float | None, str]:
    """Evidence-weighted average of the cards that could be scored."""
    scored = [c for c in results if c.score is not None and c.status in ("pass", "fail")]
    if not scored:
        return None, "No card had enough data to score."
    w = [EVIDENCE_WEIGHT[c.evidence_strength] for c in scored]
    score = sum(c.score * wi for c, wi in zip(scored, w)) / sum(w)
    skipped = len(results) - len(scored)
    return round(score, 1), (
        f"Average of {len(scored)} scored cards, strong-evidence cards weighted 1.0 and moderate 0.6"
        + (f"; {skipped} card(s) skipped (not applicable / not enough data)." if skipped else ".")
    )


def analyze_snapshot(
    snap: StockSnapshot,
    cards: list[StrategyCard] | None = None,
    news: list[NewsItem] | None = None,
    news_note: str | None = None,
) -> StockAnalysis:
    metrics = compute_metrics(snap)
    flags = scan(snap, metrics, news, news_note)
    results = [card.score_fn(metrics) for card in (cards or ALL_CARDS)]
    score, why = overall(results)
    last = snap.bars[-1] if snap.bars else None
    bench = compare(snap.ticker, snap.bars, snap.benchmark_ticker, snap.benchmark_bars) if snap.bars and snap.benchmark_bars else None
    notes = list(snap.notes)
    if snap.financials and len(snap.financials.annual) < 5:
        notes.append(f"Only {len(snap.financials.annual)} fiscal years of statements (Yahoo free tier); "
                     "long-record rules (Graham) are checked over that shorter window.")
    return StockAnalysis(
        ticker=snap.ticker, as_of=snap.as_of, computed_at=utcnow(),
        price=last.close if last else None, currency=last.currency if last else None,
        price_source=f"{last.source} close {last.date}, fetched {last.fetched_at:%Y-%m-%d %H:%M} UTC" if last else None,
        overall_score=score, overall_explanation=why,
        passes=[c.name for c in results if c.status == "pass"],
        cards=results, benchmark=bench, red_flags=flags, metrics=metrics, notes=notes,
    )


def sync_cards(store: Store, cards: list[StrategyCard] | None = None) -> None:
    """Register cards. added_at is set once and never changed, so live performance can be
    tracked from the day each card entered the app (strategies decay once famous)."""
    now = utcnow().isoformat()
    with store.conn:
        for c in cards or ALL_CARDS:
            rules = json.dumps([r.model_dump() for r in c.rules])
            evidence = json.dumps([e.model_dump() for e in c.evidence])
            store.conn.execute(
                "INSERT INTO strategies (id, name, rules_json, evidence, added_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name, rules_json=excluded.rules_json, "
                "evidence=excluded.evidence",
                (c.id, c.name, rules, evidence, now),
            )


def save_scores(store: Store, analysis: StockAnalysis) -> None:
    ts = analysis.computed_at.isoformat()
    with store.conn:
        for c in analysis.cards:
            store.conn.execute(
                "INSERT INTO scores (ticker, strategy_id, score, details_json, computed_at) VALUES (?,?,?,?,?)",
                (analysis.ticker, c.card_id, c.score, c.model_dump_json(), ts),
            )
        store.conn.execute(
            "INSERT INTO scores (ticker, strategy_id, score, details_json, computed_at) VALUES (?,?,?,?,?)",
            (analysis.ticker, "overall", analysis.overall_score,
             json.dumps({"explanation": analysis.overall_explanation, "passes": analysis.passes}), ts),
        )


def fetch_news(md: MarketData, ticker: str) -> tuple[list[NewsItem] | None, str | None]:
    """(headlines, None) or (None, why not checked). News never blocks the analysis."""
    if md.news_provider_for(ticker) is None:
        why = "non-US ticker (Finnhub free tier is US only)" if "." in ticker else "no FINNHUB_API_KEY in .env"
        return None, f"news ({why})"
    try:
        return md.get_company_news(ticker, days=7), None
    except ProviderError as exc:
        return None, f"news (Finnhub error: {exc})"


def analyze_stock(md: MarketData, ticker: str, as_of: dt.date | None = None, save: bool = True) -> StockAnalysis:
    snap = load_snapshot(md, ticker, as_of)
    news, note = fetch_news(md, snap.ticker)
    result = analyze_snapshot(snap, news=news, news_note=note)
    if save:
        sync_cards(md.store)
        save_scores(md.store, result)
    return result
