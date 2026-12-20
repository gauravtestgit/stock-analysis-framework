"""Checks that the per-company-type settings in FinanceConfig.company_type_adjustments
are actually applied. The orchestrator passes the company type as a string
('turnaround'), the table is keyed by config.CompanyType, and the analyzers
import a second CompanyType from models.company - before the fix none of
those matched, so every type silently got the mature settings. No network.

Run: python -m src.share_insights_v1.tests.test_company_type_adjustments
"""
from unittest import mock

from ..config.config import FinanceConfig, CompanyType as ConfigCompanyType
from ..models.company import CompanyType as ModelCompanyType
from ..implementations.analyzers import dcf_analyzer
from ..implementations.analyzers.dcf_analyzer import DCFAnalyzer
from ..implementations.analyzers.comparable_analyzer import ComparableAnalyzer


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


SECTOR, INDUSTRY = 'Technology', 'Software - Application'


def _params(cfg, company_type, grade='B'):
    return cfg.get_adjusted_parameters(sector=SECTOR, industry=INDUSTRY,
                                       company_type=company_type, quality_grade=grade)


def test_lookup(results):
    cfg = FinanceConfig()
    growth = cfg.company_type_adjustments[ConfigCompanyType.GROWTH_PROFITABLE]
    results.append(check('string finds the entry', cfg.type_adjustments_for('growth_profitable') == growth))
    results.append(check('config enum finds the entry', cfg.type_adjustments_for(ConfigCompanyType.GROWTH_PROFITABLE) == growth))
    results.append(check('models enum finds the entry', cfg.type_adjustments_for(ModelCompanyType.GROWTH_PROFITABLE) == growth))
    results.append(check('ETF (no config entry) gets nothing', cfg.type_adjustments_for(ModelCompanyType.ETF) == {}))
    results.append(check('unknown string gets nothing', cfg.type_adjustments_for('mature') == {}))
    results.append(check('None gets nothing', cfg.type_adjustments_for(None) == {}))
    results.append(check('turnaround carries the 20% discount',
                         cfg.type_adjustments_for('turnaround').get('valuation_discount') == 0.20))


def test_adjusted_parameters(results):
    cfg = FinanceConfig()
    industry = cfg.get_industry_config(SECTOR, INDUSTRY)
    mature = _params(cfg, 'mature_profitable')

    # Every form of the type gives the same parameters
    for form in ('growth_profitable', ConfigCompanyType.GROWTH_PROFITABLE, ModelCompanyType.GROWTH_PROFITABLE):
        results.append(check(f'same parameters from {form!r}', _params(cfg, form) == _params(cfg, 'growth_profitable')))

    expected_cap = min(0.30, industry.max_cagr * 1.2)  # grade B multiplier is 1.0
    growth = _params(cfg, 'growth_profitable')
    results.append(check('growth cap x1.2', abs(growth['max_cagr'] - expected_cap) < 1e-12,
                         f"{growth['max_cagr']:.4f} vs {expected_cap:.4f}"))
    results.append(check('growth terminal +0.5%',
                         abs(growth['terminal_growth'] - min(0.04, industry.terminal_growth + 0.005)) < 1e-12))
    results.append(check('growth differs from mature', growth['max_cagr'] != mature['max_cagr']))

    cyclical = _params(cfg, 'cyclical')
    results.append(check('cyclical cap x0.8', abs(cyclical['max_cagr'] - industry.max_cagr * 0.8) < 1e-12))
    results.append(check('cyclical terminal -0.5%',
                         abs(cyclical['terminal_growth'] - max(0.01, industry.terminal_growth - 0.005)) < 1e-12))

    turnaround = _params(cfg, 'turnaround')
    results.append(check('turnaround multiples x0.8',
                         all(abs(turnaround[m] - mature[m] * 0.8) < 1e-9
                             for m in ('ev_ebitda_multiple', 'pe_multiple', 'ps_multiple', 'pb_multiple'))))
    results.append(check('turnaround growth cap x1.5', abs(turnaround['max_cagr'] - min(0.30, industry.max_cagr * 1.5)) < 1e-12))

    results.append(check('mature unchanged from industry', abs(mature['max_cagr'] - industry.max_cagr) < 1e-12
                         and mature['terminal_growth'] == min(0.04, max(0.01, industry.terminal_growth))))
    results.append(check('commodity (no entry) same as mature', _params(cfg, 'commodity') == mature))


