"""Checks that the DCF values free cash flow before interest: after-tax
interest is added back when the cash flow statement reports interest paid
under operating activities, and nothing is added when it's under financing.
No network.

Run: python -m src.share_insights_v1.tests.test_dcf_interest_addback
"""
import dataclasses
from unittest import mock

import numpy as np
import pandas as pd

from ..config.config import FinanceConfig, COST_OF_EQUITY_ERP
from ..dashboard import dcf_workings as w
from ..implementations.calculators.dcf_calculator.dcf_engine import DCFEngine
from ..implementations.calculators.dcf_calculator.interest_addback import add_back_interest
from ..implementations.data_providers.yahoo_provider import YahooFinanceProvider
from ..models.dcf_inputs import DCFInputs

YEARS = pd.to_datetime(['2025-12-31', '2024-12-31', '2023-12-31', '2022-12-31'])
ERP = dict(cost_of_equity_method=COST_OF_EQUITY_ERP)


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def close(a, b, tol=1e-6):
    return a is not None and b is not None and abs(a - b) <= tol * max(1.0, abs(b))


def _company(interest=None, section=None, fcf=(2.89e9, 3.01e9, 4.17e9, 3.35e9)):
    """A KMI-like company: $2.89B reported FCF, $1.81B interest paid."""
    stmt = pd.DataFrame({'Operating Income': [4.7e9] * 4, 'Pretax Income': [4.0e9] * 4}, index=YEARS).T
    return DCFInputs(
        symbol='TEST', fcf_row=pd.Series(list(fcf), index=YEARS),
        ebitda_row=pd.Series([7.18e9, 6.74e9, 6.51e9, 6.25e9], index=YEARS),
        income_statement=stmt, total_debt=33.4e9, total_cash=0.92e9, shares_outstanding=2.23e9,
        previous_close=32.53, debt_to_equity_pct=100, ev_to_ebitda=13.8, beta=0.59,
        sector='Energy', industry='Oil & Gas Midstream', market_cap=72e9, risk_free_rate=0.0497,
        country='United States', risk_free_rate_source='US 10-year Treasury (^TNX)',
        interest_paid_row=None if interest is None else pd.Series(list(interest), index=YEARS),
        interest_paid_section=section,
    )


def _run_engine(inputs):
    engine = DCFEngine(FinanceConfig(**ERP))
    with mock.patch.object(engine.growth_calc, 'calculate_fcf_cagr', return_value=0.02), \
         mock.patch.object(engine.growth_calc, 'calculate_ebitda_cagr', return_value=0.04):
        return engine.calculate_dcf('TEST', inputs)


def _cashflow(**rows):
    n = max(len(v) for v in rows.values())
    return pd.DataFrame({k: list(v) + [np.nan] * (n - len(v)) for k, v in rows.items()}, index=YEARS[:n]).T


