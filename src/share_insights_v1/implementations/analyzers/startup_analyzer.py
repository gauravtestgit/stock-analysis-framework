from typing import Dict, Any, Optional
from ...interfaces.analyzer import IAnalyzer
from ...models.company import CompanyType
from ...config.config import FinanceConfig
from ...utils.currency import unconverted_reason
from ...utils.income_stmt_helpers import get_revenue_row, REVENUE_KEYS, statement_frame
import numpy as np

class StartupAnalyzer(IAnalyzer):
    """Startup analysis for loss-making companies"""
    
    def __init__(self, config: Optional[FinanceConfig] = None):
        self.config = config if config is not None else FinanceConfig()
    
    def analyze(self, ticker: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Perform startup analysis"""
        try:
            metrics = data.get('financial_metrics', {})
            problem = unconverted_reason(metrics.get('currency_conversion'))
            if problem:
                return {'error': problem}
            company_info = data.get('company_info', {})
            sector = company_info.get('sector', '')
            industry = company_info.get('industry', '')
            statements = metrics.get('revenue_data_statements') or {}
            cashflow = statement_frame(statements.get('cashflow'))
            income_stmt = statement_frame(statements.get('annual_income_stmt'))
            balance_sheet = statement_frame(statements.get('annual_balance_sheet'))
            
            burn_rate = 0
            runway_quarters = 0
            
            if not cashflow.empty and 'Free Cash Flow' in cashflow.index:
                fcf_data = cashflow.loc['Free Cash Flow'].dropna()
                if len(fcf_data) > 0 and fcf_data.iloc[0] < 0:
                    burn_rate = abs(fcf_data.iloc[0]) / 4  # Quarterly burn
                    if metrics['total_cash'] > 0:
                        runway_quarters = metrics['total_cash'] / burn_rate
            
            # Enhanced revenue growth analysis

            revenue_growth_rates = []
            current_revenue = 0
            revenue_volatility = 0
            unreliable_revenue_periods = 0

            if not income_stmt.empty and any(k in income_stmt.index for k in REVENUE_KEYS):
                revenue_data = get_revenue_row(income_stmt).dropna()
                current_revenue = revenue_data.iloc[0]
                window = revenue_data.iloc[:min(len(revenue_data), 4)]

                # Lumpy, non-recurring revenue (common in pre-revenue biotech/startups -
                # a one-time licensing or milestone payment landing in one period and not
                # the next) makes YoY growth arithmetically correct but practically
                # meaningless. Confirmed on FDMT: a $37K year sandwiched between $20.7M
                # and $85.2M years produced a +230,195% YoY growth rate that got
                # classified as "Hypergrowth" and fed straight into the valuation
                # multiple. A period that's a sharp, isolated dip relative to BOTH its
                # neighbors (collapsed, then fully recovered the very next period) is a
                # reporting-timing artifact, not organic growth or decline - flag it and
                # exclude both growth comparisons that touch it, rather than let one bad
                # data point drive the whole revenue multiple.
                unreliable_idx = set()
                for i in range(1, len(window) - 1):
                    value, newer, older = window.iloc[i], window.iloc[i - 1], window.iloc[i + 1]
                    if newer > 0 and older > 0 and value < newer * 0.10 and value < older * 0.10:
                        unreliable_idx.add(i)

                for i in range(1, len(window)):
                    if i in unreliable_idx or (i - 1) in unreliable_idx:
                        unreliable_revenue_periods += 1
                        continue
                    if window.iloc[i] > 0:
                        growth = (window.iloc[i - 1] - window.iloc[i]) / window.iloc[i]
                        revenue_growth_rates.append(growth)

                # Calculate revenue volatility as risk factor
                if len(revenue_growth_rates) > 1:
                    revenue_volatility = np.std(revenue_growth_rates)
            
            runway_years = runway_quarters / 4 if runway_quarters > 0 else 0
            median_growth = np.median(revenue_growth_rates) if revenue_growth_rates else 0
            
            # Enhanced risk assessment
            risk_factors = []
            risk_score = 0  # 0-100 scale
            
            # Cash runway risks
            if runway_years < 0.5:
                risk_factors.append("CRITICAL: Less than 6 months cash runway")
                risk_score += 40
            elif runway_years < 1:
                risk_factors.append("CRITICAL: Less than 1 year cash runway")
                risk_score += 30
            elif runway_years < 2:
                risk_factors.append("HIGH: Less than 2 years cash runway")
                risk_score += 20
            elif runway_years < 3:
                risk_factors.append("MODERATE: Less than 3 years cash runway")
                risk_score += 10
            
            # Growth quality risks
            if median_growth < 0:
                risk_factors.append("CRITICAL: Declining revenue")
                risk_score += 25
            elif median_growth < 0.10:
                risk_factors.append("HIGH: Revenue growth below 10%")
                risk_score += 20
            elif median_growth < 0.20:
                risk_factors.append("MODERATE: Revenue growth below 20% startup threshold")
                risk_score += 10
            
            # Revenue volatility risk
            if revenue_volatility > 0.5:
                risk_factors.append("HIGH: Highly volatile revenue pattern")
                risk_score += 15
            elif revenue_volatility > 0.3:
                risk_factors.append("MODERATE: Volatile revenue pattern")
                risk_score += 10
            
            # Data quality risks
            if len(revenue_growth_rates) < 2:
                risk_factors.append("HIGH: Insufficient revenue history")
                risk_score += 15

            if unreliable_revenue_periods > 0:
                risk_factors.append(
                    f"DATA QUALITY: Excluded {unreliable_revenue_periods} revenue comparison(s) "
                    "distorted by an isolated near-zero period - likely one-time/non-recurring revenue"
                )
                risk_score += 10

            # Dilution risk - a cash-burning company can extend its runway by issuing new
            # shares rather than ever technically running out of cash, which the burn-rate/
            # runway figures alone don't capture. Confirmed real on FDMT: share count grew
            # from 32.6M to 57.6M (+76.6%) over the 4 annual periods yfinance returns.
            dilution_rate = None
            try:
                if not balance_sheet.empty and 'Ordinary Shares Number' in balance_sheet.index:
                    shares_history = balance_sheet.loc['Ordinary Shares Number'].dropna()
                    if len(shares_history) >= 2 and shares_history.iloc[-1] > 0:
                        years_span = len(shares_history) - 1
                        total_change = (shares_history.iloc[0] - shares_history.iloc[-1]) / shares_history.iloc[-1]
                        dilution_rate = total_change / years_span
            except Exception:
                dilution_rate = None

            if dilution_rate is not None:
                if dilution_rate > 0.20:
                    risk_factors.append(f"HIGH: Heavy share dilution (~{dilution_rate:.0%}/year)")
                    risk_score += 15
                elif dilution_rate > 0.10:
                    risk_factors.append(f"MODERATE: Notable share dilution (~{dilution_rate:.0%}/year)")
                    risk_score += 8

            # Sector-specific risks
            high_risk_sectors = ['Biotechnology', 'Energy', 'Materials']
            if sector in high_risk_sectors:
                risk_factors.append(f"SECTOR RISK: {sector} has high regulatory/commodity risks")
                risk_score += 10
            
            # Get startup-specific parameters from config
            startup_params = self.config.type_adjustments_for(
                CompanyType.STARTUP_LOSS_MAKING
            )
            base_multiple = startup_params.get('revenue_multiple_base', 2.0)
            growth_premium = startup_params.get('growth_multiple_premium', 1.5)
            startup_risk_premium = startup_params.get('risk_premium', 0.05)
            
            # Enhanced revenue multiple calculation using config
            growth_multiple = self.config.get_startup_revenue_multiple(median_growth, sector)
            
            # Apply severe risk adjustments to multiple
            risk_adjustment = 1.0
            
            # Critical cash runway discount
            if runway_years < 0.5:
                risk_adjustment *= 0.1  # 90% discount for <6 months runway
            elif runway_years < 1:
                risk_adjustment *= 0.3  # 70% discount for <1 year runway
            elif runway_years < 2:
                risk_adjustment *= 0.6  # 40% discount for <2 years runway
            
            # Declining revenue discount
            if median_growth < -0.1:  # >10% decline
                risk_adjustment *= 0.2  # Additional 80% discount
            elif median_growth < 0:  # Any decline
                risk_adjustment *= 0.5  # Additional 50% discount
            
            # Overall risk score discount
            if risk_score > 70:
                risk_adjustment *= 0.3  # Additional severe discount
            elif risk_score > 50:
                risk_adjustment *= 0.6  # Additional high discount
            
            adjusted_multiple = growth_multiple * risk_adjustment
            
            # Stage-based differentiation
            stage = "Unknown"
            stage_multiple = 1.0
            
            if current_revenue < 1e6:  # <$1M revenue
                stage = "Pre-Revenue/Seed"
                stage_multiple = 0.5
            elif current_revenue < 10e6:  # <$10M revenue
                stage = "Early Stage"
                stage_multiple = 0.7
            elif current_revenue < 100e6:  # <$100M revenue
                stage = "Growth Stage"
                stage_multiple = 1.0
            else:
                stage = "Late Stage"
                stage_multiple = 1.2
            
            final_multiple = adjusted_multiple * stage_multiple
            
            # Growth assessment with enhanced criteria
            growth_quality = "Unknown"
            if revenue_growth_rates:
                if median_growth > 1.0:  # >100% growth
                    growth_quality = "Hypergrowth (>100%)"
                elif median_growth > 0.50:
                    growth_quality = "Exceptional (50-100%)"
                elif median_growth > 0.30:
                    growth_quality = "Strong (30-50%)"
                elif median_growth > 0.15:
                    growth_quality = "Moderate (15-30%)"
                elif median_growth > 0:
                    growth_quality = "Weak (<15%)"
                else:
                    growth_quality = "Declining"
            
            # Conservative growth projections with risk adjustment
            growth_decay = 0.8 if median_growth > 0.5 else 0.9  # High growth decays faster
            projected_revenue_1yr = current_revenue * (1 + min(median_growth * 0.8, 0.40))  # More conservative
            projected_revenue_2yr = projected_revenue_1yr * (1 + min(median_growth * growth_decay * 0.6, 0.30))
            
            # Calculate enterprise values
            current_ev = current_revenue * final_multiple
            forward_ev_1yr = projected_revenue_1yr * final_multiple
            forward_ev_2yr = projected_revenue_2yr * final_multiple
            
            # Convert to equity value with debt handling
            total_debt = metrics['total_debt']
            total_cash = metrics['total_cash']
            net_debt = total_debt - total_cash
            shares_outstanding = metrics.get('shares_outstanding', 0)
            
            current_price_est = 0
            forward_price_1yr = 0
            forward_price_2yr = 0
            
            if shares_outstanding > 0:
                # For heavily leveraged companies, use asset-based approach
                if net_debt > current_ev * 0.8:  # Debt > 80% of EV
                    # Use revenue multiple approach with debt discount
                    debt_discount = min(0.8, net_debt / current_ev)  # Cap at 80% discount
                    current_price_est = max(0.1, (current_ev * (1 - debt_discount)) / shares_outstanding)
                    forward_price_1yr = max(0.1, (forward_ev_1yr * (1 - debt_discount)) / shares_outstanding)
                    forward_price_2yr = max(0.1, (forward_ev_2yr * (1 - debt_discount)) / shares_outstanding)
                else:
                    # Standard EV - Net Debt approach
                    current_price_est = max(0.1, (current_ev - net_debt) / shares_outstanding)
                    forward_price_1yr = max(0.1, (forward_ev_1yr - net_debt) / shares_outstanding)
                    forward_price_2yr = max(0.1, (forward_ev_2yr - net_debt) / shares_outstanding)
            
            # Enhanced recommendation logic aligned with valuation
            def get_startup_recommendation():
                current_price = metrics.get('current_price', 0)
                upside = ((current_price_est - current_price) / current_price * 100) if current_price > 0 else 0
                
                # Critical risks = Strong Sell regardless of valuation
                if runway_years < 0.5:
                    return "Strong Sell"
                elif risk_score > 70:
                    return "Strong Sell"
                elif runway_years < 1 and median_growth < 0:
                    return "Strong Sell"
                
                # Align recommendation with calculated upside
                elif upside > 100 and runway_years > 2 and median_growth > 0.2:
                    return "Speculative Buy"
                elif upside > 50 and runway_years > 1.5 and median_growth > 0.1:
                    return "Hold"
                elif upside > 0 and runway_years > 1:
                    return "Hold"
                else:
                    return "Sell"

            return {
                'method': 'Enhanced Startup Analysis',
                'stage': stage,
                'cash_runway_years': runway_years,
                'predicted_price': current_price_est,
                'price_1y': forward_price_1yr,
                'price_2y': forward_price_2yr,
                'quarterly_burn_rate': burn_rate,
                'revenue_growth_rates': [f"{rate:.1%}" for rate in revenue_growth_rates],
                'unreliable_revenue_periods': unreliable_revenue_periods,
                'median_growth': f"{median_growth:.1%}",
                'revenue_volatility': f"{revenue_volatility:.1%}",
                'growth_quality': growth_quality,
                'dilution_rate_annual': f"{dilution_rate:.1%}" if dilution_rate is not None else None,
                'risk_factors': risk_factors,
                'risk_score': risk_score,
                'recommendation': get_startup_recommendation(),
                'revenue_multiple_breakdown': {
                    'base_multiple': growth_multiple,
                    'risk_adjustment': risk_adjustment,
                    'stage_adjustment': stage_multiple,
                    'final_multiple': final_multiple
                },
                'current_revenue': current_revenue,
                'projected_revenue_1yr': projected_revenue_1yr,
                'projected_revenue_2yr': projected_revenue_2yr,
                'implied_value_estimate': current_revenue * final_multiple if current_revenue > 0 else 0,
                'confidence_level': 'Very Low - Speculative' if risk_score > 40 else 'Low - High Risk',
                'investment_type': 'Venture Capital Style - Total Loss Possible'
            }
            
        except Exception as e:
            # self.error_analysis.append(f"startup_analysis():{str(e)}")
            return {'error': f"Startup analysis failed: {e}"}
            
        except Exception as e:
            return {'error': str(e)}
    
    def _calculate_risk_score(self, revenue_growth: float, runway_years: float, revenue: float) -> float:
        """Calculate risk score for startup"""
        risk_score = 0
        
        # Revenue risk (40 points)
        if revenue < 10_000_000:  # Less than $10M
            risk_score += 20
        elif revenue < 50_000_000:  # Less than $50M
            risk_score += 10
        
        # Growth risk (30 points)
        if revenue_growth < 0.1:  # Less than 10%
            risk_score += 30
        elif revenue_growth < 0.2:  # Less than 20%
            risk_score += 15
        
        # Runway risk (30 points)
        if runway_years < 1:
            risk_score += 30
        elif runway_years < 2:
            risk_score += 20
        elif runway_years < 3:
            risk_score += 10
        
        return min(risk_score, 100)
    
    def _generate_startup_recommendation(self, risk_score: float, runway_years: float, 
                                       revenue_growth: float, estimated_value: float, 
                                       market_cap: float) -> str:
        """Generate startup recommendation"""
        if runway_years < 1:
            return "AVOID - Critical runway risk"
        elif risk_score > 70:
            return "AVOID - Too many risk factors"
        elif revenue_growth > 0.5 and runway_years > 2:
            return "SPECULATIVE BUY - HIGH REWARD/HIGH RISK"
        elif revenue_growth > 0.2 and runway_years > 1.5:
            return "SPECULATIVE BUY - Monitor closely"
        else:
            return "HOLD/AVOID - High uncertainty"
    
    def is_applicable(self, company_type: str) -> bool:
        """Startup analysis only applies to loss-making companies"""
        return company_type == CompanyType.STARTUP_LOSS_MAKING.value