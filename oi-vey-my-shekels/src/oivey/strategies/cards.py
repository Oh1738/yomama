"""The strategy library. Rules are written in our own words; no book text is reproduced.

Selection test (CLAUDE.md): the author has a public, verifiable track record, OR there is
backtest/academic evidence the idea beat the market over decades. Evidence links are below
each card. "moderate" = mostly the author's own record / practitioner backtests;
"strong" = peer-reviewed, replicated across decades and countries.

Every card is measured against just holding the index (TA-125 / S&P 500) - the Bogle baseline.
"""

from __future__ import annotations

from oivey.strategies.base import Evidence, Rule, StrategyCard

GRAHAM = StrategyCard(
    id="graham_defensive",
    name="Graham defensive investor",
    source_book="Benjamin Graham, The Intelligent Investor (rev. 1973), defensive-investor stock criteria",
    core_idea="Buy big, financially strong companies with a long record of profits and dividends, "
    "only when the price is modest relative to earnings and book value.",
    rules=[
        Rule(id="size", label="Large company (market cap)", metric="market_cap_usd", op=">=", threshold=2e9, soft=5e8),
        Rule(id="current_ratio", label="Current assets at least 2x current debts", metric="current_ratio", op=">=", threshold=2.0, soft=1.0),
        Rule(id="ltd", label="Long-term debt no bigger than net current assets", metric="ltd_to_nca", op="<=", threshold=1.0, soft=2.0),
        Rule(id="profits", label="Profitable every year we have data for", metric="positive_earnings_fraction", op=">=", threshold=1.0, soft=0.5, required=True),
        Rule(id="dividends", label="Dividends paid every year for 20 years", metric="dividend_years_paid", op=">=", threshold=20, soft=5),
        Rule(id="growth", label="Earnings per share growing (~1/3 per decade = 2.9%/yr)", metric="earnings_growth_cagr", op=">=", threshold=0.029, soft=0.0, required=True),
        Rule(id="pe", label="Price no more than 15x average earnings (3 yrs)", metric="pe_3y_avg", op="<=", threshold=15, soft=25, weight=1.5, required=True),
        Rule(id="pe_pb", label="P/E x P/B no more than 22.5", metric="pe_x_pb", op="<=", threshold=22.5, soft=40, weight=1.5, required=True),
    ],
    evidence=[
        Evidence(claim="Cheap stocks (high book-to-market / earnings yield) earned higher average returns in US data 1963-1990.",
                 source="Fama & French (1992), Journal of Finance", url="https://doi.org/10.1111/j.1540-6261.1992.tb04398.x", kind="academic"),
        Evidence(claim="Value strategies beat glamour strategies 1968-1990 without higher measured risk.",
                 source="Lakonishok, Shleifer & Vishny (1994), Journal of Finance", url="https://doi.org/10.1111/j.1540-6261.1994.tb04772.x", kind="academic"),
        Evidence(claim="Graham's students who followed his price-vs-value approach beat the market for decades (track records listed).",
                 source="Buffett (1984), The Superinvestors of Graham-and-Doddsville", url="https://business.columbia.edu/insights/chazen-global-insights/superinvestors-graham-and-doddsville", kind="track_record"),
    ],
    evidence_strength="strong",
    when_it_fails="Graham required ALL criteria; we allow partial credit only on the balance-sheet rules. "
    "Long stretches where growth/tech leads (late 1990s, 2010s): value lagged the index for over a decade. "
    "Very few modern companies pass all rules, so the strict version can mean holding almost nothing.",
    adaptations=[
        "Size: Graham's 1970s sales floor replaced with a $2B market cap.",
        "Earnings record: Graham wanted 10 years; free Yahoo data has ~4, so 'every year' means every year we can see.",
        "EPS = net income / year-end shares (Yahoo free data has no reported EPS rows).",
    ],
    not_for_flag="is_financial_or_utility",
    not_for_reason="Graham used different tests for banks/insurers and utilities; balance-sheet rules don't fit them.",
)

