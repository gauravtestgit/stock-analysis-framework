"""Checks the exit multiple cap (a stock's own EV/EBITDA above 25x is capped,
not replaced by the sector default) and the warning when the perpetuity and
exit-multiple terminal values disagree by more than 2x. No network.

Run: python -m src.share_insights_v1.tests.test_dcf_terminal_gap
"""
from unittest import mock

import pandas as pd

from ..config.config import FinanceConfig, COST_OF_EQUITY_ERP
from ..dashboard import dcf_workings as w
from ..implementations.calculators.dcf_calculator import terminal_calculator as tc
from ..implementations.calculators.dcf_calculator.dcf_engine import DCFEngine, lower_confidence
from ..implementations.analyzers.dcf_analyzer import DCFAnalyzer
from ..models.dcf_inputs import DCFInputs

YEARS = pd.to_datetime(['2025-12-31', '2024-12-31', '2023-12-31', '2022-12-31'])


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def close(a, b, tol=1e-6):
    return a is not None and b is not None and abs(a - b) <= tol * max(1.0, abs(b))


def _company(fcf=10e9, ebitda=30e9, ev_ebitda=15.0):
    stmt = pd.DataFrame({'Operating Income': [20e9] * 4, 'Interest Expense': [1e9] * 4,
                         'Pretax Income': [19e9] * 4}, index=YEARS).T
    return DCFInputs(
        symbol='TEST', fcf_row=pd.Series([fcf] * 4, index=YEARS), ebitda_row=pd.Series([ebitda] * 4, index=YEARS),
        income_statement=stmt, total_debt=20e9, total_cash=5e9, shares_outstanding=1e9, previous_close=100.0,
        debt_to_equity_pct=20, ev_to_ebitda=ev_ebitda, beta=1.0, sector='Technology', industry='Software',
        market_cap=100e9, risk_free_rate=0.045, country='United States', risk_free_rate_source='test',
    )


def _engine(inputs, g=0.05):
    engine = DCFEngine(FinanceConfig(cost_of_equity_method=COST_OF_EQUITY_ERP, default_terminal_growth=0.025))
    with mock.patch.object(engine.growth_calc, 'calculate_fcf_cagr', return_value=g), \
         mock.patch.object(engine.growth_calc, 'calculate_ebitda_cagr', return_value=g):
        return engine.calculate_dcf('TEST', inputs)


