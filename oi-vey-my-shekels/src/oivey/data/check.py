"""Step-1 smoke check: `oivey-fetch AAPL TEVA.TA` (or `python -m oivey.data.check ...`).

Fetches ~1 month of history twice per ticker and shows the second call is served from
the SQLite cache. Prints source + timestamp for every number. Not financial advice.
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys

from oivey.data.providers.base import ProviderError
from oivey.data.service import build_market_data


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tickers", nargs="*", default=["AAPL", "TEVA.TA"])
    ap.add_argument("--days", type=int, default=30)
    args = ap.parse_args(argv)

    md = build_market_data()
    start = dt.date.today() - dt.timedelta(days=args.days)
    ok = True
    for ticker in args.tickers:
        print(f"\n=== {ticker} ===")
        try:
            first = md.get_history(ticker, start)
            second = md.get_history(ticker, start)
        except ProviderError as exc:
            print(f"  FAILED: {exc}")
            ok = False
            continue
        if not first.bars:
            print("  no bars returned")
            ok = False
            continue
        last = first.bars[-1]
        print(f"  bars: {len(first.bars)}  last: {last.date} close={last.close:.2f} {last.currency}")
        print(f"  source={last.source} fetched_at={last.fetched_at.isoformat()} (free data, may be delayed)")
        print(f"  call 1 from_cache={first.from_cache}   call 2 from_cache={second.from_cache}")
        if not second.from_cache:
            print("  WARNING: second call was not served from cache")
            ok = False
        try:
            q = md.get_quote(ticker)
            print(f"  quote: {q.price:.2f} {q.currency}  source={q.source} fetched_at={q.fetched_at.isoformat()}")
        except ProviderError as exc:
            print(f"  quote failed: {exc}")
    print(f"\nDB: {md.store.path}")
    print("Research tool only - not financial advice.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
