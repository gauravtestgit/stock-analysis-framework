from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np
import pandas as pd

from .debug_printer import debug_print

# Regression settings for the price-based beta. Weekly returns over two years
# is the standard convention (it's Bloomberg's default) - daily returns
# understate beta for thinly traded stocks, whose prices lag the index.
MIN_WEEKLY_RETURNS = 52      # at least a year of weekly returns
MIN_R_SQUARED = 0.10         # below this the index explains almost none of the stock's moves
# Blume adjustment toward the market beta of 1.0 (the weights Bloomberg uses
# for "adjusted beta"): raw betas regress toward 1 over time, so this is a
# better forecast of future beta than the raw regression slope.
ADJUSTED_BETA_RAW_WEIGHT = 0.67


@dataclass
class RegressionBeta:
    raw: float
    adjusted: float
    r_squared: float
    weeks: int


def regress_beta(stock_close: pd.Series, benchmark_close: pd.Series) -> Optional[RegressionBeta]:
    """Beta of a stock against a market index from daily closing prices, via
    ordinary least squares on weekly simple returns. Returns None when there
    are fewer than MIN_WEEKLY_RETURNS overlapping weeks."""
    # Keep only days both traded, then take each week's last close so the
    # two series always measure the same span of time.
    daily = pd.concat({'stock': stock_close, 'market': benchmark_close}, axis=1, join='inner').dropna()
    if daily.empty:
        return None
    weekly = daily.resample('W-FRI').last().dropna()
    returns = weekly.pct_change().dropna()
    if len(returns) < MIN_WEEKLY_RETURNS:
        return None

    # OLS slope = cov(stock, market) / var(market), both with the same ddof.
    cov = np.cov(returns['stock'], returns['market'])
    market_var = cov[1, 1]
    if market_var == 0:
        return None
    raw = cov[0, 1] / market_var
    r_squared = cov[0, 1] ** 2 / (cov[0, 0] * market_var) if cov[0, 0] > 0 else 0.0
    adjusted = ADJUSTED_BETA_RAW_WEIGHT * raw + (1 - ADJUSTED_BETA_RAW_WEIGHT) * 1.0
    return RegressionBeta(raw=float(raw), adjusted=float(adjusted), r_squared=float(r_squared), weeks=len(returns))


