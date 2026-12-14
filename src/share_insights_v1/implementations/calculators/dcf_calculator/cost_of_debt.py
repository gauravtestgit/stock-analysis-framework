"""Cost of debt and its tax shield, from a company's own income statement.

Cost of debt = risk-free rate + the credit spread for the rating implied by
interest coverage (operating income / interest expense), the synthetic-rating
method. Coverage and pretax income are summed over the last few years, so one
bad year doesn't turn an investment-grade borrower into a default risk.
"""
from dataclasses import dataclass
from typing import Optional, Tuple

import pandas as pd

from ....config.config import FinanceConfig

# Rows tried in order. Operating income comes first: Yahoo's 'EBIT' line is
# pretax income plus interest, so it includes non-operating gains and losses.
_OPERATING_INCOME_ROWS = ('Operating Income', 'EBIT')
_INTEREST_ROWS = ('Interest Expense', 'Interest Expense Non Operating')
_PRETAX_ROWS = ('Pretax Income',)


@dataclass
class DebtCost:
    pre_tax: float                     # risk-free rate + spread
    after_tax: float                   # pre_tax * (1 - tax_rate)
    spread: float
    rating: str
    interest_coverage: Optional[float]  # None when there's no usable interest data
    coverage_years: int                 # years both operating income and interest were reported
    tax_rate: float
    tax_basis: str                      # 'statutory:<country>', 'default', or 'loss_making'


def _first_row(stmt: pd.DataFrame, names) -> Optional[pd.Series]:
    for name in names:
        if name in stmt.index:
            return pd.to_numeric(stmt.loc[name], errors='coerce')
    return None


def interest_coverage(income_statement: pd.DataFrame, years: int) -> Tuple[Optional[float], int]:
    """Summed operating income / summed interest expense over the most recent
    `years` years in which both were reported. (None, 0) without usable data."""
    if income_statement is None or income_statement.empty:
        return None, 0
    op = _first_row(income_statement, _OPERATING_INCOME_ROWS)
    interest = _first_row(income_statement, _INTEREST_ROWS)
    if op is None or interest is None:
        return None, 0
    op, interest = op.iloc[:years], interest.iloc[:years]
    both = op.notna() & interest.notna()
    total_interest = float(interest[both].abs().sum())
    if not both.any() or total_interest == 0:
        return None, 0
    return float(op[both].sum()) / total_interest, int(both.sum())


def credit_rating(coverage: Optional[float], config: FinanceConfig) -> Tuple[str, float]:
    """(rating, spread) for an interest coverage ratio; the configured default
    when coverage is unknown."""
    if coverage is None:
        return config.default_credit_rating, config.default_credit_spread
    for lower_bound, rating, spread in config.credit_spreads:
        if coverage > lower_bound:
            return rating, spread
    # The table's last row has a -inf bound, so this only runs for NaN
    return config.default_credit_rating, config.default_credit_spread


def marginal_tax_rate(income_statement: pd.DataFrame, country: Optional[str],
                      config: FinanceConfig) -> Tuple[float, str]:
    """The tax rate interest saves: zero when pretax income summed over the
    coverage window is not positive (no taxable profit to shield), otherwise the
    statutory rate for the company's country, or config.tax_rate if unlisted."""
    pretax = None
    if income_statement is not None and not income_statement.empty:
        pretax = _first_row(income_statement, _PRETAX_ROWS)
    if pretax is not None:
        window = pretax.iloc[:config.coverage_years].dropna()
        if len(window) and float(window.sum()) <= 0:
            return 0.0, 'loss_making'
    if country and country in config.country_tax_rates:
        return config.country_tax_rates[country], f'statutory:{country}'
    return config.tax_rate, 'default'


def cost_of_debt(income_statement: pd.DataFrame, country: Optional[str],
                 risk_free_rate: float, config: FinanceConfig) -> DebtCost:
    coverage, years_used = interest_coverage(income_statement, config.coverage_years)
    rating, spread = credit_rating(coverage, config)
    tax_rate, tax_basis = marginal_tax_rate(income_statement, country, config)
    pre_tax = risk_free_rate + spread
    return DebtCost(
        pre_tax=pre_tax, after_tax=pre_tax * (1 - tax_rate), spread=spread, rating=rating,
        interest_coverage=coverage, coverage_years=years_used, tax_rate=tax_rate, tax_basis=tax_basis,
    )