LYNCH = StrategyCard(
    id="lynch_peg",
    name="Lynch growth at a reasonable price (PEG)",
    source_book="Peter Lynch, One Up on Wall Street (1989)",
    core_idea="A growing company is fairly priced when its P/E is about equal to its growth rate; "
    "look for P/E well below growth, real profits and little debt.",
    rules=[
        Rule(id="peg", label="PEG (P/E / growth %) at most 1", metric="peg", op="<=", threshold=1.0, soft=2.0, weight=2, required=True),
        Rule(id="growth_min", label="Earnings growing at least 10%/yr", metric="earnings_growth_cagr", op=">=", threshold=0.10, soft=0.0),
        Rule(id="growth_max", label="Growth not suspiciously fast (<= 50%/yr)", metric="earnings_growth_cagr", op="<=", threshold=0.50, soft=1.0, required=True),
        Rule(id="debt", label="Low debt (debt/equity <= 0.5)", metric="debt_to_equity", op="<=", threshold=0.5, soft=1.5),
        Rule(id="profitable", label="Actually profitable (P/E exists, <= 40)", metric="pe_ttm", op="<=", threshold=40, soft=80, required=True),
    ],
    evidence=[
        Evidence(claim="Fidelity Magellan under Lynch returned ~29.2%/yr 1977-1990, roughly double the S&P 500 (~14%/yr).",
                 source="Fidelity Magellan Fund record (summary)", url="https://en.wikipedia.org/wiki/Fidelity_Magellan_Fund", kind="track_record"),
        Evidence(claim="Same record, with S&P 500 comparison for 1977-1990.",
                 source="The Motley Fool (2026)", url="https://www.fool.com/investing/2026/10/02/peter-lynch-annual-return-fidelity-magellan/", kind="track_record"),
    ],
    evidence_strength="moderate",
    when_it_fails="A PEG built on a temporary growth spurt (e.g. recovering from a bad year) looks cheap but isn't - "
    "hence the 'not suspiciously fast' core rule. The evidence is Lynch's own record, not proof that the PEG rule alone works - he also did "
    "deep company research we can't automate. Past growth often doesn't continue; PEG uses historic growth here.",
    adaptations=["Growth = historic net income per share growth (Lynch preferred analysts' forward estimates)."],
)

MAGIC = StrategyCard(
    id="greenblatt_magic",
    name="Greenblatt Magic Formula",
    source_book="Joel Greenblatt, The Little Book That Beats the Market (2005)",
    core_idea="Buy good businesses (high return on capital) at bargain prices (high earnings yield).",
    rules=[
        Rule(id="ey", label="Earnings yield (EBIT / enterprise value) >= 10%", metric="earnings_yield", op=">=", threshold=0.10, soft=0.03, weight=1.5, required=True),
        Rule(id="roc", label="Return on capital >= 25%", metric="roc", op=">=", threshold=0.25, soft=0.08, weight=1.5, required=True),
        Rule(id="size", label="Not a micro-cap (>= $50M)", metric="market_cap_usd", op=">=", threshold=5e7),
    ],
    evidence=[
        Evidence(claim="Author's backtest 1988-2004: ~30.8%/yr vs ~12.4% for the S&P 500 (self-reported, method not fully disclosed).",
                 source="Greenblatt, Magic Formula Investing", url="https://www.magicformulainvesting.com/", kind="backtest"),
        Evidence(claim="Independent replication found much lower returns (~13.8% CAGR) and high sensitivity to assumptions.",
                 source="Alpha Architect / Wesley Gray (2011)", url="https://alphaarchitect.com/2011/06/909/", kind="backtest"),
        Evidence(claim="1963-2022 out-of-sample test: positive alpha, but weaker after 2000 and deep drawdowns 2018-2020.",
                 source="Schwartz & Hanauer, Formula Investing (summary)", url="https://quantpedia.com/out-of-sample-test-of-formula-investing-strategies/", kind="academic"),
    ],
    evidence_strength="moderate",
    when_it_fails="Multi-year stretches of lagging the index (2018-2020). Cheap stocks can be cheap for a reason. "
    "The original ranks the whole market; single-stock thresholds here only approximate 'top of the ranking'.",
    adaptations=[
        "Greenblatt ranks all stocks and buys the top ~30; we use absolute thresholds until a universe scan exists.",
        "Net working capital is not cleaned of excess cash.",
    ],
    not_for_flag="is_financial_or_utility",
    not_for_reason="Greenblatt excluded financials and utilities (EBIT / capital means something else for them).",
)

