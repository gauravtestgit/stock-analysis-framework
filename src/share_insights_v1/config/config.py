import functools
import os
from dataclasses import dataclass, field
from typing import Dict, Optional
from enum import Enum

from dotenv import load_dotenv

# Values for FinanceConfig.cost_of_equity_method
COST_OF_EQUITY_ERP = 'equity_risk_premium'
COST_OF_EQUITY_MARKET_RETURN = 'market_return'
COST_OF_EQUITY_METHODS = (COST_OF_EQUITY_ERP, COST_OF_EQUITY_MARKET_RETURN)
COST_OF_EQUITY_ENV_VAR = 'DCF_COST_OF_EQUITY_METHOD'


@functools.cache
def _load_env_once() -> None:
    # Read .env here too, so the setting doesn't depend on which module
    # happened to call load_dotenv first. Existing environment variables win.
    load_dotenv()


def default_cost_of_equity_method() -> str:
    """The cost-of-equity formula for the headline DCF: DCF_COST_OF_EQUITY_METHOD
    from the environment or .env, else the fixed equity risk premium. Read each
    time a FinanceConfig is built, so a running process picks up an environment
    change only after a restart (.env is read once)."""
    _load_env_once()
    raw = os.environ.get(COST_OF_EQUITY_ENV_VAR, '').strip().lower()
    if not raw:
        return COST_OF_EQUITY_ERP
    if raw not in COST_OF_EQUITY_METHODS:
        raise ValueError(
            f"{COST_OF_EQUITY_ENV_VAR}={raw!r} is not valid; use one of: {', '.join(COST_OF_EQUITY_METHODS)}"
        )
    return raw


def other_cost_of_equity_method(method: str) -> str:
    """The formula that isn't `method`, for the side-by-side DCF scenario."""
    return COST_OF_EQUITY_MARKET_RETURN if method == COST_OF_EQUITY_ERP else COST_OF_EQUITY_ERP

class CompanyType(Enum):
    MATURE_PROFITABLE = "mature_profitable"
    GROWTH_PROFITABLE = "growth_profitable"
    CYCLICAL = "cyclical"
    TURNAROUND = "turnaround"
    STARTUP_LOSS_MAKING = "startup_loss_making"
    REIT = "reit"
    FINANCIAL = "financial"
    COMMODITY = "commodity"

@dataclass
class IndustryConfig:
    """Configuration for specific industry parameters"""
    max_cagr: float
    terminal_growth: float
    ev_ebitda_multiple: float
    pe_multiple: float
    ps_multiple: float
    pb_multiple: float
    cyclical_discount: float = 0.0
    risk_premium: float = 0.0

