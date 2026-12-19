"""Checks both cost-of-equity formulas, the risk-free rate floor, and the
rate-shock scenario under each. No network.

Run: python -m src.share_insights_v1.tests.test_cost_of_equity
"""
import os
from types import SimpleNamespace

import pandas as pd

from ..config import config as config_module
from ..config.config import (
    FinanceConfig, COST_OF_EQUITY_ERP, COST_OF_EQUITY_MARKET_RETURN, COST_OF_EQUITY_ENV_VAR,
)
from ..implementations.analyzers.dcf_analyzer import DCFAnalyzer
from ..implementations.calculators.dcf_calculator.wacc_calculator import WACCCalculator


def _inputs(beta=1.5, rf=0.0493, debt_to_equity_pct=0, total_debt=0.0):
    return SimpleNamespace(
        symbol='TEST', beta=beta, industry='software', sector='technology', market_cap=1e9,
        debt_to_equity_pct=debt_to_equity_pct, total_debt=total_debt, income_statement=pd.DataFrame(),
        risk_free_rate=rf, beta_price_history=None, country=None, risk_free_rate_source=None,
    )


def _coe(cfg, **inputs):
    return WACCCalculator(cfg).calculate_wacc(_inputs(**inputs))


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def close(a, b):
    return abs(a - b) < 1e-12


def main():
    results = []
    # Start from a clean environment whatever .env or the shell says
    config_module._load_env_once()
    saved_env = os.environ.pop(COST_OF_EQUITY_ENV_VAR, None)
    try:
        return _run(results)
    finally:
        os.environ.pop(COST_OF_EQUITY_ENV_VAR, None)
        if saved_env is not None:
            os.environ[COST_OF_EQUITY_ENV_VAR] = saved_env


