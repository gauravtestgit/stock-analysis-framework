"""Checks the P/E history (utils/pe_history.py), the provider's EPS from
statements (currency, ADR share scaling, trailing step) and the Comparable
analyzer's display-only use of it. No network.

Run: python -m src.share_insights_v1.tests.test_pe_history
"""
from unittest import mock

import numpy as np
import pandas as pd

from ..implementations.analyzers.comparable_analyzer import ComparableAnalyzer
from ..implementations.data_providers import yahoo_provider
from ..utils import pe_history as ph

YEARS = pd.to_datetime(['2025-12-31', '2024-12-31', '2023-12-31', '2022-12-31'])


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def close_to(a, b, tol=1e-6):
    return a is not None and b is not None and abs(a - b) <= tol * max(1.0, abs(b))


def _prices(start='2021-12-24', end='2026-12-24', value=100.0, tz=None):
    idx = pd.bdate_range(start, end, tz=tz)
    return pd.Series(value, index=idx, dtype=float)


def _points(eps_by_year):
    return [{'fiscal_year_end': d, 'eps': e, 'basis': 'annual'} for d, e in eps_by_year]


def main():
    r = []

    # EPS from statements
    ni = pd.Series([400.0, 300.0, 200.0, np.nan], index=YEARS)
    shares = pd.Series([100.0, 100.0, 100.0, 100.0], index=YEARS)
    pts = ph.annual_eps(ni, shares)
    r.append(check('eps: years with both figures, oldest first',
                   [p['fiscal_year_end'] for p in pts] == ['2023-12-31', '2024-12-31', '2025-12-31']
                   and [p['eps'] for p in pts] == [2.0, 3.0, 4.0]))
    pts = ph.annual_eps(ni, shares, rate=0.5, share_scale=0.5)
    r.append(check('eps: converted and per traded unit', [p['eps'] for p in pts] == [2.0, 3.0, 4.0]))
    r.append(check('eps: missing rows give nothing', ph.annual_eps(None, shares) == []))

    # Trailing step
    base = _points([('2024-12-31', 3.0), ('2025-12-31', 4.0)])
    t = ph.with_trailing_eps(base, pd.Timestamp('2026-09-30'), 5.0)
    r.append(check('ttm: added after the latest year', t[-1] == {'fiscal_year_end': '2026-09-30', 'eps': 5.0, 'basis': 'ttm'}
                   and len(t) == 3))
    t = ph.with_trailing_eps(base, pd.Timestamp('2025-12-27'), 4.2)
    r.append(check('ttm: replaces a year ending within days', len(t) == 2 and t[-1]['basis'] == 'ttm'
                   and t[-1]['eps'] == 4.2))
    r.append(check('ttm: older than the latest year ignored',
                   ph.with_trailing_eps(base, pd.Timestamp('2025-06-30'), 9.0) == base))
    r.append(check('ttm: none available', ph.with_trailing_eps(base, None, None) == base))

    # Weekly P/E
    eps_pts = _points([('2022-12-31', 2.0), ('2023-12-31', 4.0), ('2024-12-31', 5.0), ('2025-12-31', 10.0)])
    res = ph.build_pe_history(_prices(), eps_pts)
    pe = [v for v in res['chart']['pe'] if v is not None]
    r.append(check('pe: starts at the first fiscal year end', res['chart']['dates'][0] >= '2022-12-31'))
    r.append(check('pe: steps with each year', set(pe) == {50.0, 25.0, 20.0, 10.0}, f"{sorted(set(pe))}"))
    r.append(check('pe: today uses the latest EPS', close_to(res['current_pe'], 10.0)))
    r.append(check('pe: percentile of today', close_to(res['current_percentile'], 0.0)
                   and ph.percentile_label(res['current_percentile']) == 'cheap vs its own history'))
    r.append(check('pe: price at median P/E', close_to(res['price_at_median_pe'], 10.0 * res['median_pe'])))
    r.append(check('pe: range ordered', res['min_pe'] <= res['p10_pe'] <= res['median_pe'] <= res['p90_pe'] <= res['max_pe']))
    r.append(check('pe: years shown', 3.8 <= res['years'] <= 4.1, f"{res['years']}"))

    loss = ph.build_pe_history(_prices(), _points([('2022-12-31', -1.0), ('2023-12-31', 0.5),
                                                   ('2024-12-31', 4.0), ('2025-12-31', 5.0)]))
    r.append(check('pe: loss and near-zero years left out', loss['loss_weeks'] > 50
                   and loss['excluded_weeks'] > 100 and loss['max_pe'] <= ph.MAX_MEANINGFUL_PE,
                   f"{loss['loss_weeks']} {loss['excluded_weeks']} {loss.get('max_pe')}"))
    r.append(check('pe: loss weeks are gaps in the chart', None in loss['chart']['pe']))
    now_loss = ph.build_pe_history(_prices(), _points([('2022-12-31', 2.0), ('2023-12-31', 4.0),
                                                       ('2024-12-31', 5.0), ('2025-12-31', -1.0)]))
    r.append(check('pe: loss today, no percentile or price', now_loss['current_pe'] is None
                   and now_loss['current_percentile'] is None and now_loss['price_at_median_pe'] is None))
    r.append(check('pe: under two years of usable weeks is an error',
                   'error' in ph.build_pe_history(_prices(), _points([('2026-06-30', 4.0)]))))
    r.append(check('pe: no EPS is an error', 'error' in ph.build_pe_history(_prices(), [])))
    r.append(check('pe: no prices is an error', 'error' in ph.build_pe_history(None, eps_pts)))
    r.append(check('pe: timezone-aware prices', 'error' not in ph.build_pe_history(
        _prices(tz='America/New_York'), eps_pts)))

    # Provider: ADR scaling, conversion, trailing step
    scale = yahoo_provider.YahooFinanceProvider._traded_units_per_share
    bs_shares = pd.Series([600.0, 610.0], index=YEARS[:2])
    r.append(check('units: ADR of 6 shares', close_to(scale({'marketCap': 1000.0, 'currentPrice': 10.0}, bs_shares), 100 / 600)))
    r.append(check('units: ordinary stock left alone', scale({'marketCap': 5700.0, 'currentPrice': 10.0}, bs_shares) == 1.0))
    r.append(check('units: A-share balance sheet (BRK-B)', close_to(scale({'marketCap': 9e6, 'currentPrice': 10.0},
                                                                            bs_shares), 9e5 / 600)))
    r.append(check('units: nothing to compare', scale({}, bs_shares) == 1.0 and scale({'marketCap': 1.0}, None) == 1.0))

    def provider_for(info, ni_row='Net Income Common Stockholders'):
        stock = mock.MagicMock()
        stock.info = info
        stock.income_stmt = pd.DataFrame([[4e9, 3e9, 2e9, 1e9]], index=[ni_row], columns=YEARS)
        stock.balance_sheet = pd.DataFrame([[1e9, 1e9, 1e9, 1e9]], index=['Ordinary Shares Number'], columns=YEARS)
        stock.history.return_value = pd.DataFrame({'Close': _prices(value=40.0)})
        prov = yahoo_provider.YahooFinanceProvider.__new__(yahoo_provider.YahooFinanceProvider)
        return stock, prov

    info = {'currency': 'USD', 'financialCurrency': 'USD', 'marketCap': 40e9, 'currentPrice': 40.0,
            'trailingEps': 4.4, 'mostRecentQuarter': int(pd.Timestamp('2026-09-30').timestamp())}
    stock, prov = provider_for(info)
    with mock.patch.object(yahoo_provider.yf, 'Ticker', return_value=stock):
        out = prov.get_pe_history('TEST')
    r.append(check('provider: annual EPS then trailing', [p['eps'] for p in out['eps_points']] == [1.0, 2.0, 3.0, 4.0, 4.4]
                   and out['eps_points'][-1]['basis'] == 'ttm', f"{out.get('error', '')}"))
    r.append(check('provider: today matches trailing P/E', close_to(out['current_pe'], 40 / 4.4)))

    conv = dict(info, financialCurrency='JPY', marketCap=40e9 / 5, trailingEps=None)
    stock, prov = provider_for(conv, ni_row='Net Income')
    with mock.patch.object(yahoo_provider.yf, 'Ticker', return_value=stock), \
            mock.patch.object(yahoo_provider.YahooFinanceProvider, '_get_exchange_rate', return_value=(0.01, '2026-12-24')):
        out = prov.get_pe_history('TEST')
    r.append(check('provider: converted and per ADR (5 shares)', close_to(out['eps_points'][-1]['eps'], 4e9 * 0.01 / 2e8),
                   f"{out.get('error') or out['eps_points'][-1]}"))
    pence = dict(info, currency='GBp', financialCurrency='USD')
    stock, prov = provider_for(pence)
    with mock.patch.object(yahoo_provider.yf, 'Ticker', return_value=stock):
        out = prov.get_pe_history('TEST')
    r.append(check('provider: pence prices refused', 'error' in out and 'median_pe' not in out, out.get('error', '')))

    # Comparable: display only, off in batch, failures contained
    metrics = {'total_revenue': 10e9, 'net_income': 1e9, 'shares_outstanding': 1e9, 'current_price': 20.0,
               'book_value_per_share': 5.0, 'ebitda': 2e9, 'total_debt': 1e9, 'total_cash': 1e9}
    data = {'financial_metrics': metrics, 'company_info': {'sector': 'Technology', 'industry': 'Software'},
            'quality_grade': 'B', 'company_type': 'mature_profitable'}
    history = mock.MagicMock()
    history.get_pe_history.return_value = {'median_pe': 20.0, 'current_pe': 25.0}
    with_hist = ComparableAnalyzer(use_peer_comparison=False, history_provider=history).analyze('TEST', data)
    without = ComparableAnalyzer(use_peer_comparison=False, use_pe_history=False).analyze('TEST', data)
    r.append(check('comparable: history attached', with_hist.get('pe_history') == {'median_pe': 20.0, 'current_pe': 25.0}))
    r.append(check('comparable: value unchanged by it', with_hist['predicted_price'] == without['predicted_price']
                   and without['pe_history'] is None))
    history.get_pe_history.side_effect = RuntimeError('rate limited')
    failed = ComparableAnalyzer(use_peer_comparison=False, history_provider=history).analyze('TEST', data)
    r.append(check('comparable: failure contained', 'error' not in failed
                   and failed['pe_history'] == {'error': 'rate limited'}))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
