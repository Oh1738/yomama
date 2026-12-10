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

## Tests (offline)

```powershell
pytest
```

## Data notes
- Yahoo (yfinance): free, unofficial, ~15–20 min delayed, can break → `pip install -U yfinance`.
- Finnhub free key: US quotes + news only; history is premium so it stays on Yahoo.
- Cached history auto-refreshes if Yahoo re-adjusts past prices (splits/dividends).
- All stored fundamentals ratios are fractions (0.05 = 5%), including dividend yield and debt/equity.
