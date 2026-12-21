import numpy as np
from typing import Dict, Optional
from ....utils.debug_printer import debug_print
from ....config.config import FinanceConfig

# A stock's own EV/EBITDA above this is capped here rather than replaced by
# the sector default: replacing it meant 25.1x became 12x (COST, at 31x,
# lost over half its exit value) while KO at 24.6x kept its own
MAX_EXIT_MULTIPLE = 25.0

# The two terminal methods are flagged as disagreeing when the exit value is
# more than this multiple of the perpetuity value, or less than its inverse
METHOD_GAP_LIMIT = 2.0


def implied_perpetual_growth(terminal_value: float, fcf_future: float, wacc: float) -> float:
    """The growth rate forever that makes the perpetuity formula give
    terminal_value: solves TV = FCF x (1 + g) / (WACC - g) for g."""
    return (terminal_value * wacc - fcf_future) / (terminal_value + fcf_future)


def method_gap(perpetuity_value: float, multiple_value: float, fcf_future: float, wacc: float) -> Dict:
    """How far apart the two terminal values are: their ratio, the growth
    forever the exit value implies, and whether the gap is flagged. Empty
    when either value isn't positive (only one method is then used)."""
    if not (perpetuity_value and perpetuity_value > 0 and multiple_value and multiple_value > 0):
        return {}
    ratio = multiple_value / perpetuity_value
    flag = 'exit_high' if ratio > METHOD_GAP_LIMIT else 'exit_low' if ratio < 1 / METHOD_GAP_LIMIT else None
    return {'ratio': ratio, 'implied_growth': implied_perpetual_growth(multiple_value, fcf_future, wacc),
            'flag': flag}


