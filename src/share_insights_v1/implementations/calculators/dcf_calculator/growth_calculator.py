import pandas as pd
import numpy as np
from typing import Dict, List, Optional
from ....utils.cagr_calculations import get_cagr
from ....utils.debug_printer import debug_print
from ....utils.income_stmt_helpers import REVENUE_KEYS
from ....config.config import FinanceConfig
from ....models.dcf_inputs import DCFInputs, AnalystEstimate


def estimate_fcf_from_net_income(income_stmt: pd.DataFrame, symbol: str) -> Optional[pd.Series]:
    """Rough FCF estimate (net income + D&A - capex at 4% of revenue) for
    when the cash flow statement has no Free Cash Flow line."""
    try:
        if income_stmt.empty:
            debug_print("Cannot estimate FCF - no income statement data")
            return None

        if 'Net Income' not in income_stmt.index:
            debug_print("Cannot estimate FCF - no net income data")
            return None

        net_incomes = income_stmt.loc['Net Income']

        debug_print(f"\nEstimating FCF from Net Income for {symbol}:")
        debug_print(f"Available Net Income data: {len(net_incomes)} years")

        estimated_fcf = {}

        for date, net_income in net_incomes.items():
            if pd.isna(net_income):
                continue

            fcf_estimate = net_income

            # Add back depreciation & amortization (if available)
            try:
                da_keys = ['Depreciation And Amortization', 'Depreciation', 'Amortization']
                da_amount = 0

                for key in da_keys:
                    if key in income_stmt.index:
                        da_value = income_stmt.loc[key, date]
                        if not pd.isna(da_value):
                            da_amount += abs(da_value)  # Make positive
                            break

                fcf_estimate += da_amount

            except Exception as e:
                debug_print(f"  Warning: Could not add D&A for {date}: {e}")

            # Subtract estimated capex (rough estimate as % of revenue)
            try:
                revenue_key = next((k for k in REVENUE_KEYS if k in income_stmt.index), None)
                if revenue_key:
                    revenue = income_stmt.loc[revenue_key, date]
                    if not pd.isna(revenue):
                        # Rough estimate: capex = 3-5% of revenue for most companies
                        estimated_capex = revenue * 0.04  # 4% estimate
                        fcf_estimate -= estimated_capex

            except Exception as e:
                debug_print(f"  Warning: Could not estimate capex for {date}: {e}")

            estimated_fcf[date] = fcf_estimate

        if estimated_fcf:
            debug_print("Estimated FCF by year:")
            for date, fcf in estimated_fcf.items():
                debug_print(f"  {date.year}: ${fcf:,.0f}")

            return pd.Series(estimated_fcf)
        else:
            debug_print("Could not estimate any FCF values")
            return None

    except Exception as e:
        debug_print(f"FCF estimation failed: {e}")
        return None