def _run(results):
    # 0. Environment variable sets the default formula
    for value, expected in (('market_return', COST_OF_EQUITY_MARKET_RETURN), (' Market_Return ', COST_OF_EQUITY_MARKET_RETURN),
                            ('equity_risk_premium', COST_OF_EQUITY_ERP), ('', COST_OF_EQUITY_ERP)):
        os.environ[COST_OF_EQUITY_ENV_VAR] = value
        results.append(check(f'env {value!r} -> {expected}', FinanceConfig().cost_of_equity_method == expected))
    os.environ[COST_OF_EQUITY_ENV_VAR] = 'capm'
    try:
        FinanceConfig()
        results.append(check('invalid env value rejected', False))
    except ValueError as e:
        results.append(check('invalid env value rejected', COST_OF_EQUITY_ENV_VAR in str(e)))
    os.environ.pop(COST_OF_EQUITY_ENV_VAR)

    base = FinanceConfig()
    mr = base.with_overrides(cost_of_equity_method=COST_OF_EQUITY_MARKET_RETURN)

    results.append(check('default method is fixed premium', base.cost_of_equity_method == COST_OF_EQUITY_ERP))
    results.append(check('defaults: premium 5.5%, floor 4%, market return 8%',
                         (base.equity_risk_premium, base.risk_free_rate_floor, base.market_return) == (0.055, 0.04, 0.08)))

    # 1. Fixed premium: rf + beta * 5.5%
    w = _coe(base, beta=1.5, rf=0.0493)
    results.append(check('ERP: 4.93% + 1.5 x 5.5% = 13.18%', close(w['cost_equity'], 0.0493 + 1.5 * 0.055),
                         f"{w['cost_equity']:.4%}"))
    results.append(check('ERP: reports method, premium, no market return',
                         w['cost_of_equity_method'] == COST_OF_EQUITY_ERP and w['equity_risk_premium'] == 0.055
                         and w['market_return'] is None))

    # 2. Floor: live rf below 4% is lifted to 4%; observed rate still reported
    w = _coe(base, beta=1.0, rf=0.03)
    results.append(check('ERP: live rf 3% floored to 4%', close(w['risk_free_rate'], 0.04)
                         and close(w['risk_free_rate_observed'], 0.03) and close(w['cost_equity'], 0.04 + 0.055),
                         f"{w['cost_equity']:.4%}"))
    w = _coe(base, beta=1.0, rf=None)
    results.append(check('ERP: rf unavailable -> 4% default', close(w['risk_free_rate'], 0.04)))

    # 3. An explicit override is used as given, even below the floor
    w = _coe(base.with_overrides(risk_free_rate_override=0.025), beta=1.0, rf=0.0493)
    results.append(check('ERP: override 2.5% not floored', close(w['risk_free_rate'], 0.025)
                         and close(w['cost_equity'], 0.025 + 0.055)))

    # 4. Market return formula reproduces the original exactly, no floor
    w = _coe(mr, beta=1.5, rf=0.0493)
    results.append(check('MR: 4.93% + 1.5 x (8% - 4.93%) = 9.535%',
                         close(w['cost_equity'], 0.0493 + 1.5 * (0.08 - 0.0493)), f"{w['cost_equity']:.4%}"))
    results.append(check('MR: reports premium 3.07% and market return 8%',
                         close(w['equity_risk_premium'], 0.08 - 0.0493) and w['market_return'] == 0.08))
    w = _coe(mr, beta=1.0, rf=0.03)
    results.append(check('MR: rf 3% not floored', close(w['risk_free_rate'], 0.03)))

    # 5. +1% rf: fixed premium moves cost of equity +1% for any beta;
    #    market return formula alone moves it by (1 - beta)
    for beta in (0.6, 1.0, 1.5, 2.2):
        lo = _coe(base.with_overrides(risk_free_rate_override=0.05), beta=beta)['cost_equity']
        hi = _coe(base.with_overrides(risk_free_rate_override=0.06), beta=beta)['cost_equity']
        results.append(check(f'ERP: rf +1% -> cost of equity +1% (beta {beta})', abs((hi - lo) - 0.01) < 1e-12))
    lo = _coe(mr.with_overrides(risk_free_rate_override=0.05), beta=1.5)['cost_equity']
    hi = _coe(mr.with_overrides(risk_free_rate_override=0.06), beta=1.5)['cost_equity']
    results.append(check('MR: rf +1% alone -> cost of equity -0.5% (beta 1.5)', abs((hi - lo) + 0.005) < 1e-12))

    # 6. WACC blends the new cost of equity with after-tax debt (debt equal to
    #    market cap; no statements, so the default BB spread and tax rate)
    w = _coe(base, beta=1.0, rf=0.05, total_debt=1e9)
    expected = 0.5 * (0.05 + 0.055) + 0.5 * (0.05 + base.default_credit_spread) * (1 - base.tax_rate)
    results.append(check('WACC with 50/50 debt', close(w['wacc'], expected), f"{w['wacc']:.4%}"))

    # 7. Unknown method is rejected
    try:
        _coe(base.with_overrides(cost_of_equity_method='capm2'))
        results.append(check('unknown method rejected', False))
    except ValueError:
        results.append(check('unknown method rejected', True))

    # 8. Rate-shock scenario overrides under each formula, and the analyzer's
    #    config reaching every scenario
    for cfg, label, expect_mr in ((base, 'ERP', False), (mr, 'MR', True)):
        analyzer = DCFAnalyzer(config=cfg)
        calls = []
        analyzer._run_scenario = lambda *a, overrides: calls.append(overrides) or {}
        analyzer._run_preset_scenarios('T', None, cfg, {}, None, '', '', 'C',
                                       {'dcf_calculations': {'risk_free_rate': 0.0493}})
        shock = next(o for o in calls if 'risk_free_rate_override' in o)
        ok = close(shock['risk_free_rate_override'], 0.0593) and (('market_return' in shock) == expect_mr)
        if expect_mr:
            ok = ok and close(shock['market_return'], 0.09)
        results.append(check(f'{label}: rate shock overrides {shock}', ok))
        other = COST_OF_EQUITY_ERP if expect_mr else COST_OF_EQUITY_MARKET_RETURN
        results.append(check(f'{label}: other-formula scenario runs {other}',
                             {'cost_of_equity_method': other} in calls and len(calls) == 5))

    # 9. Scenario keys and the other formula's numbers, end to end through
    #    the scenario runner (the DCF engine itself is stubbed out)
    for cfg, other_key in ((base, 'coe_market_return'), (mr, 'coe_equity_risk_premium')):
        analyzer = DCFAnalyzer(config=cfg)
        analyzer._run_scenario = lambda t, i, c, *a, overrides: {'dcf_calculations': _coe(c)}
        scen = analyzer._run_preset_scenarios('T', None, cfg, {}, None, '', '', 'C',
                                              {'dcf_calculations': {'risk_free_rate': 0.0493}})
        alt = scen[other_key]['dcf_calculations']
        results.append(check(f'{cfg.cost_of_equity_method} base -> scenario {other_key}',
                             set(scen) == {'bull_high_growth', 'bear', 'rate_shock_100bps', other_key, 'forward_guidance'}
                             and alt['cost_of_equity_method'] == other_key[4:]))

    custom = DCFAnalyzer(config=mr)
    captured = {}
    custom._run_scenario = lambda t, i, c, *a, overrides: captured.setdefault('cfg', c) and {}
    custom.run_preset_scenarios = False
    custom.data_provider = SimpleNamespace(get_dcf_inputs=lambda t: SimpleNamespace(currency_conversion=None))
    custom.analyze('T', {'company_info': {}, 'financial_metrics': {}})
    results.append(check("analyzer's config method reaches base case",
                         captured['cfg'].cost_of_equity_method == COST_OF_EQUITY_MARKET_RETURN))

    print(f"\n{sum(results)}/{len(results)} passed")
    return all(results)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