PIOTROSKI = StrategyCard(
    id="piotroski_f",
    name="Piotroski F-score",
    source_book="Joseph Piotroski (2000), 'Value Investing: The Use of Historical Financial Statement Information'",
    core_idea="Nine yes/no accounting checks separate improving companies from deteriorating ones. "
    "Most powerful among cheap (high book-to-market) stocks.",
    rules=[
        Rule(id="roa", label="Profitable (ROA > 0)", metric="f_roa", op=">=", threshold=1),
        Rule(id="cfo", label="Positive operating cash flow", metric="f_cfo", op=">=", threshold=1),
        Rule(id="droa", label="ROA improved", metric="f_droa", op=">=", threshold=1),
        Rule(id="accrual", label="Cash flow > accounting profit", metric="f_accrual", op=">=", threshold=1),
        Rule(id="dlever", label="Less long-term debt (vs assets)", metric="f_dlever", op=">=", threshold=1),
        Rule(id="dliquid", label="Better current ratio", metric="f_dliquid", op=">=", threshold=1),
        Rule(id="eq_offer", label="No new shares issued", metric="f_eq_offer", op=">=", threshold=1),
        Rule(id="dmargin", label="Higher gross margin", metric="f_dmargin", op=">=", threshold=1),
        Rule(id="dturn", label="Higher asset turnover", metric="f_dturn", op=">=", threshold=1),
    ],
    pass_score=88.0,  # 8 or 9 of 9 = "high F-score" in the paper
    evidence=[
        Evidence(claim="Among high book-to-market firms 1976-1996, buying high F-score and shorting low F-score earned ~23%/yr.",
                 source="Piotroski (2000), Journal of Accounting Research", url="https://doi.org/10.2307/2672906", kind="academic"),
    ],
    evidence_strength="strong",
    when_it_fails="Works best on small, cheap, neglected stocks; much weaker on large popular stocks. "
    "It is a backward-looking accounting check - a great score can't see a coming shock.",
    adaptations=["ROA uses year-end assets (paper: start-of-year).", "Equity-issuance check uses year-end share count."],
)

