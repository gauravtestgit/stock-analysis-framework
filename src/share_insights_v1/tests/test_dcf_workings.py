"""Checks the Base Case workings shown in the DCF panel: number formatting,
that the engine records every input a step needs, and that each displayed
step follows from the numbers before it. No network.

Run: python -m src.share_insights_v1.tests.test_dcf_workings
"""
from unittest import mock

import pandas as pd

from ..config.config import FinanceConfig, COST_OF_EQUITY_ERP
from ..models.dcf_inputs import DCFInputs
from ..implementations.calculators.dcf_calculator.dcf_engine import DCFEngine
from ..implementations.calculators import residual_income as ri
from ..dashboard import dcf_workings as w
from .test_residual_income import _inputs as bank_inputs

ERP = dict(cost_of_equity_method=COST_OF_EQUITY_ERP)
YEARS = pd.to_datetime(['2025-12-31', '2024-12-31', '2023-12-31', '2022-12-31'])


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def close(a, b, tol=1e-6):
    return a is not None and b is not None and abs(a - b) <= tol * max(1.0, abs(b))


def _company(fcf=100e9, ebitda=150e9, debt=50e9, cash=20e9, shares=10e9, ev_ebitda=15.0):
    stmt = pd.DataFrame({'Operating Income': [120e9] * 4, 'Interest Expense': [3e9] * 4,
                         'Pretax Income': [115e9] * 4}, index=YEARS).T
    return DCFInputs(
        symbol='TEST', fcf_row=pd.Series([fcf, fcf * 0.9, fcf * 0.8, fcf * 0.7], index=YEARS),
        ebitda_row=pd.Series([ebitda, ebitda * 0.9, ebitda * 0.8, ebitda * 0.7], index=YEARS),
        income_statement=stmt, total_debt=debt, total_cash=cash, shares_outstanding=shares,
        previous_close=200.0, debt_to_equity_pct=20, ev_to_ebitda=ev_ebitda, beta=1.1,
        sector='Technology', industry='Software', market_cap=2000e9, risk_free_rate=0.045,
        country='United States', risk_free_rate_source='US 10-year Treasury (^TNX)',
    )


def _run_engine(inputs, **cfg):
    engine = DCFEngine(FinanceConfig(**ERP, **cfg))
    with mock.patch.object(engine.growth_calc, 'calculate_fcf_cagr', return_value=0.08), \
         mock.patch.object(engine.growth_calc, 'calculate_ebitda_cagr', return_value=0.06):
        return engine.calculate_dcf('TEST', inputs)


def _result(dc, predicted=None, current=200.0, params=None):
    return {'dcf_calculations': dc, 'predicted_price': dc['share_price'] if predicted is None else predicted,
            'current_price': current, 'parameters_used': params or {'max_cagr': '20.0%', 'terminal_growth': '3.0%',
                                                                    'max_terminal_value_ratio': '100%',
                                                                    'sector': 'Technology', 'industry': 'Software',
                                                                    'quality_adjustment': 'B'}}


def _rows(sections):
    """{step: (calculation, result)} across all sections."""
    return {r[0]: (r[1], r[2]) for s in sections for r in s.rows}