@dataclass
class FinanceConfig:
    # Base CAGR Configuration
    max_cagr_threshold: float = 0.15
    min_cagr_threshold: float = -0.10
    default_cagr: float = 0.05
    
    # Base DCF Configuration
    default_terminal_growth: float = 0.025
    default_discount_rate: float = 0.10
    default_tax_rate: float = 0.21
    
    # Data Quality Thresholds
    min_data_points: int = 3
    max_ev_ebitda_multiple: float = 25.0
    default_ev_ebitda_multiple: float = 12.0
    use_default_ebitda_multiple: bool = False
    
    # Return configs
    years: int = 5

    # Residual income (excess return) model for banks, lenders and insurers
    # (see calculators/residual_income.py). For them debt is raw material, not
    # financing, so the FCF/WACC DCF doesn't fit and Yahoo reports no EBITDA.
    #   value = book equity + PV of (ROE - cost of equity) x book equity
    # Financial Services companies use it when their industry is listed here,
    # their symbol is listed, or they report no EBITDA. The rest of the sector
    # (card networks, asset managers, exchanges) uses the normal DCF.
    residual_income_industries: tuple = (
        'Banks - Diversified', 'Banks - Regional', 'Mortgage Finance',
        'Insurance - Life', 'Insurance - Property & Casualty', 'Insurance - Diversified',
        'Insurance - Reinsurance', 'Insurance - Specialty',
    )
    # Lenders whose statements happen to include EBITDA
    residual_income_symbols: tuple = ('KLAR',)
    # ROE fades linearly from its recent average (year 1) to the long-run ROE
    # (final year) over residual_income_years. Long-run ROE = cost of equity +
    # excess_return_persistence x (recent ROE - cost of equity) when ROE is
    # above the cost of equity; below it, ROE recovers fully to the cost of
    # equity (a business earning less than its cost of equity recovers or
    # shrinks; it doesn't destroy value forever). roe_adjustment shifts the
    # starting ROE (the bear scenario uses it).
    residual_income_years: int = 5
    excess_return_persistence: float = 0.5
    roe_adjustment: float = 0.0
    # Years of history averaged for ROE and the payout ratio (dividends + buybacks)
    residual_income_history_years: int = 4

    # Cost of debt (see dcf_calculator/cost_of_debt.py):
    #   pre-tax = rf + credit spread for the rating implied by interest coverage,
    #   coverage = operating income / interest expense, both summed over the last
    #   coverage_years years, so one bad year doesn't set the rating.
    # Spreads: Damodaran, large non-financial firms, January 2026
    # (pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/ratings.html).
    # Rows are (coverage must exceed, rating, spread), highest first.
    credit_spreads: tuple = (
        (8.5, 'AAA', 0.0040),
        (6.5, 'AA', 0.0055),
        (5.5, 'A+', 0.0070),
        (4.25, 'A', 0.0078),
        (3.0, 'A-', 0.0089),
        (2.5, 'BBB', 0.0111),
        (2.25, 'BB+', 0.0138),
        (2.0, 'BB', 0.0184),
        (1.75, 'B+', 0.0275),
        (1.5, 'B', 0.0321),
        (1.25, 'B-', 0.0509),
        (0.8, 'CCC', 0.0885),
        (0.65, 'CC', 0.1261),
        (0.2, 'C', 0.1600),
        (float('-inf'), 'D', 0.1900),
    )
    coverage_years: int = 4
    # Used when interest expense or operating income isn't reported
    default_credit_rating: str = 'BB'
    default_credit_spread: float = 0.0184

    # Tax shield on interest: zero when pretax income over coverage_years sums to
    # a loss, else the headline statutory corporate rate for the company's
    # country (Yahoo's country name), else tax_rate.
    tax_rate: float = 0.21
    country_tax_rates: Dict[str, float] = field(default_factory=lambda: {
        'United States': 0.21,
        'Australia': 0.30,
        'New Zealand': 0.28,
        'Canada': 0.265,
        'United Kingdom': 0.25,
        'Ireland': 0.125,
        'Netherlands': 0.258,
        'Sweden': 0.206,
        'Singapore': 0.17,
        'Hong Kong': 0.165,
    })

    # Cost of equity (CAPM). cost_of_equity_method picks the formula:
    #   COST_OF_EQUITY_ERP ('equity_risk_premium'):
    #       cost_equity = max(rf, risk_free_rate_floor) + beta * equity_risk_premium
    #       The premium is fixed, so a move in rf moves cost_equity one-for-one
    #       for every beta.
    #   COST_OF_EQUITY_MARKET_RETURN ('market_return'):
    #       cost_equity = rf + beta * (market_return - rf)
    #       The original formula. The premium is whatever is left after rf, so it
    #       shrinks as rf rises (3.07% at rf 4.93%), and for beta > 1 a higher rf
    #       lowers cost_equity. No floor is applied.
    # rf is the 10-year government bond yield of the company's reporting
    # currency: live US Treasury (^TNX) for most, the hand-maintained table in
    # config/risk_free_rates.py for NZD and AUD, unless risk_free_rate_override
    # is set. The floor applies to all of them.
    # An explicit override is used as given, never floored.
    # The default comes from DCF_COST_OF_EQUITY_METHOD (see
    # default_cost_of_equity_method); every DCF also runs the other formula as a
    # scenario, so both numbers are always visible.
    cost_of_equity_method: str = field(default_factory=default_cost_of_equity_method)
    equity_risk_premium: float = 0.055
    risk_free_rate_floor: float = 0.04
    market_return: float = 0.08

    # Not read by the DCF, which uses the 10-year government bond yield above
    risk_free_rate: float = 0.045

    # DCF scenario levers - defaults reproduce the historical (uncapped/live-fetched) behavior
    max_terminal_value_ratio: float = 1.0  # 1.0 = terminal value dominance cap disabled
    risk_free_rate_override: Optional[float] = None  # None = the reporting currency's 10-year yield
    use_forward_guidance_growth: bool = False  # True = prefer analyst next-year consensus
    # growth over historical CAGR, falling back to historical CAGR when coverage is thin
    
    # Industry-specific configurations
    industry_configs: Dict[str, IndustryConfig] = field(default_factory=lambda: {
        # Technology Sectors
        'Technology': IndustryConfig(
            max_cagr=0.20, terminal_growth=0.030, ev_ebitda_multiple=18.0,
            pe_multiple=25.0, ps_multiple=6.0, pb_multiple=3.5
        ),
        'Software - Application': IndustryConfig(
            max_cagr=0.25, terminal_growth=0.035, ev_ebitda_multiple=22.0,
            pe_multiple=35.0, ps_multiple=8.0, pb_multiple=4.0
        ),
        'Software - Infrastructure': IndustryConfig(
            max_cagr=0.15, terminal_growth=0.025, ev_ebitda_multiple=16.0,
            pe_multiple=22.0, ps_multiple=5.0, pb_multiple=3.0
        ),
        'Semiconductors': IndustryConfig(
            max_cagr=0.18, terminal_growth=0.030, ev_ebitda_multiple=20.0,
            pe_multiple=28.0, ps_multiple=4.0, pb_multiple=3.5, cyclical_discount=0.10
        ),
        
        # Healthcare
        'Healthcare': IndustryConfig(
            max_cagr=0.12, terminal_growth=0.030, ev_ebitda_multiple=15.0,
            pe_multiple=22.0, ps_multiple=4.0, pb_multiple=2.8
        ),
        'Biotechnology': IndustryConfig(
            max_cagr=0.30, terminal_growth=0.035, ev_ebitda_multiple=25.0,
            pe_multiple=45.0, ps_multiple=12.0, pb_multiple=4.0, risk_premium=0.02
        ),
        'Drug Manufacturers - Major': IndustryConfig(
            max_cagr=0.08, terminal_growth=0.025, ev_ebitda_multiple=12.0,
            pe_multiple=16.0, ps_multiple=3.0, pb_multiple=2.5
        ),
        
        # Financial Services
        'Financial Services': IndustryConfig(
            max_cagr=0.08, terminal_growth=0.020, ev_ebitda_multiple=10.0,
            pe_multiple=12.0, ps_multiple=2.5, pb_multiple=1.2
        ),
        'Banks - Regional': IndustryConfig(
            max_cagr=0.06, terminal_growth=0.020, ev_ebitda_multiple=8.0,
            pe_multiple=10.0, ps_multiple=2.0, pb_multiple=1.0
        ),
        'Fintech': IndustryConfig(  # Added for TIGR-like companies
            max_cagr=0.25, terminal_growth=0.030, ev_ebitda_multiple=20.0,
            pe_multiple=28.0, ps_multiple=8.0, pb_multiple=4.0
        ),
        
        # Energy & Materials
        'Energy': IndustryConfig(
            max_cagr=0.08, terminal_growth=0.015, ev_ebitda_multiple=8.0,
            pe_multiple=15.0, ps_multiple=1.0, pb_multiple=1.5, cyclical_discount=0.15
        ),
        # Pipelines and storage earn contracted, often inflation-indexed fees
        # rather than the oil price, so they get a terminal growth near
        # long-run inflation instead of Energy's 1.5%. The other values are
        # Energy's, unchanged.
        'Oil & Gas Midstream': IndustryConfig(
            max_cagr=0.08, terminal_growth=0.025, ev_ebitda_multiple=8.0,
            pe_multiple=15.0, ps_multiple=1.0, pb_multiple=1.5, cyclical_discount=0.15
        ),
        'Oil & Gas E&P': IndustryConfig(
            max_cagr=0.10, terminal_growth=0.010, ev_ebitda_multiple=6.0,
            pe_multiple=12.0, ps_multiple=0.8, pb_multiple=1.2, cyclical_discount=0.20
        ),
        'Materials': IndustryConfig(
            max_cagr=0.08, terminal_growth=0.020, ev_ebitda_multiple=10.0,
            pe_multiple=16.0, ps_multiple=1.5, pb_multiple=1.8, cyclical_discount=0.12
        ),
        
        # Consumer
        'Consumer Cyclical': IndustryConfig(
            max_cagr=0.10, terminal_growth=0.025, ev_ebitda_multiple=12.0,
            pe_multiple=18.0, ps_multiple=1.5, pb_multiple=2.0, cyclical_discount=0.08
        ),
        'Consumer Staples': IndustryConfig(
            max_cagr=0.06, terminal_growth=0.025, ev_ebitda_multiple=14.0,
            pe_multiple=20.0, ps_multiple=2.0, pb_multiple=2.5
        ),
        'Restaurants': IndustryConfig(
            max_cagr=0.12, terminal_growth=0.025, ev_ebitda_multiple=16.0,
            pe_multiple=24.0, ps_multiple=2.5, pb_multiple=3.0
        ),
        
        # Utilities & REITs
        'Utilities': IndustryConfig(
            max_cagr=0.04, terminal_growth=0.020, ev_ebitda_multiple=10.0,
            pe_multiple=16.0, ps_multiple=2.0, pb_multiple=1.4
        ),
        'Real Estate': IndustryConfig(
            max_cagr=0.06, terminal_growth=0.022, ev_ebitda_multiple=15.0,
            pe_multiple=20.0, ps_multiple=3.0, pb_multiple=1.8
        ),
        
        # Communication Services
        'Communication Services': IndustryConfig(
            max_cagr=0.08, terminal_growth=0.025, ev_ebitda_multiple=12.0,
            pe_multiple=18.0, ps_multiple=2.5, pb_multiple=2.0
        ),
        'Entertainment': IndustryConfig(
            max_cagr=0.12, terminal_growth=0.025, ev_ebitda_multiple=15.0,
            pe_multiple=22.0, ps_multiple=3.0, pb_multiple=2.5
        ),
        
        # Industrials
        'Industrials': IndustryConfig(
            max_cagr=0.08, terminal_growth=0.025, ev_ebitda_multiple=12.0,
            pe_multiple=18.0, ps_multiple=1.8, pb_multiple=2.2
        ),
        'Aerospace & Defense': IndustryConfig(
            max_cagr=0.06, terminal_growth=0.020, ev_ebitda_multiple=11.0,
            pe_multiple=16.0, ps_multiple=1.5, pb_multiple=2.0
        ),
    })
    
    # Company type adjustments
    company_type_adjustments: Dict[CompanyType, Dict[str, float]] = field(default_factory=lambda: {
        CompanyType.MATURE_PROFITABLE: {
            'cagr_multiplier': 1.0,
            'terminal_growth_adjustment': 0.0,
            'risk_premium': 0.0
        },
        CompanyType.GROWTH_PROFITABLE: {
            'cagr_multiplier': 1.2,
            'terminal_growth_adjustment': 0.005,
            'risk_premium': 0.01
        },
        CompanyType.CYCLICAL: {
            'cagr_multiplier': 0.8,
            'terminal_growth_adjustment': -0.005,
            'risk_premium': 0.015,
            'apply_cyclical_discount': True
        },
        CompanyType.TURNAROUND: {
            'cagr_multiplier': 1.5,
            'terminal_growth_adjustment': 0.0,
            'risk_premium': 0.025,
            'valuation_discount': 0.20,
            # 20% off all multiples, the same size as valuation_discount above,
            # so each valuation method carries one turnaround penalty. Was 0.3
            # (70% off) while the lookup bug kept it from ever applying - live
            # runs showed that flipping Buy-rated turnarounds to Strong Sell
            'multiple_discount': 0.8
        },
        CompanyType.STARTUP_LOSS_MAKING: {
            'revenue_multiple_base': 2.0,  # More conservative base
            'growth_multiple_premium': 1.5,  # Reduced premium
            'risk_premium': 0.05,
            'min_growth_threshold': 0.15,  # 15% minimum for startups
            'runway_critical_months': 6,  # Critical runway threshold
            'runway_warning_months': 18,  # Warning threshold
            'volatility_penalty': 0.2,  # Penalty for high revenue volatility
            'stage_multipliers': {
                'pre_revenue': 0.3,
                'seed': 0.5, 
                'early': 0.7,
                'growth': 1.0,
                'late': 1.2
            }
        }
    })
    
    def get_industry_config(self, sector: str, industry: str) -> IndustryConfig:
        """Get industry-specific configuration with fallback logic"""
        # First try specific industry
        if industry in self.industry_configs:
            return self.industry_configs[industry]
        
        # Then try sector
        if sector in self.industry_configs:
            return self.industry_configs[sector]
        
        # Default fallback
        return IndustryConfig(
            max_cagr=self.max_cagr_threshold,
            terminal_growth=self.default_terminal_growth,
            ev_ebitda_multiple=self.default_ev_ebitda_multiple,
            pe_multiple=18.0,
            ps_multiple=2.5,
            pb_multiple=2.0
        )
    
    def get_startup_risk_adjustments(self, runway_years: float, revenue_volatility: float, 
                                   data_quality: str) -> Dict[str, float]:
        """Calculate risk adjustments specific to startup analysis"""
        startup_config = self.company_type_adjustments[CompanyType.STARTUP_LOSS_MAKING]
        
        # Runway risk adjustment
        runway_months = runway_years * 12
        if runway_months < startup_config['runway_critical_months']:
            runway_adjustment = 0.3  # Severe discount
        elif runway_months < startup_config['runway_warning_months']:
            runway_adjustment = 0.6  # High discount
        elif runway_months < 36:  # Less than 3 years
            runway_adjustment = 0.8  # Moderate discount
        else:
            runway_adjustment = 1.0  # No discount
        
        # Volatility adjustment
        if revenue_volatility > 0.5:
            volatility_adjustment = 0.7
        elif revenue_volatility > 0.3:
            volatility_adjustment = 0.85
        else:
            volatility_adjustment = 1.0
        
        # Data quality adjustment
        data_adjustments = {'High': 1.0, 'Medium': 0.9, 'Low': 0.7}
        data_adjustment = data_adjustments.get(data_quality, 0.8)
        
        return {
            'runway_adjustment': runway_adjustment,
            'volatility_adjustment': volatility_adjustment,
            'data_adjustment': data_adjustment,
            'combined_adjustment': runway_adjustment * volatility_adjustment * data_adjustment
        }
    
    def with_overrides(self, **overrides) -> "FinanceConfig":
        """Return a copy of this config with the given fields overridden.

        Uses copy.copy (shallow) rather than dataclasses.replace: callers like
        DCFAnalyzer set ad-hoc, non-dataclass-field attributes (e.g. `company_type`)
        directly on a config instance, and dataclasses.replace only reconstructs
        declared fields via __init__, silently dropping those. copy.copy preserves
        the full instance __dict__, including such ad-hoc attributes.
        """
        import copy
        new_config = copy.copy(self)
        for key, value in overrides.items():
            if value is not None:
                setattr(new_config, key, value)
        return new_config

    def type_adjustments_for(self, company_type) -> Dict[str, float]:
        """The company_type_adjustments entry for a company type given as a
        string ('growth_profitable'), this module's CompanyType or the one in
        models.company. The orchestrator passes the string, and a plain dict
        lookup never matches an enum key, so every lookup goes through here.
        Unknown types (including ETF) get no adjustments."""
        value = getattr(company_type, 'value', company_type)
        try:
            return self.company_type_adjustments.get(CompanyType(value), {})
        except ValueError:
            return {}

    def get_adjusted_parameters(self, sector: str, industry: str,
                              company_type, quality_grade: str) -> Dict[str, float]:
        """Get fully adjusted parameters for a specific company"""
        industry_config = self.get_industry_config(sector, industry)
        type_adjustments = self.type_adjustments_for(company_type)
        
        # Base parameters from industry
        params = {
            'max_cagr': industry_config.max_cagr,
            'terminal_growth': industry_config.terminal_growth,
            'ev_ebitda_multiple': industry_config.ev_ebitda_multiple,
            'pe_multiple': industry_config.pe_multiple,
            'ps_multiple': industry_config.ps_multiple,
            'pb_multiple': industry_config.pb_multiple,
            'risk_premium': industry_config.risk_premium
        }
        
        # Apply company type adjustments
        if 'cagr_multiplier' in type_adjustments:
            params['max_cagr'] *= type_adjustments['cagr_multiplier']
        
        if 'terminal_growth_adjustment' in type_adjustments:
            params['terminal_growth'] += type_adjustments['terminal_growth_adjustment']
        
        if 'risk_premium' in type_adjustments:
            params['risk_premium'] += type_adjustments['risk_premium']
        
        # Apply cyclical discount if applicable
        if type_adjustments.get('apply_cyclical_discount') and industry_config.cyclical_discount > 0:
            params['cyclical_discount'] = industry_config.cyclical_discount
        
        # Quality adjustments
        quality_multipliers = {'A': 1.1, 'B': 1.0, 'C': 0.9, 'D': 0.8}
        quality_mult = quality_multipliers.get(quality_grade, 1.0)
        
        if quality_mult != 1.0:
            params['max_cagr'] *= quality_mult
            params['ev_ebitda_multiple'] *= quality_mult
            params['pe_multiple'] *= quality_mult
            params['ps_multiple'] *= quality_mult
            params['pb_multiple'] *= quality_mult
        
        # Apply turnaround multiple discount
        if 'multiple_discount' in type_adjustments:
            discount = type_adjustments['multiple_discount']
            params['ev_ebitda_multiple'] *= discount
            params['pe_multiple'] *= discount
            params['ps_multiple'] *= discount
            params['pb_multiple'] *= discount
        
        # Apply caps and floors
        params['max_cagr'] = min(params['max_cagr'], 0.30)  # Never exceed 30%
        params['max_cagr'] = max(params['max_cagr'], 0.02)  # Minimum 2%
        params['terminal_growth'] = min(params['terminal_growth'], 0.040)  # Max 4%
        params['terminal_growth'] = max(params['terminal_growth'], 0.010)  # Min 1%
        
        return params
    
    def get_startup_revenue_multiple(self, revenue_growth: float, sector: str) -> float:
        """Calculate appropriate revenue multiple for startups with enhanced risk controls"""
        startup_config = self.company_type_adjustments[CompanyType.STARTUP_LOSS_MAKING]
        base_multiple = startup_config['revenue_multiple_base']
        
        # More conservative growth-based premium
        if revenue_growth > 1.0:  # >100% growth
            growth_premium = 4.0  # Reduced from 6.0
        elif revenue_growth > 0.5:  # >50% growth
            growth_premium = 3.0  # Reduced from 4.0
        elif revenue_growth > 0.3:  # >30% growth
            growth_premium = 2.5  # Reduced from 3.0
        elif revenue_growth > 0.2:  # >20% growth
            growth_premium = 2.0
        elif revenue_growth > 0.1:  # >10% growth
            growth_premium = 1.5
        else:
            growth_premium = 1.0
        
        # More conservative sector multipliers
        sector_multipliers = {
            'Technology': 1.2,  # Reduced from 1.3
            'Healthcare': 1.1,  # Reduced from 1.2
            'Biotechnology': 1.3,  # Reduced from 1.5
            'Consumer Cyclical': 0.8,
            'Energy': 0.6,
            'Financial Services': 0.9,  # Reduced from 1.0
            'Communication Services': 1.0,
            'Industrials': 0.7,
            'Materials': 0.6
        }
        
        sector_mult = sector_multipliers.get(sector, 0.9)  # Default reduced to 0.9
        
        # Apply growth decay for very high growth (unsustainable)
        if revenue_growth > 0.75:
            sustainability_discount = 0.8
        elif revenue_growth > 0.5:
            sustainability_discount = 0.9
        else:
            sustainability_discount = 1.0
        
        final_multiple = base_multiple * growth_premium * sector_mult * sustainability_discount
        
        return min(final_multiple, 10.0)  # Reduced cap from 15x to 10x

