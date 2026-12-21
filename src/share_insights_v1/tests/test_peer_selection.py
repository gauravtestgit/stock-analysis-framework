"""Checks how Comparable peers are chosen: industry first (screener, else
Yahoo's industry page for US stocks, else the sector's companies in the same
industry), one exchange listing per company, closest in size within limits,
topped up from the sector only when the industry is thin, and a median peer
value. No network.

Run: python -m src.share_insights_v1.tests.test_peer_selection
"""
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from ..implementations.analyzers.comparable_analyzer import ComparableAnalyzer
from ..implementations.data_providers import yahoo_peer_provider as ypp

Provider = ypp.YahooPeerProvider


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def q(symbol, name=None, cap=1e9, exchange='NMS', full='NasdaqGS'):
    return {'symbol': symbol, 'longName': name or symbol, 'exchange': exchange, 'fullExchangeName': full,
            'marketCap': cap}


def otc(symbol, name, cap=1e9):
    return q(symbol, name, cap, 'PNK', 'OTC Markets OTCPK')


def fake_screen(by_value):
    """yf.screen stand-in: quotes per (field, value), ignoring the size band."""
    def screen(query, **kwargs):
        ops = [op for op in query.operands if op.operator.upper() == 'EQ']
        field, value = next((o.operands[0], o.operands[1]) for o in ops if o.operands[0] != 'region')
        return {'quotes': by_value.get((field, value), [])}
    return screen


