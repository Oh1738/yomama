"""Facts the money-health checks rely on - each with its source and the day it was checked.

Israeli tax and savings rules change (budgets, reforms). These were researched on CHECKED_ON
from official sources where available (Israel Tax Authority on gov.il, Kol Zchut, IRS,
Investor.gov / SEC, Israel Securities Authority, S&P SPIVA). Before acting on any of them,
open the link: if a number moved, update it here. Not tax or financial advice.
"""

from __future__ import annotations

import datetime as dt

from pydantic import BaseModel

CHECKED_ON = dt.date(2026, 12, 10)


class Fact(BaseModel):
    id: str
    text: str
    value: float | None = None
    source_name: str
    source: str
    checked_on: dt.date = CHECKED_ON
    caveat: str | None = None

    def line(self) -> str:
        tail = f" Caveat: {self.caveat}" if self.caveat else ""
        return f"{self.text} [{self.source_name}, checked {self.checked_on}: {self.source}]{tail}"


_F = [
    # ------------------------------------------------------------- Israeli tax
    Fact(id="cg_tax", value=0.25,
         text="Individuals pay 25% tax on the REAL (inflation-adjusted) capital gain when selling shares.",
         source_name="Israel Tax Authority, form 1322 (securities capital gains, tax year 2025)",
         source="https://www.gov.il/BlobFolder/service/reporting-and-payment-2025-annual-tax-report-for-individuals/he/Service_Pages_Income_tax_annual-report-2026_1322-2025.pdf",
         caveat="The app estimates on the nominal ILS gain, so its estimate is a bit HIGH; your broker computes the real figure."),
    Fact(id="cg_tax_substantial", value=0.30,
         text="30% instead of 25% for a 'substantial shareholder' (10%+ of a company).",
         source_name="Israel Tax Authority, form 1322 (tax year 2025)",
         source="https://www.gov.il/BlobFolder/service/reporting-and-payment-2025-annual-tax-report-for-individuals/he/Service_Pages_Income_tax_annual-report-2026_1322-2025.pdf"),
    Fact(id="surtax", value=721_560,
         text="Surtax (mas yesef): +3% on yearly taxable income above 721,560 ILS (2026), capital gains included.",
         source_name="Israel Tax Authority, 2026 monthly withholding booklet",
         source="https://www.gov.il/BlobFolder/generalpage/income-tax-monthly-deductions-booklet/he/generalInformation_income-tax-monthly-deductions-booklet_monthly-deductions-booklet-2026.pdf"),
    Fact(id="surtax_capital", value=0.02,
         text="Since 2025 an extra +2% on capital income (dividends, interest, capital gains) above the same threshold, so up to 30% total.",
         source_name="Israel Tax Authority, execution instruction 05/2025 (surtax)",
         source="https://www.gov.il/BlobFolder/policy/inst-05-2025/he/IncomeTax_inst-05-2025.pdf"),
    Fact(id="us_dividend_withholding", value=0.25,
         text="US stocks: the US withholds 25% of dividends for Israeli residents under the tax treaty, if your broker has your W-8BEN form (30% without it).",
         source_name="IRS tax treaty table 1 (US-Israel)",
         source="https://www.irs.gov/pub/irs-lbi/tax-treaty-table-1.pdf"),
    # -------------------------------------------------- Israeli tax-advantaged
    Fact(id="keren_hishtalmut",
         text="Keren hishtalmut: gains are tax-free after 6 years (3 for studies). Use it before a taxable brokerage account.",
         source_name="Kol Zchut - keren hishtalmut",
         source="https://www.kolzchut.org.il/he/%D7%A7%D7%A8%D7%9F_%D7%94%D7%A9%D7%AA%D7%9C%D7%9E%D7%95%D7%AA",
         caveat="2026 tax-free deposit ceiling for self-employed is 20,566 ILS (FNX summary, https://www.fnx.co.il/ishtalmutfund/ishtalmutfund-information/taxbenefits/); the Treasury has floated cutting the benefit - check before relying on it."),
    Fact(id="gemel_lehashkaa", value=83_641,
         text="Kupat gemel lehashkaa: up to 83,641 ILS/yr deposits (2026, all funds together). Withdraw any time paying 25% on the real gain, or tax-free on gains if taken as a monthly annuity from age 60.",
         source_name="Kol Zchut - kupat gemel lehashkaa + annuity exemption",
         source="https://www.kolzchut.org.il/he/%D7%A4%D7%98%D7%95%D7%A8_%D7%9E%D7%9E%D7%A1_%D7%A2%D7%9C_%D7%A8%D7%95%D7%95%D7%97%D7%99%D7%9D_%D7%91%D7%A7%D7%95%D7%A4%D7%AA_%D7%92%D7%9E%D7%9C_%D7%9C%D7%94%D7%A9%D7%A7%D7%A2%D7%94_%D7%94%D7%9E%D7%A9%D7%95%D7%9C%D7%9E%D7%AA_%D7%9B%D7%A7%D7%A6%D7%91%D7%94_%D7%9C%D7%90%D7%97%D7%A8_%D7%92%D7%99%D7%9C_60",
         caveat="The 83,641 cap is from fund-manager tables (e.g. https://www.fnx.co.il/gemel/gemelhashkaa/tikrot-hafkada-hatvot-mas-gemelashkaa/); a 2026 Treasury proposal would merge these into one 'investment account' - not law yet."),
    # ------------------------------------------------------- before investing
    Fact(id="emergency_fund", value=3,
         text="Keep 3-6 months of living expenses as an emergency fund before investing.",
         source_name="SEC / Investor.gov - Saving and Investing roadmap",
         source="https://www.investor.gov/sites/investorgov/files/2019-02/Saving-and-Investing.pdf"),
    Fact(id="high_interest_debt", value=0.08,
         text="Pay off credit cards and other high-interest debt (about 8%+ a year) first - virtually no investment reliably beats that.",
         source_name="Investor.gov - Pay off credit cards or other high interest debt",
         source="https://www.investor.gov/introduction-investing/investing-basics/save-and-invest/pay-credit-cards-or-other-high-interest"),
    Fact(id="time_horizon", value=5,
         text="Money you'll need soon belongs in less volatile places; this app's rule: money needed within ~5 years stays out of single stocks.",
         source_name="Investor.gov - Asset allocation",
         source="https://www.investor.gov/introduction-investing/getting-started/asset-allocation"),
    Fact(id="isa_first_steps",
         text="If your only savings is also your safety cushion, choose lower risk; picture how losses of 5-10% would feel before you invest.",
         source_name="Israel Securities Authority - first steps in investing",
         source="https://www.investors.isa.gov.il/nav-index/nav-bar/getting-started?nav_node=menu-612dd843cbed9"),
    Fact(id="spiva",
         text="79% of active US large-cap funds trailed the S&P 500 in 2025 - beating the index is hard, so most money stays in index funds (core) and picks stay small (satellite).",
         source_name="S&P Dow Jones Indices - SPIVA U.S. Year-End 2025",
         source="https://www.spglobal.com/spdji/en/spiva/article/spiva-us-year-end-2025/"),
]
FACTS: dict[str, Fact] = {f.id: f for f in _F}


def fact(fid: str) -> Fact:
    return FACTS[fid]


def sources_markdown(ids: list[str] | None = None) -> str:
    rows = [FACTS[i] for i in ids] if ids else _F
    return "\n".join(f"- {f.line()}" for f in rows)
