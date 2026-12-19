"""Converting a company's reported figures into the currency its shares trade in.

Some companies report in one currency and trade in another (Sony reports in
yen, its ADR trades in USD). A value per share is only comparable with the
share price once the reported figures are in the trading currency, so the data
provider converts them before any analyzer sees them.

One rate, today's, is used for every year: historical rates would mix currency
moves into the growth rates.
"""
from dataclasses import asdict, dataclass
from typing import Any, Dict, Optional

import pandas as pd

# Yahoo quotes some exchanges in hundredths of the currency (London in pence)
# while market cap and per-share figures stay in the main unit
MINOR_UNITS = {'GBp': 'GBP', 'GBX': 'GBP', 'ZAc': 'ZAR', 'ILA': 'ILS'}


@dataclass(frozen=True)
class CurrencyConversion:
    """How reported figures were converted. rate is None when they couldn't
    be, in which case the figures are still in from_currency."""
    from_currency: str
    to_currency: str
    rate: Optional[float] = None
    as_of: Optional[str] = None      # date of the rate, YYYY-MM-DD
    problem: Optional[str] = None    # why there is no rate

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def unconverted_reason(conversion: Optional[Dict[str, Any]]) -> Optional[str]:
    """Why reported figures can't be compared with the share price, or None if
    they can (converted, or no conversion needed). Takes the to_dict() form."""
    if not conversion or conversion.get('rate'):
        return None
    return (f"Reported figures are in {conversion.get('from_currency')} but the shares trade in "
            f"{conversion.get('to_currency')}, and they couldn't be converted: "
            f"{conversion.get('problem') or 'no exchange rate'}.")


def conversion_caption(conversion: Optional[Dict[str, Any]]) -> Optional[str]:
    """One line for the UI saying what was converted and at what rate."""
    if not conversion or not conversion.get('rate'):
        return None
    as_of = f", rate of {conversion['as_of']}" if conversion.get('as_of') else ''
    return (f"Reports in {conversion['from_currency']}. Reported figures are converted to "
            f"{conversion['to_currency']} at {conversion['rate']:.5g}{as_of}.")


def _is_money_row(name: Any) -> bool:
    name = str(name)
    return not ('Shares' in name or name == 'Share Issued' or 'Tax Rate' in name)


def convert_statement(df: Optional[pd.DataFrame], rate: Optional[float]) -> Optional[pd.DataFrame]:
    """A copy of a statement (line items as the index) with money rows
    multiplied by rate. Share counts and tax rates are left alone."""
    if df is None or df.empty or not rate:
        return df
    out = df.apply(pd.to_numeric, errors='coerce').astype(float)
    money = [_is_money_row(i) for i in out.index]
    out.loc[money] = out.loc[money] * rate
    return out
