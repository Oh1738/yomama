"""`oivey-analyze AAPL TEVA.TA` - score stocks against every strategy card. Not financial advice."""

from __future__ import annotations

import argparse
import sys

from oivey.data.providers.base import ProviderError
from oivey.data.service import build_market_data
from oivey.strategies.analyze import analyze_stock
from oivey.strategies.cards import ALL_CARDS


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("tickers", nargs="*")
    ap.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    ap.add_argument("--cards", action="store_true", help="list the strategy cards with their evidence")
    args = ap.parse_args(argv)

    if args.cards:
        for c in ALL_CARDS:
            print(f"\n## {c.name} [{c.evidence_strength} evidence]\n{c.core_idea}\nSource: {c.source_book}")
            for e in c.evidence:
                print(f"  - {e.claim} ({e.source}) {e.url}")
            print(f"  When it fails: {c.when_it_fails}")
        return 0
    if not args.tickers:
        ap.error("give at least one ticker, or --cards")

    md = build_market_data()
    rc = 0
    for t in args.tickers:
        try:
            a = analyze_stock(md, t)
        except ProviderError as exc:
            print(f"{t}: FAILED - {exc}", file=sys.stderr)
            rc = 1
            continue
        print(a.model_dump_json(indent=2) if args.json else a.to_markdown())
        print()
    return rc


if __name__ == "__main__":
    sys.exit(main())
