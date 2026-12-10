"""Guardrails: what a trade really costs, and whether it breaks your own limits.

- per-stock cap (max_position_pct, default 8%)
- core/satellite: single stocks at most satellite_max_pct (default 20%) of your investments,
  the rest in index funds (core_tickers you log + core_elsewhere from the money-health answers)
- real cost: broker fee (your settings), ILS<->USD conversion (your settings, live rate from
  Yahoo), and for sells an estimate of Israeli capital-gains tax (25%, knowledge.py).
Estimates for planning - your broker's statement is the truth. Not tax or financial advice.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

from oivey.data.providers.base import ProviderError, utcnow
from oivey.data.service import MarketData, normalize_ticker
from oivey.data.store import Store
from oivey.journal import core_tickers, fees_are_placeholders, get_float_setting
from oivey.money_health.gate import LOW_RISK_SATELLITE_PCT, gate_status, load_answers
from oivey.money_health.knowledge import FACTS
from oivey.portfolio import BASE_CURRENCY, default_currency, portfolio_view, positions


class TradeCost(BaseModel):
    ticker: str
    side: Literal["buy", "sell"]
    shares: float
    price: float
    currency: str
    value: float = Field(description="shares x price, trade currency")
    value_ils: float | None
    broker_fee: float = Field(description="trade currency")
    broker_fee_ils: float | None
    fx_cost_ils: float = 0.0
    tax_estimate_ils: float = 0.0
    gain_ils: float | None = None
    total_cost_ils: float | None
    cost_pct: float | None = Field(None, description="total cost as % of the trade value")
    usd_ils: float | None = None
    fx_source: str | None = None
    notes: list[str] = Field(default_factory=list)

    def to_markdown(self) -> str:
        cur = self.currency

        def ils(v: float | None) -> str:
            return "n/a" if v is None else f"{v:,.2f} ILS"
        lines = [f"## Real cost of {self.side.upper()} {self.shares:g} {self.ticker} at {self.price:g} {cur}",
                 f"- trade value: {self.value:,.2f} {cur}" + (f" = {ils(self.value_ils)}" if cur != BASE_CURRENCY else ""),
                 f"- broker fee: {self.broker_fee:,.2f} {cur}" + (f" ({ils(self.broker_fee_ils)})" if cur != BASE_CURRENCY else "")]
        if cur != BASE_CURRENCY:
            rate = f"{self.usd_ils:.4f}" if self.usd_ils else "n/a"
            lines.append(f"- ILS<->{cur} conversion: {ils(self.fx_cost_ils)} (USD/ILS {rate}, {self.fx_source})")
        if self.side == "sell":
            g = "n/a" if self.gain_ils is None else f"{self.gain_ils:+,.0f} ILS"
            lines.append(f"- capital-gains tax estimate: {ils(self.tax_estimate_ils)} (gain {g})")
        pct = f" = {self.cost_pct:.2f}% of the trade" if self.cost_pct is not None else ""
        what = "fees + conversion + tax estimate" if self.side == "sell" else "fees + conversion"
        lines.append(f"**Total cost ({what}): {ils(self.total_cost_ils)}{pct}**")
        lines += [f"- {n}" for n in self.notes]
        return "\n".join(lines)


def _usd_ils(md: MarketData, now: dt.datetime) -> tuple[float | None, str | None, str | None]:
    try:
        fx = md.get_fx_rate("USD", BASE_CURRENCY, now=now)
        return fx.rate, f"{fx.source} {fx.on}, fetched {fx.fetched_at:%Y-%m-%d %H:%M} UTC", None
    except ProviderError as exc:
        return None, None, f"No USD/ILS rate ({exc}); ILS amounts unknown."


def trade_cost(
    md: MarketData, store: Store, ticker: str, side: Literal["buy", "sell"], shares: float, price: float,
    now: dt.datetime | None = None,
) -> TradeCost:
    if shares <= 0 or price <= 0:
        raise ValueError("Shares and price must be positive.")
    now = now or utcnow()
    ticker = normalize_ticker(ticker)
    cur = default_currency(ticker)
    us = cur == "USD"
    value = shares * price
    fee_pct = get_float_setting(store, "fee_pct_us" if us else "fee_pct_tase") / 100
    fee_min = get_float_setting(store, "fee_min_us" if us else "fee_min_tase")
    fee = max(value * fee_pct, fee_min)
    notes: list[str] = []
    rate, fx_src = 1.0, "n/a"
    if us:
        rate, fx_src, err = _usd_ils(md, now)
        if err:
            notes.append(err)
    to_ils = (lambda v: v * rate) if rate else (lambda v: None)  # noqa: E731
    value_ils, fee_ils = to_ils(value), to_ils(fee)
    fx_cost = (value_ils or 0) * get_float_setting(store, "fx_spread_pct") / 100 if us else 0.0
    tax, gain = 0.0, None
    if side == "sell":
        held = next((p for p in positions(store) if p.ticker == ticker), None)
        if held is None:
            notes.append(f"You have no logged {ticker} position, so the tax estimate is skipped (log your buys first).")
        elif rate:
            # Nominal ILS gain at today's FX on both legs: the app doesn't store the FX of each buy.
            gain = (shares * (price - held.avg_cost) - fee) * rate
            tax = max(0.0, gain) * FACTS["cg_tax"].value
            notes.append(f"Tax: {FACTS['cg_tax'].value:.0%} of the gain. {FACTS['cg_tax'].caveat} "
                         f"Losses this year can offset gains - your broker nets them. Source: {FACTS['cg_tax'].source}")
            notes.append(f"Above {FACTS['surtax'].value:,.0f} ILS yearly income, surtax adds 3% + 2% on capital income "
                         f"({FACTS['surtax_capital'].source}).")
            if us:
                notes.append("For US stocks the real gain is measured in ILS, so the dollar's move since you bought changes it.")
    if us:
        notes.append(f"Dividends: {FACTS['us_dividend_withholding'].text} ({FACTS['us_dividend_withholding'].source})")
    if fees_are_placeholders(store):
        notes.append("Fees are PLACEHOLDERS - set your broker's real ones (oivey_settings: fee_pct_tase, fee_min_tase, "
                     "fee_pct_us, fee_min_us, fx_spread_pct).")
    total = None if value_ils is None else (fee_ils or 0) + fx_cost + tax
    return TradeCost(
        ticker=ticker, side=side, shares=shares, price=price, currency=cur, value=value, value_ils=value_ils,
        broker_fee=fee, broker_fee_ils=fee_ils, fx_cost_ils=fx_cost, tax_estimate_ils=tax, gain_ils=gain,
        total_cost_ils=total, cost_pct=(100 * total / value_ils) if total is not None and value_ils else None,
        usd_ils=rate if us else None, fx_source=fx_src if us else None, notes=notes,
    )


class LimitCheck(BaseModel):
    weight_after_pct: float | None
    cap_pct: float
    satellite_after_pct: float | None
    satellite_max_pct: float
    total_ils_after: float | None
    breaches: list[str]
    notes: list[str]

    def to_markdown(self) -> str:
        f = lambda v: "n/a" if v is None else f"{v:.1f}%"  # noqa: E731
        lines = ["## Your limits after this trade",
                 f"- this stock: {f(self.weight_after_pct)} of your investments (cap {self.cap_pct:g}%)",
                 f"- single stocks (satellite): {f(self.satellite_after_pct)} (max {self.satellite_max_pct:g}%; the rest in index funds)"]
        lines += [f"- **OVER LIMIT:** {b}" for b in self.breaches]
        lines += [f"- {n}" for n in self.notes]
        return "\n".join(lines)


def limit_check(
    md: MarketData, store: Store, ticker: str, side: Literal["buy", "sell"], value_ils: float | None,
    now: dt.datetime | None = None,
) -> LimitCheck:
    """Weights AFTER the trade. Total = logged holdings + money in index funds elsewhere."""
    ticker = normalize_ticker(ticker)
    view = portfolio_view(md, store, now=now)
    core = set(core_tickers(store))
    elsewhere = load_answers(store).core_elsewhere or 0.0
    cap = get_float_setting(store, "max_position_pct")
    sat_max = get_float_setting(store, "satellite_max_pct")
    gate = gate_status(store)
    notes: list[str] = []
    if gate.risk_profile == "low" and sat_max > LOW_RISK_SATELLITE_PCT:
        sat_max = LOW_RISK_SATELLITE_PCT
        notes.append(f"Your risk quiz came out low, so single stocks are held to {LOW_RISK_SATELLITE_PCT:g}%.")
    if value_ils is None:
        return LimitCheck(weight_after_pct=None, cap_pct=cap, satellite_after_pct=None, satellite_max_pct=sat_max,
                          total_ils_after=None, breaches=[], notes=notes + ["No ILS value for this trade, limits not checked."])
    sign = 1 if side == "buy" else -1
    holdings = {h.ticker: (h.value_ils or 0.0) for h in view.holdings}
    holdings[ticker] = max(0.0, holdings.get(ticker, 0.0) + sign * value_ils)
    total = sum(holdings.values()) + elsewhere
    if total <= 0:
        return LimitCheck(weight_after_pct=None, cap_pct=cap, satellite_after_pct=None, satellite_max_pct=sat_max,
                          total_ils_after=0.0, breaches=[], notes=notes)
    sat = sum(v for t, v in holdings.items() if t not in core)
    weight = 100 * holdings[ticker] / total
    sat_pct = 100 * sat / total
    breaches = []
    if side == "buy" and ticker not in core and weight > cap:
        breaches.append(f"{ticker} would be {weight:.1f}% of your investments, over your {cap:g}% per-stock cap.")
    if side == "buy" and ticker not in core and sat_pct > sat_max:
        breaches.append(f"single stocks would be {sat_pct:.1f}% of your investments, over your {sat_max:g}% satellite limit.")
    if not elsewhere and not core:
        notes.append("No index-fund money recorded, so every logged stock counts against a small total. Add the money you "
                     "hold in index funds (oivey_money_health core_elsewhere) or mark logged index funds (core_tickers).")
    notes.append(f"Why core/satellite: {FACTS['spiva'].text} ({FACTS['spiva'].source})")
    return LimitCheck(weight_after_pct=weight, cap_pct=cap, satellite_after_pct=sat_pct, satellite_max_pct=sat_max,
                      total_ils_after=total, breaches=breaches, notes=notes)
