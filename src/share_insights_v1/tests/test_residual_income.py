"""Checks the residual income valuation for banks, insurers and lenders:
routing, ROE / payout history, the valuation maths against closed forms, and
the analyzer's scenarios. No network.

Run: python -m src.share_insights_v1.tests.test_residual_income
"""
from unittest import mock

import numpy as np
import pandas as pd

from ..config.config import FinanceConfig, COST_OF_EQUITY_ERP
from ..models.company import CompanyType
from ..models.dcf_inputs import DCFInputs
from ..implementations.analyzers.dcf_analyzer import DCFAnalyzer
from ..implementations.calculators import residual_income as ri

ERP = dict(cost_of_equity_method=COST_OF_EQUITY_ERP)


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def close(a, b, tol=1e-9):
    return a is not None and b is not None and abs(a - b) < tol


def _series(values, year_ends):
    """Values most recent first, NaN for a missing year."""
    return pd.Series([np.nan if v is None else v for v in values], index=pd.to_datetime(year_ends))


YEARS = ['2025-12-31', '2024-12-31', '2023-12-31', '2022-12-31']


def _inputs(net_income=(15, 15, 15, 15), book=(100, 100, 100, 100), dividends=(-9, -9, -9, -9),
            sector='Financial Services', industry='Banks - Regional', symbol='BANK', ebitda=None,
            beta=1.0, rf=0.045, shares=10.0, buybacks=None):
    income = pd.DataFrame({'Net Income Common Stockholders': _series(net_income, YEARS[:len(net_income)])}).T
    return DCFInputs(
        symbol=symbol, fcf_row=None, ebitda_row=ebitda, income_statement=income,
        total_debt=0.0, total_cash=0.0, shares_outstanding=shares, previous_close=20.0,
        debt_to_equity_pct=0, ev_to_ebitda=None, beta=beta, sector=sector, industry=industry,
        market_cap=200.0, risk_free_rate=rf, country='United States',
        dividends_paid_row=_series(dividends, YEARS[:len(dividends)]) if dividends is not None else None,
        share_buybacks_row=_series(buybacks, YEARS[:len(buybacks)]) if buybacks is not None else None,
        book_equity_loader=lambda: _series(book, YEARS[:len(book)]) if book is not None else None,
    )


