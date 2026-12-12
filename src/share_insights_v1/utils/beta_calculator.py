from typing import Optional

import numpy as np
import pandas as pd

from .debug_printer import debug_print


class BetaCalculator:
    """Beta with fallbacks: the provider-reported beta, then an industry
    average, then a sector average, then an estimate from company
    characteristics, then the market beta of 1.0.

    There used to be a step between the reported beta and the industry
    average that regressed 2 years of prices against ^GSPC, but it read an
    'Adj Close' column yfinance no longer returns, so it always returned None
    and the chain fell through to the industry average anyway.
    """

    def __init__(self, symbol: str, reported_beta: Optional[float], industry: str, sector: str,
                 market_cap: float, debt_to_equity_pct: float, net_income: Optional[pd.Series]):
        self.symbol = symbol
        self.reported_beta = reported_beta
        self.industry = industry
        self.sector = sector
        self.market_cap = market_cap
        self.debt_to_equity_pct = debt_to_equity_pct
        self.net_income = net_income

    def get_beta_with_fallbacks(self):
        debug_print(f"Getting beta for {self.symbol}...")

        beta = self.get_reported_beta()
        debug_print(f"  reported beta: {beta}")
        if beta is not None and self.is_valid_beta(beta):
            debug_print(f"✓ Using reported beta: {beta:.3f}")
            return beta

        beta = self.get_industry_beta()
        if beta is not None:
            debug_print(f"✓ Using industry average beta: {beta:.3f}")
            return beta

        beta = self.get_sector_beta()
        if beta is not None:
            debug_print(f"✓ Using sector average beta: {beta:.3f}")
            return beta

        beta = self.estimate_beta_from_characteristics()
        if beta is not None:
            debug_print(f"✓ Using characteristics-based beta: {beta:.3f}")
            return beta

        default_beta = 1.0
        debug_print(f"⚠️  Using default market beta: {default_beta}")
        return default_beta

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
