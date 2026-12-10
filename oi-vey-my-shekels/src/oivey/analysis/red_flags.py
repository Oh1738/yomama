"""Layer 2 - red-flag scan, independent of any strategy.

A pick reaches the user only if Layer 1 (a strategy card passes) AND Layer 2 (no HIGH flag)
both pass. Medium flags are shown on the approval card but don't block.
News flags are keyword matches on headlines - a prompt to READ them, not a judgement.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from oivey.analysis.metrics import Metric
from oivey.analysis.snapshot import StockSnapshot
from oivey.data.providers.base import NewsItem

NEGATIVE_WORDS = (
    "lawsuit", "sued", "investigation", "probe", "fraud", "downgrade", "recall", "bankrupt",
    "default", "restatement", "restate", "guidance cut", "cuts guidance", "lowers guidance",
    "layoff", "resigns", "short seller", "subpoena", "delist", "going concern", "warning",
)


class RedFlag(BaseModel):
    id: str
    severity: Literal["high", "medium"]
    title: str
    detail: str
    source: str


class RedFlagReport(BaseModel):
    ticker: str
    flags: list[RedFlag]
    checked: list[str] = Field(description="checks that had data")
    not_checked: list[str] = Field(description="checks skipped for lack of data, with reason")
    headlines: list[NewsItem] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not any(f.severity == "high" for f in self.flags)

    def to_markdown(self) -> str:
        verdict = "PASSED (no high-severity flags)" if self.passed else "FAILED (high-severity flag)"
        lines = [f"## Layer 2 - red flags: {verdict}"]
        lines += [f"- **{f.severity.upper()}** {f.title}: {f.detail} _({f.source})_" for f in self.flags] or ["- none found"]
        lines.append(f"Checked: {', '.join(self.checked) or 'nothing'}")
        if self.not_checked:
            lines.append("Not checked: " + "; ".join(self.not_checked))
        if "news headlines" in self.checked and not self.headlines:
            lines.append("News: no stories about this company in the last 7 days.")
        if self.headlines:
            lines.append("Recent headlines (read them yourself - matching dates are overlap, not cause):")
            lines += [f"- {h.published_at:%Y-%m-%d} {h.headline} ({h.news_source or h.source})" for h in self.headlines[:8]]
        return "\n".join(lines)


def _pct(a: float, b: float) -> float:
    return a / b - 1


def scan(
    snap: StockSnapshot,
    metrics: dict[str, Metric],
    news: list[NewsItem] | None = None,
    news_note: str | None = None,
) -> RedFlagReport:
    flags: list[RedFlag] = []
    checked: list[str] = []
    skipped: list[str] = []
    fin = snap.financials
    A = fin.annual if fin else []
    src = f"{fin.source} statements FY{A[0].period_end} vs FY{A[1].period_end}" if len(A) >= 2 else "n/a"

    if len(A) >= 2:
        c, p = A[0].values, A[1].values
        # rising debt
        if "total_debt" in c and "total_debt" in p:
            checked.append("debt")
            d0, d1 = c["total_debt"], p["total_debt"]
            if d1 > 0 and _pct(d0, d1) > 0.25:
                eq = c.get("equity")
                de = d0 / eq if eq and eq > 0 else None
                sev = "high" if de is None or de > 2 else "medium"
                flags.append(RedFlag(id="rising_debt", severity=sev, title="Debt rising fast",
                                     detail=f"total debt up {_pct(d0, d1):.0%} in a year"
                                     + (f", debt/equity now {de:.2f}" if de is not None else ", equity negative"),
                                     source=src))
        # falling earnings
        if "net_income" in c and "net_income" in p:
            checked.append("earnings")
            n0, n1 = c["net_income"], p["net_income"]
            if n1 > 0 and n0 <= 0:
                flags.append(RedFlag(id="turned_to_loss", severity="high", title="Turned to a loss",
                                     detail=f"net income {n1:,.0f} -> {n0:,.0f} ({fin.financial_currency})", source=src))
            elif n1 > 0 and _pct(n0, n1) < -0.25:
                flags.append(RedFlag(id="falling_earnings", severity="medium", title="Earnings falling",
                                     detail=f"net income down {-_pct(n0, n1):.0%} in a year", source=src))
        if "revenue" in c and "revenue" in p and p["revenue"] > 0:
            checked.append("revenue")
            if _pct(c["revenue"], p["revenue"]) < -0.10:
                flags.append(RedFlag(id="falling_revenue", severity="medium", title="Sales shrinking",
                                     detail=f"revenue down {-_pct(c['revenue'], p['revenue']):.0%} in a year", source=src))
        if "operating_cash_flow" in c:
            checked.append("cash flow")
            if c["operating_cash_flow"] < 0:
                flags.append(RedFlag(id="negative_cash_flow", severity="high", title="Burning cash",
                                     detail="operating cash flow negative last fiscal year", source=src))
        if "equity" in c:
            checked.append("equity")
            if c["equity"] <= 0:
                flags.append(RedFlag(id="negative_equity", severity="medium", title="Negative book equity",
                                     detail="liabilities exceed assets (sometimes just big buybacks - check why)",
                                     source=src))
    else:
        skipped.append("statement checks (fewer than 2 fiscal years of data)")

    dil = metrics.get("shares_change_1y")
    if dil and dil.value is not None:
        checked.append("dilution")
        if dil.value > 0.03:
            flags.append(RedFlag(id="dilution", severity="high" if dil.value > 0.10 else "medium",
                                 title="Share dilution", detail=f"share count up {dil.value:.1%} in a year",
                                 source=dil.source))

    qy = metrics.get("q_eps_growth_yoy")
    if qy and qy.value is not None:
        checked.append("latest quarter")
        if qy.value <= -0.30:
            flags.append(RedFlag(id="quarter_drop", severity="medium", title="Latest quarter profit dropped",
                                 detail=f"{qy.value:.0%} vs same quarter last year", source=qy.source))

    Q = [q for q in (fin.quarterly if fin else []) if "net_income" in q.values][:4]
    if len(Q) == 4:
        ttm = sum(q.values["net_income"] for q in Q)
        top = max(Q, key=lambda q: q.values["net_income"])
        others = sorted(q.values["net_income"] for q in Q if q is not top)
        typical = others[1]  # median of the other three quarters
        checked.append("one-off profit")
        # GOOGL Q2-2026: $112B vs a typical ~$35B quarter -> 48% of TTM: clearly one-off.
        if ttm > 0 and top.values["net_income"] > 0.4 * ttm and top.values["net_income"] > 2 * max(typical, 0):
            flags.append(RedFlag(id="one_off_profit", severity="medium", title="Profit concentrated in one quarter",
                                 detail=f"quarter to {top.period_end} = {top.values['net_income'] / ttm:.0%} of the last "
                                 "12 months' profit - maybe a one-time gain; P/E may look cheaper than it is",
                                 source=f"{fin.source} quarterly statements"))

    hi = metrics.get("pct_from_52w_high")
    if hi and hi.value is not None:
        checked.append("price drawdown")
        if hi.value <= -0.40:
            flags.append(RedFlag(id="price_crash", severity="medium", title="Price far below its high",
                                 detail=f"{hi.value:.0%} from the 52-week high - find out why before buying",
                                 source=hi.source))

    headlines = list(news or [])
    if news is None:
        skipped.append(news_note or "news (no provider)")
    else:
        checked.append("news headlines")
        hits = [h for h in headlines if any(w in h.headline.lower() for w in NEGATIVE_WORDS)]
        if hits:
            flags.append(RedFlag(id="negative_news", severity="medium", title="Negative-sounding headlines",
                                 detail=f"{len(hits)} of {len(headlines)} recent headlines match words like "
                                 f"lawsuit/downgrade/probe, e.g. '{hits[0].headline[:120]}'. Keyword match only - read them.",
                                 source=f"{hits[0].source} company news"))
    return RedFlagReport(ticker=snap.ticker, flags=flags, checked=checked, not_checked=skipped, headlines=headlines)
