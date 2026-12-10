"""Holdings derived from the trade log (average-cost method), valued at the latest cached close.

The user places every order himself in his broker and logs it here. Values are research-grade:
free closes, ~15-20 min delayed or end-of-day, and no broker fees/taxes unless he logged fees.
"""

from __future__ import annotations

import datetime as dt
from typing import Literal

from pydantic import BaseModel

from oivey.analysis.prices import ret_between
from oivey.analysis.snapshot import benchmark_for
from oivey.data.providers.base import ProviderError, utcnow
from oivey.data.service import MarketData, normalize_ticker
from oivey.data.store import Store, _iso, _parse_ts
from oivey.journal import JournalError, core_tickers, get_setting

BASE_CURRENCY = "ILS"


def default_currency(ticker: str) -> str:
    return "ILS" if ticker.endswith(".TA") else "USD"


class Position(BaseModel):
    ticker: str
    shares: float
    avg_cost: float
    currency: str
    cost_basis: float
    realized_pnl: float
    first_buy: dt.date


def positions(store: Store) -> list[Position]:
    rows = [dict(r) for r in store.conn.execute("SELECT * FROM trades ORDER BY traded_at, id")]
    return _replay(rows)


def _replay(rows: list[dict]) -> list[Position]:
    """Average-cost replay in date order. Raises JournalError if shares would ever go negative."""
    book: dict[str, dict] = {}
    for r in rows:
        p = book.setdefault(r["ticker"], {"shares": 0.0, "cost": 0.0, "realized": 0.0, "currency": r["currency"],
                                          "first_buy": None})
        if r["side"] == "buy":
            if p["shares"] == 0:
                p["first_buy"] = _parse_ts(r["traded_at"]).date()
            p["shares"] += r["shares"]
            p["cost"] += r["shares"] * r["price"] + r["fees"]
        else:
            if r["shares"] > p["shares"] + 1e-9:
                raise JournalError(
                    f"On {r['traded_at'][:10]} you'd be selling {r['shares']:g} {r['ticker']} "
                    f"but only hold {p['shares']:g} at that date. Check the dates of your logged trades."
                )
            avg = p["cost"] / p["shares"] if p["shares"] else 0.0
            p["realized"] += r["shares"] * (r["price"] - avg) - r["fees"]
            p["cost"] -= avg * r["shares"]
            p["shares"] -= r["shares"]
            if p["shares"] < 1e-9:
                p["shares"], p["cost"] = 0.0, 0.0
    return [
        Position(ticker=t, shares=p["shares"], avg_cost=p["cost"] / p["shares"], currency=p["currency"],
                 cost_basis=p["cost"], realized_pnl=p["realized"], first_buy=p["first_buy"])
        for t, p in sorted(book.items()) if p["shares"] > 0
    ]


def log_trade(
    store: Store,
    ticker: str,
    side: Literal["buy", "sell"],
    shares: float,
    price: float,
    currency: str | None = None,
    fees: float = 0.0,
    traded_at: dt.datetime | None = None,
    note: str | None = None,
    last_close: float | None = None,
) -> int:
    ticker = normalize_ticker(ticker)
    currency = (currency or default_currency(ticker)).upper()
    if shares <= 0 or price <= 0 or fees < 0:
        raise JournalError("Shares and price must be positive, fees zero or more.")
    if currency == "ILA":
        raise JournalError("Log TASE prices in shekels (ILS), not agorot: divide by 100.")
    if last_close and ticker.endswith(".TA") and 50 < price / last_close < 200:
        raise JournalError(f"{price} looks like agorot (last close {last_close:.2f} ILS). "
                           f"Did you mean {price / 100:.2f} ILS?")
    now = utcnow()
    when = _iso(traded_at or now)
    # Replay ALL trades with this one inserted at its date: a back-dated sell (or a back-dated
    # buy that comes before an existing sell) must never leave a negative holding at any point.
    existing = [dict(r) for r in store.conn.execute("SELECT * FROM trades WHERE ticker=?", (ticker,))]
    candidate = {"ticker": ticker, "side": side, "shares": shares, "price": price, "currency": currency,
                 "fees": fees, "traded_at": when, "id": 10**12}
    if side == "sell":
        held = next((p.shares for p in _replay(sorted(existing, key=lambda r: (r["traded_at"], r["id"])))), 0.0)
        if shares > held + 1e-9:
            raise JournalError(f"You hold {held:g} {ticker}; can't log selling {shares:g}.")
    _replay(sorted(existing + [candidate], key=lambda r: (r["traded_at"], r["id"])))
    with store.conn:
        cur = store.conn.execute(
            "INSERT INTO trades (ticker, side, shares, price, currency, fees, traded_at, note, logged_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (ticker, side, shares, price, currency, fees, when, note, _iso(now)),
        )
    return cur.lastrowid


