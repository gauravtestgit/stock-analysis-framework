"""
DCF calculator entry point using the modular dcf_calculator architecture
"""
from typing import Dict
from .dcf_calculator.dcf_engine import DCFEngine
from ...config.config import FinanceConfig
from ...models.dcf_inputs import DCFInputs

def get_share_price(ticker_symbol: str, config: FinanceConfig, inputs: DCFInputs) -> Dict:
    """
    Clean interface for DCF calculation.
    Config contains all adjusted parameters from analyzer; `inputs` comes from
    a data provider's get_dcf_inputs and can be reused across scenarios.
    """
    engine = DCFEngine(config)
    return engine.calculate_dcf(ticker_symbol, inputs)
