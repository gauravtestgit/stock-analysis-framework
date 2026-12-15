"""Stocks whose results need a manual check before you rely on them.

These stocks are still analysed in full. The reason is attached to their
results (attention_note), shown on the Live Analysis page and written to the
batch CSVs, so a misleading target or rating isn't taken at face value.

Add a stock when you find a known data or model problem the app can't fix
for itself; remove it once the problem is fixed. Keys are tickers as entered
(Yahoo symbols, upper case, with exchange suffix).
"""
from typing import Dict, Optional

_BERKSHIRE = ("Reported net income includes unrealised gains and losses on its ~$300bn stock "
              "portfolio, so earnings, ROE and any valuation built on them swing with the stock "
              "market. Check against Berkshire's operating earnings.")


def _currency_mismatch(reports: str, trades: str) -> str:
    return (f"Reports its financial statements in {reports} but trades in {trades}. The app doesn't "
            f"convert currencies, so valuations built on reported figures are in {reports} and "
            f"compared with a {trades} share price.")


ATTENTION_LIST: Dict[str, str] = {
    'BRK-A': _BERKSHIRE,
    'BRK-B': _BERKSHIRE,
    'ANZ.NZ': _currency_mismatch('AUD', 'NZD'),
    'XRO.AX': _currency_mismatch('NZD', 'AUD'),
    'BHP.AX': _currency_mismatch('USD', 'AUD'),
    'RIO.AX': _currency_mismatch('USD', 'AUD'),
}


def attention_note(ticker: str) -> Optional[str]:
    """Why this stock needs a manual check, or None if it isn't listed."""
    return ATTENTION_LIST.get((ticker or '').strip().upper())