class GrowthCalculator:
    """Handles growth rate calculations with sector-specific adjustments"""
    
    def __init__(self, config: FinanceConfig = None):
        self.config = config or FinanceConfig()
        self.cyclical_sectors = ["Semiconductors", "Auto Manufacturers", "Steel", "Mining", "Oil & Gas"]
        self.cyclical_industries = ["Semiconductors", "Auto Manufacturers", "Steel", "Aluminum", "Copper"]
    
    def calculate_fcf_cagr(self, inputs: DCFInputs) -> float:
        """Calculate FCF CAGR using config parameters. When
        config.use_forward_guidance_growth is set, prefers the analyst
        next-year revenue consensus growth (used as a proxy - there is no
        direct forward FCF estimate) over historical CAGR, falling back to
        historical CAGR when analyst coverage is thin or unavailable."""
        if self.config.use_forward_guidance_growth:
            forward_growth = self._get_forward_guidance_growth(
                inputs.forward_estimates.revenue_next_year, 'revenue estimate')
            if forward_growth is not None:
                debug_print(f"Using forward guidance revenue growth as FCF growth proxy: {forward_growth:.1%}")
                return forward_growth
            debug_print("Forward guidance unavailable for FCF - falling back to historical CAGR")
        try:
            return self._get_raw_fcf_cagr(inputs)
        except Exception as e:
            debug_print(f"FCF CAGR calculation error: {e}")
            return self.config.default_cagr

    def calculate_ebitda_cagr(self, inputs: DCFInputs) -> float:
        """Calculate EBITDA CAGR using config parameters. When
        config.use_forward_guidance_growth is set, prefers the analyst
        next-year EPS consensus growth (used as a proxy - there is no
        direct forward EBITDA estimate) over historical CAGR, falling back to
        historical CAGR when analyst coverage is thin or unavailable."""
        if self.config.use_forward_guidance_growth:
            forward_growth = self._get_forward_guidance_growth(
                inputs.forward_estimates.eps_next_year, 'EPS estimate')
            if forward_growth is not None:
                debug_print(f"Using forward guidance EPS growth as EBITDA growth proxy: {forward_growth:.1%}")
                return forward_growth
            debug_print("Forward guidance unavailable for EBITDA - falling back to historical CAGR")
        try:
            return self._get_raw_ebitda_cagr(inputs)
        except Exception as e:
            debug_print(f"EBITDA CAGR calculation error: {e}")
            return self.config.default_cagr

    def _get_forward_guidance_growth(self, estimate: Optional[AnalystEstimate], label: str,
                                     min_analysts: int = 2) -> Optional[float]:
        """Analyst consensus next-year growth rate, or None on missing data or
        thin analyst coverage so callers fall back to historical CAGR."""
        if estimate is None or estimate.growth is None:
            return None
        if estimate.analyst_count is None or estimate.analyst_count < min_analysts:
            debug_print(f"Forward guidance from {label} has thin coverage "
                        f"({estimate.analyst_count} analysts) - skipping")
            return None
        # Loose sanity bound rather than the sector cap - analyst consensus is
        # already a real-world number, this just guards against a data glitch
        return max(min(estimate.growth, 1.5), -0.5)

    def get_forward_guidance_summary(self, inputs: DCFInputs) -> Dict:
        """Raw analyst forward-estimate details for display purposes,
        independent of which growth rate ultimately gets used for the DCF
        (which may fall back to historical CAGR if this is thin/unavailable).
        Missing fields are simply omitted."""
        summary = {}
        estimates = inputs.forward_estimates

        for prefix, estimate in (('eps', estimates.eps_next_year), ('revenue', estimates.revenue_next_year)):
            if estimate is None:
                continue
            if estimate.growth is not None:
                summary[f'{prefix}_growth_next_year'] = estimate.growth
            if estimate.average is not None:
                summary[f'{prefix}_estimate_next_year'] = estimate.average
            if estimate.analyst_count is not None:
                summary[f'{prefix}_analysts_count'] = int(estimate.analyst_count)

        if estimates.long_term_growth is not None:
            summary['long_term_growth_estimate'] = estimates.long_term_growth

        return summary

    def _get_raw_fcf_cagr(self, inputs: DCFInputs) -> float:
        """Extract raw FCF CAGR from existing logic"""
        if inputs.fcf_row is not None:
            fcf_data = inputs.fcf_row.dropna()
        else:
            estimated_fcf = estimate_fcf_from_net_income(inputs.income_statement, inputs.symbol)
            fcf_data = estimated_fcf.dropna() if estimated_fcf is not None else pd.Series()

        if fcf_data is None or fcf_data.empty or len(fcf_data) < 2:
            raise Exception("No Cash Flow Data Available")

        fcf_values = fcf_data.values
        debug_print(f'FCF Beginning: ${fcf_values[-1]:,.2f}, FCF Ending: ${fcf_values[0]:,.2f}, Period: {len(fcf_values)}')

        return get_cagr(fcf_values, simple_cagr=False,
                       max_threshold=self.config.max_cagr_threshold,
                       default=self.config.default_cagr)

    def _get_raw_ebitda_cagr(self, inputs: DCFInputs) -> float:
        """Extract raw EBITDA CAGR from existing logic"""
        if inputs.ebitda_row is None:
            raise KeyError('EBITDA')
        ebitda_data = inputs.ebitda_row.dropna()
        ebitda_values = ebitda_data.values
        debug_print(f'Ebitda Beginning: ${ebitda_values[-1]:,.2f}, Ebitda Ending: ${ebitda_values[0]:,.2f}, Period: {len(ebitda_values)}')
        
        return get_cagr(ebitda_values,
                       max_threshold=self.config.max_cagr_threshold,
                       default=self.config.default_cagr,
                       simple_cagr=False)
    
    def _is_cyclical(self, sector: str, industry: str) -> bool:
        """Check if company is in cyclical sector/industry"""
        return (sector in self.cyclical_sectors or 
                industry in self.cyclical_industries)
    
    def _handle_cyclical_growth(self, ticker, raw_cagr: float, metric_type: str = "fcf") -> float:
        """Handle growth for cyclical companies"""
        debug_print(f"Applying cyclical adjustments for {metric_type.upper()}")
        
        # For severely declining cyclical companies (like MU with -63% FCF decline)
        if raw_cagr < -0.30:  # >30% decline
            debug_print(f"Severe decline detected ({raw_cagr:.1%}), using conservative negative growth")
            return max(raw_cagr * 0.2, -0.10)  # 20% of decline or -10% max negative
        
        # For moderately declining cyclical companies  
        elif raw_cagr < 0:
            debug_print(f"Negative growth detected ({raw_cagr:.1%}), using modest recovery")
            return max(raw_cagr * 0.5, -0.02)  # Half the decline or -2% max negative
        
        # For positive growth, cap at reasonable levels for cyclicals
        else:
            return min(raw_cagr, 0.08)  # Cap cyclical growth at 8%
    
    def _apply_growth_constraints(self, raw_cagr: float) -> float:
        """Apply general growth constraints"""
        # Cap extreme positive growth
        if raw_cagr > self.config.max_cagr_threshold:
            debug_print(f"Capping growth from {raw_cagr:.1%} to {self.config.max_cagr_threshold:.1%}")
            return self.config.max_cagr_threshold
        
        # Handle negative growth
        if raw_cagr < -0.20:  # >20% decline
            debug_print(f"Large decline detected ({raw_cagr:.1%}), using conservative projection")
            return max(raw_cagr * 0.5, 0.03)  # Half the decline or 3% min
        
        return raw_cagr