def main():
    r = []
    calc = tc.TerminalCalculator(FinanceConfig(default_ev_ebitda_multiple=12.0))

    # 1. Exit multiple: capped at 25x, default only when there's none
    r.append(check('31x (COST) capped at 25x, not replaced by 12x', calc._get_ebitda_multiple_used(31.0) == 25.0))
    r.append(check('24.6x (KO) kept', calc._get_ebitda_multiple_used(24.6) == 24.6))
    r.append(check('25.1x -> 25x (no cliff at 25)', calc._get_ebitda_multiple_used(25.1) == 25.0))
    r.append(check('none / negative -> sector default',
                   calc._get_ebitda_multiple_used(None) == 12.0 and calc._get_ebitda_multiple_used(-3) == 12.0))
    r.append(check('basis labels', calc._multiple_basis(31) == 'capped' and calc._multiple_basis(15) == 'reported'
                   and calc._multiple_basis(None) == 'default'))

    # 2. Implied growth: the perpetuity value implies the growth it was built with
    fcf, wacc, g = 100.0, 0.09, 0.025
    pg = fcf * (1 + g) / (wacc - g)
    r.append(check('implied growth of the perpetuity value = its own growth',
                   close(tc.implied_perpetual_growth(pg, fcf, wacc), g)))

    # 3. Gap ratio and flags
    gap = tc.method_gap(pg, 2.5 * pg, fcf, wacc)
    r.append(check('exit 2.5x perpetuity -> flagged high', gap['flag'] == 'exit_high' and close(gap['ratio'], 2.5)))
    r.append(check('implied growth above the perpetuity growth', gap['implied_growth'] > g,
                   f"{gap['implied_growth']:.2%}"))
    r.append(check('exit 1.8x -> not flagged', tc.method_gap(pg, 1.8 * pg, fcf, wacc)['flag'] is None))
    r.append(check('exit 0.4x -> flagged low', tc.method_gap(pg, 0.4 * pg, fcf, wacc)['flag'] == 'exit_low'))
    r.append(check('one method missing -> no gap',
                   tc.method_gap(0, 500.0, fcf, wacc) == {} and tc.method_gap(pg, 0, fcf, wacc) == {}))

    # 4. Confidence steps
    r.append(check('confidence steps down', lower_confidence('High') == 'Medium'
                   and lower_confidence('Medium') == 'Low' and lower_confidence('Low') == 'Low'))

    # 5. Engine: gap recorded; confidence lowered only when flagged
    agree = _engine(_company(ev_ebitda=8.0))
    far = _engine(_company(ev_ebitda=25.0))
    r.append(check('engine records the gap', agree['terminal_method_gap'].get('ratio') is not None
                   and far['terminal_method_gap']['ratio'] > agree['terminal_method_gap']['ratio'],
                   f"{agree['terminal_method_gap']['ratio']:.2f}x vs {far['terminal_method_gap']['ratio']:.2f}x"))
    r.append(check('engine: flagged gap lowers confidence',
                   far['terminal_method_gap']['flag'] == 'exit_high' and far['confidence'] in ('Medium', 'Low')
                   and agree['terminal_method_gap']['flag'] is None))
    capped = _engine(_company(ev_ebitda=31.0))
    r.append(check('engine uses 25x for a 31x stock', capped['ev_ebitda_multiple_used'] == 25.0
                   and capped['ev_ebitda_multiple_basis'] == 'capped' and capped['ev_ebitda_multiple'] == 31.0))
    r.append(check('31x and 25x give the same value', close(capped['share_price'], far['share_price'])))

    # 6. Analyzer confidence: one step lower when flagged
    analyzer = DCFAnalyzer(run_preset_scenarios=False, data_provider=mock.Mock())
    data = {'company_info': {'sector': 'Technology', 'industry': 'Software'}, 'company_type': 'mature_profitable',
            'quality_grade': 'B', 'financial_metrics': {}}
    for label, dc, want in (('flagged', far, 'Medium'), ('not flagged', agree, 'High')):
        with mock.patch.object(DCFAnalyzer, '_run_scenario', wraps=analyzer._run_scenario), \
             mock.patch('src.share_insights_v1.implementations.analyzers.dcf_analyzer.dcf_yf.get_share_price',
                        return_value=dc), \
             mock.patch('src.share_insights_v1.implementations.analyzers.dcf_analyzer.uses_residual_income',
                        return_value=False):
            analyzer.data_provider.get_dcf_inputs.return_value = _company()
            res = analyzer.analyze('TEST', data)
        r.append(check(f'analyzer confidence ({label}, mature company) = {want}', res.get('confidence') == want,
                       str(res.get('confidence') or res.get('error'))))

    # 7. Workings
    def rows(dc):
        res = {'dcf_calculations': dc, 'predicted_price': dc['share_price'], 'current_price': 100.0,
               'parameters_used': {'max_cagr': '20.0%', 'terminal_growth': '2.5%', 'max_terminal_value_ratio': '100%',
                                   'sector': 'Technology', 'industry': 'Software', 'quality_adjustment': 'B'}}
        secs = w.build_workings(res)
        s3 = [s for s in secs if s.title.startswith('3.')][0]
        return {x[0]: (x[1], x[2]) for x in s3.rows}, s3.note
    rw, note = rows(far)
    r.append(check('workings: methods compared row', rw.get('Methods compared', ('', ''))[1] == f"{far['terminal_method_gap']['ratio']:.1f}×"
                   and 'growth forever' in rw['Methods compared'][0]))
    r.append(check('workings: warning when flagged', note.startswith('⚠️ The two methods disagree')))
    rw, note = rows(agree)
    r.append(check('workings: no warning when they agree', '⚠️' not in (note or '') and 'Methods compared' in rw))
    rw, _ = rows(capped)
    r.append(check('workings: cap explained', 'reported 31.0× capped at 25×' in rw['Exit multiple'][0]))
    old = dict(capped); old.pop('terminal_method_gap'); old.pop('ev_ebitda_multiple_basis')
    old.update(ev_ebitda_multiple_used=12.0)
    rw, _ = rows(old)
    r.append(check('workings: older stored run still explained', 'above 25×, so the sector multiple is used'
                   in rw['Exit multiple'][0] and 'Methods compared' not in rw))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
