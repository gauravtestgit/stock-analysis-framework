from typing import Dict
from ....utils.debug_printer import debug_print
from ....utils.beta_calculator import BetaCalculator
from ....config.config import FinanceConfig, COST_OF_EQUITY_MARKET_RETURN, COST_OF_EQUITY_METHODS
from ....models.dcf_inputs import DCFInputs

class WACCCalculator:
    """Handles WACC and cost of capital calculations"""

    def __init__(self, config: FinanceConfig = None):
        self.config = config or FinanceConfig()

    def calculate_wacc(self, inputs: DCFInputs) -> Dict:
        """Calculate WACC with all components"""
        equity = self._calculate_cost_of_equity(inputs)
        cost_equity = equity['cost_equity']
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
            **equity,
            'debt_to_equity': debt_to_equity,
            'equity_weight': equity_weight,
            'debt_weight': debt_weight
        }

    def _calculate_cost_of_equity(self, inputs: DCFInputs) -> Dict:
        """Calculate cost of equity using CAPM, with the formula chosen by
        config.cost_of_equity_method (see FinanceConfig for both formulas).

        Returns cost_equity, risk_free_rate (the rate used, after any floor),
        risk_free_rate_observed (before the floor), equity_risk_premium (the
        premium actually applied), market_return (None unless that method is
        used), cost_of_equity_method, beta and beta_source."""
        method = self.config.cost_of_equity_method
        if method not in COST_OF_EQUITY_METHODS:
            raise ValueError(
                f"Unknown cost_of_equity_method {method!r}; expected one of {COST_OF_EQUITY_METHODS}"
            )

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
        observed_rf = self._get_risk_free_rate(inputs)

        if method == COST_OF_EQUITY_MARKET_RETURN:
            risk_free_rate = observed_rf
            market_return = self.config.market_return
            premium = market_return - risk_free_rate
        else:
            # An explicit override is the user's chosen rate, so only the
            # live-fetched yield is floored
            if self.config.risk_free_rate_override is not None:
                risk_free_rate = observed_rf
            else:
                risk_free_rate = max(observed_rf, self.config.risk_free_rate_floor)
            market_return = None
            premium = self.config.equity_risk_premium

        cost_equity = risk_free_rate + beta * premium
        debug_print(f'Cost of equity ({method}): {risk_free_rate:.4f} + {beta:.3f} x {premium:.4f}')
        return {
            'cost_equity': cost_equity,
            'cost_of_equity_method': method,
            'risk_free_rate': risk_free_rate,
            'risk_free_rate_observed': observed_rf,
            'equity_risk_premium': premium,
            'market_return': market_return,
            'beta': beta,
            'beta_source': calculator.source,
        }

    def _get_risk_free_rate(self, inputs: DCFInputs) -> float:
        """Risk-free rate from the 10-year treasury, or a scenario override if
        configured. Before any floor."""
        if self.config.risk_free_rate_override is not None:
            return self.config.risk_free_rate_override
        if inputs.risk_free_rate is None:
            debug_print("Warning: Could not fetch risk-free rate, using default")
            return 0.04  # Default 4%
        return inputs.risk_free_rate
