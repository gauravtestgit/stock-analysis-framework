"""Checks that peer multiples used by the Comparable analysis are in one
currency (foreign reporters' EV/EBITDA, P/S and P/B are recalculated), and
that the screener keeps one listing per company. No network.

Run: python -m src.share_insights_v1.tests.test_peer_currency
"""
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from ..implementations.data_providers import yahoo_peer_provider as ypp
from ..implementations.data_providers.yahoo_provider import YahooFinanceProvider


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def close(a, b, tol=1e-6):
    return a is not None and b is not None and abs(a - b) <= tol * max(1.0, abs(b))


CNY_USD = 1 / 7.1

# BABA as Yahoo gives it: USD market cap over CNY figures
BABA = {
    'longName': 'Alibaba Group Holding Limited', 'financialCurrency': 'CNY', 'currency': 'USD',
    'trailingPE': 12.4, 'enterpriseToEbitda': 0.81, 'priceToSalesTrailing12Months': 0.19, 'priceToBook': 1.14,
    'marketCap': 208e9, 'totalRevenue': 1000e9, 'ebitda': 180e9, 'totalDebt': 250e9, 'totalCash': 400e9,
    'returnOnEquity': 0.1, 'revenueGrowth': 0.05, 'profitMargins': 0.12,
}
DASH = {
    'longName': 'DoorDash, Inc.', 'financialCurrency': 'USD', 'currency': 'USD',
    'trailingPE': 70.6, 'enterpriseToEbitda': 42.2, 'priceToSalesTrailing12Months': 4.39, 'priceToBook': 6.98,
    'marketCap': 75e9,
}
PENCE = dict(BABA, longName='London Co', financialCurrency='GBP', currency='GBp')
NO_RATE = dict(BABA, longName='Nowhere Co', financialCurrency='XXX', currency='USD')
INFOS = {'BABA': BABA, 'DASH': DASH, 'LON.L': PENCE, 'NORATE': NO_RATE}


def _provider(book_equity=1100e9):
    """Peer provider with yfinance and exchange rates stubbed out."""
    provider = ypp.YahooPeerProvider()
    fx = YahooFinanceProvider()
    rates = {('CNY', 'USD'): CNY_USD}
    fx._get_exchange_rate = lambda a, b: (rates.get((a, b)), '2026-12-21')
    fx._get_book_equity = lambda stock, ticker, rate=None: (
        pd.Series([book_equity * (rate or 1)]) if book_equity is not None else None)
    provider._fx_provider = fx
    return provider


def _metrics(provider, tickers):
    with mock.patch.object(ypp.yf, 'Ticker', side_effect=lambda t: SimpleNamespace(info=INFOS[t])):
        return provider.get_peer_metrics(tickers)


def _quote(symbol, name, exchange='NMS', full='NasdaqGS', cap=1e9):
    return {'symbol': symbol, 'longName': name, 'exchange': exchange, 'fullExchangeName': full, 'marketCap': cap}


def main():
    r = []

    # 1. Foreign reporter: EV/EBITDA, P/S, P/B recalculated in USD; P/E kept
    m = _metrics(_provider(), ['BABA', 'DASH'])
    baba, dash = m['BABA'], m['DASH']
    r.append(check('BABA P/S = USD cap / (CNY revenue x rate)', close(baba['price_to_sales'], 208e9 / (1000e9 * CNY_USD)),
                   f"{baba['price_to_sales']:.2f} (Yahoo 0.19)"))
    ev = 208e9 + (250e9 - 400e9) * CNY_USD
    r.append(check('BABA EV/EBITDA recalculated', close(baba['ev_ebitda'], ev / (180e9 * CNY_USD)),
                   f"{baba['ev_ebitda']:.2f} (Yahoo 0.81)"))
    r.append(check('BABA P/B from converted book equity', close(baba['price_to_book'], 208e9 / (1100e9 * CNY_USD)),
                   f"{baba['price_to_book']:.2f}"))
    r.append(check('BABA P/E unchanged (EPS already in USD)', baba['pe_ratio'] == 12.4))
    r.append(check('BABA records the conversion', baba['currency_conversion']['from_currency'] == 'CNY'
                   and close(baba['currency_conversion']['rate'], CNY_USD)))
    r.append(check('BABA ratios that need no currency unchanged', baba['roe'] == 0.1 and baba['profit_margin'] == 0.12))

    # 2. Same-currency peer untouched
    r.append(check('DASH (USD/USD) untouched', dash['ev_ebitda'] == 42.2 and dash['price_to_sales'] == 4.39
                   and dash['price_to_book'] == 6.98 and 'currency_conversion' not in dash))

    # 3. Can't convert: only P/E kept
    m = _metrics(_provider(), ['LON.L', 'NORATE'])
    for t in ('LON.L', 'NORATE'):
        p = m[t]
        r.append(check(f'{t}: no conversion -> only P/E kept', p['pe_ratio'] == 12.4 and p['ev_ebitda'] is None
                       and p['price_to_sales'] is None and p['price_to_book'] is None))

    # 4. No or negative book equity: no P/B, other ratios still converted
    m = _metrics(_provider(book_equity=None), ['BABA'])
    r.append(check('no balance sheet -> no P/B', m['BABA']['price_to_book'] is None and m['BABA']['price_to_sales'] > 1))
    m = _metrics(_provider(book_equity=-5e9), ['BABA'])
    r.append(check('negative book equity -> no P/B', m['BABA']['price_to_book'] is None))

    # 5. One listing per company: exchange listing kept over OTC
    one = ypp.YahooPeerProvider._one_listing_per_company
    quotes = [
        _quote('AMZN', 'Amazon.com, Inc.', cap=2858e9),
        _quote('BABAF', 'Alibaba Group Holding Limited', 'PNK', 'OTC Markets OTCPK', 207e9),
        _quote('BABA', 'Alibaba Group Holding Limited', 'NYQ', 'NYSE', 208e9),
        _quote('PROSF', 'Prosus N.V.', 'PNK', 'OTC Markets OTCPK', 72.5e9),
        _quote('PROSY', 'Prosus N.V.', 'PNK', 'OTC Markets OTCPK', 72.1e9),
        _quote('DASH', 'DoorDash, Inc.', cap=75e9),
    ]
    symbols = [s for s, _ in one(quotes, 'AMZN')]
    r.append(check('BABA kept, BABAF dropped', 'BABA' in symbols and 'BABAF' not in symbols, str(symbols)))
    r.append(check('two OTC lines -> first kept', symbols.count('PROSF') + symbols.count('PROSY') == 1))
    r.append(check('target excluded', 'AMZN' not in symbols))
    r.append(check('other peers kept', 'DASH' in symbols and len(symbols) == 3))
    symbols = [s for s, _ in one(quotes, 'BABA')]
    r.append(check("target's other listing (BABAF for BABA) excluded", 'BABAF' not in symbols and 'BABA' not in symbols))

    # 6. Screener returns one listing per company, closest in size first
    provider = ypp.YahooPeerProvider()
    with mock.patch.object(ypp.yf, 'screen', return_value={'quotes': quotes}):
        peers = provider._screen_peers('AMZN', 'Consumer Cyclical', 'Internet Retail', 2858e9, 'us_market')
    r.append(check('screener peers deduplicated', 'BABAF' not in peers and 'BABA' in peers, str(peers)))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