def main():
    r = []
    cfg = FinanceConfig(**ERP)

    # 1. Routing
    ebitda = _series([10, 10], YEARS[:2])
    r.append(check('bank -> residual income', ri.uses_residual_income(_inputs(), cfg)))
    r.append(check('insurer with EBITDA -> residual income (by industry)',
                   ri.uses_residual_income(_inputs(industry='Insurance - Diversified', ebitda=ebitda), cfg)))
    r.append(check('card network (Credit Services, EBITDA) -> DCF',
                   not ri.uses_residual_income(_inputs(industry='Credit Services', symbol='V', ebitda=ebitda), cfg)))
    r.append(check('lender without EBITDA -> residual income',
                   ri.uses_residual_income(_inputs(industry='Credit Services', symbol='SOFI'), cfg)))
    r.append(check('listed lender symbol (KLAR) with EBITDA -> residual income',
                   ri.uses_residual_income(_inputs(industry='Credit Services', symbol='KLAR', ebitda=ebitda), cfg)))
    r.append(check('non-financial without EBITDA -> not residual income',
                   not ri.uses_residual_income(_inputs(sector='Technology', industry='Software'), cfg)))

    # 2. ROE pairs each year's profit with the prior year end's equity, by date
    ni = _series([12, 11, 10, 9], YEARS)
    be = _series([130, 120, 110, 100], YEARS)
    roe, payout, n, basis = ri.historical_returns(ni, be, None, 4)
    r.append(check('ROE = sum NI / sum opening equity (3 pairs)',
                   close(roe, (12 + 11 + 10) / (120 + 110 + 100)) and n == 3 and basis == 'beginning_equity',
                   f'({roe:.4f}, n={n})'))
    r.append(check('no dividend line -> payout 0', payout == 0.0))
    # A balance sheet missing 2024 (as Westpac's skips a year): 2025 has no
    # opening equity and is dropped; 2024 and 2023 still pair with 2023 and 2022
    be_gap = _series([130, None, 110, 100], YEARS)
    roe, _, n, _ = ri.historical_returns(ni, be_gap, None, 4)
    r.append(check('missing balance sheet year skipped, not misaligned',
                   close(roe, (11 + 10) / (110 + 100)) and n == 2, f'({roe:.4f}, n={n})'))
    # Positional pairing would have matched 2025's profit with the 2023 equity
    r.append(check('not paired by column position', not close(roe, (12 + 10) / (110 + 100))))
    roe, _, n, _ = ri.historical_returns(ni, be, None, 2)
    r.append(check('history limited to the most recent years', n == 2 and close(roe, 23 / 230)))
    roe, _, n, basis = ri.historical_returns(_series([12], YEARS[:1]), _series([130], YEARS[:1]), None, 4)
    r.append(check('one year only -> ending equity basis', basis == 'ending_equity' and close(roe, 12 / 130)))

    div = _series([-6, -5.5, None, -4], YEARS)
    _, payout, _, _ = ri.historical_returns(ni, be, div, 4)
    r.append(check('payout uses only years with a dividend figure', close(payout, (6 + 5.5) / (12 + 11)),
                   f'({payout:.4f})'))
    # Buybacks count as payout alongside dividends; a year with only one of
    # them still counts, a year with neither is left out
    bb = _series([-3, None, -2, None], YEARS)
    _, payout, _, _ = ri.historical_returns(ni, be, div, 4, share_buybacks=bb)
    r.append(check('payout = (dividends + buybacks) / NI over years reporting either',
                   close(payout, (6 + 3 + 5.5 + 0 + 2) / (12 + 11 + 10)), f'({payout:.4f})'))
    _, payout, _, _ = ri.historical_returns(ni, be, None, 4, share_buybacks=bb)
    r.append(check('buybacks only (no dividend line)', close(payout, (3 + 2) / (12 + 10)), f'({payout:.4f})'))
    _, payout, _, _ = ri.historical_returns(ni, be, _series([-30, -30, -30, -30], YEARS), 4)
    r.append(check('payout capped at 100%', payout == 1.0))
    _, payout, _, _ = ri.historical_returns(_series([-5, -5, -5, -5], YEARS), be, div, 4)
    r.append(check('losses -> payout 0', payout == 0.0))
    try:
        ri.historical_returns(ni, _series([1, 2], ['2010-12-31', '2009-12-31']), None, 4)
        r.append(check('no overlapping years raises', False))
    except ValueError:
        r.append(check('no overlapping years raises', True))

    # 3. Long-run ROE
    r.append(check('above Ke keeps persistence x excess', close(ri.long_run_roe(0.18, 0.10, 0.5), 0.14)))
    r.append(check('below Ke recovers to Ke whatever persistence', close(ri.long_run_roe(0.05, 0.10, 1.0), 0.10)))

    # 4. Valuation maths. Ke = 4.5% + 1.0 x 5.5% = 10%.
    # Constant ROE 15%, payout 60% -> book grows 6%; with terminal growth 6% the
    # model must equal the justified P/B: (ROE - g) / (Ke - g) = 0.09 / 0.04 = 2.25
    c = FinanceConfig(**ERP, excess_return_persistence=1.0, default_terminal_growth=0.06)
    v = ri.value_equity(_inputs(), c)
    r.append(check('cost of equity 10%', close(v['cost_equity'], 0.10)))
    r.append(check('ROE 15%, payout 60% from history', close(v['roe_recent'], 0.15) and close(v['payout_ratio'], 0.6)))
    r.append(check('constant ROE = justified P/B 2.25x book', close(v['implied_price_to_book'], 2.25),
                   f"({v['implied_price_to_book']:.6f})"))
    r.append(check('per share = equity / shares', close(v['share_price'], 2.25 * 100 / 10)))
    r.append(check('book value per share', close(v['book_value_per_share'], 10.0)))
    # Same 60% payout split into dividends 6 + buybacks 3 -> same answer
    v = ri.value_equity(_inputs(dividends=(-6, -6, -6, -6), buybacks=(-3, -3, -3, -3)), c)
    r.append(check('value_equity counts buybacks in payout', close(v['payout_ratio'], 0.6)
                   and close(v['implied_price_to_book'], 2.25)))

    # ROE equal to Ke -> worth exactly book
    v = ri.value_equity(_inputs(net_income=(10, 10, 10, 10)), FinanceConfig(**ERP))
    r.append(check('ROE = Ke -> value = book', close(v['implied_price_to_book'], 1.0)))

    # No persistence: excess fades to zero by year 5, no terminal value
    c0 = FinanceConfig(**ERP, excess_return_persistence=0.0)
    v = ri.value_equity(_inputs(), c0)
    roes = [p['roe'] for p in v['projection']]
    r.append(check('ROE fades linearly 15% -> 10%', all(close(a, b) for a, b in zip(roes, [0.15, 0.1375, 0.125, 0.1125, 0.10]))))
    r.append(check('no persistence -> terminal value 0', close(v['terminal_value'], 0.0)))
    expected, book = 0.0, 100.0
    for t, roe_t in enumerate(roes, 1):
        expected += (roe_t - 0.10) * book / 1.1 ** t
        book += roe_t * book * 0.4
    r.append(check('PV of residual income matches hand calculation', close(v['pv_residual_income'], expected)))
    r.append(check('equity = book + PV(RI) + PV(TV)',
                   close(v['equity_value'], v['book_value'] + v['pv_residual_income'] + v['pv_terminal_value'])))

    # Ordering: more persistence -> more value when ROE > Ke
    vals = [ri.value_equity(_inputs(), FinanceConfig(**ERP, excess_return_persistence=p))['share_price'] for p in (0, 0.5, 1)]
    r.append(check('value rises with persistence', vals[0] < vals[1] < vals[2], f'({[round(x, 2) for x in vals]})'))

    # Below Ke: value under book, and persistence doesn't make it worse
    low = [ri.value_equity(_inputs(net_income=(5, 5, 5, 5)), FinanceConfig(**ERP, excess_return_persistence=p))['share_price']
           for p in (0, 1)]
    r.append(check('ROE below Ke -> below book', low[0] < 10.0))
    r.append(check('ROE below Ke -> persistence ignored', close(low[0], low[1])))

    # roe_adjustment shifts the starting ROE
    v = ri.value_equity(_inputs(), FinanceConfig(**ERP, roe_adjustment=-0.02))
    r.append(check('roe_adjustment -2 points', close(v['roe_start'], 0.13)))

    # Errors
    for name, kwargs, c in (('negative book equity', dict(book=(-5, -5, -5, -5)), cfg),
                            ('no book equity', dict(book=None), cfg),
                            ('no shares', dict(shares=0), cfg),
                            ('Ke not above growth', dict(), FinanceConfig(**ERP, default_terminal_growth=0.12))):
        try:
            ri.value_equity(_inputs(**kwargs), c)
            r.append(check(f'{name} raises', False))
        except ValueError:
            r.append(check(f'{name} raises', True))

    # 5. Analyzer: financials are applicable; banks get residual income scenarios
    analyzer = DCFAnalyzer(config=FinanceConfig(**ERP), data_provider=mock.Mock())
    r.append(check('financial companies applicable', analyzer.is_applicable(CompanyType.FINANCIAL.value)))
    r.append(check('ETFs still not applicable', not analyzer.is_applicable(CompanyType.ETF.value)))

    analyzer.data_provider.get_dcf_inputs.return_value = _inputs()
    data = {'company_info': {'sector': 'Financial Services', 'industry': 'Banks - Regional'},
            'financial_metrics': {'current_price': 20.0}, 'company_type': CompanyType.FINANCIAL.value}
    res = analyzer.analyze('BANK', data)
    r.append(check('bank analyzed without error', 'error' not in res, str(res.get('error', ''))))
    if 'error' not in res:
        sc = res['scenarios']
        r.append(check('method is residual income', res['method'] == 'Residual Income Valuation'))
        r.append(check('scenario set', set(sc) == {'base_case', 'bull_high_growth', 'bear', 'rate_shock_100bps',
                                                  'coe_market_return'}, f'({sorted(sc)})'))
        r.append(check('no scenario errors', not any('error' in s for s in sc.values())))
        p = {k: s.get('predicted_price') for k, s in sc.items()}
        r.append(check('bear < base < bull', p['bear'] < p['base_case'] < p['bull_high_growth'], f'({p})'))
        r.append(check('rate shock lowers value', p['rate_shock_100bps'] < p['base_case']))
        r.append(check('rate shock raised Ke by 1 point',
                       close(sc['rate_shock_100bps']['dcf_calculations']['cost_equity'],
                             sc['base_case']['dcf_calculations']['cost_equity'] + 0.01)))
        r.append(check('terminal growth from Banks - Regional config (2%)',
                       close(res['dcf_calculations']['terminal_growth'], 0.02)))
        r.append(check('upside computed against current price',
                       close(res['upside_downside_pct'], (res['predicted_price'] / 20.0 - 1) * 100)))

    # A financial fee business goes through the normal DCF engine
    analyzer.data_provider.get_dcf_inputs.return_value = _inputs(industry='Credit Services', symbol='V', ebitda=ebitda)
    analyzer.run_preset_scenarios = False
    with mock.patch('src.share_insights_v1.implementations.analyzers.dcf_analyzer.dcf_yf.get_share_price',
                    return_value={'share_price': 50.0, 'equity_value': 500.0}) as dcf:
        res = analyzer.analyze('V', {**data, 'company_info': {'sector': 'Financial Services', 'industry': 'Credit Services'}})
    r.append(check('fee business uses the DCF engine', dcf.called and res.get('method') == 'DCF Analysis'))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
