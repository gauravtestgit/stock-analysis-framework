import pandas as pd

# Yahoo dropped 'Total Revenue' from income_stmt/quarterly_income_stmt in favor
# of 'Operating Revenue' (confirmed across every ticker checked, not a
# per-ticker quirk, the same kind of rename as the EBITDA one below) - try both
# so a future reversal or a ticker that still has the old row doesn't need
# another fix.
REVENUE_KEYS = ('Total Revenue', 'Operating Revenue')


def get_ebitda_row(income_stmt: pd.DataFrame) -> pd.Series:
    """Yahoo's annual income_stmt dropped the plain 'EBITDA' row in favor of
    'Normalized EBITDA' at some point (confirmed across every ticker checked,
    not a per-ticker quirk) - prefer whichever is present so a future reversal
    or a ticker that still has the old row doesn't need another fix."""
    for key in ('EBITDA', 'Normalized EBITDA'):
        if key in income_stmt.index:
            return income_stmt.loc[key]
    raise KeyError('EBITDA')


def get_revenue_key(income_stmt: pd.DataFrame) -> str:
    """Whichever of REVENUE_KEYS is present in this income_stmt's index."""
    for key in REVENUE_KEYS:
        if key in income_stmt.index:
            return key
    raise KeyError('Total Revenue')


def get_revenue_row(income_stmt: pd.DataFrame) -> pd.Series:
    return income_stmt.loc[get_revenue_key(income_stmt)]


def statement_frame(serialized: dict) -> pd.DataFrame:
    """Rebuild a provider-serialized statement ({date: {row: value}}) into the
    same shape yfinance returns: rows = line items, columns = period dates,
    most recent first."""
    if not serialized:
        return pd.DataFrame()
    df = pd.DataFrame(serialized).apply(pd.to_numeric, errors='coerce')
    return df[sorted(df.columns, reverse=True)]


def get_revenue_value(row_dict: dict, default=0):
    """Same fallback for a single already-serialized row (e.g. one column of
    annual_income_stmt pulled out as a plain dict), where callers index by
    row-name key rather than via DataFrame.loc."""
    for key in REVENUE_KEYS:
        if key in row_dict:
            return row_dict.get(key, default) or default
    return default
