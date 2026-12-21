from typing import Dict, Any, Optional
from ...interfaces.analyzer import IAnalyzer
from ...interfaces.data_provider import IDataProvider
from ...models.company import CompanyType
from ...models.dcf_inputs import DCFInputs
from ..calculators import dcf_yf_new as dcf_yf
from ..calculators.residual_income import uses_residual_income, value_equity as residual_income_value
from ..calculators.dcf_calculator.dcf_engine import lower_confidence
from ...config.config import FinanceConfig, COST_OF_EQUITY_MARKET_RETURN, other_cost_of_equity_method
from ...utils.currency import unconverted_reason
from ...utils.debug_printer import debug_print

class DCFAnalyzer(IAnalyzer):
    """DCF valuation analyzer implementation using original dcf_yf logic.

    Computes a Base Case (identical to the original single-scenario behavior)
    plus a few automatic alternative scenarios (Bull/Bear/Rate Shock), and an
    optional user-supplied Custom scenario if overrides are provided via
    data['dcf_overrides']. Top-level result fields always reflect the Base
    Case, unchanged - scenarios are nested under result['scenarios'].
    """

    def __init__(self, config: Optional[FinanceConfig] = None, run_preset_scenarios: bool = True,
                 data_provider: Optional[IDataProvider] = None):
        self.config = config if config is not None else FinanceConfig()
        # Bull/Bear/Rate-Shock cost extra compute (cheap, no new network calls -
        # they reuse the same DCF inputs as Base Case) but Forward Guidance adds
        # 3 genuinely separate analyst-estimate requests per stock. Batch runs
        # only ever read the top-level (base-case) predicted_price, never
        # result['scenarios'], so this lets batch skip all 5 preset scenarios.
        self.run_preset_scenarios = run_preset_scenarios
        if data_provider is None:
            from ..data_providers.yahoo_provider import YahooFinanceProvider
            data_provider = YahooFinanceProvider()
        self.data_provider = data_provider

    def analyze(self, ticker: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Perform DCF analysis using original dcf_yf functions"""
        try:
            company_info = data.get('company_info', {})
            sector = company_info.get('sector', '')
            industry = company_info.get('industry', '')
            quality_grade = data.get('quality_grade', 'C')
            company_type = data.get('company_type', CompanyType.MATURE_PROFITABLE)
            metrics = data.get('financial_metrics', {})
            # Get adjusted parameters from config
            params = self.config.get_adjusted_parameters(
                sector=sector,
                industry=industry,
                company_type=company_type,
                quality_grade=quality_grade
            )

            # Create temporary config with adjusted parameters
            base_tmp_config = FinanceConfig()
            base_tmp_config.use_default_ebitda_multiple = True
            base_tmp_config.default_ev_ebitda_multiple = params.get('ev_ebitda_multiple', base_tmp_config.default_ev_ebitda_multiple)
            base_tmp_config.max_cagr_threshold = params.get('max_cagr', base_tmp_config.max_cagr_threshold)
            base_tmp_config.default_terminal_growth = params.get('terminal_growth', base_tmp_config.default_terminal_growth)
            # The cost-of-equity formula and its inputs come from the analyzer's
            # config, so a config passed in is honoured by every scenario
            for capm_field in ('cost_of_equity_method', 'equity_risk_premium',
                               'risk_free_rate_floor', 'market_return'):
                setattr(base_tmp_config, capm_field, getattr(self.config, capm_field))

            # Pass company type for risk adjustments
            base_tmp_config.company_type = company_type

            # Fetched once and reused across every scenario run below
            try:
                inputs = self.data_provider.get_dcf_inputs(ticker)
            except Exception as e:
                raise Exception(f"DCF calculation failed: {e}")
            # A value in the wrong currency is worse than none
            problem = unconverted_reason(inputs.currency_conversion)
            if problem:
                raise Exception(problem)

            base = self._run_scenario(
                ticker, inputs, base_tmp_config, metrics, company_type,
                sector, industry, quality_grade, overrides={}
            )

            scenarios = {'base_case': base}
            if self.run_preset_scenarios:
                scenarios.update(self._run_preset_scenarios(
                    ticker, inputs, base_tmp_config, metrics, company_type,
                    sector, industry, quality_grade, base,
                    residual_income=uses_residual_income(inputs, base_tmp_config),
                ))

            dcf_overrides = data.get('dcf_overrides')
            if dcf_overrides:
                try:
                    custom_cfg = base_tmp_config.with_overrides(**dcf_overrides)
                    scenarios['custom'] = self._run_scenario(
                        ticker, inputs, custom_cfg, metrics, company_type,
                        sector, industry, quality_grade, overrides=dcf_overrides
                    )
                except Exception as e:
                    scenarios['custom'] = {'error': str(e)}

            # Top-level fields are exactly the Base Case's, unchanged from before
            # this scenario support was added - only the new 'scenarios' key is additive
            result = dict(base)
            result['scenarios'] = scenarios
            return result

        except Exception as e:
            return {'error': str(e)}

    def _run_preset_scenarios(self, ticker: str, inputs: DCFInputs, base_tmp_config: FinanceConfig,
                             metrics: Dict[str, Any], company_type, sector: str, industry: str,
                             quality_grade: str, base: Dict[str, Any],
                             residual_income: bool = False) -> Dict[str, Dict[str, Any]]:
        """Compute the automatic Bull/Bear/Rate-Shock/other-formula/Forward-Guidance
        scenarios. Each runs independently so one failing doesn't affect the Base
        Case or the others. Residual income valuations (banks, insurers,
        lenders) get their own Bull/Bear and no Forward Guidance."""
        # The rate the Base Case actually used, after any floor
        base_rf = base.get('dcf_calculations', {}).get('risk_free_rate')

        # Isolates Fed-move sensitivity - growth assumptions untouched. Under the
        # fixed-premium formula, rf + 1% raises cost_equity by exactly 1% for any
        # beta. Under the market-return formula, rf alone would change cost_equity
        # by (1-beta) per unit, which goes NEGATIVE for beta > 1 (a rate hike
        # would raise the price), so market_return moves by the same 1% to hold
        # the premium constant.
        rate_shock = {'risk_free_rate_override': (base_rf + 0.01) if base_rf is not None else None}
        if base_tmp_config.cost_of_equity_method == COST_OF_EQUITY_MARKET_RETURN:
            rate_shock['market_return'] = base_tmp_config.market_return + 0.01

        alt_method = other_cost_of_equity_method(base_tmp_config.cost_of_equity_method)

        preset_overrides = {
            # A much higher growth ceiling (still capped, not unbounded - a fully
            # open cap risks one data anomaly producing a non-credible number) so
            # real historical CAGR flows through for hypergrowth names that the
            # base sector/quality cap would otherwise clamp far below their actual
            # trajectory
            'bull_high_growth': {
                'max_cagr_threshold': 0.75,
            },
            # Tighter growth, lower terminal growth, and this is the scenario that
            # actually exercises the terminal-value dominance cap
            'bear': {
                'max_cagr_threshold': max(base_tmp_config.max_cagr_threshold * 0.5, 0.02),
                'default_terminal_growth': max(base_tmp_config.default_terminal_growth - 0.010, 0.005),
                'max_terminal_value_ratio': 0.85,
            },
            'rate_shock_100bps': rate_shock,
            # The same Base Case under the other cost-of-equity formula, so both
            # are always visible side by side. Keyed by the formula it uses
            # (coe_market_return or coe_equity_risk_premium).
            f'coe_{alt_method}': {
                'cost_of_equity_method': alt_method,
            },
            # Uses analyst next-year consensus growth (from earnings_estimate /
            # revenue_estimate) instead of historical CAGR - a genuinely different
            # signal (forward Wall Street consensus vs. backward realized trend),
            # not just a different cap on the same historical number. Falls back
            # to the identical Base Case behavior per-metric when analyst coverage
            # is thin or unavailable (see GrowthCalculator._get_forward_guidance_growth),
            # so max_cagr_threshold is deliberately left at the Base Case value.
            'forward_guidance': {
                'use_forward_guidance_growth': True,
            },
        }
        if residual_income:
            preset_overrides = {
                # Today's excess return over the cost of equity persists in full
                'bull_high_growth': {'excess_return_persistence': 1.0},
                # ROE 2 points lower, fading all the way to the cost of equity,
                # and lower terminal growth
                'bear': {
                    'excess_return_persistence': 0.0,
                    'roe_adjustment': -0.02,
                    'default_terminal_growth': max(base_tmp_config.default_terminal_growth - 0.010, 0.005),
                },
                'rate_shock_100bps': rate_shock,
                f'coe_{alt_method}': {'cost_of_equity_method': alt_method},
            }

        results = {}
        for name, overrides in preset_overrides.items():
            try:
                cfg = base_tmp_config.with_overrides(**overrides)
                results[name] = self._run_scenario(
                    ticker, inputs, cfg, metrics, company_type,
                    sector, industry, quality_grade, overrides=overrides
                )
            except Exception as e:
                debug_print(f"DCF scenario '{name}' failed for {ticker}: {e}")
                results[name] = {'error': str(e)}
        return results

    def _run_scenario(self, ticker: str, inputs: DCFInputs, cfg: FinanceConfig, metrics: Dict[str, Any],
                     company_type, sector: str, industry: str, quality_grade: str,
                     overrides: Dict[str, Any]) -> Dict[str, Any]:
        """Run one scenario against an adjusted config and shape the result.
        Banks, insurers and lenders are valued with the residual income model,
        everything else with the FCF DCF; both produce the same result shape."""
        residual_income = uses_residual_income(inputs, cfg)
        if residual_income:
            dcf_calcuations = residual_income_value(inputs, cfg)
        else:
            dcf_calcuations = dcf_yf.get_share_price(ticker_symbol=ticker, config=cfg, inputs=inputs)
        dcf_calcuations['currency_conversion'] = inputs.currency_conversion
        share_price = dcf_calcuations.get('share_price', 0) or 0
        equity_value = dcf_calcuations.get('equity_value', 0) or 0

        current_price = metrics.get('current_price', 0)

        if current_price > 0:
            upside_downside = ((share_price - current_price) / current_price) * 100
        else:
            upside_downside = 0

        # Apply valuation discount if applicable
        valuation_discount = self.config.type_adjustments_for(
            company_type
        ).get('valuation_discount', 0.0)

        if valuation_discount > 0:
            share_price *= (1 - valuation_discount)
            upside_downside = ((share_price - current_price) / current_price) * 100 if current_price > 0 else 0

        recommendation = self._generate_recommendation(upside_downside)

        if residual_income:
            model_parameters = {
                'model': 'Residual income (book value + excess returns)',
                'forecast_years': cfg.residual_income_years,
                'excess_return_persistence': f"{cfg.excess_return_persistence:.0%}",
                'roe_adjustment': f"{cfg.roe_adjustment:+.1%}" if cfg.roe_adjustment else None,
                'terminal_growth': f"{cfg.default_terminal_growth:.1%}",
            }
        else:
            model_parameters = {
                'max_cagr': f"{cfg.max_cagr_threshold:.1%}",
                'terminal_growth': f"{cfg.default_terminal_growth:.1%}",
                'max_terminal_value_ratio': f"{cfg.max_terminal_value_ratio:.0%}",
            }

        confidence = 'High' if getattr(company_type, 'value', company_type) == CompanyType.MATURE_PROFITABLE.value else 'Medium'
        # One step lower when the perpetuity and exit-multiple values disagree
        if ((dcf_calcuations or {}).get('terminal_method_gap') or {}).get('flag'):
            confidence = lower_confidence(confidence)

        return {
            'method': 'Residual Income Valuation' if residual_income else 'DCF Analysis',
            'applicable': True,
            'predicted_price': share_price,
            'current_price': current_price,
            'upside_downside_pct': upside_downside,
            'total_equity_value': equity_value,
            'confidence': confidence,
            'valuation': 'Undervalued' if upside_downside > 20 else 'Overvalued' if upside_downside < -20 else 'Fair Value',
            'recommendation': recommendation,
            'dcf_calculations': dcf_calcuations,
            'parameters_used': {
                **model_parameters,
                'sector': sector,
                'industry': industry,
                'quality_adjustment': quality_grade,
                'valuation_discount': f"{valuation_discount:.1%}" if valuation_discount > 0 else None
            },
            'config_deltas': overrides
        }

    def _generate_recommendation(self, upside_downside: float) -> str:
        """Generate recommendation based on upside/downside"""
        if upside_downside > 25:
            return "Strong Buy"
        elif upside_downside > 10:
            return "Buy"
        elif upside_downside < -25:
            return "Strong Sell"
        elif upside_downside < -10:
            return "Sell"
        else:
            return "Hold"

    def is_applicable(self, company_type: str) -> bool:
        """Check if the valuation applies to a company type. Financial companies
        are included: banks, insurers and lenders get the residual income model,
        the rest of the sector the normal DCF (see uses_residual_income)."""
        applicable_types = [
            CompanyType.MATURE_PROFITABLE.value,
            CompanyType.GROWTH_PROFITABLE.value,
            CompanyType.TURNAROUND.value,
            CompanyType.CYCLICAL.value,
            CompanyType.COMMODITY.value,
            CompanyType.REIT.value,
            CompanyType.FINANCIAL.value,
        ]
        return company_type in applicable_types