CANSLIM = StrategyCard(
    id="oneil_canslim",
    name="O'Neil CAN SLIM",
    source_book="William O'Neil, How to Make Money in Stocks",
    core_idea="Buy fast-growing market leaders near new highs, in a rising market. Growth + momentum.",
    rules=[
        Rule(id="C", label="C: latest quarter profit up >= 25% vs a year ago", metric="q_eps_growth_yoy", op=">=", threshold=0.25, soft=0.0, required=True),
        Rule(id="A", label="A: yearly earnings growth >= 25% (3 yrs)", metric="annual_eps_growth_3y", op=">=", threshold=0.25, soft=0.05, required=True),
        Rule(id="N", label="N: within 15% of the 52-week high", metric="pct_from_52w_high", op=">=", threshold=-0.15, soft=-0.35),
        Rule(id="S", label="S: trading volume rising", metric="volume_trend", op=">=", threshold=1.0, soft=0.7, weight=0.5),
        Rule(id="L", label="L: leader - beat the index by 10+ pts over 12 months", metric="rs_12m", op=">=", threshold=0.10, soft=-0.10),
        Rule(id="I", label="I: institutions own >= 20%", metric="inst_ownership", op=">=", threshold=0.20, soft=0.05, weight=0.5),
        Rule(id="M", label="M: market in an uptrend (index above 200-day avg)", metric="bench_above_200dma", op=">=", threshold=0.0, soft=-0.10),
    ],
    evidence=[
        Evidence(claim="AAII's CAN SLIM screen: ~19.2%/yr price gain 1998 - May 2023 vs ~5.7%/yr for the S&P 500 "
                 "(hypothetical portfolio, no costs, often very few stocks pass).",
                 source="AAII Journal, 'A Tribute to William O'Neil: Revisiting the CAN SLIM Strategy'",
                 url="https://www.aaii.com/journal/article/68036-a-tribute-to-william-o-neil-revisiting-the-can-slim-strategy", kind="backtest"),
    ],
    evidence_strength="moderate",
    when_it_fails="Bear markets and sharp rotations: high-growth leaders fall hardest. Needs strict sell discipline "
    "(O'Neil cuts losses at ~7-8%), which the app can't do for you. High turnover = high costs and taxes.",
    adaptations=[
        "RS rating (top 20% of all stocks) approximated by beating the index by 10+ points.",
        "Quarterly growth uses net income (share counts per quarter not in free data).",
    ],
)

DIVIDEND = StrategyCard(
    id="dividend_growth",
    name="Dividend growth (Aristocrats style)",
    source_book="S&P 500 Dividend Aristocrats index methodology (S&P Dow Jones Indices)",
    core_idea="Companies that raised their dividend year after year, can afford it, and keep growing it, "
    "tend to be durable, shareholder-friendly businesses.",
    rules=[
        Rule(id="streak", label="Dividend raised 10+ years in a row (Aristocrats: 25)", metric="dividend_increase_streak", op=">=", threshold=10, soft=3, weight=1.5, required=True),
        Rule(id="payout", label="Pays out <= 60% of profits (room to keep raising)", metric="payout_ratio", op="<=", threshold=0.60, soft=0.90),
        Rule(id="growth", label="Dividend grew >= 5%/yr over 5 years", metric="dividend_cagr_5y", op=">=", threshold=0.05, soft=0.0),
        Rule(id="fcf", label="Free cash flow positive every year we see", metric="fcf_positive_fraction", op=">=", threshold=1.0, soft=0.5),
    ],
    evidence=[
        Evidence(claim="Index rules: S&P 500 members that increased dividends at least 25 consecutive years.",
                 source="S&P DJI, S&P Dividend Aristocrats Indices Methodology",
                 url="https://www.spglobal.com/spdji/tc/documents/methodologies/methodology-sp-dividend-aristocrats-indices.pdf", kind="index_provider"),
        Evidence(claim="Index-provider research on the Aristocrats' long-run return and risk vs the S&P 500 (not independent).",
                 source="S&P DJI, 'A Fundamental Look at S&P 500 Dividend Aristocrats'",
                 url="https://www.spglobal.com/spdji/en/research/article/a-fundamental-look-at-sp-500-dividend-aristocrats", kind="index_provider"),
    ],
    evidence_strength="moderate",
    when_it_fails="Strong growth/tech rallies (dividend payers lag). Rising interest rates hit dividend stocks. "
    "Companies sometimes stretch to keep a streak alive - watch the payout ratio. Survivorship: the list drops companies that cut.",
    adaptations=["10-year streak (Dividend Achievers-style) instead of 25, so TASE companies can qualify; partial credit from 3."],
    not_for_flag="pays_no_dividend",
    not_for_reason="The company pays no dividend, so a dividend-growth strategy doesn't apply.",
)

