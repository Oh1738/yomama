"""Turn a StockSnapshot into named, explainable numbers.

Each Metric carries its unit, source and a note, so a card can say exactly why a rule passed.
Statement values are in the financial currency; prices in the price currency. Every
price-vs-statement ratio goes through market_cap_fin, which is FX-converted (TEVA.TA fix).

Internally NO_EARNINGS (infinity) marks "not meaningful because the company loses money,
doesn't grow or has negative equity". Builder.add turns it into value=None + `not_meaningful`,
which makes "P/E <= 15" style rules FAIL instead of being silently skipped as missing data.
"""

from __future__ import annotations

import datetime as dt
import math

from pydantic import BaseModel, Field

from oivey.analysis.prices import (
    annualized_vol,
    bar_on_or_before,
    beta,
    daily_returns,
    ret_between,
    sma,
)
from oivey.analysis.snapshot import StockSnapshot
from oivey.data.providers.base import StatementPeriod

NO_EARNINGS = math.inf
FINANCIAL_SECTORS = {"Financial Services", "Utilities"}


class Metric(BaseModel):
    name: str
    value: float | None
    unit: str  # pct | x | years | count | flag | usd | ratio
    source: str
    note: str | None = None
    not_meaningful: str | None = Field(None, description="why there is no sensible value; rules then FAIL")

    def display(self) -> str:
        v = self.value
        if self.not_meaningful:
            return f"n/a ({self.not_meaningful})"
        if v is None:
            return "n/a"
        if self.unit == "pct":
            pct = v * 100
            pct = 0.0 if abs(pct) < 0.005 else pct  # no "-0.00%"
            return f"{pct:.2f}%" if abs(pct) < 10 else f"{pct:.1f}%"
        if self.unit == "x":
            return f"{v:.2f}x"
        if self.unit == "usd":
            return f"${v / 1e9:.2f}B" if abs(v) >= 1e9 else f"${v / 1e6:.0f}M"
        if self.unit == "flag":
            return "yes" if v >= 1 else "no"
        if self.unit in ("years", "count"):
            return f"{v:g}"
        return f"{v:.3g}"


def _cagr(new: float | None, old: float | None, years: float) -> float | None:
    """Growth per year. Shrinking to a loss -> -100%; from a loss -> unknown."""
    if new is None or old is None or years <= 0:
        return None
    if new <= 0:
        return -1.0
    if old <= 0:
        return None
    return (new / old) ** (1 / years) - 1


