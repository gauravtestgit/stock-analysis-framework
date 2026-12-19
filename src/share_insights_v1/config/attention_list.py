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


ATTENTION_LIST: Dict[str, str] = {
    'BRK-A': _BERKSHIRE,
    'BRK-B': _BERKSHIRE,
    'ANZ.NZ': ("Yahoo's headline revenue and net income for this listing are about 1.75 times the "
               "figures it gives for ANZ.AX, the same company (seen December 2026), so the P/E and P/S "
               "values in the Comparable analysis are too high. The DCF uses the annual statements, "
               "which agree."),
}


def attention_note(ticker: str) -> Optional[str]:
    """Why this stock needs a manual check, or None if it isn't listed."""
    return ATTENTION_LIST.get((ticker or '').strip().upper())