class TerminalCalculator:
    """Handles terminal value calculations with dominance checks"""
    
    def __init__(self, config: FinanceConfig = None):
        self.config = config or FinanceConfig()

    def calculate_terminal_value(self, fcf_future: float, ebitda_future: float,
                               wacc: float, ev_to_ebitda: Optional[float]) -> Dict:
        """Calculate terminal value using hybrid approach"""

        # Calculate both methods
        perpetuity_value = self._perpetuity_growth_method(fcf_future, wacc)
        multiple_value = self._ebitda_multiple_method(ev_to_ebitda, ebitda_future)
        
        # Get average
        average_value = self._get_weighted_average(perpetuity_value, multiple_value)
        
        return {
            'terminal_value_pg': perpetuity_value,
            'terminal_value_ebitda_multiple': multiple_value,
            'average_terminal_value': average_value,
            'ev_ebitda_multiple_used': self._get_ebitda_multiple_used(ev_to_ebitda),
            'ev_ebitda_multiple_basis': self._multiple_basis(ev_to_ebitda),
            'terminal_growth_used': self._terminal_growth(wacc),
            'method_gap': method_gap(perpetuity_value, multiple_value, fcf_future, wacc),
        }

    def _terminal_growth(self, wacc: float) -> float:
        """The perpetuity growth rate, held at least 0.5 points below WACC."""
        growth_rate = self.config.default_terminal_growth
        if growth_rate >= wacc:
            growth_rate = min(self.config.default_terminal_growth, wacc - 0.005)
        return growth_rate
    
    def apply_terminal_caps(self, terminal_value: float, pv_fcf: float) -> Dict:
        """Apply terminal value dominance caps"""
        total_value = terminal_value + pv_fcf
        
        # Handle edge cases for terminal ratio calculation
        if total_value <= 0:
            # If total value is negative or zero, terminal dominance is not meaningful
            debug_print(f"Warning: Total value is {total_value:,.0f}, skipping terminal caps")
            return {
                'adjusted_terminal_value': terminal_value,
                'adjustment_factor': 1.0,
                'confidence_impact': 'Low',  # Low confidence due to negative total value
                'original_ratio': 1.0 if terminal_value > 0 else 0.0
            }
        
        terminal_ratio = terminal_value / total_value
        debug_print(f"Terminal value ratio: {terminal_ratio:.1%}")

        # Read the cap threshold from config each call (not a cached instance attribute) -
        # this is what makes the cap a per-scenario lever rather than a fixed global
        max_ratio = self.config.max_terminal_value_ratio

        # The cap formula below solves for the terminal value that hits the target
        # ratio, which is only algebraically valid when pv_fcf is positive - for
        # negative pv_fcf (near-term cash flows are a net drag, common for early-stage
        # growth/turnaround names) it produces a nonsensical, more-negative "capped"
        # value than pv_fcf itself. Skip the cap in that case and just flag low
        # confidence; turnaround-specific handling already exists separately in
        # DCFEngine._apply_risk_adjustments.
        if pv_fcf <= 0:
            if terminal_ratio > max_ratio and max_ratio < 1.0:
                debug_print(f"Terminal ratio {terminal_ratio:.1%} exceeds cap but pv_fcf is non-positive - "
                             f"cap formula not applicable here, leaving terminal value unadjusted")
                return {
                    'adjusted_terminal_value': terminal_value,
                    'adjustment_factor': 1.0,
                    'confidence_impact': 'Low',
                    'original_ratio': terminal_ratio
                }

        # Only apply caps if we have a reasonable max_ratio (< 1.0)
        if terminal_ratio > max_ratio and max_ratio < 1.0:
            debug_print(f"Terminal value dominance detected ({terminal_ratio:.1%}), applying caps")

            # Reduce terminal value to acceptable ratio
            max_terminal = pv_fcf * (max_ratio / (1 - max_ratio))
            adjustment_factor = max_terminal / terminal_value if terminal_value != 0 else 1.0

            return {
                'adjusted_terminal_value': max_terminal,
                'adjustment_factor': adjustment_factor,
                'confidence_impact': 'Low',  # Lower confidence due to high terminal dependence
                'original_ratio': terminal_ratio
            }

        return {
            'adjusted_terminal_value': terminal_value,
            'adjustment_factor': 1.0,
            'confidence_impact': 'None',
            'original_ratio': terminal_ratio
        }
    
    def _perpetuity_growth_method(self, fcf_future: float, wacc: float) -> float:
        """Calculate terminal value using perpetuity growth"""
        # Perpetuity growth model invalid for negative FCF
        if fcf_future <= 0:
            debug_print(f"Warning: Negative FCF ${fcf_future:,.0f} - perpetuity growth model not applicable")
            return 0

        growth_rate = self._terminal_growth(wacc)
        if growth_rate != self.config.default_terminal_growth:
            debug_print(f'Growth rate {self.config.default_terminal_growth} must be less than WACC {wacc}; '
                        f'using {growth_rate:.2%}')

        terminal_value_pg = fcf_future * (1 + growth_rate) / (wacc - growth_rate)
        debug_print(f"Terminal Value Perpetuity Growth: ${terminal_value_pg:,.0f}")
        return terminal_value_pg
    
    def _get_ebitda_multiple_used(self, ev_to_ebitda: Optional[float]) -> float:
        """Get the actual EV/EBITDA multiple used in calculations"""
        if ev_to_ebitda is None or ev_to_ebitda <= 0:
            return self.config.default_ev_ebitda_multiple
        return min(ev_to_ebitda, MAX_EXIT_MULTIPLE)

    @staticmethod
    def _multiple_basis(ev_to_ebitda: Optional[float]) -> str:
        """'reported', 'capped' (above MAX_EXIT_MULTIPLE) or 'default' (none usable)."""
        if ev_to_ebitda is None or ev_to_ebitda <= 0:
            return 'default'
        return 'capped' if ev_to_ebitda > MAX_EXIT_MULTIPLE else 'reported'

    def _ebitda_multiple_method(self, ev_to_ebitda: Optional[float], ebitda_future: float) -> float:
        """Calculate terminal value using EBITDA multiple"""
        ev_ebitda_multiple = self._get_ebitda_multiple_used(ev_to_ebitda)
        
        if ev_ebitda_multiple == self.config.default_ev_ebitda_multiple:
            debug_print(f"Warning: Using default EV/EBITDA multiple {ev_ebitda_multiple}x")
        else:
            debug_print(f'using retrieved EV/EBITDA multiple: {ev_ebitda_multiple}x')
        
        terminal_enterprise_value = ebitda_future * ev_ebitda_multiple
        debug_print(f"EV/EBITDA Multiple: {ev_ebitda_multiple:.1f}x")
        debug_print(f"Terminal Value EBITDA Multiple: ${terminal_enterprise_value:,.0f}")
        
        return terminal_enterprise_value
    
    def _get_weighted_average(self, perpetuity_value: float, multiple_value: float) -> float:
        """Get simple average (original DCF logic)"""
        # Handle None values
        if perpetuity_value is None or perpetuity_value <= 0:
            debug_print("Warning: Using only EBITDA multiple method (perpetuity growth unavailable)")
            return multiple_value
        if multiple_value is None or multiple_value <= 0:
            debug_print("Warning: Using only perpetuity growth method (EBITDA multiple unavailable)")
            return perpetuity_value
        
        # Simple equal weighting (original behavior)
        average_value = (perpetuity_value + multiple_value) / 2
        debug_print(f'Average Terminal Value: ${average_value:,.0f}')
        return average_value