def _div(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


class _Builder:
    def __init__(self) -> None:
        self.out: dict[str, Metric] = {}

    def add(self, name: str, value: float | None, unit: str, source: str, note: str | None = None) -> None:
        nm = None
        if value is not None and math.isinf(value):
            value, nm = None, "losing money, shrinking or negative equity"
        self.out[name] = Metric(name=name, value=value, unit=unit, source=source, note=note, not_meaningful=nm)


def compute_metrics(snap: StockSnapshot) -> dict[str, Metric]:
    m = _Builder()
    _price_metrics(snap, m)
    _fundamental_metrics(snap, m)
    return m.out


# ------------------------------------------------------------------ prices
def _price_metrics(snap: StockSnapshot, m: _Builder) -> None:
    bars, bench = snap.bars, snap.benchmark_bars
    if not bars:
        return
    d0 = bars[-1].date
    src = f"{bars[-1].source} daily closes to {d0} (fetched {bars[-1].fetched_at:%Y-%m-%d %H:%M} UTC)"
    bsrc = f"{snap.benchmark_ticker} closes to {d0}"
    y1, m1 = d0 - dt.timedelta(days=365), d0 - dt.timedelta(days=30)

    m.add("last_close", bars[-1].close, "ratio", src, f"{bars[-1].currency}")
    r121, b121 = ret_between(bars, y1, m1), ret_between(bench, y1, m1)
    m.add("ret_12_1", r121, "pct", src, "return from 12 months ago to 1 month ago (skips last month)")
    m.add("bench_ret_12_1", b121, "pct", bsrc)
    m.add("rs_12_1", None if r121 is None or b121 is None else r121 - b121, "pct", src,
          f"12-1 month return minus {snap.benchmark_ticker}")
    r12, b12 = ret_between(bars, y1, d0), ret_between(bench, y1, d0)
    m.add("ret_12m", r12, "pct", src)
    m.add("rs_12m", None if r12 is None or b12 is None else r12 - b12, "pct", src,
          f"12 month return minus {snap.benchmark_ticker}")

    year = [b for b in bars if b.date > y1]
    if bar_on_or_before(bars, y1) is not None and year:
        m.add("pct_from_52w_high", bars[-1].close / max(b.close for b in year) - 1, "pct", src,
              "0% = at the 52-week closing high")
    else:
        m.add("pct_from_52w_high", None, "pct", src, "less than a year of prices")

    s200 = sma(bars, 200)
    m.add("above_200dma", None if s200 is None else bars[-1].close / s200 - 1, "pct", src,
          "distance above the 200-day average")
    b200 = sma(bench, 200)
    m.add("bench_above_200dma", None if b200 is None or not bench else bench[-1].close / b200 - 1, "pct", bsrc,
          "market trend: index vs its 200-day average")

    rets = {d: r for d, r in daily_returns(bars).items() if d > y1}
    brets = {d: r for d, r in daily_returns(bench).items() if d > y1}
    m.add("vol_1y", annualized_vol(list(rets.values())), "pct", src, "annualized daily volatility, last year")
    m.add("bench_vol_1y", annualized_vol(list(brets.values())), "pct", bsrc)
    m.add("beta_1y", beta(rets, brets), "x", src, f"sensitivity to {snap.benchmark_ticker}, last year")

    vols = [b.volume for b in bars if b.volume]
    if len(vols) >= 250:
        m.add("volume_trend", (sum(vols[-50:]) / 50) / (sum(vols[-250:]) / 250), "x", src,
              "avg volume last 50 days / last 250 days")
    else:
        m.add("volume_trend", None, "x", src, "not enough volume history")


# ------------------------------------------------------------ fundamentals
def _ttm(fin_q: list[StatementPeriod], annual: list[StatementPeriod], field: str) -> tuple[float | None, str]:
    """Trailing 12 months from the last 4 quarters if they're consecutive, else last fiscal year."""
    q = [p for p in fin_q if field in p.values][:4]
    if len(q) == 4 and (q[0].period_end - q[3].period_end).days <= 300:
        return sum(p.values[field] for p in q), f"TTM to {q[0].period_end}"
    if annual and field in annual[0].values:
        return annual[0].values[field], f"FY to {annual[0].period_end}"
    return None, "missing"


def _per_share_growth(new: StatementPeriod, old: StatementPeriod) -> float | None:
    """CAGR of net income per share; falls back to total net income only if EITHER year lacks
    a share count (never mixes per-share with totals)."""
    ni_n, ni_o = new.values.get("net_income"), old.values.get("net_income")
    if ni_n is None or ni_o is None:
        return None
    sh_n, sh_o = new.values.get("shares_outstanding"), old.values.get("shares_outstanding")
    if sh_n and sh_o:
        ni_n, ni_o = ni_n / sh_n, ni_o / sh_o
    years = (new.period_end - old.period_end).days / 365.25
    return _cagr(ni_n, ni_o, years)


def _dividend_years(divs: list[tuple[dt.date, float]], last_full_year: int) -> dict[int, tuple[float, float]]:
    """year -> (total paid, last payment)."""
    out: dict[int, tuple[float, float]] = {}
    for day, amt in divs:
        if day.year > last_full_year:
            continue
        tot, _ = out.get(day.year, (0.0, 0.0))
        out[day.year] = (tot + amt, amt)
    return out


def _fundamental_metrics(snap: StockSnapshot, m: _Builder) -> None:
    fin = snap.financials
    if fin is None or not fin.annual or not snap.bars:
        return
    A, Q = fin.annual, fin.quarterly
    a0 = A[0].values
    price = snap.bars[-1].close
    fx = snap.fx_fin_to_price.rate if snap.fx_fin_to_price else None
    fx_usd = snap.fx_fin_to_usd.rate if snap.fx_fin_to_usd else None
    fx_txt = (
        f"; FX {snap.fx_fin_to_price.base}->{snap.fx_fin_to_price.quote} {fx:.4f} ({snap.fx_fin_to_price.source} "
        f"{snap.fx_fin_to_price.on})" if fx and fx != 1.0 and snap.fx_fin_to_price else ""
    )
    src = f"{fin.source} statements FY{A[0].period_end} ({fin.financial_currency}), fetched {fin.fetched_at:%Y-%m-%d}"
    vsrc = f"{src}; price {price:.2f} {fin.price_currency} on {snap.bars[-1].date}{fx_txt}"

    m.add("annual_years", float(len(A)), "count", src, "fiscal years of statements available (Yahoo free: ~4)")
    m.add("is_financial_or_utility", 1.0 if fin.sector in FINANCIAL_SECTORS else 0.0, "flag", src,
          f"sector: {fin.sector}")
    m.add("inst_ownership", fin.held_pct_institutions, "pct", f"{fin.source} info")

    # --- size & valuation (needs FX when price and statements differ in currency)
    shares = fin.shares_outstanding or a0.get("shares_outstanding")
    mcap = price * shares / fx if shares and fx else None
    m.add("market_cap_usd", mcap * fx_usd if mcap and fx_usd else None, "usd", vsrc)

    ni_ttm, ni_basis = _ttm(Q, A, "net_income")
    ebit_ttm, ebit_basis = _ttm(Q, A, "ebit")
    rev_ttm, _ = _ttm(Q, A, "revenue")
    gp_ttm, _ = _ttm(Q, A, "gross_profit")

    if mcap is None or ni_ttm is None:
        pe = None
    else:
        pe = mcap / ni_ttm if ni_ttm > 0 else NO_EARNINGS
    m.add("pe_ttm", pe, "x", vsrc, f"market cap / net income ({ni_basis})")

    ni_hist = [p.values["net_income"] for p in A[:3] if "net_income" in p.values]
    if mcap is None or len(ni_hist) < 3:
        pe3 = None
    else:
        avg = sum(ni_hist) / 3
        pe3 = mcap / avg if avg > 0 else NO_EARNINGS
    m.add("pe_3y_avg", pe3, "x", vsrc, "market cap / average net income of last 3 fiscal years (Graham)")

    eq = a0.get("equity")
    pb = None if mcap is None or eq is None else (mcap / eq if eq > 0 else NO_EARNINGS)
    m.add("pb", pb, "x", vsrc, "market cap / book equity")
    pexpb = None if pe3 is None or pb is None else pe3 * pb  # inf propagates
    m.add("pe_x_pb", pexpb, "x", vsrc, "Graham: P/E (3y avg) x P/B")

    oldest = next((p for p in reversed(A) if "net_income" in p.values), None)
    years = (A[0].period_end - oldest.period_end).days / 365.25 if oldest else 0
    growth = _per_share_growth(A[0], oldest) if oldest and oldest is not A[0] else None
    m.add("earnings_growth_cagr", growth, "pct", src,
          f"net income per share growth per year over {years:.1f} years (historic, not forecast)")
    if pe is None:
        peg = None
    elif pe >= NO_EARNINGS or (growth is not None and growth <= 0):
        peg = NO_EARNINGS  # losing money or shrinking -> PEG can't be good
    elif growth is None:
        peg = None
    else:
        peg = pe / (growth * 100)
    m.add("peg", peg, "x", vsrc, "P/E divided by growth % per year")

    debt, cash = a0.get("total_debt", 0.0), a0.get("cash", 0.0)
    ev = mcap + debt - cash if mcap is not None else None
    m.add("earnings_yield", _div(ebit_ttm, ev) if ev and ev > 0 else None, "pct", vsrc,
          f"EBIT ({ebit_basis}) / enterprise value (Greenblatt)")
    ca, cl, ppe = a0.get("current_assets"), a0.get("current_liabilities"), a0.get("net_ppe")
    if ca is not None and cl is not None and ppe is not None and ebit_ttm is not None:
        capital = max(ca - cl, 0.0) + ppe
        roc = ebit_ttm / capital if capital > 0 else None
    else:
        roc = None
    m.add("roc", roc, "pct", src, "EBIT / (net working capital + net fixed assets) (Greenblatt)")

    # --- quality
    m.add("roe", ni_ttm / eq if ni_ttm is not None and eq and eq > 0 else None, "pct", src,
          "net income / book equity")
    m.add("gross_margin", _div(gp_ttm, rev_ttm), "pct", src)
    m.add("gross_profitability", _div(gp_ttm, a0.get("total_assets")), "pct", src,
          "gross profit / total assets (Novy-Marx)")
    de = None if eq is None else (a0.get("total_debt", 0.0) / eq if eq > 0 else NO_EARNINGS)
    m.add("debt_to_equity", de, "x", src, "total debt / book equity")
    m.add("current_ratio", _div(ca, cl), "x", src)
    if ca is not None and cl is not None:
        ltd = a0.get("long_term_debt", 0.0)
        nca = ca - cl
        m.add("ltd_to_nca", ltd / nca if nca > 0 else (0.0 if ltd == 0 else NO_EARNINGS), "x", src,
              "long-term debt / net current assets (Graham wants <= 1)")
    else:
        m.add("ltd_to_nca", None, "x", src)

    nis = [p.values.get("net_income") for p in A if p.values.get("net_income") is not None]
    m.add("positive_earnings_fraction", sum(1 for x in nis if x > 0) / len(nis) if nis else None, "pct", src,
          f"share of the last {len(nis)} fiscal years with a profit")
    roes = [p.values["net_income"] / p.values["equity"] for p in A
            if "net_income" in p.values and p.values.get("equity", 0) > 0]
    m.add("roe_consistency", sum(1 for r in roes if r >= 0.12) / len(roes) if roes else None, "pct", src,
          f"share of the last {len(roes)} years with ROE >= 12%")
    fcfs = [p.values.get("free_cash_flow", (p.values["operating_cash_flow"] + p.values.get("capex", 0.0))
                         if "operating_cash_flow" in p.values else None) for p in A]
    fcfs = [f for f in fcfs if f is not None]
    m.add("fcf_positive_fraction", sum(1 for f in fcfs if f > 0) / len(fcfs) if fcfs else None, "pct", src,
          f"share of the last {len(fcfs)} years with positive free cash flow")

    # --- growth (CAN SLIM)
    q0 = Q[0] if Q else None
    q_prev = next((p for p in Q if 330 <= (q0.period_end - p.period_end).days <= 400), None) if q0 else None
    if q0 and q_prev and "net_income" in q0.values and "net_income" in q_prev.values:
        new, old = q0.values["net_income"], q_prev.values["net_income"]
        qg = (new / old - 1) if old > 0 else (-1.0 if new <= 0 else None)
    else:
        qg = None
    m.add("q_eps_growth_yoy", qg, "pct", src,
          f"latest quarter net income vs same quarter a year earlier ({q0.period_end if q0 else 'n/a'})")
    g3 = _per_share_growth(A[0], A[3]) if len(A) >= 4 else None
    m.add("annual_eps_growth_3y", g3, "pct", src, "net income per share growth per year, last 3 years")

    # --- dividends & payouts (dividends are per share in price currency)
    last_full = snap.as_of.year - 1
    dy = _dividend_years(fin.dividends, last_full)
    paid = 0
    y = last_full
    while dy.get(y, (0, 0))[0] > 0:
        paid += 1
        y -= 1
    m.add("dividend_years_paid", float(paid), "years", f"{fin.source} dividend history",
          f"consecutive calendar years with a dividend, to {last_full}")
    streak = 0
    y = last_full
    while y - 1 in dy and y in dy and (dy[y][0] > dy[y - 1][0] or dy[y][1] > dy[y - 1][1]):
        streak += 1
        y -= 1
    m.add("dividend_increase_streak", float(streak), "years", f"{fin.source} dividend history",
          "consecutive years the yearly total (or regular payment) went up")
    d_new, d_old = dy.get(last_full, (0.0, 0.0))[0], dy.get(last_full - 5, (0.0, 0.0))[0]
    d5 = _cagr(d_new, d_old, 5) if d_old > 0 else None  # stopped paying -> -100%
    m.add("dividend_cagr_5y", d5, "pct", f"{fin.source} dividend history",
          f"dividend per share growth per year {last_full - 5}-{last_full}")
    ttm_div = sum(a for d, a in fin.dividends if (snap.bars[-1].date - d).days <= 365)
    m.add("pays_no_dividend", 1.0 if paid == 0 and ttm_div == 0 else 0.0, "flag", f"{fin.source} dividend history")
    m.add("dividend_yield", ttm_div / price if price > 0 else None, "pct", vsrc, "dividends last 12 months / price")
    div_paid = -a0.get("dividends_paid", 0.0)
    ni0 = a0.get("net_income")
    if ni0 is None:
        payout = None
    elif div_paid <= 0:
        payout = 0.0
    else:
        payout = div_paid / ni0 if ni0 > 0 else NO_EARNINGS
    m.add("payout_ratio", payout, "pct", src, "dividends paid / net income, last fiscal year")
    payout_cash = div_paid - a0.get("buybacks", 0.0) - a0.get("stock_issued", 0.0)
    m.add("net_payout_yield", payout_cash / mcap if mcap else None, "pct", vsrc,
          "(dividends + buybacks - new shares sold) / market cap, last fiscal year")
    sh0 = a0.get("shares_outstanding")
    sh1 = A[1].values.get("shares_outstanding") if len(A) > 1 else None
    m.add("shares_change_1y", _div(sh0, sh1) - 1 if sh0 and sh1 else None, "pct", src,
          "change in share count over the last fiscal year (+ = dilution)")

    _piotroski(A, m, src)


def _piotroski(A: list[StatementPeriod], m: _Builder, src: str) -> None:
    """Piotroski (2000) F-score signals, latest fiscal year vs the one before.
    Simplification: ROA uses end-of-year assets (paper uses beginning-of-year)."""
    names = ["f_roa", "f_cfo", "f_droa", "f_accrual", "f_dlever", "f_dliquid", "f_eq_offer", "f_dmargin", "f_dturn"]
    if len(A) < 2:
        for n in names:
            m.add(n, None, "flag", src, "needs 2 fiscal years")
        return
    c, p = A[0].values, A[1].values

    def r(a, b):
        return _div(a, b)

    def flag(cond):
        return None if cond is None else (1.0 if cond else 0.0)

    def cmp(x, y, op):
        if x is None or y is None:
            return None
        return x > y if op == ">" else x < y

    roa_c, roa_p = r(c.get("net_income"), c.get("total_assets")), r(p.get("net_income"), p.get("total_assets"))
    cfo = c.get("operating_cash_flow")
    lev_c, lev_p = r(c.get("long_term_debt", 0.0), c.get("total_assets")), r(p.get("long_term_debt", 0.0), p.get("total_assets"))
    cr_c, cr_p = r(c.get("current_assets"), c.get("current_liabilities")), r(p.get("current_assets"), p.get("current_liabilities"))
    gm_c, gm_p = r(c.get("gross_profit"), c.get("revenue")), r(p.get("gross_profit"), p.get("revenue"))
    to_c, to_p = r(c.get("revenue"), c.get("total_assets")), r(p.get("revenue"), p.get("total_assets"))
    sh_c, sh_p = c.get("shares_outstanding"), p.get("shares_outstanding")

    m.add("f_roa", flag(None if roa_c is None else roa_c > 0), "flag", src, "profitable (ROA > 0)")
    m.add("f_cfo", flag(None if cfo is None else cfo > 0), "flag", src, "positive operating cash flow")
    m.add("f_droa", flag(cmp(roa_c, roa_p, ">")), "flag", src, "ROA improved vs last year")
    m.add("f_accrual", flag(None if cfo is None or roa_c is None or not c.get("total_assets")
                            else cfo / c["total_assets"] > roa_c), "flag", src,
          "cash flow beats accounting profit (earnings quality)")
    lev = None if lev_c is None or lev_p is None else (lev_c < lev_p or lev_c == lev_p == 0)
    m.add("f_dlever", flag(lev), "flag", src, "long-term debt / assets went down")
    m.add("f_dliquid", flag(cmp(cr_c, cr_p, ">")), "flag", src, "current ratio went up")
    m.add("f_eq_offer", flag(None if sh_c is None or sh_p is None else sh_c <= sh_p), "flag", src,
          "no new shares issued")
    m.add("f_dmargin", flag(cmp(gm_c, gm_p, ">")), "flag", src, "gross margin went up")
    m.add("f_dturn", flag(cmp(to_c, to_p, ">")), "flag", src, "asset turnover (sales / assets) went up")