QUALITY = StrategyCard(
    id="quality_buffett",
    name="Quality (Buffett / Fisher, quantifiable parts)",
    source_book="Buffett's Berkshire Hathaway letters; Philip Fisher, Common Stocks and Uncommon Profits",
    core_idea="Durable, highly profitable businesses with little debt compound value. Only the measurable "
    "parts: high returns on equity, high gross profitability, low debt, consistency.",
    rules=[
        Rule(id="roe", label="Return on equity >= 15%", metric="roe", op=">=", threshold=0.15, soft=0.05, weight=1.5, required=True),
        Rule(id="consistent", label="ROE >= 12% every year we see", metric="roe_consistency", op=">=", threshold=1.0, soft=0.5),
        Rule(id="gp", label="Gross profit / assets >= 30% (Novy-Marx)", metric="gross_profitability", op=">=", threshold=0.30, soft=0.10),
        Rule(id="debt", label="Debt/equity <= 0.5", metric="debt_to_equity", op="<=", threshold=0.5, soft=2.0),
        Rule(id="fcf", label="Free cash flow positive every year we see", metric="fcf_positive_fraction", op=">=", threshold=1.0, soft=0.5),
    ],
    evidence=[
        Evidence(claim="Gross profitability predicts returns about as well as book-to-market (US 1963-2010).",
                 source="Novy-Marx (2013), Journal of Financial Economics", url="https://doi.org/10.1016/j.jfineco.2013.01.003", kind="academic"),
        Evidence(claim="Buying quality and shorting junk earned significant risk-adjusted returns in the US and 24 other countries.",
                 source="Asness, Frazzini & Pedersen (2019), Review of Accounting Studies", url="https://doi.org/10.1007/s11142-018-9470-2", kind="academic"),
        Evidence(claim="Berkshire's Sharpe ratio 0.79 (1976-2017); its alpha is largely explained by cheap, safe, quality stocks plus ~1.7x leverage.",
                 source="Frazzini, Kabiller & Pedersen (2018), Financial Analysts Journal", url="https://doi.org/10.2469/faj.v74.n4.3", kind="academic"),
    ],
    evidence_strength="strong",
    when_it_fails="Quality stocks get expensive (they can lag when junk rallies, e.g. 2003, 2009 rebounds). "
    "Buffett's edge also came from leverage and judgment about moats that numbers can't capture. "
    "High ROE can come from buybacks shrinking equity, not a great business.",
    not_for_flag="is_financial_or_utility",
    not_for_reason="Bank/utility leverage and margins aren't comparable to industrial companies.",
)

MOMENTUM = StrategyCard(
    id="momentum_12_1",
    name="Momentum (12-1 month)",
    source_book="Jegadeesh & Titman (1993); popularized in many quant books",
    core_idea="Stocks that beat the market over the past year (skipping the latest month) tend to keep "
    "beating it for the next several months.",
    rules=[
        Rule(id="relative", label="12-1 month return beat the index by 10+ pts", metric="rs_12_1", op=">=", threshold=0.10, soft=-0.05, weight=2, required=True),
        Rule(id="absolute", label="12-1 month return positive", metric="ret_12_1", op=">=", threshold=0.0, soft=-0.10),
        Rule(id="trend", label="Price above its 200-day average", metric="above_200dma", op=">=", threshold=0.0, soft=-0.10),
    ],
    evidence=[
        Evidence(claim="Buying past 3-12 month winners and selling losers earned ~1%/month in US stocks 1965-1989.",
                 source="Jegadeesh & Titman (1993), Journal of Finance", url="https://doi.org/10.1111/j.1540-6261.1993.tb04702.x", kind="academic"),
        Evidence(claim="Momentum premium found across countries and asset classes.",
                 source="Asness, Moskowitz & Pedersen (2013), Journal of Finance", url="https://doi.org/10.1111/jofi.12021", kind="academic"),
    ],
    evidence_strength="strong",
    when_it_fails="Momentum crashes: sharp market rebounds after crashes (2009: losers soared, winners lagged badly). "
    "Needs frequent rebalancing - costs and taxes eat a lot of the premium for an individual.",
    adaptations=["Classic momentum ranks the whole market; we test 'beat the index by 10+ points' for a single stock."],
)
MOMENTUM.evidence.append(Evidence(
    claim="Momentum strategies suffer rare but severe crashes, typically in rebounds after market declines.",
    source="Daniel & Moskowitz (2016), Journal of Financial Economics", url="https://doi.org/10.1016/j.jfineco.2015.12.002", kind="academic"))

