"""How far a price has stretched from its moving average, and whether that
stretch has tended to close in the past.

Price itself trends with earnings, so it's the distance from the average that
is tested for reversion: d = ln(price / 200-day average). Bands sit at the
stock's typical distance (the mean of d) plus or minus 1 and 2 standard
deviations, so a stock that usually trades above its average isn't read as
stretched just for doing so.

The mean and standard deviation come from the whole history shown, so the
past episodes are judged with hindsight. That's fine for describing how the
stock has behaved; it isn't a backtest of a trading rule.
"""
import math
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

WINDOW = 200            # trading days in the moving average
STRETCHED_Z = 1.5       # an episode starts when |z| reaches this
REVERTED_Z = 0.5        # and counts as reverted once |z| is back within this
HORIZON = 60            # trading days allowed for that
MIN_DISTANCES = 250     # about a year of distances after the average is warm
MIN_EPISODES = 5


def _episodes(z: pd.Series, close: pd.Series) -> List[Dict[str, Any]]:
    """Each time |z| reaches STRETCHED_Z: did it get back within REVERTED_Z
    inside HORIZON trading days? An episode still inside its window at the
    end of the data is left out, and a new one can't start until the last
    one is settled."""
    values, prices = z.to_numpy(), close.reindex(z.index).to_numpy()
    out, i, n = [], 0, len(values)
    while i < n:
        if abs(values[i]) < STRETCHED_Z:
            i += 1
            continue
        side = 'below' if values[i] < 0 else 'above'
        window = values[i + 1:i + 1 + HORIZON]
        back = np.nonzero(np.abs(window) <= REVERTED_Z)[0]
        if len(back):
            days = int(back[0]) + 1
            reverted = True
        elif i + HORIZON < n:
            days, reverted = None, False
        else:
            break  # still open
        end = min(i + HORIZON, n - 1)
        out.append({
            'date': z.index[i].strftime('%Y-%m-%d'),
            'side': side,
            'z': round(float(values[i]), 2),
            'reverted': reverted,
            'days': days,
            'forward_return': float(prices[end] / prices[i] - 1) if prices[i] else None,
        })
        i += days if reverted else HORIZON
    return out


def _side_summary(episodes: List[Dict[str, Any]], side: str) -> Dict[str, Any]:
    mine = [e for e in episodes if e['side'] == side]
    returns = [e['forward_return'] for e in mine if e['forward_return'] is not None]
    return {
        'count': len(mine),
        'reverted': sum(e['reverted'] for e in mine),
        'median_forward_return': float(np.median(returns)) if returns else None,
    }


def _verdict(total: int, rate: Optional[float]) -> str:
    if total < MIN_EPISODES or rate is None:
        return 'Not enough episodes'
    if rate >= 0.7:
        return 'Strong'
    if rate >= 0.5:
        return 'Moderate'
    return 'Weak'


def _half_life(d: pd.Series) -> Optional[float]:
    """Trading days for a gap to halve, from an AR(1) fit of the distance on
    its previous value. None when the fit shows no pull back to the mean."""
    x = d.to_numpy() - d.mean()
    if len(x) < 3:
        return None
    phi = float(np.polyfit(x[:-1], x[1:], 1)[0])
    if not 0 < phi < 1:
        return None
    return math.log(0.5) / math.log(phi)


def _weekly_chart(close, mean, mu, sigma) -> Dict[str, list]:
    frame = pd.DataFrame({'close': close, 'mean': mean}).dropna()
    frame = frame.resample('W-FRI').last().dropna()

    def _band(k):
        return [round(float(v), 4) for v in frame['mean'] * np.exp(mu + k * sigma)]

    return {
        'dates': [d.strftime('%Y-%m-%d') for d in frame.index],
        'close': [round(float(v), 4) for v in frame['close']],
        'mean': [round(float(v), 4) for v in frame['mean']],
        'upper_2': _band(2), 'upper_1': _band(1), 'lower_1': _band(-1), 'lower_2': _band(-2),
    }


def analyze_mean_reversion(close: Optional[pd.Series]) -> Dict[str, Any]:
    """Mean-reversion summary for a daily close series (oldest first).
    Returns {'error': ...} when there isn't enough history."""
    if close is None:
        return {'error': 'No price history'}
    close = close.dropna()
    close = close[close > 0]
    if close.index.tz is not None:
        close = close.copy()
        close.index = close.index.tz_localize(None)
    mean = close.rolling(WINDOW).mean()
    d = np.log(close / mean).dropna()
    if len(d) < MIN_DISTANCES:
        return {'error': f'Needs about {(WINDOW + MIN_DISTANCES) // 250 + 1} years of prices; '
                         f'{len(close)} trading days available'}

    mu, sigma = float(d.mean()), float(d.std())
    if not sigma:
        return {'error': 'Price has not moved'}
    z = (d - mu) / sigma
    episodes = _episodes(z, close)
    reverted = sum(e['reverted'] for e in episodes)
    rate = reverted / len(episodes) if episodes else None
    days = [e['days'] for e in episodes if e['reverted']]
    latest_mean = float(mean.iloc[-1])

    return {
        'window': WINDOW,
        'years': round((close.index[-1] - close.index[0]).days / 365.25, 1),
        'current_price': float(close.iloc[-1]),
        'mean_price': latest_mean,
        'typical_price': latest_mean * math.exp(mu),
        'distance_pct': math.exp(float(d.iloc[-1])) - 1,
        'typical_distance_pct': math.exp(mu) - 1,
        'sigma_pct': sigma,
        'z_score': float(z.iloc[-1]),
        'bands': {f'{name}': latest_mean * math.exp(mu + k * sigma)
                  for name, k in (('lower_2', -2), ('lower_1', -1), ('upper_1', 1), ('upper_2', 2))},
        'half_life_days': _half_life(d),
        'episodes': {
            'total': len(episodes),
            'reverted': reverted,
            'reversion_rate': rate,
            'median_days_to_revert': float(np.median(days)) if days else None,
            'below': _side_summary(episodes, 'below'),
            'above': _side_summary(episodes, 'above'),
            'thresholds': {'stretched_z': STRETCHED_Z, 'reverted_z': REVERTED_Z, 'horizon_days': HORIZON},
        },
        'verdict': _verdict(len(episodes), rate),
        'chart': _weekly_chart(close, mean, mu, sigma),
    }