def main():
    r = []

    # 1. Formatting
    r.append(check('money in billions, trillions kept as billions', w.money(2717.4e9) == '$2,717.40B'
                   and w.money(655.149e9) == '$655.15B'))
    r.append(check('money millions and small', w.money(37.76e6) == '$37.76M' and w.money(1234) == '$1,234'))
    r.append(check('negative money uses a minus sign', w.money(-5e9) == '−$5.00B'))
    r.append(check('percent', w.pct(0.106469) == '10.65%' and w.pct(-0.0123, 1) == '−1.2%'))
    r.append(check('share counts', w.count(14.53e9) == '14.53B' and w.count(845.2e6) == '845.20M'))
    r.append(check('missing values', w.money(None) == 'n/a' and w.pct(None) == 'n/a'))
    md = w.to_markdown([['a', '$1|2']], ['Step', 'Result'], right_aligned=(1,))
    r.append(check('markdown escapes $ and |, right-aligns numbers', '\\$1/2' in md and '|---|---:|' in md))

    # 2. The engine records each input the workings need
    dc = _run_engine(_company())
    for key in ('base_fcf', 'base_ebitda', 'projection_years', 'terminal_growth', 'equity_weight',
                'total_debt', 'total_cash', 'shares_outstanding', 'original_share_price', 'risk_discount'):
        r.append(check(f'engine records {key}', dc.get(key) is not None))
    r.append(check('year 1 FCF = latest FCF × (1 + growth)', close(dc['projected_free_cash_flows'][0], dc['base_fcf'] * 1.08)))
    r.append(check('final EBITDA = latest × (1 + growth)^5', close(dc['ebitda_future'], dc['base_ebitda'] * 1.06 ** 5)))
    r.append(check('WACC = we × Ke + wd × Kd after tax', close(
        dc['wacc'], dc['equity_weight'] * dc['cost_equity'] + dc['debt_weight'] * dc['after_tax_cost_of_debt'])))
    g = dc['terminal_growth']
    r.append(check('perpetuity TV = FCF5 × (1+g) ÷ (WACC − g)',
                   close(dc['terminal_value_pg'], dc['fcf_future'] * (1 + g) / (dc['wacc'] - g))))
    r.append(check('PV of terminal = average × discount factor',
                   close(dc['pv_terminal_value'], dc['average_terminal_value'] / (1 + dc['wacc']) ** 5)))
    r.append(check('net debt = debt − cash', close(dc['adjusted_debt'], dc['total_debt'] - dc['total_cash'])))
    r.append(check('per share = equity ÷ shares', close(dc['share_price'], dc['equity_value'] / dc['shares_outstanding'])))

    # Terminal growth held below WACC is what the workings show
    dc_hi = _run_engine(_company(), default_terminal_growth=0.5)
    r.append(check('terminal growth recorded after the WACC limit', close(dc_hi['terminal_growth'], dc_hi['wacc'] - 0.005)))

    # 3. DCF workings
    sections = w.build_workings(_result(dc))
    titles = [s.title for s in sections]
    r.append(check('four DCF sections', len(sections) == 4 and titles[0].startswith('1. Discount rate'), str(titles)))
    rows = _rows(sections)
    r.append(check('WACC row shows the weights and rates', w.pct(dc['cost_equity']) in rows['WACC'][0]
                   and rows['WACC'][1] == w.pct(dc['wacc'])))
    r.append(check('cost of equity row: rf + beta × premium', rows['Cost of equity'][0] == '4.50% + 1.10 × 5.50% premium'))
    table = sections[1].table
    r.append(check('forecast table: one row per year plus total', len(table['rows']) == 6
                   and table['rows'][-1][-1] == w.money(dc['pv_fcf'])))
    r.append(check('forecast table discount factor', table['rows'][0][2] == f"{1 / (1 + dc['wacc']):.4f}"))
    r.append(check('note gives the starting FCF and growth', w.money(dc['base_fcf']) in sections[1].note and '8.00%' in sections[1].note))
    r.append(check('perpetuity row', rows['Perpetuity growth'][1] == w.money(dc['terminal_value_pg'])))
    r.append(check('exit multiple row uses the reported multiple', '× 15.0×' in rows['Exit multiple'][0]
                   and 'outside' not in rows['Exit multiple'][0]))
    r.append(check('average row', rows['Average'][1] == w.money(dc['average_terminal_value'])))
    r.append(check('no cap row when the cap is off', 'Capped' not in rows))
    r.append(check('net debt row shows debt and cash', rows['Net debt'][0] == 'debt $50.00B − cash $20.00B'))
    r.append(check('per share row', rows['Per share'][0].endswith('÷ 10.00B shares') and
                   rows['Per share'][1] == w.per_share(dc['share_price'])))
    upside = dc['share_price'] / 200 - 1
    r.append(check('vs current price', rows['vs current price'][1] == f"{'+' if upside >= 0 else ''}{w.pct(upside, 1)}"))
    r.append(check('settings line', w.settings_line(_result(dc)).startswith('Settings for Technology / Software (quality B)')))

    # Reported multiple above 25x -> capped at 25x, explained
    rows = _rows(w.build_workings(_result(_run_engine(_company(ev_ebitda=40.0)))))
    r.append(check('multiple above 25x capped and explained', 'reported 40.0× capped at 25×' in rows['Exit multiple'][0]
                   and '× 25.0×' in rows['Exit multiple'][0]))

    # Terminal value cap applied
    dc_cap = _run_engine(_company(), max_terminal_value_ratio=0.5)
    rows = _rows(w.build_workings(_result(dc_cap)))
    r.append(check('cap row when the cap binds', 'Capped' in rows and rows['Capped'][1] == w.money(dc_cap['adjusted_terminal_value'])))
    r.append(check('capped terminal = PV of FCF × r ÷ (1 − r)', close(dc_cap['adjusted_terminal_value'], dc_cap['pv_fcf'])))

    # Negative FCF: no perpetuity value, explained
    dc_neg = _run_engine(_company(fcf=-10e9))
    sections = w.build_workings(_result(dc_neg))
    rows = _rows(sections)
    r.append(check('negative FCF: perpetuity not used', rows['Perpetuity growth'][1] == '—'))
    r.append(check('negative FCF: losses-shrink note', 'losses shrink' in sections[1].note))
    r.append(check('one method -> no average row', 'Average' not in rows and 'Terminal value' in rows))

    # Company-type discount applied by the analyzer after the engine
    rows = _rows(w.build_workings(_result(dc, predicted=dc['share_price'] * 0.8)))
    r.append(check('company-type discount row', '(1 − 20%)' in rows['Company-type discount'][0]))

    # Older saved results without the new inputs still render
    old = {k: v for k, v in dc.items() if k not in ('base_fcf', 'base_ebitda', 'equity_weight', 'total_debt',
                                                     'total_cash', 'shares_outstanding', 'terminal_growth',
                                                     'original_share_price', 'projection_years')}
    try:
        rows = _rows(w.build_workings(_result(old)))
        r.append(check('older result renders', rows['Per share'][1] == w.per_share(dc['share_price'])
                       and '10.00B shares' in rows['Per share'][0]))
    except Exception as e:
        r.append(check('older result renders', False, repr(e)))
    r.append(check('no result -> no sections', w.build_workings({}) == []))

    # 4. Residual income workings
    v = ri.value_equity(bank_inputs(), FinanceConfig(**ERP))
    r.append(check('residual income records shares and terminal book',
                   v['shares_outstanding'] == 10.0 and v['terminal_book_value'] > v['book_value']))
    res = {'dcf_calculations': v, 'predicted_price': v['share_price'], 'current_price': 20.0,
           'parameters_used': {'model': 'Residual income (book value + excess returns)', 'forecast_years': 5,
                               'excess_return_persistence': '50%', 'terminal_growth': '2.5%',
                               'sector': 'Financial Services', 'industry': 'Banks - Regional'}}
    sections = w.build_workings(res)
    rows = _rows(sections)
    r.append(check('five residual income sections', len(sections) == 5, str([s.title for s in sections])))
    r.append(check('long-run ROE formula', rows['Long-run ROE'][0] == '10.00% + 50% × (15.00% − 10.00%)'
                   and rows['Long-run ROE'][1] == '12.50%'))
    r.append(check('projection table rows', len(sections[2].table['rows']) == 6))
    tv = (v['long_run_roe'] - v['cost_equity']) * v['terminal_book_value'] / (v['cost_equity'] - v['terminal_growth'])
    r.append(check('terminal value from the shown book', close(v['terminal_value'], tv)
                   and w.money(v['terminal_book_value']) in rows['Terminal value'][0]))
    r.append(check('equity = book + PV RI + PV TV', rows['Equity value'][1] == w.money(v['equity_value'])))
    r.append(check('price to book row', rows['Price to book'][1] == f"{v['implied_price_to_book']:.2f}×"))
    r.append(check('residual income settings line', '50% of excess return kept long run' in w.settings_line(res)))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