LOW_VOL = StrategyCard(
    id="low_volatility",
    name="Low volatility / low beta",
    source_book="Haugen & Baker; Baker, Bradley & Wurgler (2011); Frazzini & Pedersen (2014)",
    core_idea="Calmer, lower-beta stocks have historically delivered about the same or better returns than "
    "jumpy stocks - with much less pain on the way.",
    rules=[
        Rule(id="beta", label="Beta vs index <= 0.8", metric="beta_1y", op="<=", threshold=0.8, soft=1.3, weight=1.5, required=True),
        Rule(id="vol", label="Annual volatility <= 25%", metric="vol_1y", op="<=", threshold=0.25, soft=0.45),
    ],
    evidence=[
        Evidence(claim="Low-volatility and low-beta US stocks outperformed high-risk stocks 1968-2008 (the 'low-volatility anomaly').",
                 source="Baker, Bradley & Wurgler (2011), Financial Analysts Journal", url="https://doi.org/10.2469/faj.v67.n1.4", kind="academic"),
        Evidence(claim="Betting against beta earns positive risk-adjusted returns in US, 19 international equity markets and other assets.",
                 source="Frazzini & Pedersen (2014), Journal of Financial Economics", url="https://doi.org/10.1016/j.jfineco.2013.10.005", kind="academic"),
    ],
    evidence_strength="strong",
    when_it_fails="Strong bull markets led by risky stocks (it lags). Rising interest rates (low-vol stocks are often "
    "bond-like utilities/staples). Beta from one year of data is noisy.",
)

SHAREHOLDER_YIELD = StrategyCard(
    id="shareholder_yield",
    name="Shareholder yield (net payout)",
    source_book="Boudoukh, Michaely, Richardson & Roberts (2007); Meb Faber, Shareholder Yield",
    core_idea="Count everything a company hands back - dividends AND buybacks, minus new shares it sells. "
    "High net payout signals cash generation and undervaluation.",
    rules=[
        Rule(id="npy", label="Net payout yield >= 5%", metric="net_payout_yield", op=">=", threshold=0.05, soft=0.0, weight=2, required=True),
        Rule(id="dilution", label="Share count not growing", metric="shares_change_1y", op="<=", threshold=0.0, soft=0.03),
    ],
    evidence=[
        Evidence(claim="Net payout yield (dividends + repurchases - issuance) predicts returns much better than dividend yield alone (US 1972-2003).",
                 source="Boudoukh, Michaely, Richardson & Roberts (2007), Journal of Finance", url="https://doi.org/10.1111/j.1540-6261.2007.01224.x", kind="academic"),
    ],
    evidence_strength="moderate",
    when_it_fails="Buybacks funded with debt, or done at sky-high prices, destroy value. A one-year snapshot is "
    "noisy (one big buyback year looks great). Weak in growth-led markets.",
)

ALL_CARDS: list[StrategyCard] = [
    GRAHAM, LYNCH, MAGIC, PIOTROSKI, CANSLIM, DIVIDEND, QUALITY, MOMENTUM, LOW_VOL, SHAREHOLDER_YIELD,
]
CARDS_BY_ID = {c.id: c for c in ALL_CARDS}

# Strategies decay once famous - published anomalies lose about half their returns
# after publication. Each card is therefore tracked live from the day it was added.
DECAY_EVIDENCE = Evidence(
    claim="Anomaly returns are ~26% lower out-of-sample and ~58% lower after publication.",
    source="McLean & Pontiff (2016), Journal of Finance", url="https://doi.org/10.1111/jofi.12365", kind="academic",
)
