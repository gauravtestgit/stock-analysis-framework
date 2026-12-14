"""Checks the cost of debt (synthetic rating from interest coverage), the tax
shield, and market-value WACC weights. No network.

Run: python -m src.share_insights_v1.tests.test_cost_of_debt
"""
from types import SimpleNamespace

import numpy as np
import pandas as pd

from ..config.config import FinanceConfig
from ..implementations.calculators.dcf_calculator.cost_of_debt import (
    cost_of_debt, credit_rating, interest_coverage, marginal_tax_rate,
)
from ..implementations.calculators.dcf_calculator.wacc_calculator import WACCCalculator

CFG = FinanceConfig()


def _stmt(**rows):
    """Income statement, most recent year first, one column per year."""
    n = max(len(v) for v in rows.values())
    cols = pd.to_datetime([f'{2025 - i}-12-31' for i in range(n)])
    return pd.DataFrame({k: list(v) + [np.nan] * (n - len(v)) for k, v in rows.items()}, index=cols).T


def _inputs(stmt=None, total_debt=0.0, market_cap=1e9, de_pct=0, country=None, beta=1.0, rf=0.05):
    return SimpleNamespace(
        symbol='TEST', beta=beta, industry='software', sector='technology', market_cap=market_cap,
        debt_to_equity_pct=de_pct, total_debt=total_debt,
        income_statement=stmt if stmt is not None else pd.DataFrame(),
        risk_free_rate=rf, beta_price_history=None, country=country, risk_free_rate_source=None,
    )


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def close(a, b):
    return abs(a - b) < 1e-12