def main():
    r = []
    one = Provider._one_listing_per_company

    # 1. One exchange listing per company; OTC lines and the target's other listings dropped
    quotes = [q('AMZN', 'Amazon.com, Inc.', 2858e9), otc('BABAF', 'Alibaba Group Holding Limited', 207e9),
              q('BABA', 'Alibaba Group Holding Limited', 208e9), otc('PROSF', 'Prosus N.V.', 72e9),
              q('DASH', 'DoorDash, Inc.', 75e9), q('GOOG', 'Alphabet Inc.'), q('GOOGL', 'Alphabet Inc.')]
    symbols = [s for s, _ in one(quotes, 'AMZN')]
    r.append(check('OTC lines dropped (BABAF, PROSF)', 'BABAF' not in symbols and 'PROSF' not in symbols, str(symbols)))
    r.append(check('exchange listing kept (BABA), target excluded', 'BABA' in symbols and 'AMZN' not in symbols))
    r.append(check('two exchange lines of one company -> first kept', symbols.count('GOOG') + symbols.count('GOOGL') == 1))
    r.append(check("target's other line excluded (GOOG for GOOGL)", 'GOOG' not in [s for s, _ in one(quotes, 'GOOGL')]))

    # 2. Closest in size: 5x band when it has 3+, else within 50x; ratio, not difference
    p = Provider()
    cands = [('HALF', 50.0), ('DOUBLE', 200.0), ('TRIPLE', 300.0), ('TENTH', 10.0), ('TINY', 1.0), ('NONE', None)]
    r.append(check('band has 3 -> only in-band peers', p._closest_in_size(cands, 100.0) == ['HALF', 'DOUBLE', 'TRIPLE']))
    r.append(check('half and double are equally close', p._closest_in_size([('A', 200.0), ('B', 50.0)], 100.0) == ['A', 'B']))
    thin = [('HALF', 50.0), ('TENTH', 10.0), ('TINY', 1.0), ('BIG', 4000.0)]
    r.append(check('thin band -> closest within 30x (TINY 100x and BIG 40x dropped)',
                   p._closest_in_size(thin, 100.0) == ['HALF', 'TENTH']))
    r.append(check('size unknown -> first five as given',
                   p._closest_in_size([(str(i), None) for i in range(7)], 0) == ['0', '1', '2', '3', '4']))

    # 3. Industry slugs for Yahoo's industry pages
    slug = Provider._industry_slug
    r.append(check('slug: Beverages - Non-Alcoholic', slug('Beverages - Non-Alcoholic') == 'beverages-non-alcoholic'))
    r.append(check('slug: Oil & Gas E&P', slug('Oil & Gas E&P') == 'oil-gas-e-p'))
    r.append(check('slug: Drug Manufacturers - Specialty & Generic',
                   slug('Drug Manufacturers - Specialty & Generic') == 'drug-manufacturers-specialty-generic'))

    # 4. yfinance's own value list is skipped: Yahoo accepts 'Oil & Gas Midstream'
    try:
        Provider._Query('eq', ['industry', 'Oil & Gas Midstream'])
        r.append(check("'Oil & Gas Midstream' query builds", True))
    except ValueError as e:
        r.append(check("'Oil & Gas Midstream' query builds", False, str(e)))

    # 5. Screener finds the industry: closest in size, no sector lookup
    screen = fake_screen({('industry', 'Oil & Gas Midstream'): [
        q('KMI', 'Kinder Morgan', 72e9), q('ENB', 'Enbridge', 120e9), q('WMB', 'Williams', 88e9),
        q('EPD', 'Enterprise Products', 80e9), q('ET', 'Energy Transfer', 66e9), q('AM', 'Antero Midstream', 10e9),
        otc('EBBNF', 'Enbridge', 120e9)]})
    with mock.patch.object(ypp.yf, 'screen', side_effect=screen) as s:
        peers = p._screen_peers('KMI', 'Energy', 'Oil & Gas Midstream', 72e9, 'us_market')
    r.append(check('midstream peers from the industry; AM (7x smaller) outside the band',
                   peers == ['ET', 'EPD', 'WMB', 'ENB'], str(peers)))
    r.append(check('no sector query when the industry is enough',
                   all('sector' not in str(c) for c in s.call_args_list)))

    # 6. Dashed US industry: screener returns nothing -> Yahoo's industry page
    top = pd.DataFrame({'name': ['The Coca-Cola Company', 'PepsiCo, Inc.', 'Monster Beverage', 'Keurig Dr Pepper',
                                 'Coca-Cola Consolidated', 'Celsius'],
                        'market weight': [0.525, 0.248, 0.113, 0.062, 0.0195, 0.0117]},
                       index=pd.Index(['KO', 'PEP', 'MNST', 'KDP', 'COKE', 'CELH'], name='symbol'))
    with mock.patch.object(ypp.yf, 'screen', side_effect=fake_screen({})), \
         mock.patch.object(ypp.yf, 'Industry', return_value=SimpleNamespace(top_companies=top)) as ind:
        peers = p._screen_peers('KO', 'Consumer Defensive', 'Beverages - Non-Alcoholic', 402e9, 'us_market')
    r.append(check('KO peers from the industry page', peers[:3] == ['PEP', 'MNST', 'KDP'] and 'KO' not in peers,
                   str(peers)))
    r.append(check('industry page looked up by slug', ind.call_args[0][0] == 'beverages-non-alcoholic'))
    with mock.patch.object(ypp.yf, 'Industry', return_value=SimpleNamespace(top_companies=top)):
        cands = {c['symbol']: c['marketCap'] for c in p._industry_page('Beverages - Non-Alcoholic', 'KO', 402e9)}
    r.append(check('peer size from market weight (PEP = 402B x 0.248/0.525)',
                   abs(cands['PEP'] - 402e9 * 0.248 / 0.525) < 1e3, f"{cands['PEP'] / 1e9:.0f}B"))

    # 7. Dashed non-US industry: the sector's companies whose industry matches
    sector_quotes = [q('CBA.AX', 'Commonwealth Bank', 264e9), q('WBC.AX', 'Westpac', 113e9),
                     q('NAB.AX', 'NAB', 109e9), q('ANZ.AX', 'ANZ', 112e9), q('MQG.AX', 'Macquarie', 80e9),
                     q('QBE.AX', 'QBE', 30e9)]
    industries = {'CBA.AX': 'Banks - Diversified', 'WBC.AX': 'Banks - Diversified', 'NAB.AX': 'Banks - Diversified',
                  'ANZ.AX': 'Banks - Diversified', 'MQG.AX': 'Capital Markets', 'QBE.AX': 'Insurance - Diversified'}
    with mock.patch.object(ypp.yf, 'screen', side_effect=fake_screen({('sector', 'Financial Services'): sector_quotes})), \
         mock.patch.object(ypp.yf, 'Ticker', side_effect=lambda t: SimpleNamespace(info={'industry': industries[t]})), \
         mock.patch.object(ypp.yf, 'Industry') as ind:
        peers = p._screen_peers('CBA.AX', 'Financial Services', 'Banks - Diversified', 264e9, 'au_market')
    r.append(check('CBA.AX peers are the other banks', sorted(peers) == ['ANZ.AX', 'NAB.AX', 'WBC.AX'], str(peers)))
    r.append(check('no US industry page for an ASX stock', not ind.called))

    # 8. Thin industry: topped up from the sector to MIN_PEERS, industry peers first
    screen = fake_screen({('industry', 'Consumer Electronics'): [q('AAPL', 'Apple', 4900e9), q('SONY', 'Sony', 148e9),
                                                                q('SONO', 'Sonos', 2e9)],
                          ('sector', 'Technology'): [q('AAPL', 'Apple', 4900e9), q('NVDA', 'NVIDIA', 3389e9),
                                                     q('MSFT', 'Microsoft', 3358e9), q('AVGO', 'Broadcom', 1871e9),
                                                     q('SONY', 'Sony', 148e9)]})
    with mock.patch.object(ypp.yf, 'screen', side_effect=screen):
        peers = p._screen_peers('AAPL', 'Technology', 'Consumer Electronics', 4900e9, 'us_market')
    r.append(check('thin industry: SONY (33x) and SONO dropped, sector peers closest in size',
                   peers == ['NVDA', 'MSFT', 'AVGO'], str(peers)))
    screen = fake_screen({('industry', 'Consumer Electronics'): [q('AAPL', 'Apple', 4900e9), q('SONY', 'Sony', 400e9)],
                          ('sector', 'Technology'): [q('NVDA', 'NVIDIA', 3389e9), q('MSFT', 'Microsoft', 3358e9),
                                                     q('SONY', 'Sony', 400e9)]})
    with mock.patch.object(ypp.yf, 'screen', side_effect=screen):
        peers = p._screen_peers('AAPL', 'Technology', 'Consumer Electronics', 4900e9, 'us_market')
    r.append(check('thin industry: industry peer first, topped up to 3 from sector',
                   peers == ['SONY', 'NVDA', 'MSFT'], str(peers)))

    # 9. Nothing anywhere -> static table
    with mock.patch.object(ypp.yf, 'screen', side_effect=fake_screen({})), \
         mock.patch.object(ypp.yf, 'Industry', side_effect=Exception('down')):
        peers = p.get_industry_peers('NVDA', 'Technology', 'Semiconductors', 3389e9, 'us_market')
    r.append(check('no live peers -> static table', peers == ['AMD', 'INTC', 'QCOM', 'AVGO'], str(peers)))

    # 10. Peer value is the median: one outlier doesn't move it
    avg = ComparableAnalyzer()._average_peer_metrics({
        'A': {'ev_ebitda': 9.6}, 'B': {'ev_ebitda': 3.6}, 'C': {'ev_ebitda': 42.2},
        'D': {'ev_ebitda': 21.0}, 'E': {'ev_ebitda': 149.6}})
    r.append(check('median EV/EBITDA ignores the 150x holding company', abs(avg['ev_ebitda'] - 21.0) < 1e-9,
                   f"{avg['ev_ebitda']}"))
    avg = ComparableAnalyzer()._average_peer_metrics({'A': {'pe_ratio': 10.0}, 'B': {'pe_ratio': 20.0}})
    r.append(check('two peers -> their mean', abs(avg['pe_ratio'] - 15.0) < 1e-9))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
