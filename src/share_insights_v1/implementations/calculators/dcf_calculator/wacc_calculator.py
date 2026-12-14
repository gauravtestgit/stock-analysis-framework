from typing import Dict, Tuple
from ....utils.debug_printer import debug_print
from .cost_of_debt import cost_of_debt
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
        debt_weight, weight_basis = self._debt_weight(inputs)
        equity_weight = 1 - debt_weight
        # Debt is priced off the same risk-free rate as equity (after any
        # floor), so a rate shock moves both
        debt = cost_of_debt(inputs.income_statement, inputs.country, equity['risk_free_rate'], self.config)

        wacc = equity_weight * cost_equity + debt_weight * debt.after_tax

        debug_print(f'Cost of Equity: {cost_equity}')
        debug_print(f'Cost of debt: {debt.pre_tax:.4f} ({debt.rating}, coverage {debt.interest_coverage}) '
                    f'after tax {debt.after_tax:.4f} at {debt.tax_rate:.1%} ({debt.tax_basis})')
        debug_print(f'Debt weight: {debt_weight:.4f} ({weight_basis})')
        debug_print(f'WACC: {wacc}')

        return {
            'wacc': wacc,
            **equity,
            'cost_of_debt': debt.pre_tax,
            'after_tax_cost_of_debt': debt.after_tax,
            'credit_rating': debt.rating,
            'credit_spread': debt.spread,
            'interest_coverage': debt.interest_coverage,
            'coverage_years': debt.coverage_years,
            'tax_rate': debt.tax_rate,
            'tax_basis': debt.tax_basis,
            'equity_weight': equity_weight,
            'debt_weight': debt_weight,
            'debt_weight_basis': weight_basis,
        }

    @staticmethod
    def _debt_weight(inputs: DCFInputs) -> Tuple[float, str]:
        """Debt's share of the company's value at market prices:
        debt / (debt + market cap). Book debt-to-equity is only a fallback when
        there's no market cap: buybacks and unrecorded intangibles make book
        equity a poor measure of what the equity is worth."""
        debt = max(inputs.total_debt or 0.0, 0.0)
        market_cap = inputs.market_cap or 0.0
        if market_cap > 0:
            return debt / (debt + market_cap), 'market'
        book_ratio = (inputs.debt_to_equity_pct or 0) / 100
        if book_ratio > 0:
            return book_ratio / (1 + book_ratio), 'book'
        return 0.0, 'none'

    def cost_of_equity(self, inputs: DCFInputs) -> Dict:
        """CAPM cost of equity on its own, for valuations that discount equity
        cash flows directly (the residual income model)."""
        return self._calculate_cost_of_equity(inputs)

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
        observed_rf, rf_source = self._get_risk_free_rate(inputs)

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
            'risk_free_rate_source': rf_source,
            'equity_risk_premium': premium,
            'market_return': market_return,
            'beta': beta,
            'beta_source': calculator.source,
        }

    def _get_risk_free_rate(self, inputs: DCFInputs) -> Tuple[float, str]:
        """Risk-free rate (the provider's 10-year government bond yield for the
        reporting currency, or a scenario override if configured) and where it
        came from. Before any floor."""
        if self.config.risk_free_rate_override is not None:
            return self.config.risk_free_rate_override, 'override'
        if inputs.risk_free_rate is None:
            debug_print("Warning: Could not fetch risk-free rate, using default")
            return 0.04, 'default 4% (fetch failed)'
        return inputs.risk_free_rate, inputs.risk_free_rate_source or 'data provider'
