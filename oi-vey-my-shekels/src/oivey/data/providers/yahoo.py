"""Yahoo Finance via yfinance. Free, no key, UNOFFICIAL - it can break without warning.

TASE tickers end in `.TA` and Yahoo prices them in agorot (ILA). We convert to shekels
(ILS) here so nothing downstream ever sees agorot.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import re
from collections.abc import Callable
from typing import Any

from oivey.data.providers.base import (
    CompanyEvent,
    Financials,
    FundamentalValue,
    NewsItem,
    NoDataError,
    PartialDataError,
    PriceBar,
    PriceProvider,
    ProviderError,
    Quote,
    StatementPeriod,
    normalize_currency,
    utcnow,
)

log = logging.getLogger(__name__)

SOURCE = "yahoo"

# Ratio-type fields: unit-free, so no currency conversion needed.
# Money-denominated fields (market cap, EPS...) come later with explicit currency handling.
FUNDAMENTAL_FIELDS = (
    "trailingPE",
    "forwardPE",
    "pegRatio",
    "trailingPegRatio",
    "priceToBook",
    "returnOnEquity",
    "returnOnAssets",
    "profitMargins",
    "operatingMargins",
    "grossMargins",
    "debtToEquity",
    "currentRatio",
    "quickRatio",
    "dividendYield",
    "payoutRatio",
    "revenueGrowth",
    "earningsGrowth",
    "beta",
)


# Yahoo reports these in PERCENT (AAPL dividendYield 0.31 = 0.31%, debtToEquity 84 = 84%)
# while the rest are fractions (ROE 1.42 = 142%). Convert so EVERY ratio we store is a fraction.
PERCENT_FIELDS = {"dividendYield", "debtToEquity"}
# Price / statement ratios that Yahoo gets wrong when the stock trades in one currency
# and reports in another (TEVA.TA: ILS price, USD statements). We compute these ourselves.
PRICE_RATIO_FIELDS = {"trailingPE", "forwardPE", "pegRatio", "trailingPegRatio", "priceToBook"}


# Canonical field -> Yahoo row labels, first one present wins. Yahoo renames rows sometimes;
# add new spellings here rather than touching the metrics code.
FIELD_MAP: dict[str, tuple[str, ...]] = {
    "revenue": ("Total Revenue", "Operating Revenue"),
    "gross_profit": ("Gross Profit",),
    "ebit": ("EBIT", "Operating Income"),
    "net_income": ("Net Income Common Stockholders", "Net Income"),
    "total_assets": ("Total Assets",),
    "current_assets": ("Current Assets",),
    "current_liabilities": ("Current Liabilities",),
    "long_term_debt": ("Long Term Debt", "Long Term Debt And Capital Lease Obligation"),
    "total_debt": ("Total Debt",),
    "cash": ("Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents"),
    "equity": ("Stockholders Equity", "Common Stock Equity"),
    "net_ppe": ("Net PPE",),
    "shares_outstanding": ("Ordinary Shares Number", "Share Issued"),
    "operating_cash_flow": ("Operating Cash Flow",),
    "capex": ("Capital Expenditure",),
    "free_cash_flow": ("Free Cash Flow",),
    "dividends_paid": ("Cash Dividends Paid", "Common Stock Dividend Paid"),
    "buybacks": ("Repurchase Of Capital Stock", "Common Stock Payments"),
    "stock_issued": ("Issuance Of Capital Stock", "Common Stock Issuance"),
}


def _statement_periods(*frames: Any) -> list[StatementPeriod]:
    """Merge Yahoo statement DataFrames (rows=labels, cols=period dates) into periods, newest first."""
    by_date: dict[dt.date, dict[str, float]] = {}
    for df in frames:
        if df is None or getattr(df, "empty", True):
            continue
        for col in df.columns:
            day = col.date() if hasattr(col, "date") else dt.date.fromisoformat(str(col)[:10])
            values = by_date.setdefault(day, {})
            for field, labels in FIELD_MAP.items():
                if field in values:
                    continue
                for label in labels:
                    if label in df.index:
                        v = _num(df.at[label, col])
                        if v is not None:
                            values[field] = v
                            break
    # Yahoo pads old periods with all-NaN columns -> drop periods with nothing useful.
    periods = [StatementPeriod(period_end=d, values=v) for d, v in by_date.items() if len(v) >= 2]
    return sorted(periods, key=lambda p: p.period_end, reverse=True)


def _num(value: Any) -> float | None:
    """NaN / None / garbage -> None."""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def _total_shares(info: dict) -> float | None:
    """All share classes. Yahoo's sharesOutstanding counts only one class for GOOGL / BRK-B
    (GOOGL: 5.9B vs 12.3B real); impliedSharesOutstanding covers every class."""
    vals = [v for v in (_num(info.get("impliedSharesOutstanding")), _num(info.get("sharesOutstanding"))) if v]
    return max(vals) if vals else None


def _first_key(mapping: Any, *keys: str) -> Any:
    """First non-missing value; yfinance's FastInfo raises KeyError/AttributeError on unknown keys."""
    for key in keys:
        try:
            value = mapping[key]
        except (KeyError, AttributeError, TypeError):
            continue
        if value is not None:
            return value
    return None