def _run_dcf(company_type, value=100.0, price=50.0):
    """DCFAnalyzer._run_scenario with the valuation itself mocked out."""
    analyzer = DCFAnalyzer(run_preset_scenarios=False, data_provider=mock.Mock())
    with mock.patch.object(dcf_analyzer, 'uses_residual_income', return_value=False), \
         mock.patch.object(dcf_analyzer.dcf_yf, 'get_share_price',
                           return_value={'share_price': value, 'equity_value': value * 10}):
        return analyzer._run_scenario('TEST', mock.Mock(), FinanceConfig(), {'current_price': price},
                                      company_type, SECTOR, INDUSTRY, 'B', overrides={})


def test_dcf_analyzer(results):
    t = _run_dcf('turnaround')
    results.append(check('turnaround string: 20% discount applied', abs(t['predicted_price'] - 80.0) < 1e-9,
                         f"{t['predicted_price']}"))
    results.append(check('turnaround upside uses discounted price', abs(t['upside_downside_pct'] - 60.0) < 1e-9))
    results.append(check('discount shown in parameters', t['parameters_used']['valuation_discount'] == '20.0%'))
    results.append(check('turnaround models enum: discount applied',
                         abs(_run_dcf(ModelCompanyType.TURNAROUND)['predicted_price'] - 80.0) < 1e-9))

    g = _run_dcf('growth_profitable')
    results.append(check('growth: no discount', g['predicted_price'] == 100.0 and g['parameters_used']['valuation_discount'] is None))

    results.append(check('mature string: High confidence', _run_dcf('mature_profitable')['confidence'] == 'High'))
    results.append(check('mature enum: High confidence', _run_dcf(ModelCompanyType.MATURE_PROFITABLE)['confidence'] == 'High'))
    results.append(check('growth: Medium confidence', g['confidence'] == 'Medium'))


def _run_comparable(company_type, grade):
    metrics = {'current_price': 1.0, 'net_income': 1e9, 'shares_outstanding': 1e8,
               'total_revenue': 0, 'book_value_per_share': 0, 'ebitda': 0}
    data = {'financial_metrics': metrics, 'company_info': {'sector': SECTOR, 'industry': INDUSTRY},
            'company_type': company_type, 'quality_grade': grade}
    return ComparableAnalyzer(use_peer_comparison=False).analyze('TEST', data)


def test_comparable_analyzer(results):
    # EPS 10, so fair value is 10 x P/E multiple: far above 3x the $1 price
    distressed = _run_comparable('turnaround', 'D')
    results.append(check('distressed turnaround capped at 3x price', abs(distressed.get('predicted_price', 0) - 3.0) < 1e-9,
                         f"{distressed.get('predicted_price')}"))
    growth = _run_comparable('growth_profitable', 'D')
    results.append(check('growth not capped', growth.get('predicted_price', 0) > 3.0, f"{growth.get('predicted_price')}"))


def test_midstream(results):
    """Pipelines get 2.5% terminal growth; other Energy companies keep 1.5%."""
    cfg = FinanceConfig()
    mid = cfg.get_adjusted_parameters(sector='Energy', industry='Oil & Gas Midstream',
                                      company_type='commodity', quality_grade='B')
    energy = cfg.get_adjusted_parameters(sector='Energy', industry='Oil & Gas Integrated',
                                         company_type='commodity', quality_grade='B')
    results.append(check('midstream terminal growth 2.5%', abs(mid['terminal_growth'] - 0.025) < 1e-9,
                         f"{mid['terminal_growth']:.3f}"))
    results.append(check('other Energy keeps 1.5%', abs(energy['terminal_growth'] - 0.015) < 1e-9))
    results.append(check('midstream multiples same as Energy',
                         all(abs(mid[k] - energy[k]) < 1e-9 for k in ('max_cagr', 'ev_ebitda_multiple', 'pe_multiple',
                                                                       'ps_multiple', 'pb_multiple'))))
    cyc = cfg.get_adjusted_parameters(sector='Energy', industry='Oil & Gas Midstream',
                                      company_type='cyclical', quality_grade='B')
    results.append(check('cyclical midstream gets 2.5% - 0.5%', abs(cyc['terminal_growth'] - 0.020) < 1e-9))


def main():
    results = []
    test_lookup(results)
    test_adjusted_parameters(results)
    test_dcf_analyzer(results)
    test_comparable_analyzer(results)
    test_midstream(results)
    print(f"\n{sum(results)}/{len(results)} passed")


if __name__ == '__main__':
    main()
