"""Checks that companies reporting in another currency than they trade in are
converted once, in the data provider, and nobody else is touched. No network.

Run: python -m src.share_insights_v1.tests.test_currency_conversion
"""
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from ..dashboard.dcf_workings import build_workings
from ..implementations.analyzers.comparable_analyzer import ComparableAnalyzer
from ..implementations.analyzers.dcf_analyzer import DCFAnalyzer
from ..implementations.analyzers.startup_analyzer import StartupAnalyzer
from ..implementations.data_providers import yahoo_provider
from ..implementations.data_providers.yahoo_provider import YahooFinanceProvider
from ..utils.currency import conversion_caption, convert_statement, unconverted_reason
from .test_attention_list import _orchestrate

RATE = 0.01
YEARS = pd.to_datetime(['2026-03-31', '2025-03-31', '2024-03-31'])


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return bool(ok)


def close(a, b, tol=1e-9):
    return a is not None and abs(a - b) <= tol * max(1, abs(b))


def _frame(rows):
    return pd.DataFrame(rows, index=YEARS).T


def _stock(**info):
    """A company with 1,000 of market cap (trading currency) and statements
    100 times larger in the reporting currency."""
    base = dict(symbol='TEST', currency='USD', financialCurrency='JPY', currentPrice=10.0, previousClose=10.0,
                sharesOutstanding=100, impliedSharesOutstanding=100, marketCap=1000.0, totalDebt=20000.0,
                totalCash=10000.0, totalRevenue=200000.0, netIncomeToCommon=8000.0, ebitda=15000.0, beta=1.0,
                enterpriseToEbitda=0.7, priceToSalesTrailing12Months=0.005, bookValue=99.0, trailingEps=0.8,
                sector='Technology', industry='Consumer Electronics', profitMargins=0.04, totalCashPerShare=100.0)
    base.update(info)
    return SimpleNamespace(
        info=base, dividends=pd.Series(dtype=float),
        income_stmt=_frame({'Total Revenue': [200000, 190000, 180000], 'Net Income': [8000, 7500, 7000],
                            'Normalized EBITDA': [15000, 14000, 13000], 'EBITDA': [15000, 14000, 13000],
                            'Tax Rate For Calcs': [.25, .25, .25], 'Diluted Average Shares': [100, 100, 100]}),
        quarterly_income_stmt=pd.DataFrame(), quarterly_cashflow=pd.DataFrame(),
        quarterly_financials=pd.DataFrame(), financials=pd.DataFrame(),
        cashflow=_frame({'Free Cash Flow': [6000, 5800, 5600]}),
        balance_sheet=_frame({'Common Stock Equity': [50000, 48000, 46000], 'Total Assets': [150000, 1, 1]}),
        revenue_estimate=pd.DataFrame({'avg': [210000.], 'growth': [.05], 'numberOfAnalysts': [5]}, index=['+1y']),
        earnings_estimate=pd.DataFrame({'avg': [90.], 'growth': [.06], 'numberOfAnalysts': [5]}, index=['+1y']),
        growth_estimates=None)


def _provider(stock, closes=None):
    """(metrics, dcf inputs, provider) with Yahoo replaced by `stock`."""
    provider = YahooFinanceProvider()
    provider._fx_cache = {}
    provider.get_close_history = mock.Mock(side_effect=lambda symbol, period: (closes or {}).get(symbol, pd.Series(dtype=float)))
    with mock.patch.object(yahoo_provider.yf, 'Ticker', return_value=stock), \
         mock.patch.object(provider, '_get_risk_free_rate', return_value=(0.045, 'test')):
        metrics, inputs = provider.get_financial_metrics('TEST'), provider.get_dcf_inputs('TEST')
        inputs.forward_estimates, inputs.book_equity_row  # lazy loaders
    return metrics, inputs, provider


def _data(metrics):
    return {'financial_metrics': metrics, 'company_info': {'sector': 'Technology', 'industry': 'Consumer Electronics'},
            'company_type': 'mature_profitable', 'quality_grade': 'B'}