def _market_time(t: Any) -> dt.datetime | None:
    """regularMarketTime from the chart metadata (already loaded by fast_info), as UTC."""
    try:
        raw = t.history_metadata.get("regularMarketTime")
    except Exception:
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return dt.datetime.fromtimestamp(raw, dt.timezone.utc)
    if isinstance(raw, dt.datetime):
        return (raw if raw.tzinfo else raw.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc)
    return None


def _to_date(ts: Any) -> dt.date | None:
    if isinstance(ts, dt.datetime):
        return ts.date()
    if isinstance(ts, dt.date):
        return ts
    try:
        return dt.date.fromisoformat(str(ts)[:10])
    except ValueError:
        return None


def _guess_currency(ticker: str) -> str | None:
    """Last-resort fallback only when Yahoo did not tell us the currency."""
    if ticker.upper().endswith(".TA"):
        return "ILA"
    return None


# Words too generic to tell one company's news from another's.
NAME_STOPWORDS = frozenset(
    "the and of for inc corp corporation company co ltd limited plc group holding holdings "
    "industries industry systems bank israel israeli international technologies technology "
    "pharmaceutical pharmaceuticals class ordinary shares sa nv ag se".split()
)


def _name_keywords(ticker: str, info: dict) -> set[str]:
    """Distinctive words that a story about this company should mention (lowercase)."""
    words = {ticker.split(".")[0].lower()}
    for key in ("shortName", "longName"):
        name = info.get(key)
        if isinstance(name, str):
            words.update(w for w in re.split(r"[^a-z0-9]+", name.lower()) if len(w) >= 3)
    return {w for w in words if w and w not in NAME_STOPWORDS}


def _first_name_word(info: dict) -> str | None:
    for key in ("longName", "shortName"):
        name = info.get(key)
        if isinstance(name, str):
            words = [w for w in re.split(r"[^a-z0-9]+", name.lower()) if w and w != "the"]
            if words:
                return words[0]
    return None


def _mentions(text: str, keywords: set[str]) -> bool:
    low = text.lower()
    return any(re.search(rf"\b{re.escape(w)}\b", low) for w in keywords)


