# Oi Vey My Shekels_

Personal investing **research + discipline** tool. **It never trades** — you approve every
pick and place every order yourself in your broker. **Not financial advice.**

See `CLAUDE.md` for the full brief and build order.

## Setup (Windows, PowerShell)

```powershell
cd oi-vey-my-shekels
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env   # then put your Finnhub key in .env (optional for step 1)
```

## Step 1 check — data layer + cache

```powershell
oivey-fetch AAPL TEVA.TA
```

Fetches ~30 days twice per ticker; the 2nd call must say `from_cache=True`. TASE prices are
shown in **ILS** (Yahoo sends agorot; we divide by 100). Every number shows its source and
fetch time. Data lives in `data/oivey.db` (git-ignored).

## Step 2 — strategy library

```powershell
oivey-analyze AAPL TEVA.TA      # score against all 10 cards + compare vs S&P 500 / TA-125
oivey-analyze --cards           # list the cards, their evidence links and when they fail
oivey-analyze AAPL --json       # machine-readable
```

10 cards (`src/oivey/strategies/cards.py`): Graham defensive, Lynch PEG, Greenblatt Magic Formula,
Piotroski F-score, O'Neil CAN SLIM, Dividend growth, Quality (Buffett/Fisher), Momentum 12-1,
Low volatility, Shareholder yield. Each has rules in plain words, evidence links, an evidence
strength (strong = peer-reviewed, moderate = author's record / practitioner backtest), when it
fails, and how we adapted it.

How scoring works:
- **Rule**: full credit if met; partial credit on a straight line between the "soft" value and the
  threshold; zero beyond. Losses / negative equity count as a **fail**, never as "no data".
- **Card score** = weighted average of rule credits (0–100). **Pass** = score ≥ pass mark AND every
  **[core]** rule fully met. Under 70% data → "insufficient data". Banks/utilities skip cards that
  don't fit them; non-payers skip the dividend card.
- **Overall** = average of scored cards, strong evidence weighted 1.0, moderate 0.6.
- Every score is saved in the `scores` table; each card's `added_at` is fixed on first run so its
  live performance can be tracked (published strategies decay — McLean & Pontiff 2016).

Data honesty notes:
- Valuation ratios are computed by us, not taken from Yahoo: Yahoo divides ILS prices by USD
  earnings for TEVA.TA-style stocks (P/E 95 instead of ~30). We convert with Yahoo's FX rate.
- Multi-class companies (GOOGL, BRK-B) use all share classes.
- Free Yahoo statements cover ~4 years, so "10-year" rules are checked over what's available.
- Benchmark comparison is price return on both sides (no TA-125 total-return series on Yahoo).

## Tests (offline)

```powershell
pytest
```

## Data notes
- Yahoo (yfinance): free, unofficial, ~15–20 min delayed, can break → `pip install -U yfinance`.
- Finnhub free key: US quotes + news only; history is premium so it stays on Yahoo.
- Cached history auto-refreshes if Yahoo re-adjusts past prices (splits/dividends).
- All stored fundamentals ratios are fractions (0.05 = 5%), including dividend yield and debt/equity.