def main():
    r = []
    fx = {'JPYUSD=X': pd.Series([0.02, RATE], index=pd.to_datetime(['2026-12-17', '2026-12-18']))}

    # 1. Statement helper
    src = _stock().income_stmt
    out = convert_statement(src, RATE)
    r.append(check('money rows converted', close(out.loc['Total Revenue'].iloc[0], 2000)))
    r.append(check('shares and tax rate left alone', out.loc['Diluted Average Shares'].iloc[0] == 100
                   and out.loc['Tax Rate For Calcs'].iloc[0] == .25))
    r.append(check('original not modified', src.loc['Total Revenue'].iloc[0] == 200000))
    r.append(check('no rate returns it unchanged', convert_statement(src, None) is src))

    # 2. Converted metrics
    m, i, provider = _provider(_stock(), fx)
    r.append(check('no error', 'error' not in m, str(m.get('error', ''))))
    for key, want in dict(total_revenue=2000, net_income=80, ebitda=150, total_debt=200, total_cash=100,
                          free_cash_flow=60, total_assets=1500, enterprise_value=1100, ps_ratio=0.5,
                          ev_ebitda_multiple=1100 / 150, book_value_per_share=5, pb_ratio=2,
                          cash_per_share=1).items():
        r.append(check(f'metrics {key}', close(m[key], want), str(m[key])))
    r.append(check('market cap, price and EPS untouched',
                   (m['market_cap'], m['current_price'], m['trailing_eps']) == (1000.0, 10.0, 0.8)))
    r.append(check('growth unaffected', close(m['yearly_revenue_growth'], 10000 / 190000)))
    statement = next(iter(m['revenue_data_statements']['annual_income_stmt'].values()))
    r.append(check('statements for the dashboard converted', close(statement['Total Revenue'], 2000)))
    r.append(check('conversion recorded', m['currency_conversion'] == {
        'from_currency': 'JPY', 'to_currency': 'USD', 'rate': RATE, 'as_of': '2026-12-18', 'problem': None}))
    r.append(check('rate fetched once for both calls', provider.get_close_history.call_count == 1))

    # 3. Converted DCF inputs
    r.append(check('DCF cash flow, EBITDA, debt, cash', close(i.fcf_row.iloc[0], 60) and close(i.ebitda_row.iloc[0], 150)
                   and close(i.total_debt, 200) and close(i.total_cash, 100)))
    r.append(check('DCF book equity', close(i.book_equity_row.iloc[0], 500)))
    r.append(check('DCF EV/EBITDA recalculated', close(i.ev_to_ebitda, 1100 / 150)))
    est = i.forward_estimates
    r.append(check('revenue estimate converted, EPS level dropped, growth kept',
                   close(est.revenue_next_year.average, 2100) and est.eps_next_year.average is None
                   and est.eps_next_year.growth == .06))

    # 4. Same value as a company that reported in USD all along
    usd = _stock(financialCurrency='USD', totalDebt=200., totalCash=100., totalRevenue=2000., netIncomeToCommon=80.,
                 ebitda=150., enterpriseToEbitda=1100 / 150, priceToSalesTrailing12Months=.5, bookValue=5.)
    for name in ('income_stmt', 'cashflow', 'balance_sheet'):
        setattr(usd, name, convert_statement(getattr(usd, name), RATE))
    m_usd, i_usd, p_usd = _provider(usd)
    r.append(check('same-currency stock: no conversion, no rate fetched', m_usd['currency_conversion'] is None
                   and i_usd.currency_conversion is None and p_usd.get_close_history.call_count == 0))
    def dcf(metrics, inputs):
        return DCFAnalyzer(run_preset_scenarios=False, data_provider=SimpleNamespace(
            get_dcf_inputs=lambda t: inputs)).analyze('TEST', _data(metrics))
    a, b = dcf(m, i), dcf(m_usd, i_usd)
    r.append(check('DCF matches USD twin', 'error' not in a and close(a['predicted_price'], b['predicted_price'], 1e-6),
                   f"{a.get('predicted_price')} {a.get('error', '')}"))
    comparable = ComparableAnalyzer(use_peer_comparison=False)
    ca, cb = comparable.analyze('TEST', _data(m)), comparable.analyze('TEST', _data(m_usd))
    r.append(check('Comparable matches USD twin', close(ca['predicted_price'], cb['predicted_price'], 1e-6)))
    r.append(check('workings mention the conversion', 'Reports in JPY' in build_workings(a)[0].note))
    r.append(check('workings silent without one', 'Reports in' not in (build_workings(b)[0].note or '')))

    # 5. Share counts: whole company for converted stocks only
    m_c, i_c, _ = _provider(_stock(impliedSharesOutstanding=400), fx)
    r.append(check('converted: implied share count', m_c['shares_outstanding'] == i_c.shares_outstanding == 400))
    m_s, i_s, _ = _provider(_stock(financialCurrency='USD', impliedSharesOutstanding=400))
    r.append(check('same currency: share count unchanged', m_s['shares_outstanding'] == i_s.shares_outstanding == 100))

    # 6. Rate lookup
    m_inv, _, _ = _provider(_stock(), {'USDJPY=X': pd.Series([100.], index=YEARS[:1])})
    r.append(check('falls back to the inverse pair', close(m_inv['currency_conversion']['rate'], .01)))
    provider.get_close_history = mock.Mock(side_effect=RuntimeError('down'))
    provider._fx_cache = {k: (v[0], v[1], 0) for k, v in provider._fx_cache.items()}
    r.append(check('failed refresh keeps the last rate', provider._get_exchange_rate('JPY', 'USD') == (RATE, '2026-12-18')))

    # 7. No rate, or prices in pence: an error, never a wrong-currency value
    for name, stock in (('no rate', _stock()), ('pence', _stock(currency='GBp', financialCurrency='GBP'))):
        m_x, i_x, _ = _provider(stock)
        for label, res in (('DCF', dcf(m_x, i_x)), ('Comparable', comparable.analyze('TEST', _data(m_x))),
                           ('Startup', StartupAnalyzer().analyze('TEST', _data(m_x)))):
            r.append(check(f'{name}: {label} returns an error', "couldn't be converted" in res.get('error', '')
                           and 'predicted_price' not in res))
        r.append(check(f'{name}: figures left as reported', m_x['total_revenue'] == 200000))
    r.append(check('messages', unconverted_reason(None) is None and unconverted_reason(m['currency_conversion']) is None
                   and conversion_caption(None) is None and conversion_caption(m_x['currency_conversion']) is None))

    # 8. The orchestrator warns when figures couldn't be converted
    metrics = {'current_price': 10.0, 'currency_conversion': m_x['currency_conversion']}
    with mock.patch('src.share_insights_v1.services.orchestration.analysis_orchestrator.unconverted_reason',
                    side_effect=lambda c: unconverted_reason(metrics['currency_conversion'])):
        r.append(check('attention note set', "couldn't be converted" in (_orchestrate('AAPL')['attention_note'] or '')))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