class BetaCalculator:
    """Beta with fallbacks: the provider-reported beta, then a beta regressed
    from two years of weekly prices against the stock's home market index,
    then an industry average, then a sector average, then an estimate from
    company characteristics, then the market beta of 1.0.

    After get_beta_with_fallbacks(), `source` names the step that was used.
    """

    def __init__(self, symbol: str, reported_beta: Optional[float], industry: str, sector: str,
                 market_cap: float, debt_to_equity_pct: float, net_income: Optional[pd.Series],
                 price_history_loader: Optional[Callable] = None):
        self.symbol = symbol
        self.reported_beta = reported_beta
        self.industry = industry
        self.sector = sector
        self.market_cap = market_cap
        self.debt_to_equity_pct = debt_to_equity_pct
        self.net_income = net_income
        # Called only if the reported beta is unusable, since it costs two
        # price-history requests. Returns a BenchmarkPriceHistory or None.
        self.price_history_loader = price_history_loader
        self.source = None

    def get_beta_with_fallbacks(self):
        debug_print(f"Getting beta for {self.symbol}...")

        beta = self.get_reported_beta()
        debug_print(f"  reported beta: {beta}")
        if beta is not None and self.is_valid_beta(beta):
            debug_print(f"✓ Using reported beta: {beta:.3f}")
            self.source = 'reported'
            return beta

        beta = self.calculate_beta_from_prices()
        if beta is not None:
            debug_print(f"✓ Using price-regression beta: {beta:.3f}")
            self.source = 'price_regression'
            return beta

        beta = self.get_industry_beta()
        if beta is not None:
            debug_print(f"✓ Using industry average beta: {beta:.3f}")
            self.source = 'industry_average'
            return beta

        beta = self.get_sector_beta()
        if beta is not None:
            debug_print(f"✓ Using sector average beta: {beta:.3f}")
            self.source = 'sector_average'
            return beta

        beta = self.estimate_beta_from_characteristics()
        if beta is not None:
            debug_print(f"✓ Using characteristics-based beta: {beta:.3f}")
            self.source = 'characteristics'
            return beta

        default_beta = 1.0
        debug_print(f"⚠️  Using default market beta: {default_beta}")
        self.source = 'default'
        return default_beta

    def calculate_beta_from_prices(self) -> Optional[float]:
        """Adjusted beta from regress_beta(), or None if there's no price
        history, too little of it, too weak a fit, or an implausible result."""
        if self.price_history_loader is None:
            return None
        try:
            history = self.price_history_loader()
        except Exception as e:
            debug_print(f"  price history failed: {str(e)[:50]}...")
            return None
        if history is None:
            debug_print("  no price history / benchmark for regression")
            return None

        result = regress_beta(history.stock_close, history.benchmark_close)
        if result is None:
            debug_print(f"  fewer than {MIN_WEEKLY_RETURNS} weeks of overlapping prices vs {history.benchmark_symbol}")
            return None
        debug_print(f"  vs {history.benchmark_symbol}: raw {result.raw:.3f}, adjusted {result.adjusted:.3f}, "
                    f"R² {result.r_squared:.3f}, {result.weeks} weeks")
        if result.r_squared < MIN_R_SQUARED:
            debug_print(f"  R² below {MIN_R_SQUARED} - regression rejected")
            return None
        if not self.is_valid_beta(result.adjusted):
            debug_print("  adjusted beta outside valid range - regression rejected")
            return None
        return result.adjusted

    def get_reported_beta(self):
        try:
            beta = self.reported_beta
            if beta is not None and not pd.isna(beta):
                return float(beta)
        except Exception as e:
            debug_print(f"  reported beta failed: {str(e)[:50]}...")
        return None

    def get_industry_beta(self):
        try:
            industry = self.industry.lower()

            # Industry beta mapping (based on historical averages)
            industry_betas = {
                # Technology
                'software': 1.3,
                'hardware': 1.4,
                'semiconductors': 1.5,
                'internet': 1.4,
                'telecommunications': 0.8,

                # Healthcare
                'biotechnology': 1.2,
                'pharmaceuticals': 0.9,
                'medical devices': 1.0,
                'healthcare': 0.9,

                # Financial
                'banks': 1.2,
                'insurance': 1.1,
                'investment': 1.4,
                'financial services': 1.2,
                'reit': 0.8,

                # Consumer
                'retail': 1.2,
                'restaurants': 1.3,
                'apparel': 1.4,
                'automotive': 1.3,
                'consumer goods': 1.0,

                # Industrial
                'aerospace': 1.1,
                'construction': 1.3,
                'machinery': 1.2,
                'transportation': 1.2,
                'logistics': 1.1,

                # Materials & Energy
                'oil & gas': 1.4,
                'mining': 1.5,
                'chemicals': 1.1,
                'steel': 1.4,
                'utilities': 0.6,

                # Others
                'agriculture': 0.8,
                'tobacco': 0.7,
                'defense': 0.9
            }

            for key, beta in industry_betas.items():
                if key in industry:
                    debug_print(f"  Industry '{industry}' matched to '{key}'")
                    return beta

            debug_print(f"  Industry '{industry}' not found in mapping")
            return None

        except Exception as e:
            debug_print(f"  Industry beta lookup failed: {str(e)[:50]}...")
            return None

    def get_sector_beta(self):
        try:
            sector = self.sector.lower()

            sector_betas = {
                'technology': 1.3,
                'healthcare': 1.0,
                'financial services': 1.2,
                'consumer cyclical': 1.2,
                'consumer defensive': 0.8,
                'industrials': 1.1,
                'energy': 1.3,
                'materials': 1.2,
                'utilities': 0.6,
                'real estate': 0.8,
                'communication services': 1.1
            }

            for key, beta in sector_betas.items():
                if key in sector:
                    debug_print(f"  Sector '{sector}' matched to '{key}'")
                    return beta

            debug_print(f"  Sector '{sector}' not found in mapping")
            return None

        except Exception as e:
            debug_print(f"  Sector beta lookup failed: {str(e)[:50]}...")
            return None

    def estimate_beta_from_characteristics(self):
        try:
            beta_estimate = 1.0

            # Smaller companies = higher beta
            market_cap = self.market_cap
            if market_cap > 0:
                if market_cap > 50e9:  # Large cap (>$50B)
                    size_adjustment = -0.2
                elif market_cap > 10e9:  # Mid cap ($10B-$50B)
                    size_adjustment = 0.0
                elif market_cap > 2e9:  # Small cap ($2B-$10B)
                    size_adjustment = 0.2
                else:  # Micro cap (<$2B)
                    size_adjustment = 0.4

                beta_estimate += size_adjustment
                debug_print(f"  Size adjustment: {size_adjustment:+.2f} (Market cap: ${market_cap/1e9:.1f}B)")

            # Higher debt = higher beta
            debt_to_equity = self.debt_to_equity_pct
            if debt_to_equity and debt_to_equity > 0:
                leverage_ratio = debt_to_equity / 100  # Convert from percentage
                if leverage_ratio > 1.0:  # High leverage
                    leverage_adjustment = 0.3
                elif leverage_ratio > 0.5:  # Moderate leverage
                    leverage_adjustment = 0.1
                else:  # Low leverage
                    leverage_adjustment = -0.1

                beta_estimate += leverage_adjustment
                debug_print(f"  Leverage adjustment: {leverage_adjustment:+.2f} (D/E: {leverage_ratio:.2f})")

            # Earnings volatility as a proxy for business risk
            try:
                net_incomes = self.net_income
                if net_incomes is not None and len(net_incomes) > 1:
                    income_volatility = np.std(net_incomes) / np.abs(np.mean(net_incomes))
                    if income_volatility > 1.0:  # High volatility
                        volatility_adjustment = 0.2
                    elif income_volatility > 0.5:  # Moderate volatility
                        volatility_adjustment = 0.1
                    else:  # Low volatility
                        volatility_adjustment = -0.1

                    beta_estimate += volatility_adjustment
                    debug_print(f"  Volatility adjustment: {volatility_adjustment:+.2f}")
            except:
                pass  # Skip if data not available

            beta_estimate = max(0.2, min(beta_estimate, 2.5))

            debug_print(f"  Characteristics-based beta estimate: {beta_estimate:.3f}")
            return beta_estimate

        except Exception as e:
            debug_print(f"  Characteristics-based beta failed: {str(e)[:50]}...")
            return None

    def is_valid_beta(self, beta, min_beta=0.1, max_beta=3.0):
        if beta is None or pd.isna(beta):
            return False
        return min_beta <= beta <= max_beta
