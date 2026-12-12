from typing import Dict
from ....utils.debug_printer import debug_print
from ....utils.beta_calculator import BetaCalculator
from ....config.config import FinanceConfig
from ....models.dcf_inputs import DCFInputs

class WACCCalculator:
    """Handles WACC and cost of capital calculations"""

    def __init__(self, config: FinanceConfig = None):
        self.config = config or FinanceConfig()

    def calculate_wacc(self, inputs: DCFInputs) -> Dict:
        """Calculate WACC with all components"""
        cost_equity, risk_free_rate, beta, beta_source = self._calculate_cost_of_equity(inputs)
        debt_to_equity = inputs.debt_to_equity_pct / 100

        debug_print(f'Cost of Equity: {cost_equity}')
        debug_print(f'Debt to Equity: {debt_to_equity:.2f}')

        # Calculate weights
        if debt_to_equity == 0 or debt_to_equity is None:
            equity_weight = 1.0
            debt_weight = 0.0
        else:
            equity_weight = 1 / (1 + debt_to_equity)
            debt_weight = debt_to_equity / (1 + debt_to_equity)

        wacc = (equity_weight * cost_equity +
                debt_weight * self.config.cost_of_debt * (1 - self.config.tax_rate))

        debug_print(f'WACC: {wacc}')

        return {
            'wacc': wacc,
            'cost_equity': cost_equity,
            'risk_free_rate': risk_free_rate,
            'beta': beta,
            'beta_source': beta_source,
            'debt_to_equity': debt_to_equity,
            'equity_weight': equity_weight,
            'debt_weight': debt_weight
        }

    def _calculate_cost_of_equity(self, inputs: DCFInputs):
        """Calculate cost of equity using CAPM.
        Returns (cost_equity, risk_free_rate, beta, beta_source)."""
        income_stmt = inputs.income_statement
        net_income = income_stmt.loc['Net Income'] if not income_stmt.empty and 'Net Income' in income_stmt.index else None
        calculator = BetaCalculator(
            symbol=inputs.symbol,
            reported_beta=inputs.beta,
            industry=inputs.industry,
            sector=inputs.sector,
            market_cap=inputs.market_cap,
            debt_to_equity_pct=inputs.debt_to_equity_pct,
            net_income=net_income,
            # Through the property so the history is fetched at most once
            # per analysis, however many scenarios run.
            price_history_loader=lambda: inputs.beta_price_history,
        )
        beta = calculator.get_beta_with_fallbacks()
        risk_free_rate = self._get_risk_free_rate(inputs)

        cost_equity = risk_free_rate + beta * (self.config.market_return - risk_free_rate)
        return cost_equity, risk_free_rate, beta, calculator.source

    def _get_risk_free_rate(self, inputs: DCFInputs) -> float:
        """Risk-free rate from the 10-year treasury, or a scenario override if configured"""
        if self.config.risk_free_rate_override is not None:
            return self.config.risk_free_rate_override
        if inputs.risk_free_rate is None:
            debug_print("Warning: Could not fetch risk-free rate, using default")
            return 0.04  # Default 4%
        return inputs.risk_free_rate