class YahooProvider(PriceProvider):
    name = SOURCE

    def __init__(self, ticker_factory: Callable[[str], Any] | None = None) -> None:
        if ticker_factory is None:
            import yfinance as yf

            ticker_factory = yf.Ticker
        self._ticker_factory = ticker_factory

    # ---------------------------------------------------------------- history
    def get_history(self, ticker: str, start: dt.date, end: dt.date) -> list[PriceBar]:
        if end < start:
            raise ValueError(f"end {end} is before start {start}")
        t = self._ticker_factory(ticker)
        try:
            # yfinance `end` is exclusive -> +1 day so our `end` is inclusive.
            df = t.history(
                start=start.isoformat(),
                end=(end + dt.timedelta(days=1)).isoformat(),
                interval="1d",
                auto_adjust=False,
                actions=False,
                repair=False,
            )
        except Exception as exc:  # yfinance raises many different things
            raise ProviderError(
                f"Yahoo failed for {ticker}: {str(exc).rstrip('.')}. Yahoo is unofficial and sometimes breaks - "
                "check your internet, try again in a few minutes, or update yfinance "
                "(pip install -U yfinance)."
            ) from exc

        fetched_at = utcnow()
        if df is None or df.empty:
            if (end - start).days >= 7:
                raise NoDataError(
                    f"Yahoo returned no prices for {ticker} between {start} and {end}. "
                    "Check the ticker spelling (TASE stocks need '.TA', e.g. TEVA.TA), whether it "
                    "is delisted, or whether Yahoo is reachable (yfinance reports a dropped "
                    "connection the same way - try a known ticker like AAPL)."
                )
            return []  # short range over a weekend/holiday is legitimately empty

        raw_currency = self._currency_from(t, ticker)
        currency, mult = normalize_currency(raw_currency)

        bars: list[PriceBar] = []
        for ts, row in df.iterrows():
            day = ts.date() if hasattr(ts, "date") else dt.date.fromisoformat(str(ts)[:10])
            if day < start or day > end:
                continue
            close = _num(row.get("Close"))
            if close is None:
                continue
            vol = _num(row.get("Volume"))
            bars.append(
                PriceBar(
                    ticker=ticker,
                    date=day,
                    open=self._scale(row.get("Open"), mult),
                    high=self._scale(row.get("High"), mult),
                    low=self._scale(row.get("Low"), mult),
                    close=close * mult,
                    adj_close=self._scale(row.get("Adj Close"), mult),
                    volume=int(vol) if vol is not None else None,
                    currency=currency,
                    source=SOURCE,
                    fetched_at=fetched_at,
                )
            )
        return bars

    @staticmethod
    def _scale(value: Any, mult: float) -> float | None:
        v = _num(value)
        return None if v is None else v * mult

    @staticmethod
    def _currency_from(t: Any, ticker: str) -> str | None:
        # yfinance returns its own mapping type (HistoryMetadata), not a plain dict.
        try:
            cur = t.history_metadata.get("currency")
        except Exception:
            cur = None
        if not cur:
            cur = _guess_currency(ticker)
            log.warning("Yahoo gave no currency for %s; assuming %s", ticker, cur)
        return cur

    # ------------------------------------------------------------------ quote
    def get_quote(self, ticker: str) -> Quote:
        t = self._ticker_factory(ticker)
        try:
            fi = t.fast_info
            price = _num(_first_key(fi, "last_price", "lastPrice"))
            # fast_info.previous_close is NOT yesterday's close for US stocks (it came out 348.90
            # for AAPL when the real previous close was 354.05, flipping -0.5% into +1.0%).
            # regularMarketPreviousClose matches the exchange's close, so prefer it.
            prev = _num(_first_key(fi, "regular_market_previous_close", "regularMarketPreviousClose"))
            if prev is None:
                prev = _num(_first_key(fi, "previous_close", "previousClose"))
            raw_currency = _first_key(fi, "currency") or _guess_currency(ticker)
        except Exception as exc:
            raise ProviderError(
                f"Yahoo quote failed for {ticker}: {exc}. Check the ticker or try again later."
            ) from exc
        if price is None:
            raise NoDataError(f"Yahoo has no current price for {ticker}. Check the ticker spelling, or "
                "whether Yahoo is reachable (try a known ticker like AAPL).")
        currency, mult = normalize_currency(raw_currency)
        prev_main = prev * mult if prev is not None else None
        change = ((price - prev) / prev * 100) if prev else None
        return Quote(
            ticker=ticker,
            price=price * mult,
            previous_close=prev_main,
            change_pct=change,
            currency=currency,
            quote_time=_market_time(t),  # when the exchange printed it - Yahoo is ~15-20 min delayed
            source=SOURCE,
            fetched_at=utcnow(),
        )

    # ------------------------------------------------------------ financials
    def get_financials(self, ticker: str) -> Financials:
        t = self._ticker_factory(ticker)
        try:
            info = t.info or {}
            annual = _statement_periods(t.income_stmt, t.balance_sheet, t.cashflow)
            quarterly = _statement_periods(t.quarterly_income_stmt)
            divs = t.dividends
        except Exception as exc:
            raise ProviderError(
                f"Yahoo statements failed for {ticker}: {str(exc).rstrip('.')}. Try again later."
            ) from exc
        if not annual:
            raise NoDataError(
                f"Yahoo has no financial statements for {ticker} (ETFs/indices have none)."
            )
        raw_price_ccy = info.get("currency") or _guess_currency(ticker)
        price_ccy, mult = normalize_currency(raw_price_ccy)
        # Statements are in full units even for TASE (USD for TEVA, ILS for others), never agorot.
        fin_ccy, _ = normalize_currency(info.get("financialCurrency") or price_ccy)
        dividends: list[tuple[dt.date, float]] = []
        if divs is not None and len(divs):
            for ts, amount in divs.items():
                v = _num(amount)
                if v is not None and v > 0:
                    day = ts.date() if hasattr(ts, "date") else dt.date.fromisoformat(str(ts)[:10])
                    dividends.append((day, v * mult))  # TASE dividends come in agorot too
        dividends.sort()
        return Financials(
            ticker=ticker,
            financial_currency=fin_ccy,
            price_currency=price_ccy,
            annual=annual,
            quarterly=quarterly,
            dividends=dividends,
            shares_outstanding=_total_shares(info),
            held_pct_institutions=_num(info.get("heldPercentInstitutions")),
            sector=info.get("sector"),
            quote_type=info.get("quoteType"),
            source=SOURCE,
            fetched_at=utcnow(),
        )

    # ----------------------------------------------------------- fundamentals
    def get_fundamentals(self, ticker: str) -> list[FundamentalValue]:
        t = self._ticker_factory(ticker)
        try:
            info = t.info or {}
        except Exception as exc:
            raise ProviderError(f"Yahoo fundamentals failed for {ticker}: {exc}. Try again later.") from exc
        now = utcnow()
        out: list[FundamentalValue] = []
        price_ccy, _ = normalize_currency(info.get("currency"))
        fin_ccy, _ = normalize_currency(info.get("financialCurrency"))
        mixed = bool(price_ccy and fin_ccy and price_ccy != fin_ccy)
        for field in FUNDAMENTAL_FIELDS:
            if mixed and field in PRICE_RATIO_FIELDS:
                # Yahoo divides an ILS price by USD earnings here (TEVA.TA P/E 95 vs real ~29).
                log.info("Skipping Yahoo %s for %s: price %s vs statements %s", field, ticker, price_ccy, fin_ccy)
                continue
            v = _num(info.get(field))
            if v is not None and field in PERCENT_FIELDS:
                v = v / 100
            if v is not None:
                out.append(FundamentalValue(ticker=ticker, field=field, value=v, as_of=now, source=SOURCE))
        if not out:
            raise NoDataError(f"Yahoo has no fundamentals for {ticker}.")
        return out

    # --------------------------------------------------------------- earnings
    def get_earnings_dates(self, ticker: str) -> list[dt.date]:
        """Upcoming earnings date(s) from Yahoo's calendar (TASE included). [] when unknown."""
        t = self._ticker_factory(ticker)
        try:
            cal = t.calendar or {}
        except Exception as exc:
            raise ProviderError(f"Yahoo calendar failed for {ticker}: {exc}") from exc
        raw = cal.get("Earnings Date") if isinstance(cal, dict) else None
        if raw is None:
            return []
        out = []
        for d in raw if isinstance(raw, (list, tuple)) else [raw]:
            if isinstance(d, dt.datetime):
                d = d.date()
            if isinstance(d, dt.date):
                out.append(d)
        return sorted(set(out))

    # ---------------------------------------------------------- company events
    def get_company_events(self, ticker: str, earnings_limit: int = 60) -> list[CompanyEvent]:
        """Past earnings reports (with EPS vs estimate), splits and dividends.

        Each part is fetched on its own; one failing doesn't lose the others. Raises
        ProviderError only if all three fail.
        """
        t = self._ticker_factory(ticker)
        now = utcnow()
        _, mult = normalize_currency(_guess_currency(ticker))  # TASE dividends come in agorot
        out: list[CompanyEvent] = []
        errors: list[str] = []

        def ev(day: dt.date, kind: str, title: str, what: str) -> CompanyEvent:
            return CompanyEvent(ticker=ticker, date=day, kind=kind, title=title,
                                source=f"{SOURCE}:{what}", fetched_at=now)

        try:
            earnings = self._earnings_events(t, ticker, earnings_limit, now, "earnings_dates")
            recent = now.date() - dt.timedelta(days=400)
            if ticker.upper().endswith(".TA") and not any(recent <= e.date <= now.date() for e in earnings):
                # Yahoo's earnings history for TASE lines is often stale (TEVA.TA stops in 2013).
                # Dual-listed companies report the same day in New York: borrow those dates,
                # but only if the US symbol is the same company (names must match).
                us = self._us_twin(t, ticker)
                if us is not None:
                    twin = self._earnings_events(us[1], ticker, earnings_limit, now, f"earnings_dates of US listing {us[0]}")
                    if twin:
                        earnings = twin
            out.extend(earnings)
        except Exception as exc:
            errors.append(f"earnings: {exc}")
        try:
            for ts, ratio in (t.splits.items() if t.splits is not None else []):
                r, day = _num(ratio), _to_date(ts)
                if r and r > 0 and day:
                    label = f"{r:g}-for-1 stock split" if r >= 1 else f"1-for-{1 / r:g} reverse split"
                    out.append(ev(day, "split", label, "splits"))
        except Exception as exc:
            errors.append(f"splits: {exc}")
        try:
            for ts, amount in (t.dividends.items() if t.dividends is not None else []):
                v, day = _num(amount), _to_date(ts)
                if v and v > 0 and day:
                    out.append(ev(day, "dividend", f"Dividend {v * mult:.4g} per share (ex-date)", "dividends"))
        except Exception as exc:
            errors.append(f"dividends: {exc}")
        if len(errors) == 3:
            raise ProviderError(f"Yahoo company events failed for {ticker}: {'; '.join(errors)}")
        out.sort(key=lambda e: (e.date, e.kind))
        if errors:
            raise PartialDataError(f"Yahoo company events for {ticker} partly failed: {'; '.join(errors)}", out)
        return out

    @staticmethod
    def _earnings_events(t: Any, ticker: str, limit: int, now: dt.datetime, what: str) -> list[CompanyEvent]:
        df = t.get_earnings_dates(limit=limit)
        out: list[CompanyEvent] = []
        seen: set[dt.date] = set()
        if df is None or not len(df):
            return out
        for ts, row in df.iterrows():
            day = _to_date(ts)
            if day is None or day in seen:
                continue
            seen.add(day)
            est, rep = _num(row.get("EPS Estimate")), _num(row.get("Reported EPS"))
            surprise = _num(row.get("Surprise(%)"))
            if rep is None:
                title = "Earnings date (scheduled)" if day > now.date() else "Earnings report"
            else:
                title = f"Earnings report: EPS {rep:g}" + (f" vs {est:g} expected" if est is not None else "")
                if surprise is not None:
                    title += f" ({surprise:+.1f}% surprise)"
            out.append(CompanyEvent(ticker=ticker, date=day, kind="earnings", title=title,
                                    source=f"{SOURCE}:{what}", fetched_at=now))
        return out

    def _us_twin(self, t: Any, ticker: str) -> tuple[str, Any] | None:
        """(symbol, yfinance Ticker) of the same company's US listing, or None.
        Same company = the first word of both names matches (TEVA PHARMA IND ~ Teva Pharmaceutical)."""
        base = ticker.upper().removesuffix(".TA")
        try:
            ta_first = _first_name_word(t.info or {})
            us = self._ticker_factory(base)
            us_info = us.info or {}
        except Exception:
            return None
        us_first = _first_name_word(us_info)
        if not ta_first or not us_first or us_info.get("quoteType") not in (None, "EQUITY"):
            return None
        short, long_ = sorted((ta_first, us_first), key=len)
        if len(short) < 3 or not long_.startswith(short):
            return None
        return base, us

    def get_company_name(self, ticker: str) -> str | None:
        """Company name for news searches, without Ltd/Inc noise. None if Yahoo won't say."""
        try:
            info = self._ticker_factory(ticker).info or {}
        except Exception:
            return None
        name = info.get("longName") or info.get("shortName")
        if not isinstance(name, str):
            return None
        words = [w.strip("-'") for w in re.split(r"[^A-Za-z0-9&'-]+", name)]
        words = [w for w in words if len(w) >= 2 and w.lower() not in NAME_STOPWORDS]
        return " ".join(words[:2]) or None

    # ------------------------------------------------------------------- news
    def get_company_news(self, ticker: str, start: dt.date, end: dt.date) -> list[NewsItem]:
        """Recent stories Yahoo tags with this ticker - works for TASE (.TA) too.

        Yahoo's tagging is loose (a Hapoalim tag on a Miami condo-loan story, a NICE tag
        on an article about another company), so we keep a story only if the company's
        name or symbol shows up in its title or summary. Stories are in English.
        """
        t = self._ticker_factory(ticker)
        try:
            raw = t.news or []
        except Exception as exc:  # yfinance raises many types for network trouble
            raise ProviderError(f"Yahoo news failed for {ticker}: {exc}") from exc
        try:
            keywords = _name_keywords(ticker, t.info or {})
        except Exception:  # name lookup is only for filtering; symbol alone still works
            keywords = _name_keywords(ticker, {})
        now = utcnow()
        items: list[NewsItem] = []
        for row in raw:
            c = row.get("content", row) if isinstance(row, dict) else None
            if not isinstance(c, dict) or not c.get("title") or not c.get("pubDate"):
                continue
            try:
                published = dt.datetime.fromisoformat(str(c["pubDate"]).replace("Z", "+00:00"))
            except ValueError:
                continue
            if published.tzinfo is None:
                published = published.replace(tzinfo=dt.timezone.utc)
            if not start <= published.astimezone(dt.timezone.utc).date() <= end:
                continue
            summary = c.get("summary") or c.get("description") or None
            if keywords and not _mentions(f"{c['title']} {summary or ''}", keywords):
                continue
            provider = c.get("provider")
            link = c.get("canonicalUrl") or c.get("clickThroughUrl")
            items.append(
                NewsItem(
                    ticker=ticker,
                    headline=c["title"],
                    summary=summary,
                    url=link.get("url") if isinstance(link, dict) else None,
                    published_at=published,
                    news_source=provider.get("displayName") if isinstance(provider, dict) else None,
                    source=SOURCE,
                    fetched_at=now,
                )
            )
        return items
