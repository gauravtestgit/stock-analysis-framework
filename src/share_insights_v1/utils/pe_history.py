"""A stock's P/E over time, against its own past.

Yahoo's statements give about four fiscal years and no longer carry an EPS
row, so EPS is net income to common shareholders over the year-end share
count (which Yahoo restates for splits). Each week's P/E divides that week's
close by the EPS of the latest fiscal year ended by then. Using the year end
rather than the date results came out means each point uses the earnings it
was really trading on, a couple of months before they were published.

A fiscal year can be a year old (NVDA: annual EPS half its trailing
figure), so Yahoo's trailing twelve months EPS is added as a last step,
dated at the latest quarter end. Today's P/E then matches Yahoo's.
"""
from typing import Any, Dict, List, Optional

import pandas as pd

MIN_WEEKS = 104      # two years of usable P/E points before giving a range (BP has one)
MAX_MEANINGFUL_PE = 100   # above this earnings are near zero (BP 2024-25: 1000x+)
SAME_PERIOD_DAYS = 15     # AAPL's latest quarter ends 27 Sep, its fiscal year 30 Sep


def annual_eps(net_income: Optional[pd.Series], shares: Optional[pd.Series],
               rate: float = 1.0, share_scale: float = 1.0) -> List[Dict[str, Any]]:
    """[{'fiscal_year_end', 'eps'}] oldest first, for the years with both
    figures. `rate` converts net income into the trading currency;
    `share_scale` turns ordinary shares into the traded unit (2 shares per
    JD ADR: 0.5)."""
    if net_income is None or shares is None:
        return []
    out = []
    for date in sorted(set(net_income.dropna().index) & set(shares.dropna().index)):
        count = float(shares[date]) * share_scale
        if count > 0:
            out.append({'fiscal_year_end': pd.Timestamp(date).strftime('%Y-%m-%d'),
                        'eps': float(net_income[date]) * rate / count, 'basis': 'annual'})
    return out


def with_trailing_eps(points: List[Dict[str, Any]], period_end: Optional[pd.Timestamp],
                      eps: Optional[float]) -> List[Dict[str, Any]]:
    """Add the trailing twelve months EPS as the last step, unless it's older
    than the latest fiscal year. It replaces a fiscal year ending within
    SAME_PERIOD_DAYS of it, which covers the same twelve months."""
    if period_end is None or eps is None:
        return points
    end = pd.Timestamp(period_end).normalize()
    kept = [p for p in points
            if abs((pd.Timestamp(p['fiscal_year_end']) - end).days) > SAME_PERIOD_DAYS]
    if kept and pd.Timestamp(kept[-1]['fiscal_year_end']) > end:
        return points
    return kept + [{'fiscal_year_end': end.strftime('%Y-%m-%d'), 'eps': float(eps), 'basis': 'ttm'}]


def build_pe_history(close: Optional[pd.Series], eps_points: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Weekly P/E from daily closes and annual EPS, with where today's P/E
    sits in its own range. {'error': ...} when there isn't enough to say."""
    if close is None or close.dropna().empty:
        return {'error': 'No price history'}
    if not eps_points:
        return {'error': 'No annual earnings per share available'}
    close = close.dropna()
    if close.index.tz is not None:
        close = close.copy()
        close.index = close.index.tz_localize(None)
    weekly = close.resample('W-FRI').last().dropna()

    eps = pd.Series({pd.Timestamp(p['fiscal_year_end']): p['eps'] for p in eps_points}).sort_index()
    weekly = weekly[weekly.index >= eps.index[0]]
    if weekly.empty:
        return {'error': 'Price history starts after the latest results'}
    eps_by_week = eps.reindex(weekly.index.union(eps.index)).ffill().reindex(weekly.index)
    pe = (weekly / eps_by_week).where(eps_by_week > 0)

    # Loss years and near-zero earnings say nothing about a usual multiple
    valid = pe[pe <= MAX_MEANINGFUL_PE].dropna()
    latest_eps = float(eps.iloc[-1])
    current_pe = float(weekly.iloc[-1] / latest_eps) if latest_eps > 0 else None
    result = {
        'eps_points': eps_points,
        'latest_eps': latest_eps,
        'current_price': float(weekly.iloc[-1]),
        'current_pe': current_pe,
        'loss_weeks': int((eps_by_week <= 0).sum()),
        'excluded_weeks': int(len(weekly) - len(valid)),
        'max_meaningful_pe': MAX_MEANINGFUL_PE,
        'weeks': len(weekly),
        'years': round((weekly.index[-1] - weekly.index[0]).days / 365.25, 1),
        'chart': {
            'dates': [d.strftime('%Y-%m-%d') for d in weekly.index],
            'pe': [round(float(v), 2) if pd.notna(v) else None for v in pe],
            'eps': [round(float(v), 4) for v in eps_by_week],
        },
    }
    if len(valid) < MIN_WEEKS:
        result['error'] = (f'Only {len(valid)} weeks with a P/E between 0 and {MAX_MEANINGFUL_PE}; '
                           f'needs {MIN_WEEKS}')
        return result

    median = float(valid.median())
    result.update({
        'median_pe': median,
        'p10_pe': float(valid.quantile(0.10)),
        'p90_pe': float(valid.quantile(0.90)),
        'min_pe': float(valid.min()),
        'max_pe': float(valid.max()),
        # Share of past weeks with a lower P/E than today
        'current_percentile': (float((valid < current_pe).mean() * 100)
                               if current_pe is not None and current_pe <= MAX_MEANINGFUL_PE else None),
        # The price if the latest EPS were valued at the stock's own median P/E
        'price_at_median_pe': latest_eps * median if latest_eps > 0 else None,
    })
    return result


def percentile_label(percentile: Optional[float]) -> str:
    if percentile is None:
        return 'n/a'
    if percentile >= 80:
        return 'expensive vs its own history'
    if percentile <= 20:
        return 'cheap vs its own history'
    return 'within its usual range'
