from typing import Dict
from .growth_calculator import GrowthCalculator
from .terminal_calculator import TerminalCalculator
from .wacc_calculator import WACCCalculator
from .fcf_projector import FCFProjector
from .interest_addback import add_back_interest
from ....utils.debug_printer import debug_print
from ....config.config import FinanceConfig
from ....models.dcf_inputs import DCFInputs

def lower_confidence(level: str) -> str:
    """One step down: High -> Medium -> Low."""
    return {'High': 'Medium', 'Medium': 'Low'}.get(level, level)


class DCFEngine:
    """Main DCF calculation engine orchestrating all components"""
    
    def __init__(self, config: FinanceConfig = None):
        self.config = config or FinanceConfig()
        self.growth_calc = GrowthCalculator(config)
        self.terminal_calc = TerminalCalculator(config)
        self.wacc_calc = WACCCalculator(config)
        self.fcf_projector = FCFProjector()
    
    def calculate_dcf(self, ticker_symbol: str, inputs: DCFInputs) -> Dict:
        """Main DCF calculation using config parameters (already adjusted by analyzer).
        The same `inputs` can be reused across several scenario runs."""
        # Get company type from config (passed by analyzer)
        company_type = getattr(self.config, 'company_type', None)
        
        # Use the config as-is (already adjusted by DCF analyzer)
        # Update components with config
        self.growth_calc.config = self.config
        self.terminal_calc.config = self.config
        
        try:
            # 1. Calculate WACC
            wacc_data = self.wacc_calc.calculate_wacc(inputs)
            wacc = wacc_data['wacc']

            # 1b. Value free cash flow before interest: it's discounted at WACC
            # and net debt is subtracted below, so interest must not also come
            # out of the cash flow
            inputs, interest_addback = add_back_interest(inputs, wacc_data['tax_rate'])

            # 2. Calculate growth rates
            fcf_cagr = self.growth_calc.calculate_fcf_cagr(inputs)
            ebitda_cagr = self.growth_calc.calculate_ebitda_cagr(inputs)

            debug_print(f'FCF CAGR: {fcf_cagr}')
            debug_print(f'EBITDA CAGR: {ebitda_cagr}')

            # 2b. Forward guidance summary for display - only built when this
            # scenario actually uses it, so other scenarios don't pay for the
            # extra analyst-estimate requests
            forward_guidance = (
                self.growth_calc.get_forward_guidance_summary(inputs)
                if self.config.use_forward_guidance_growth else {}
            )

            # 3. Project future cash flows
            projected_fcf = self.fcf_projector.project_cash_flows(inputs, fcf_cagr, self.config.years)
            fcf_future = self.fcf_projector.project_future_metric(inputs, 'FCF', fcf_cagr, self.config.years)
            ebitda_future = self.fcf_projector.project_future_metric(inputs, 'EBITDA', ebitda_cagr, self.config.years)
            
            # 4. Calculate present values
            pv_fcf_list = self.fcf_projector.calculate_present_values(projected_fcf, wacc)
            pv_fcf = sum(pv_fcf_list)
            debug_print(f'PV FCF: ${pv_fcf:,.0f}')
            
            # 5. Calculate terminal value
            terminal_data = self.terminal_calc.calculate_terminal_value(
                fcf_future, ebitda_future, wacc, inputs.ev_to_ebitda
            )
            
            # 6. Discount terminal value to present value
            undiscounted_terminal_value = terminal_data['average_terminal_value']
            pv_terminal_value = self.fcf_projector.calculate_pv_terminal_value(
                undiscounted_terminal_value, wacc, self.config.years
            )
            
            # 7. Calculate terminal ratio using discounted values
            terminal_caps = self.terminal_calc.apply_terminal_caps(
                pv_terminal_value, pv_fcf
            )
            
            # 8. Calculate enterprise and equity values - uses the (possibly capped)
            # adjusted_terminal_value from step 7, not the raw pv_terminal_value, so
            # the terminal dominance cap actually affects the result when enabled
            enterprise_value = pv_fcf + terminal_caps['adjusted_terminal_value']
            equity_data = self._calculate_equity_value(inputs, enterprise_value)
            
            # 9. Apply risk adjustments for extreme cases
            risk_adjusted_equity = self._apply_risk_adjustments(
                equity_data, terminal_caps, company_type, pv_fcf
            )
            
            # 10. Determine confidence based on adjustments
            confidence = self._calculate_confidence(terminal_caps, terminal_data.get('method_gap'))
            
            # 11. Compile results
            return self._compile_results(
                ticker_symbol, inputs, wacc_data, fcf_cagr, ebitda_cagr,
                fcf_future, ebitda_future, terminal_data, terminal_caps,
                projected_fcf, pv_fcf_list, pv_fcf, pv_terminal_value,
                enterprise_value, risk_adjusted_equity, confidence, forward_guidance,
                interest_addback
            )
            
        except Exception as e:
            debug_print(f"DCF calculation error: {e}")
            raise Exception(f"DCF calculation failed: {str(e)}")
    
    def _calculate_equity_value(self, inputs: DCFInputs, enterprise_value: float) -> Dict:
        """Calculate equity value using original DCF logic"""
        total_debt = inputs.total_debt
        total_cash = inputs.total_cash
        
        debug_print(f'Total Debt: ${total_debt:,.0f}, Total Cash: ${total_cash:,.0f}')
        debug_print(f'Enterprise Value: ${enterprise_value:,.0f}, Net Debt: ${total_debt-total_cash:,.2f}')
        
        # Original logic: simple net debt calculation
        adjusted_debt = total_debt - total_cash
        equity_value = enterprise_value - adjusted_debt
        
        debug_print(f'Equity Value: ${equity_value:,.0f}')
        
        shares_outstanding = inputs.shares_outstanding
        share_price = equity_value / shares_outstanding if shares_outstanding > 0 else 0

        debug_print(f'Share Price: ${share_price:.2f}')
        debug_print(f'Ticker, DCF Share Price, Last Close Price\\n{inputs.symbol}, ${share_price:.2f}, ${inputs.previous_close:.2f}')
        
        return {
            'total_debt': total_debt,
            'total_cash': total_cash,
            'adjusted_debt': adjusted_debt,
            'equity_value': equity_value,
            'shares_outstanding': shares_outstanding,
            'share_price': share_price
        }
    
    def _apply_risk_adjustments(self, equity_data: Dict, terminal_caps: Dict, 
                               company_type, pv_fcf: float) -> Dict:
        """Apply risk adjustments for extreme valuation cases"""
        from ....models.company import CompanyType
        
        original_share_price = equity_data['share_price']
        adjusted_share_price = original_share_price
        risk_discount = 0.0
        
        # Apply extreme case discount for turnaround companies with impossible terminal dominance
        # Handle both string and enum company_type values
        is_turnaround = (company_type == CompanyType.TURNAROUND or 
                        company_type == CompanyType.TURNAROUND.value or
                        str(company_type).lower() == 'turnaround')
        
        if (is_turnaround and 
            pv_fcf < 0 and 
            terminal_caps['original_ratio'] > 1.0):
            
            # Calculate logical discount based on terminal dominance severity
            base_discount = 0.40  # Base discount for negative FCF turnaround
            
            # Additional penalty for mathematical impossibility
            excess_dominance = max(0, terminal_caps['original_ratio'] - 1.0)
            dominance_penalty = min(0.40, excess_dominance * 2.0)
            
            risk_discount = min(0.80, base_discount + dominance_penalty)
            adjusted_share_price = original_share_price * (1 - risk_discount)
            
            debug_print(f"Risk adjustment applied: {risk_discount:.0%} discount")
            debug_print(f"Original price: ${original_share_price:.2f} -> Adjusted: ${adjusted_share_price:.2f}")
        
        # Return updated equity data
        return {
            **equity_data,
            'share_price': adjusted_share_price,
            'original_share_price': original_share_price,
            'risk_discount': risk_discount
        }
    
    def _calculate_confidence(self, terminal_caps: Dict, gap: Dict = None) -> str:
        """Confidence from terminal value dominance, one step lower when the
        two terminal methods disagree (see terminal_calculator.method_gap)"""
        if terminal_caps['original_ratio'] > 0.90:
            level = "Low"
        elif terminal_caps['original_ratio'] > 0.80:
            level = "Medium"
        else:
            level = "High"
        return lower_confidence(level) if (gap or {}).get('flag') else level
    
    def _compile_results(self, ticker_symbol: str, inputs: DCFInputs, wacc_data: Dict,
                        fcf_cagr: float, ebitda_cagr: float, fcf_future: float,
                        ebitda_future: float, terminal_data: Dict, terminal_caps: Dict,
                        projected_fcf: list, pv_fcf_list: list, pv_fcf: float,
                        pv_terminal_value: float, enterprise_value: float,
                        equity_data: Dict, confidence: str, forward_guidance: Dict = None,
                        interest_addback: Dict = None) -> Dict:
        """Compile all results into final dictionary"""

        return {
            'wacc': wacc_data['wacc'],
            'cost_equity': wacc_data['cost_equity'],
            'cost_of_equity_method': wacc_data['cost_of_equity_method'],
            'risk_free_rate': wacc_data['risk_free_rate'],
            'risk_free_rate_observed': wacc_data['risk_free_rate_observed'],
            'risk_free_rate_source': wacc_data['risk_free_rate_source'],
            'equity_risk_premium': wacc_data['equity_risk_premium'],
            'market_return': wacc_data['market_return'],
            'beta': wacc_data['beta'],
            'beta_source': wacc_data['beta_source'],
            'cost_of_debt': wacc_data['cost_of_debt'],
            'after_tax_cost_of_debt': wacc_data['after_tax_cost_of_debt'],
            'credit_rating': wacc_data['credit_rating'],
            'credit_spread': wacc_data['credit_spread'],
            'interest_coverage': wacc_data['interest_coverage'],
            'tax_rate': wacc_data['tax_rate'],
            'tax_basis': wacc_data['tax_basis'],
            'debt_weight': wacc_data['debt_weight'],
            'debt_weight_basis': wacc_data['debt_weight_basis'],
            'forward_guidance': forward_guidance or {},
            'ev_ebitda_multiple': inputs.ev_to_ebitda if inputs.ev_to_ebitda is not None else self.config.default_ev_ebitda_multiple,
            'ev_ebitda_multiple_used': terminal_data.get('ev_ebitda_multiple_used', self.config.default_ev_ebitda_multiple),
            'ev_ebitda_multiple_basis': terminal_data.get('ev_ebitda_multiple_basis'),
            'terminal_method_gap': terminal_data.get('method_gap') or {},
            'fcf_cagr': fcf_cagr,
            'ebitda_cagr': ebitda_cagr,
            'fcf_future': fcf_future,
            'ebitda_future': ebitda_future,
            'terminal_value_pg': terminal_data['terminal_value_pg'],
            'terminal_value_ebitda_multiple': terminal_data['terminal_value_ebitda_multiple'],
            'average_terminal_value': terminal_data['average_terminal_value'],
            'adjusted_terminal_value': terminal_caps['adjusted_terminal_value'],
            'terminal_adjustment_factor': terminal_caps['adjustment_factor'],
            'projected_free_cash_flows': projected_fcf,
            'present_value_free_cash_flows': pv_fcf_list,
            'pv_fcf': pv_fcf,
            'pv_terminal_value': pv_terminal_value,
            'enterprise_value': enterprise_value,
            'adjusted_debt': equity_data['adjusted_debt'],
            'equity_value': equity_data['equity_value'],
            'share_price': equity_data['share_price'],
            'ticker_symbol': ticker_symbol,
            'last_close_price': inputs.previous_close,
            'confidence': confidence,
            'terminal_ratio': terminal_caps['original_ratio'],
            # Inputs to each step, so the workings can be checked by hand
            'equity_weight': wacc_data['equity_weight'],
            'base_fcf': self._latest_value(inputs.fcf_row),   # before interest when interest was added back
            'interest_addback': interest_addback or {},
            'base_ebitda': self._latest_value(inputs.ebitda_row),
            'projection_years': self.config.years,
            'terminal_growth': terminal_data.get('terminal_growth_used'),
            'max_terminal_value_ratio': self.config.max_terminal_value_ratio,
            'total_debt': equity_data['total_debt'],
            'total_cash': equity_data['total_cash'],
            'shares_outstanding': equity_data['shares_outstanding'],
            'original_share_price': equity_data['original_share_price'],
            'risk_discount': equity_data['risk_discount'],
        }

    @staticmethod
    def _latest_value(row):
        """Most recent reported value as a float, or None."""
        if row is None or len(row) == 0:
            return None
        value = row.iloc[0]
        return None if value != value else float(value)  # NaN -> None