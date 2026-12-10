"""GDELT DOC 2.0 news search - free, no key, worldwide news (many languages).

Limits (from GDELT's own error text): one request every 5 seconds; the DOC API searches
roughly the last 12 months. Over the limit it answers HTTP 429 with a plain-text message,
which we turn into a RateLimitError so callers can carry on without news.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections.abc import Callable

import requests

from oivey.data.providers.base import NewsItem, NoDataError, ProviderError, RateLimitError, utcnow

URL = "https://api.gdeltproject.org/api/v2/doc/doc"
MIN_INTERVAL = 5.5      # seconds between calls (GDELT asks for >= 5)
LOOKBACK_DAYS = 365     # DOC API window
SOURCE = "gdelt"


class GdeltClient:
    _lock = threading.Lock()
    _last_call = 0.0  # shared by every client in the process: the limit is per IP

    def __init__(
        self,
        session: requests.Session | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 20,
        url: str = URL,
    ) -> None:
        self.session = session or requests.Session()
        self.clock, self.sleep, self.timeout, self.url = clock, sleep, timeout, url

    def _wait_turn(self) -> None:
        with GdeltClient._lock:
            wait = GdeltClient._last_call + MIN_INTERVAL - self.clock()
            if wait > 0:
                self.sleep(wait)
            GdeltClient._last_call = self.clock()

    def search(self, query: str, start: dt.date, end: dt.date, ticker: str = "", max_records: int = 8,
               today: dt.date | None = None) -> list[NewsItem]:
        today = today or utcnow().date()
        if end < today - dt.timedelta(days=LOOKBACK_DAYS):
            raise NoDataError("GDELT news search only reaches back about 12 months.")
        start = max(start, today - dt.timedelta(days=LOOKBACK_DAYS))
        params = {
            "query": query, "mode": "artlist", "format": "json", "sort": "hybridrel",
            "maxrecords": str(max_records),
            "startdatetime": f"{start:%Y%m%d}000000", "enddatetime": f"{end:%Y%m%d}235959",
        }
        self._wait_turn()
        try:
            r = self.session.get(self.url, params=params, timeout=self.timeout)
        except requests.RequestException as exc:
            raise ProviderError(f"GDELT unreachable ({type(exc).__name__}). News is optional; try later.") from None
        body = (r.text or "").strip()
        if r.status_code == 429 or body.lower().startswith("please limit"):
            raise RateLimitError("GDELT is rate-limiting (max 1 request / 5 s from your IP). Try again in a minute.")
        if r.status_code != 200:
            raise ProviderError(f"GDELT answered HTTP {r.status_code}: {body[:120]}")
        if not body:
            return []  # GDELT returns an empty body when nothing matched
        try:
            data = r.json()
        except ValueError:
            raise ProviderError(f"GDELT said: {body[:160]}") from None
        now = utcnow()
        out: list[NewsItem] = []
        for a in data.get("articles") or []:
            title = (a.get("title") or "").strip()
            if not title:
                continue
            try:
                seen = dt.datetime.strptime(a.get("seendate", ""), "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
            except ValueError:
                continue
            lang = a.get("language")
            out.append(NewsItem(
                ticker=ticker, headline=title, url=a.get("url"), published_at=seen,
                news_source=a.get("domain") + (f" ({lang})" if lang and lang != "English" else "") if a.get("domain") else lang,
                source=SOURCE, fetched_at=now,
            ))
        return out


def company_query(name: str) -> str:
    """GDELT wants quotes around multi-word phrases."""
    name = name.replace('"', "").strip()
    return f'"{name}"' if " " in name else name
