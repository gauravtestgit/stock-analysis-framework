"""Checks the price-based beta against cases with known answers. No network.

Run: python -m src.share_insights_v1.tests.test_beta_regression
"""
import numpy as np
import pandas as pd

from ..models.dcf_inputs import BenchmarkPriceHistory
from ..utils.beta_calculator import (
    BetaCalculator, regress_beta, MIN_WEEKLY_RETURNS, ADJUSTED_BETA_RAW_WEIGHT,
)


def _prices_from_weekly_returns(weekly_returns, start='2024-01-05'):
    """Daily business-day closes whose Friday-to-Friday returns are exactly
    `weekly_returns` (flat Monday-Thursday)."""
    fridays = pd.date_range(start, periods=len(weekly_returns) + 1, freq='W-FRI')
    weekly_close = pd.Series(100 * np.cumprod(np.r_[1.0, 1 + np.asarray(weekly_returns)]), index=fridays)
    days = pd.bdate_range(fridays[0], fridays[-1])
    return weekly_close.reindex(days).bfill()


def _calc(history, reported=None):
    return BetaCalculator('TEST', reported, industry='software', sector='technology', market_cap=1e9,
                          debt_to_equity_pct=0, net_income=None, price_history_loader=lambda: history)


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def main():
    rng = np.random.default_rng(42)
    results = []
    market_r = rng.normal(0.002, 0.02, 104)

    # 1. Stock moves exactly 2x the market: raw beta 2, R² 1
    r = regress_beta(_prices_from_weekly_returns(2 * market_r), _prices_from_weekly_returns(market_r))
    results.append(check('exact 2x market', abs(r.raw - 2.0) < 1e-9 and abs(r.r_squared - 1) < 1e-9 and r.weeks == 104,
                         f'raw={r.raw:.6f} r2={r.r_squared:.6f} weeks={r.weeks}'))
    exp_adj = ADJUSTED_BETA_RAW_WEIGHT * 2 + (1 - ADJUSTED_BETA_RAW_WEIGHT)
    results.append(check('adjusted = 0.67*raw + 0.33', abs(r.adjusted - exp_adj) < 1e-9, f'{r.adjusted:.4f}'))

    # 2. Noisy stock: matches an independent OLS fit (np.polyfit) to 1e-9
    stock_r = 1.4 * market_r + rng.normal(0, 0.02, 104)
    r = regress_beta(_prices_from_weekly_returns(stock_r), _prices_from_weekly_returns(market_r))
    slope = np.polyfit(market_r, stock_r, 1)[0]
    r2 = np.corrcoef(market_r, stock_r)[0, 1] ** 2
    results.append(check('matches np.polyfit OLS', abs(r.raw - slope) < 1e-9 and abs(r.r_squared - r2) < 1e-9,
                         f'raw={r.raw:.6f} polyfit={slope:.6f}'))

    # 3. Days only one series traded (holidays) don't shift the weekly alignment
    stock_p, market_p = _prices_from_weekly_returns(stock_r), _prices_from_weekly_returns(market_r)
    holidays = stock_p.index[[3, 40, 41, 200, 333]]  # none are Fridays
    holidays = [d for d in holidays if d.dayofweek != 4]
    r_h = regress_beta(stock_p.drop(holidays), market_p)
    results.append(check('mid-week holidays ignored', abs(r_h.raw - slope) < 1e-9, f'raw={r_h.raw:.6f}'))

    # 4. Too little history -> None
    short = MIN_WEEKLY_RETURNS - 1
    r = regress_beta(_prices_from_weekly_returns(stock_r[:short]), _prices_from_weekly_returns(market_r[:short]))
    results.append(check(f'{short} weeks rejected', r is None))
    r = regress_beta(_prices_from_weekly_returns(stock_r[:MIN_WEEKLY_RETURNS]), _prices_from_weekly_returns(market_r[:MIN_WEEKLY_RETURNS]))
    results.append(check(f'{MIN_WEEKLY_RETURNS} weeks accepted', r is not None and r.weeks == MIN_WEEKLY_RETURNS))

    # 5. Fallback chain
    good = BenchmarkPriceHistory(_prices_from_weekly_returns(2 * market_r), _prices_from_weekly_returns(market_r), '^IDX')
    c = _calc(good, reported=1.1)
    results.append(check('valid reported beta wins, history not loaded',
                         c.get_beta_with_fallbacks() == 1.1 and c.source == 'reported'))
    loaded = []
    c = BetaCalculator('T', 1.1, 'software', 'technology', 1e9, 0, None, price_history_loader=lambda: loaded.append(1))
    c.get_beta_with_fallbacks()
    results.append(check('loader not called when reported beta valid', loaded == []))

    c = _calc(good, reported=None)
    b = c.get_beta_with_fallbacks()
    results.append(check('no reported beta -> regression', c.source == 'price_regression' and abs(b - exp_adj) < 1e-9, f'{b:.4f}'))
    c = _calc(good, reported=3.4)
    results.append(check('reported beta > 3.0 -> regression', c.get_beta_with_fallbacks() == b and c.source == 'price_regression'))

    noise = BenchmarkPriceHistory(_prices_from_weekly_returns(rng.normal(0, 0.03, 104)), _prices_from_weekly_returns(market_r), '^IDX')
    c = _calc(noise)
    results.append(check('weak fit (R² < 0.1) -> industry average', c.get_beta_with_fallbacks() == 1.3 and c.source == 'industry_average'))
    c = _calc(None)
    results.append(check('no benchmark -> industry average', c.get_beta_with_fallbacks() == 1.3 and c.source == 'industry_average'))
    huge = BenchmarkPriceHistory(_prices_from_weekly_returns(5 * market_r), _prices_from_weekly_returns(market_r), '^IDX')
    c = _calc(huge)
    results.append(check('adjusted beta > 3.0 rejected', c.get_beta_with_fallbacks() == 1.3 and c.source == 'industry_average'))

    print(f"\n{sum(results)}/{len(results)} passed")
    return all(results)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
