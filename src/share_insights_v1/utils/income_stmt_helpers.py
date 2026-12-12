import pandas as pd


def get_ebitda_row(income_stmt: pd.DataFrame) -> pd.Series:
    """Yahoo's annual income_stmt dropped the plain 'EBITDA' row in favor of
    'Normalized EBITDA' at some point (confirmed across every ticker checked,
    not a per-ticker quirk) - prefer whichever is present so a future reversal
    or a ticker that still has the old row doesn't need another fix."""
    for key in ('EBITDA', 'Normalized EBITDA'):
        if key in income_stmt.index:
            return income_stmt.loc[key]
    raise KeyError('EBITDA')