def main():
    r = []
    interest = [1.81e9, 1.82e9, 1.84e9, 1.46e9]

    # 1. The toll bridge: $75 after $25 interest, no tax -> $100 before interest
    bridge = dataclasses.replace(_company(interest=[25.0] * 4, section='operating', fcf=[75.0] * 4))
    adjusted, d = add_back_interest(bridge, 0.0)
    r.append(check('toll bridge: $75 + $25 interest = $100', close(adjusted.fcf_row.iloc[0], 100.0) and d['applied']))
    r.append(check('original inputs untouched', close(bridge.fcf_row.iloc[0], 75.0)))

    # 2. After tax: 1.81B x (1 - 21%) added to every year
    kmi = _company(interest=interest, section='operating')
    adjusted, d = add_back_interest(kmi, 0.21)
    r.append(check('latest year: 2.89B + 1.81B x 0.79', close(adjusted.fcf_row.iloc[0], 2.89e9 + 1.81e9 * 0.79),
                   f"{adjusted.fcf_row.iloc[0] / 1e9:.3f}B"))
    r.append(check('oldest year uses its own interest', close(adjusted.fcf_row.iloc[3], 3.35e9 + 1.46e9 * 0.79)))
    r.append(check('details: interest, amount, tax',
                   close(d['interest_paid'], 1.81e9) and close(d['amount'], 1.81e9 * 0.79) and close(d['tax_rate'], 0.21)))

    # 3. Interest under financing: free cash flow is already before interest
    tls = _company(interest=interest, section='financing')
    adjusted, d = add_back_interest(tls, 0.21)
    r.append(check('financing: nothing added', adjusted is tls and not d['applied'] and 'financing' in d['reason']))

    # 4. Unknown section or no figure: nothing added
    for label, inputs in (('no section', _company(interest=interest, section=None)),
                          ('no interest row', _company(section='operating'))):
        adjusted, d = add_back_interest(inputs, 0.21)
        r.append(check(f'{label}: nothing added', adjusted is inputs and not d['applied']))

    # 5. Latest year missing (AAPL): adding back only older years would bend growth
    adjusted, d = add_back_interest(_company(interest=[np.nan, np.nan, np.nan, 3.9e9], section='operating'), 0.21)
    r.append(check('latest year missing: nothing added', not d['applied'] and 'latest' in d['reason']))

    # 6. A gap in an older year takes the nearest year's figure
    adjusted, _ = add_back_interest(_company(interest=[1.8e9, np.nan, 1.6e9, 1.5e9], section='operating'), 0.0)
    r.append(check('older gap filled from nearest year', close(adjusted.fcf_row.iloc[1], 3.01e9 + 1.8e9)))

    # 7. No free cash flow row: nothing to adjust
    no_fcf = dataclasses.replace(_company(interest=interest, section='operating'), fcf_row=None)
    adjusted, d = add_back_interest(no_fcf, 0.21)
    r.append(check('no FCF row: nothing added', not d['applied'] and adjusted.fcf_row is None))

    # 7b. Lending arm (Toyota): interest paid far above interest expense -> not added
    def with_expense(inputs, expense):
        stmt = inputs.income_statement.copy()
        stmt.loc['Interest Expense'] = expense
        return dataclasses.replace(inputs, income_statement=stmt)
    tm = with_expense(_company(interest=[10.4e9] * 4, section='operating'), 0.4e9)
    adjusted, d = add_back_interest(tm, 0.30)
    r.append(check('lending arm (26x expense): nothing added', adjusted is tm and not d['applied']
                   and 'lending business' in d['reason'], d['reason'][:40]))
    wow = with_expense(_company(interest=[0.82e9] * 4, section='operating'), 0.28e9)
    adjusted, d = add_back_interest(wow, 0.30)
    r.append(check('lease interest (2.9x expense, WOW): still added', d['applied']))

    # 8. Provider: which Yahoo row says where interest sits
    ip = YahooFinanceProvider._interest_paid
    row, section = ip(_cashflow(**{'Interest Paid Cfo': [-1.0, -1.1]}), None)
    r.append(check("'Interest Paid Cfo' -> operating, positive", section == 'operating' and close(row.iloc[0], 1.0)))
    row, section = ip(_cashflow(**{'Interest Paid Direct': [-0.46, -0.4]}), None)
    r.append(check("'Interest Paid Direct' (AU/NZ) -> operating", section == 'operating' and close(row.iloc[0], 0.46)))
    row, section = ip(_cashflow(**{'Interest Paid Cff': [-0.86, -0.8]}), None)
    r.append(check("'Interest Paid Cff' (TLS) -> financing", section == 'financing' and close(row.iloc[0], 0.86)))
    row, section = ip(_cashflow(**{'Interest Paid Cfo': [np.nan, np.nan], 'Interest Paid Cff': [-0.57, -0.5]}), None)
    r.append(check('empty Cfo row + Cff (SAP) -> financing', section == 'financing'))
    row, section = ip(_cashflow(**{'Interest Paid Direct': [-0.12, -0.1], 'Interest Paid Cff': [-0.02, -0.02]}), None)
    r.append(check('operating and financing (CEN.NZ) -> only operating part', section == 'operating' and close(row.iloc[0], 0.12)))
    row, section = ip(_cashflow(**{'Interest Paid Supplemental Data': [1.81, 1.82]}), None)
    r.append(check('supplemental only (US GAAP) -> operating', section == 'operating' and close(row.iloc[0], 1.81)))
    income = pd.DataFrame({'Interest Expense': [6.8, 6.76]}, index=YEARS[:2]).T
    row, section = ip(_cashflow(**{'Interest Paid Supplemental Data': [np.nan, 7.13]}), income)
    r.append(check('missing year falls back to interest expense (T)',
                   section == 'operating' and close(row.iloc[0], 6.8) and close(row.iloc[1], 7.13)))
    row, section = ip(_cashflow(**{'Free Cash Flow': [1.0, 1.0]}), None)
    r.append(check('no interest rows -> unknown', row is None and section is None))
    ko_income = pd.DataFrame({'Interest Expense': [1.65, 1.58]}, index=YEARS[:2]).T
    row, section = ip(_cashflow(**{'Free Cash Flow': [5.3, 5.0]}), ko_income, us_gaap=True)
    r.append(check('US company, no cash flow row (KO) -> operating from interest expense',
                   section == 'operating' and close(row.iloc[0], 1.65) and close(row.iloc[1], 1.58)))
    row, section = ip(_cashflow(**{'Free Cash Flow': [5.3, 5.0]}), ko_income, us_gaap=False)
    r.append(check('non-US company, no cash flow row -> unknown', row is None and section is None))
    r.append(check('no cash flow -> unknown', ip(pd.DataFrame(), None) == (None, None)))

    # 9. Engine: base FCF is before interest and the value rises
    before = _run_engine(_company())
    after = _run_engine(_company(interest=interest, section='operating'))
    tax = after['tax_rate']
    r.append(check('engine base FCF = reported + after-tax interest',
                   close(after['base_fcf'], 2.89e9 + 1.81e9 * (1 - tax)), f"tax {tax:.0%}"))
    r.append(check('engine year 1 FCF grows from the adjusted base',
                   close(after['projected_free_cash_flows'][0], after['base_fcf'] * 1.02)))
    r.append(check('engine value rises with the add-back', after['share_price'] > before['share_price'],
                   f"{before['share_price']:.2f} -> {after['share_price']:.2f}"))
    r.append(check('engine without interest data unchanged', not before['interest_addback']['applied']
                   and close(before['base_fcf'], 2.89e9)))
    fin = _run_engine(_company(interest=interest, section='financing'))
    r.append(check('engine with interest under financing unchanged', close(fin['share_price'], before['share_price'])))

    # 10. Workings show the add-back as its own steps, and the reason otherwise
    res = {'dcf_calculations': after, 'predicted_price': after['share_price'], 'current_price': 32.53,
           'parameters_used': {'max_cagr': '8.0%', 'terminal_growth': '1.5%', 'max_terminal_value_ratio': '100%',
                               'sector': 'Energy', 'industry': 'Oil & Gas Midstream', 'quality_adjustment': 'B'}}
    rows = {row[0]: (row[1], row[2]) for s in w.build_workings(res) for row in s.rows}
    r.append(check('workings: reported FCF row', rows.get('Reported FCF', (None, None))[1] == '$2.89B'))
    r.append(check('workings: add-back row', rows.get('Add back interest', ('', ''))[0].startswith('$1.81B interest paid')))
    r.append(check('workings: FCF before interest = base',
                   rows.get('FCF before interest', (None, None))[1] == w.money(after['base_fcf'])))
    res_fin = dict(res, dcf_calculations=fin)
    s2 = [s for s in w.build_workings(res_fin) if s.title.startswith('2.')][0]
    r.append(check('workings (financing): reason in note', 'reported under financing' in s2.note))
    old = dict(after); old.pop('interest_addback')
    s2 = [s for s in w.build_workings(dict(res, dcf_calculations=old)) if s.title.startswith('2.')][0]
    r.append(check('workings: older stored run shows no add-back', not any(r_[0] == 'Add back interest' for r_ in s2.rows)))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