def main():
    results = []

    # 1. Rating table: Damodaran's bounds are "greater than", so a ratio exactly
    #    on a bound gets the lower rating
    for cov, rating, spread in ((100, 'AAA', .0040), (8.5, 'AA', .0055), (8.51, 'AAA', .0040),
                                (3.0, 'BBB', .0111), (2.0, 'B+', .0275), (2.01, 'BB', .0184),
                                (1.0, 'CCC', .0885), (0.2, 'D', .19), (-5, 'D', .19)):
        r = credit_rating(cov, CFG)
        results.append(check(f'coverage {cov} -> {rating} {spread:.2%}', r == (rating, spread), str(r)))
    results.append(check('no coverage -> default BB 1.84%', credit_rating(None, CFG) == ('BB', 0.0184)))
    results.append(check('table has 15 rows, bounds descending',
                         len(CFG.credit_spreads) == 15 and
                         all(a[0] > b[0] for a, b in zip(CFG.credit_spreads, CFG.credit_spreads[1:]))))

    # 2. Coverage is summed over the last 4 years, not the latest year alone
    #    (Air NZ's shape: one loss year after three covered years)
    air = _stmt(**{'Operating Income': [-192, 338, 408, 738, 5000], 'Interest Expense': [144, 149, 186, 164, 1]})
    cov, years = interest_coverage(air, 4)
    results.append(check('4-year summed coverage', close(cov, 1292 / 643) and years == 4, f'{cov:.3f}'))
    results.append(check('...rates BB, not D', credit_rating(cov, CFG)[0] == 'BB'))
    results.append(check('latest year alone would be D', credit_rating(-192 / 144, CFG)[0] == 'D'))

    # 3. Years missing either value are skipped
    gaps = _stmt(**{'Operating Income': [100, np.nan, 50], 'Interest Expense': [10, 20, np.nan]})
    cov, years = interest_coverage(gaps, 4)
    results.append(check('years with gaps skipped', close(cov, 10.0) and years == 1))

    # 4. Operating income is used before Yahoo's EBIT line (which includes
    #    non-operating gains); EBIT only when operating income is missing
    both = _stmt(**{'Operating Income': [-612], 'EBIT': [75], 'Interest Expense': [62]})
    results.append(check('operating income preferred over EBIT', close(interest_coverage(both, 4)[0], -612 / 62)))
    ebit_only = _stmt(**{'EBIT': [75], 'Interest Expense Non Operating': [62]})
    results.append(check('falls back to EBIT and non-operating interest', close(interest_coverage(ebit_only, 4)[0], 75 / 62)))

    # 5. No usable interest data -> default rating
    for label, stmt in (('no interest row', _stmt(**{'Operating Income': [100]})),
                        ('zero interest', _stmt(**{'Operating Income': [100], 'Interest Expense': [0]})),
                        ('empty statement', pd.DataFrame())):
        d = cost_of_debt(stmt, None, 0.05, CFG)
        results.append(check(f'{label} -> BB default', d.rating == 'BB' and d.interest_coverage is None))

    # 6. Tax shield
    profitable = _stmt(**{'Pretax Income': [-336, 189, 222, 574]})
    losses = _stmt(**{'Pretax Income': [14, -353, -297, -179]})
    results.append(check('4-year pretax profit, Australia -> 30%',
                         marginal_tax_rate(profitable, 'Australia', CFG) == (0.30, 'statutory:Australia')))
    results.append(check('one loss year inside a profitable window is still taxed',
                         marginal_tax_rate(profitable, 'New Zealand', CFG)[0] == 0.28))
    results.append(check('summed pretax loss -> 0%', marginal_tax_rate(losses, 'United States', CFG) == (0.0, 'loss_making')))
    results.append(check('unlisted country -> 21% default', marginal_tax_rate(profitable, 'Atlantis', CFG) == (0.21, 'default')))
    results.append(check('no pretax row -> country rate', marginal_tax_rate(pd.DataFrame(), 'United Kingdom', CFG)[0] == 0.25))

    # 7. Cost of debt = rf + spread, after tax
    aaa = _stmt(**{'Operating Income': [400, 380], 'Interest Expense': [10, 10], 'Pretax Income': [390, 370]})
    d = cost_of_debt(aaa, 'United States', 0.0493, CFG)
    results.append(check('AAA: 4.93% + 0.40% = 5.33%, after tax 4.21%',
                         d.rating == 'AAA' and close(d.pre_tax, 0.0533) and close(d.after_tax, 0.0533 * 0.79),
                         f'{d.pre_tax:.4%} / {d.after_tax:.4%}'))

    # 8. Market-value weights
    w = WACCCalculator(CFG)._debt_weight(_inputs(total_debt=94.479e9, market_cap=4921.3e9, de_pct=84.3))
    results.append(check('AAPL-like: market weight 1.9%, not book 45.7%',
                         abs(w[0] - 0.01883) < 1e-4 and w[1] == 'market', f'{w[0]:.4%}'))
    w = WACCCalculator(CFG)._debt_weight(_inputs(total_debt=5e9, market_cap=1e9, de_pct=0))
    results.append(check('negative book equity (no D/E) still counts the debt', close(w[0], 5 / 6) and w[1] == 'market'))
    w = WACCCalculator(CFG)._debt_weight(_inputs(total_debt=1e9, market_cap=0, de_pct=100))
    results.append(check('no market cap -> book fallback', close(w[0], 0.5) and w[1] == 'book'))
    w = WACCCalculator(CFG)._debt_weight(_inputs(total_debt=None, market_cap=None, de_pct=None))
    results.append(check('nothing known -> no debt', w == (0.0, 'none')))

    # 9. Full WACC: equity weight x cost of equity + debt weight x after-tax Kd
    stmt = _stmt(**{'Operating Income': [30, 30], 'Interest Expense': [10, 10], 'Pretax Income': [20, 20]})  # cov 3 -> BBB
    wd = WACCCalculator(CFG).calculate_wacc(_inputs(stmt, total_debt=1e9, market_cap=3e9, country='Australia', beta=1.2, rf=0.05))
    ke, kd = 0.05 + 1.2 * 0.055, (0.05 + 0.0111) * 0.70
    results.append(check('WACC = 75% x Ke + 25% x Kd(1-30%)', close(wd['wacc'], 0.75 * ke + 0.25 * kd) and
                         wd['credit_rating'] == 'BBB', f"{wd['wacc']:.4%}"))

    # 10. A rate shock moves the cost of debt too
    shocked = WACCCalculator(CFG.with_overrides(risk_free_rate_override=0.06)).calculate_wacc(
        _inputs(stmt, total_debt=1e9, market_cap=3e9, country='Australia', beta=1.2))
    results.append(check('rf +1% -> pre-tax Kd +1%', close(shocked['cost_of_debt'] - wd['cost_of_debt'], 0.01)))
    results.append(check('rf +1% -> WACC +0.75 + 0.25 x 0.7 points',
                         close(shocked['wacc'] - wd['wacc'], 0.75 * 0.01 + 0.25 * 0.01 * 0.70)))

    # 11. The floored rf feeds the cost of debt: live 3% -> 4% + spread
    floored = WACCCalculator(CFG).calculate_wacc(_inputs(stmt, total_debt=1e9, market_cap=3e9, rf=0.03))
    results.append(check('cost of debt uses floored rf', close(floored['cost_of_debt'], 0.04 + 0.0111)))

    print(f"\n{sum(results)}/{len(results)} passed")
    return all(results)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