# Example usage and validation
def validate_config():
    """Validate the configuration makes sense"""
    config = FinanceConfig()
    
    # Test different company scenarios
    test_cases = [
        ("Technology", "Software - Application", CompanyType.GROWTH_PROFITABLE, "A"),
        ("Energy", "Oil & Gas E&P", CompanyType.CYCLICAL, "C"),
        ("Healthcare", "Biotechnology", CompanyType.STARTUP_LOSS_MAKING, "B"),
        ("Financial Services", "Banks - Regional", CompanyType.MATURE_PROFITABLE, "B"),
    ]
    
    print("Configuration Validation:")
    print("-" * 60)
    
    for sector, industry, company_type, quality in test_cases:
        params = config.get_adjusted_parameters(sector, industry, company_type, quality)
        print(f"\n{industry} ({company_type.value}, Grade {quality}):")
        print(f"  Max CAGR: {params['max_cagr']:.1%}")
        print(f"  Terminal Growth: {params['terminal_growth']:.1%}")
        print(f"  EV/EBITDA: {params['ev_ebitda_multiple']:.1f}x")
        print(f"  P/E Multiple: {params['pe_multiple']:.1f}x")
        if 'cyclical_discount' in params:
            print(f"  Cyclical Discount: {params['cyclical_discount']:.1%}")

if __name__ == "__main__":
    validate_config()