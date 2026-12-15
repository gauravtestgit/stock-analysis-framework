"""Residual income (excess return) valuation for banks, lenders and insurers.

For these businesses debt is raw material rather than financing, so free cash
flow and WACC don't describe them (Yahoo reports no EBITDA or FCF for most
banks). Instead the equity is valued directly:

    value = book equity
          + PV of each year's residual income, (ROE - cost of equity) x opening book equity
          + PV of a terminal value, residual income in the year after the
            forecast / (cost of equity - terminal growth)

ROE starts at its recent average and fades linearly to a long-run ROE over the
forecast years. Book equity grows by the earnings not paid out as dividends.
The cost of equity is the same CAPM figure the DCF uses (WACCCalculator).
"""
from typing import Dict, List, Optional, Tuple

import pandas as pd

from ...config.config import FinanceConfig
from ...models.dcf_inputs import DCFInputs
from .dcf_calculator.wacc_calculator import WACCCalculator

FINANCIAL_SECTOR = 'Financial Services'
_NET_INCOME_ROWS = ('Net Income Common Stockholders', 'Net Income')
# A fiscal year apart, allowing for a changed year end or a late filing date
_PRIOR_YEAR_DAYS = (300, 430)


def uses_residual_income(inputs: DCFInputs, config: FinanceConfig) -> bool:
    """Banks, insurers and lenders in the Financial Services sector: a listed
    industry, a listed symbol, or no EBITDA line. Other financials (card
    networks, asset managers, exchanges) report EBITDA and free cash flow and
    use the normal DCF."""
    if inputs.sector != FINANCIAL_SECTOR:
        return False
    return (inputs.industry in config.residual_income_industries
            or inputs.symbol in config.residual_income_symbols
            or inputs.ebitda_row is None)


def _net_income_row(income_statement: pd.DataFrame) -> Optional[pd.Series]:
    for key in _NET_INCOME_ROWS:
        if not income_statement.empty and key in income_statement.index:
            return income_statement.loc[key]
    return None


def _reported(row: Optional[pd.Series], date) -> Optional[float]:
    if row is None or date not in row.index or pd.isna(row[date]):
        return None
    return abs(float(row[date]))


def historical_returns(net_income: pd.Series, book_equity: pd.Series,
                       dividends_paid: Optional[pd.Series], years: int,
                       share_buybacks: Optional[pd.Series] = None) -> Tuple[float, float, int, str]:
    """(ROE, payout ratio, years used, basis) over the most recent `years`
    fiscal years.

    ROE = summed net income / summed book equity at the start of each year, so
    each year's profit is paired with the prior year end's equity by date, not
    by column position (statements sometimes skip a year). When no year has a
    prior balance sheet, the latest year's ending equity is used instead
    (basis 'ending_equity').

    Payout = (dividends + share buybacks) / net income, summed over the years
    that report either figure; both take money out of book equity, so leaving
    buybacks out would grow book (and the value of high-ROE banks) too fast.
    0 when neither is reported or earnings sum to a loss, capped at 100%."""
    equity = book_equity.dropna()
    pairs: List[Tuple[pd.Timestamp, float, float]] = []
    for date, income in net_income.dropna().items():
        if len(pairs) == years:
            break
        prior = [d for d in equity.index if _PRIOR_YEAR_DAYS[0] <= (date - d).days <= _PRIOR_YEAR_DAYS[1]]
        if prior:
            pairs.append((date, float(income), float(equity[prior[0]])))

    basis = 'beginning_equity'
    if not pairs:
        common = [d for d in net_income.dropna().index if d in equity.index]
        if not common:
            raise ValueError("No year with both net income and book equity reported")
        latest = common[0]
        pairs = [(latest, float(net_income[latest]), float(equity[latest]))]
        basis = 'ending_equity'

    total_income = sum(p[1] for p in pairs)
    total_equity = sum(p[2] for p in pairs)
    if total_equity <= 0:
        raise ValueError("Book equity is not positive")
    roe = total_income / total_equity

    payout = 0.0
    paid, income_with_payout = 0.0, 0.0
    for date, income, _ in pairs:
        amounts = [a for a in (_reported(dividends_paid, date), _reported(share_buybacks, date)) if a is not None]
        if amounts:
            paid += sum(amounts)
            income_with_payout += income
    if income_with_payout > 0:
        payout = min(paid / income_with_payout, 1.0)
    return roe, payout, len(pairs), basis


