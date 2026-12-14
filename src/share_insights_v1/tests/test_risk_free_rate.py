"""Checks the risk-free rate is picked by reporting currency: the
hand-maintained NZ / AU yields for NZD and AUD reporters, the live US
Treasury for everything else, and that the WACC uses and labels it. No network.

Run: python -m src.share_insights_v1.tests.test_risk_free_rate
"""
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from ..config.config import FinanceConfig, COST_OF_EQUITY_ERP, COST_OF_EQUITY_MARKET_RETURN
from ..config.risk_free_rates import LOCAL_RISK_FREE_RATES, ManualYield
from ..implementations.calculators.dcf_calculator.wacc_calculator import WACCCalculator
from ..implementations.data_providers import yahoo_provider as yp


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def close(a, b):
    return a is not None and b is not None and abs(a - b) < 1e-12


class _FakeTicker:
    """yf.Ticker stand-in: ^TNX quotes 4.88 (percent); records every symbol asked for."""
    requested = []
    fail = False

    def __init__(self, symbol):
        _FakeTicker.requested.append(symbol)
        if _FakeTicker.fail:
            raise RuntimeError('network down')
        self.info = {'previousClose': 4.88}


def _provider_rf(currency, fail=False):
    _FakeTicker.requested, _FakeTicker.fail = [], fail
    provider = yp.YahooFinanceProvider.__new__(yp.YahooFinanceProvider)
    with mock.patch.object(yp.yf, 'Ticker', _FakeTicker):
        rate, source = provider._get_risk_free_rate(currency)
    return rate, source, list(_FakeTicker.requested)


def _inputs(rf, source, beta=1.0):
    return SimpleNamespace(
        symbol='TEST', beta=beta, industry='software', sector='technology', market_cap=1e9,
        debt_to_equity_pct=0, total_debt=0.0, income_statement=pd.DataFrame(),
        risk_free_rate=rf, beta_price_history=None, country=None, risk_free_rate_source=source,
    )


def _wacc(cfg, rf, source):
    return WACCCalculator(cfg).calculate_wacc(_inputs(rf, source))


def main():
    r = []

    # 1. Table holds sane yields for the two currencies
    for cur in ('NZD', 'AUD'):
        y = LOCAL_RISK_FREE_RATES.get(cur)
        r.append(check(f'{cur} in table', y is not None))
        if y:
            r.append(check(f'{cur} yield is a fraction between 1% and 10%', 0.01 < y.rate < 0.10, f'({y.rate})'))
            r.append(check(f'{cur} has an as_of date', bool(y.as_of)))

    # 2. Provider: NZD / AUD come from the table without a network call
    for cur in ('NZD', 'AUD'):
        rate, source, requested = _provider_rf(cur)
        manual = LOCAL_RISK_FREE_RATES[cur]
        r.append(check(f'{cur} reporter gets the manual yield', close(rate, manual.rate), f'({rate})'))
        r.append(check(f'{cur} source names manual and as-of date',
                       'manual' in source and manual.as_of in source, f'({source})'))
        r.append(check(f'{cur} makes no ^TNX request', requested == [], f'({requested})'))

    # 3. Provider: USD, other currencies and unknown currency use the live US Treasury
    for cur in ('USD', 'CAD', None):
        rate, source, requested = _provider_rf(cur)
        r.append(check(f'{cur} reporter gets ^TNX / 100', close(rate, 0.0488), f'({rate})'))
        r.append(check(f'{cur} source is ^TNX', '^TNX' in source, f'({source})'))
        r.append(check(f'{cur} asked for ^TNX', requested == ['^TNX']))

    # 4. Provider: a failed ^TNX fetch returns (None, None); the manual table still works
    r.append(check('USD fetch failure -> (None, None)', _provider_rf('USD', fail=True)[:2] == (None, None)))
    r.append(check('NZD unaffected by a network failure',
                   close(_provider_rf('NZD', fail=True)[0], LOCAL_RISK_FREE_RATES['NZD'].rate)))

    # 5. WACC uses the provider's rate and carries its source through
    erp = FinanceConfig(cost_of_equity_method=COST_OF_EQUITY_ERP)
    w = _wacc(erp, 0.0501, 'NZ 10-year government bond (manual, as of 2026-10)')
    r.append(check('cost of equity uses the NZ yield', close(w['cost_equity'], 0.0501 + 1.0 * erp.equity_risk_premium),
                   f"({w['cost_equity']})"))
    r.append(check('source carried into WACC result', w['risk_free_rate_source'].startswith('NZ 10-year')))
    r.append(check('cost of debt priced off the NZ yield', close(w['cost_of_debt'], 0.0501 + erp.default_credit_spread)))

    # 6. Floor still applies to the manual yield; override and fetch failure are labelled
    w = _wacc(erp, 0.035, 'AU 10-year government bond (manual, as of 2026-10)')
    r.append(check('manual yield below 4% is floored', close(w['risk_free_rate'], erp.risk_free_rate_floor)))
    r.append(check('observed rate kept before the floor', close(w['risk_free_rate_observed'], 0.035)))
    over = FinanceConfig(cost_of_equity_method=COST_OF_EQUITY_ERP, risk_free_rate_override=0.06)
    w = _wacc(over, 0.0501, 'NZ 10-year government bond (manual, as of 2026-10)')
    r.append(check('override beats the manual yield', close(w['risk_free_rate'], 0.06)))
    r.append(check("override labelled 'override'", w['risk_free_rate_source'] == 'override'))
    w = _wacc(erp, None, None)
    r.append(check('fetch failure falls back to 4%', close(w['risk_free_rate_observed'], 0.04)))
    r.append(check('fallback labelled', 'fetch failed' in w['risk_free_rate_source']))

    # 7. Market-return formula uses the local yield too (premium = 8% - local rf)
    mr = FinanceConfig(cost_of_equity_method=COST_OF_EQUITY_MARKET_RETURN)
    w = _wacc(mr, 0.0527, 'AU')
    r.append(check('market-return premium = market_return - AU yield',
                   close(w['equity_risk_premium'], mr.market_return - 0.0527)))

    # 8. ManualYield is immutable, so nothing can change a rate at runtime
    try:
        ManualYield(0.05, '2026-10', 'x').rate = 0.06
        r.append(check('ManualYield frozen', False))
    except Exception:
        r.append(check('ManualYield frozen', True))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
