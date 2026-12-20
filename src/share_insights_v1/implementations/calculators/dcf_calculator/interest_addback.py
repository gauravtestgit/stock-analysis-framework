"""Turn reported free cash flow into free cash flow before interest.

The DCF discounts free cash flow at WACC and then subtracts net debt. That is
only right if the cash flow is what the whole business produces, before
lenders are paid. Reported free cash flow is operating cash flow minus capex,
and where operating cash flow is after interest paid (always under US GAAP,
and by choice under IFRS) lenders would be counted twice: once in the cash
flow and again when the debt is subtracted. Adding back after-tax interest
fixes that. Interest reported under financing is already outside free cash
flow, so nothing is added.

The tax rate is the one WACC uses for the after-tax cost of debt, so the tax
saving on interest is counted once, in WACC.
"""
import copy
from typing import Any, Dict, Optional, Tuple

import pandas as pd

OPERATING = 'operating'
FINANCING = 'financing'

# Interest paid above this multiple of the income statement's interest expense
# is taken to include a lending arm's funding costs (captive finance), and is
# not added back. Lease interest keeps ordinary retailers at 2-3x (WES, WOW).
LENDING_ARM_RATIO = 5.0


def _latest(row: Optional[pd.Series]) -> Optional[float]:
    if row is None or len(row) == 0:
        return None
    value = row.iloc[0]
    return None if pd.isna(value) else float(value)


def _latest_interest_expense(income_statement: Optional[pd.DataFrame]) -> Optional[float]:
    if income_statement is None or income_statement.empty or 'Interest Expense' not in income_statement.index:
        return None
    value = _latest(income_statement.loc['Interest Expense'])
    return abs(value) if value else None


def add_back_interest(inputs: Any, tax_rate: Optional[float]) -> Tuple[Any, Dict]:
    """(inputs to value, details for the workings). The inputs returned are a
    shallow copy with fcf_row raised by interest × (1 − tax rate) when interest
    paid is inside operating cash flow; otherwise the inputs unchanged."""
    fcf = inputs.fcf_row
    interest = getattr(inputs, 'interest_paid_row', None)
    section = getattr(inputs, 'interest_paid_section', None)
    rate = min(max(tax_rate or 0.0, 0.0), 1.0)
    details = {
        'applied': False,
        'section': section,
        'reported_fcf': _latest(fcf),
        'interest_paid': None,
        'tax_rate': rate,
        'amount': None,
        'reason': None,
    }

    if fcf is None:
        details['reason'] = 'no reported free cash flow'
        return inputs, details
    if section == FINANCING:
        details['reason'] = ('interest paid is reported under financing, so free cash flow '
                             'is already before interest')
        return inputs, details
    if section != OPERATING or interest is None:
        details['reason'] = 'no interest paid figure'
        return inputs, details

    aligned = interest.reindex(fcf.index).abs()
    if pd.isna(aligned.iloc[0]):
        details['reason'] = 'no interest paid figure for the latest year'
        return inputs, details
    expense = _latest_interest_expense(getattr(inputs, 'income_statement', None))
    if expense and aligned.iloc[0] > LENDING_ARM_RATIO * expense:
        # Toyota: $10.4B paid against $0.4B of interest expense. The rest is
        # its lending business's funding cost, an operating cost there
        details['reason'] = (f"interest paid is {aligned.iloc[0] / expense:.0f}× the income statement's "
                             f"interest expense, which usually means it includes a lending business's "
                             f"funding costs")
        return inputs, details
    # A year without a figure takes the nearest year's, so a gap in the
    # interest data doesn't bend the growth rate worked out from the series
    aligned = aligned.ffill().bfill()

    addback = aligned * (1 - rate)
    adjusted = copy.copy(inputs)
    adjusted.fcf_row = fcf + addback
    details.update(applied=True, interest_paid=float(aligned.iloc[0]),
                   amount=float(addback.iloc[0]))
    return adjusted, details
