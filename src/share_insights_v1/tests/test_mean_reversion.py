"""Checks the mean-reversion bands (utils/mean_reversion.py), the technical
analyzer's use of the provider's five-year history, and the provider's
one-year slice. No network.

Run: python -m src.share_insights_v1.tests.test_mean_reversion
"""
from unittest import mock

import numpy as np
import pandas as pd

from ..implementations.analyzers.technical_analyzer import TechnicalAnalyzer
from ..implementations.data_providers import yahoo_provider
from ..utils import mean_reversion as mr


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def _dates(n, tz=None):
    return pd.bdate_range(end='2026-12-24', periods=n, tz=tz)


def _reverting(n=1260, seed=1):
    """Steady 8%/yr trend with an AR(1) wobble around it (half-life ~10 days)."""
    rng = np.random.default_rng(seed)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = 0.93 * x[i - 1] + rng.normal(0, 0.02)
    trend = np.log(100) + np.arange(n) * 0.08 / 252
    return pd.Series(np.exp(trend + x), index=_dates(n))


def _random_walk(n=1260, seed=2):
    rng = np.random.default_rng(seed)
    return pd.Series(100 * np.exp(np.cumsum(rng.normal(0.0003, 0.02, n))), index=_dates(n))


def _ohlcv(close):
    return pd.DataFrame({'Open': close, 'High': close * 1.01, 'Low': close * 0.99,
                         'Close': close, 'Volume': 1e6}, index=close.index)


def main():
    r = []

    rev = mr.analyze_mean_reversion(_reverting())
    r.append(check('reverting series: no error', 'error' not in rev, rev.get('error', '')))
    r.append(check('reverting series: short half-life', rev['half_life_days'] is not None
                   and rev['half_life_days'] < 30, f"{rev['half_life_days']}"))
    r.append(check('reverting series: strong record', rev['verdict'] == 'Strong',
                   f"{rev['verdict']} {rev['episodes']['reverted']}/{rev['episodes']['total']}"))
    r.append(check('episodes add up by side', rev['episodes']['below']['count'] + rev['episodes']['above']['count']
                   == rev['episodes']['total']))
    r.append(check('typical distance above zero for an uptrend', rev['typical_distance_pct'] > 0))
    b = rev['bands']
    r.append(check('bands ordered', b['lower_2'] < b['lower_1'] < rev['typical_price'] < b['upper_1'] < b['upper_2']))
    z_back = (np.log(rev['current_price'] / rev['mean_price']) - np.log(1 + rev['typical_distance_pct'])) / rev['sigma_pct']
    r.append(check('z-score matches distance', abs(z_back - rev['z_score']) < 1e-9))

    chart = rev['chart']
    lengths = {len(chart[k]) for k in ('dates', 'close', 'mean', 'upper_2', 'upper_1', 'lower_1', 'lower_2')}
    r.append(check('chart is weekly and aligned', len(lengths) == 1 and 180 < lengths.pop() < 230))
    r.append(check('chart bands ordered', all(lo2 < lo1 < up1 < up2 for lo2, lo1, up1, up2 in
                   zip(chart['lower_2'], chart['lower_1'], chart['upper_1'], chart['upper_2']))))

    walk = mr.analyze_mean_reversion(_random_walk())
    r.append(check('random walk: slower than the reverting series',
                   walk['half_life_days'] is None or walk['half_life_days'] > 2 * rev['half_life_days'],
                   f"{walk['half_life_days']}"))
    r.append(check('random walk: weaker record', (walk['episodes']['reversion_rate'] or 0)
                   < rev['episodes']['reversion_rate']))

    short = mr.analyze_mean_reversion(_reverting(400))
    r.append(check('short history: error, not a guess', 'error' in short and 'years of prices' in short['error']))
    r.append(check('no history: error', 'error' in mr.analyze_mean_reversion(None)))
    flat = pd.Series(50.0, index=_dates(600))
    r.append(check('flat price: error', 'error' in mr.analyze_mean_reversion(flat)))

    tz = _reverting()
    tz.index = tz.index.tz_localize('America/New_York')
    r.append(check('timezone-aware index handled', 'error' not in mr.analyze_mean_reversion(tz)))
    gappy = _reverting().copy()
    gappy.iloc[::50] = np.nan
    r.append(check('missing closes skipped', 'error' not in mr.analyze_mean_reversion(gappy)))

    # An episode can't be counted while its window is still open
    z = pd.Series([0, 0, 2.0, 1.8, 1.7], index=_dates(5))
    r.append(check('open episode left out', mr._episodes(z, pd.Series(1.0, index=z.index)) == []))
    z = pd.Series([0, -2.0, -1.0, 0.2, 0, 0], index=_dates(6))
    ep = mr._episodes(z, pd.Series([10, 8, 9, 10, 10, 10.0], index=z.index))
    r.append(check('closed episode counted', len(ep) == 1 and ep[0]['reverted'] and ep[0]['days'] == 2
                   and ep[0]['side'] == 'below', f"{ep}"))
    r.append(check('verdict needs enough episodes', mr._verdict(4, 1.0) == 'Not enough episodes'
                   and mr._verdict(5, 0.8) == 'Strong' and mr._verdict(5, 0.6) == 'Moderate'
                   and mr._verdict(5, 0.2) == 'Weak'))

    # Technical analyzer: five years when sent, one year otherwise
    long_close = _reverting()
    long_hist = _ohlcv(long_close)
    one_year = long_hist.tail(252)
    ta = TechnicalAnalyzer()
    res = ta.analyze('TEST', {'price_data': {'price_history': one_year, 'long_price_history': long_hist},
                              'financial_metrics': {}})
    r.append(check('analyzer: uses the long history', res.get('mean_reversion', {}).get('years', 0) > 4,
                   f"{res.get('error') or res.get('mean_reversion', {}).get('years')}"))
    r.append(check('analyzer: 52-week range still one year', abs(res['high_52w'] - one_year['High'].max()) < 1e-9))
    res = ta.analyze('TEST', {'price_data': {'price_history': one_year}, 'financial_metrics': {}})
    r.append(check('analyzer: one year only gives an error entry, not a failure',
                   'error' not in res and 'error' in res['mean_reversion']))
    with mock.patch('src.share_insights_v1.implementations.analyzers.technical_analyzer.analyze_mean_reversion',
                    side_effect=ValueError('boom')):
        res = ta.analyze('TEST', {'price_data': {'price_history': one_year, 'long_price_history': long_hist},
                                  'financial_metrics': {}})
    r.append(check('analyzer: a mean-reversion failure is contained',
                   'error' not in res and res['mean_reversion'] == {'error': 'boom'}))

    # Provider: one five-year fetch, last year passed on as price_history
    ticker = mock.MagicMock()
    ticker.history.side_effect = lambda **kw: long_hist if kw.get('period') == yahoo_provider.LONG_PRICE_HISTORY \
        else long_hist.tail(20)
    with mock.patch.object(yahoo_provider.yf, 'Ticker', return_value=ticker):
        pdata = yahoo_provider.YahooFinanceProvider.get_price_data(mock.MagicMock(), 'TEST')
    ph, lh = pdata.get('price_history'), pdata.get('long_price_history')
    r.append(check('provider: long history passed on', lh is not None and len(lh) == len(long_hist), f"{pdata.get('error', '')}"))
    span = (ph.index[-1] - ph.index[0]).days if ph is not None else 0
    r.append(check('provider: price_history is the last year', 355 <= span <= 366 and ph.index[-1] == long_hist.index[-1],
                   f"{span} days"))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