def long_run_roe(start_roe: float, cost_equity: float, persistence: float) -> float:
    """Returns above the cost of equity keep `persistence` of their excess in
    the long run; returns below it recover to the cost of equity."""
    excess = start_roe - cost_equity
    return cost_equity + persistence * excess if excess > 0 else cost_equity


def value_equity(inputs: DCFInputs, config: FinanceConfig) -> Dict:
    """Residual income value per share, with the workings. Raises ValueError
    when the inputs can't support a valuation."""
    book_equity = inputs.book_equity_row
    if book_equity is None or book_equity.dropna().empty:
        raise ValueError("No book equity reported")
    net_income = _net_income_row(inputs.income_statement)
    if net_income is None:
        raise ValueError("No net income reported")
    shares = inputs.shares_outstanding or 0
    if shares <= 0:
        raise ValueError("No shares outstanding reported")
    book_value = float(book_equity.dropna().iloc[0])
    if book_value <= 0:
        raise ValueError("Book equity is not positive, so the residual income model can't value it")

    roe, payout, roe_years, roe_basis = historical_returns(
        net_income, book_equity, inputs.dividends_paid_row, config.residual_income_history_years,
        share_buybacks=inputs.share_buybacks_row)

    equity = WACCCalculator(config).cost_of_equity(inputs)
    cost_equity = equity['cost_equity']
    growth = config.default_terminal_growth
    if cost_equity <= growth:
        raise ValueError(f"Cost of equity {cost_equity:.2%} must exceed terminal growth {growth:.2%}")

    start_roe = roe + config.roe_adjustment
    target_roe = long_run_roe(start_roe, cost_equity, config.excess_return_persistence)
    years = max(int(config.residual_income_years), 1)

    book = book_value
    pv_residual_income = 0.0
    projection = []
    for t in range(1, years + 1):
        year_roe = target_roe if years == 1 else start_roe + (target_roe - start_roe) * (t - 1) / (years - 1)
        residual_income = (year_roe - cost_equity) * book
        pv = residual_income / (1 + cost_equity) ** t
        pv_residual_income += pv
        projection.append({'year': t, 'roe': year_roe, 'opening_book_value': book,
                           'residual_income': residual_income, 'pv_residual_income': pv})
        book += year_roe * book * (1 - payout)

    terminal_value = (target_roe - cost_equity) * book / (cost_equity - growth)
    pv_terminal_value = terminal_value / (1 + cost_equity) ** years
    equity_value = book_value + pv_residual_income + pv_terminal_value
    share_price = equity_value / shares

    return {
        'valuation_model': 'residual_income',
        'share_price': share_price,
        'equity_value': equity_value,
        **equity,
        'book_value': book_value,
        'book_value_per_share': book_value / shares,
        'shares_outstanding': shares,
        # Book equity at the start of the year after the forecast, which the
        # terminal value is built on
        'terminal_book_value': book,
        'implied_price_to_book': equity_value / book_value,
        'roe_recent': roe,
        'roe_years': roe_years,
        'roe_basis': roe_basis,
        'roe_start': start_roe,
        'long_run_roe': target_roe,
        'excess_return_persistence': config.excess_return_persistence,
        'payout_ratio': payout,
        'terminal_growth': growth,
        'pv_residual_income': pv_residual_income,
        'terminal_value': terminal_value,
        'pv_terminal_value': pv_terminal_value,
        # Share of the value that comes from beyond the forecast
        'terminal_ratio': pv_terminal_value / equity_value if equity_value > 0 else None,
        'projection': projection,
    }