class Holding(BaseModel):
    ticker: str
    shares: float
    currency: str
    avg_cost: float
    last_price: float | None
    price_date: dt.date | None
    price_source: str | None
    value: float | None
    value_ils: float | None
    weight_pct: float | None
    over_cap: bool
    core: bool = False  # an index fund the user marked core: the per-stock cap doesn't apply
    unrealized_pct: float | None
    since_buy_return: float | None
    benchmark: str
    benchmark_since_buy: float | None


class PortfolioView(BaseModel):
    holdings: list[Holding]
    total_value_ils: float | None
    usd_ils: float | None
    fx_source: str | None
    cap_pct: float
    notes: list[str]

    def to_markdown(self) -> str:
        if not self.holdings:
            return "No holdings logged yet. After you buy in your broker, log it with oivey_log_trade."

        def f(v, fmt):
            return "n/a" if v is None else format(v, fmt)

        lines = ["| ticker | shares | avg cost | last | value (ILS) | weight | P/L | since buy vs index |", "|---|---|---|---|---|---|---|---|"]
        for h in self.holdings:
            vs = ("n/a" if h.since_buy_return is None or h.benchmark_since_buy is None else
                  f"{h.since_buy_return * 100:+.1f}% vs {h.benchmark} {h.benchmark_since_buy * 100:+.1f}%")
            weight = f(h.weight_pct, ".1f") + "%" + (" OVER CAP" if h.over_cap else " (core)" if h.core else "")
            lines.append(f"| {h.ticker} | {h.shares:g} | {h.avg_cost:.2f} {h.currency} | {f(h.last_price, '.2f')} "
                         f"({h.price_date}) | {f(h.value_ils, ',.0f')} | {weight} | "
                         f"{'n/a' if h.unrealized_pct is None else f'{h.unrealized_pct * 100:+.1f}%'} | {vs} |")
        lines.append(f"Total: {f(self.total_value_ils, ',.0f')} ILS (USD/ILS {f(self.usd_ils, '.4f')}, {self.fx_source}). "
                     f"Per-stock cap: {self.cap_pct:g}%.")
        lines += [f"- {n}" for n in self.notes]
        lines.append("Prices: free end-of-day/delayed closes; fees and taxes not included unless logged.")
        return "\n".join(lines)


def portfolio_view(md: MarketData, store: Store, now: dt.datetime | None = None) -> PortfolioView:
    now = now or utcnow()
    cap = float(get_setting(store, "max_position_pct"))
    core = set(core_tickers(store))
    notes: list[str] = []
    usd_ils = fx_src = None
    try:
        fx = md.get_fx_rate("USD", BASE_CURRENCY, now=now)
        usd_ils, fx_src = fx.rate, f"{fx.source} {fx.on}"
    except ProviderError as exc:
        notes.append(f"No USD/ILS rate, USD holdings not converted: {exc}")

    holdings: list[Holding] = []
    for p in positions(store):
        bench = benchmark_for(p.ticker)
        last = since = bench_since = None
        try:
            bars = md.get_history(p.ticker, p.first_buy - dt.timedelta(days=7), now=now).bars
            bbars = md.get_history(bench, p.first_buy - dt.timedelta(days=7), now=now).bars
            last = bars[-1] if bars else None
            if last:
                since = ret_between(bars, p.first_buy, last.date)
                bench_since = ret_between(bbars, p.first_buy, last.date)
        except ProviderError as exc:
            notes.append(f"{p.ticker}: no price ({exc})")
        value = last.close * p.shares if last else None
        rate = 1.0 if p.currency == BASE_CURRENCY else (usd_ils if p.currency == "USD" else None)
        holdings.append(Holding(
            ticker=p.ticker, shares=p.shares, currency=p.currency, avg_cost=p.avg_cost,
            last_price=last.close if last else None, price_date=last.date if last else None,
            price_source=f"{last.source} fetched {last.fetched_at:%Y-%m-%d %H:%M} UTC" if last else None,
            value=value, value_ils=value * rate if value is not None and rate else None,
            weight_pct=None, over_cap=False, core=p.ticker in core,
            unrealized_pct=(last.close / p.avg_cost - 1) if last else None,
            since_buy_return=since, benchmark=bench, benchmark_since_buy=bench_since,
        ))
    known = [h.value_ils for h in holdings if h.value_ils is not None]
    total = sum(known) if known else None
    if total:
        for h in holdings:
            if h.value_ils is not None:
                h.weight_pct = 100 * h.value_ils / total
                h.over_cap = h.weight_pct > cap and not h.core
    if holdings:
        notes.append("Weights are of what's logged here only. Log your index funds too (e.g. the ETF/fund "
                     "ticker you hold) so the per-stock cap is measured against your real total.")
    if len(known) < len(holdings):
        notes.append("Some holdings have no ILS value, so weights are of the valued part only.")
    if any(h.since_buy_return is not None for h in holdings):
        notes.append("'since buy' = price return from first buy date, same dates for the index (dividends excluded both sides).")
    return PortfolioView(holdings=holdings, total_value_ils=total, usd_ils=usd_ils, fx_source=fx_src, cap_pct=cap, notes=notes)
