from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional
import pandas as pd
from ..models.dcf_inputs import DCFInputs

class IDataProvider(ABC):
    """Interface for financial data providers"""

    @abstractmethod
    def get_financial_metrics(self, ticker: str) -> Dict[str, Any]:
        """Get basic financial metrics for a ticker"""
        pass

    @abstractmethod
    def get_price_data(self, ticker: str) -> Dict[str, Any]:
        """Get price and technical data"""
        pass

    @abstractmethod
    def get_professional_analyst_data(self, ticker: str) -> Dict[str, Any]:
        """Get price and technical data"""
        pass

    @abstractmethod
    def get_news(self, ticker: str, limit: int) -> List[Dict[str, Any]]:
        """Recent articles about this ticker, newest first, at most `limit`.
        Each item: {'title': str, 'publisher': str, 'url': str,
        'published_at': Optional[int] (unix seconds)}. Returns [] if none."""
        pass

    @abstractmethod
    def get_close_history(self, symbol: str, period: str) -> pd.Series:
        """Daily closing prices indexed by date, oldest first. `period` is one
        of '1mo', '3mo', '6mo', '1y'. Works for any symbol the provider
        covers (stocks, ETFs, futures), not just the analyzed ticker."""
        pass

    @abstractmethod
    def get_company_name(self, symbol: str) -> Optional[str]:
        """The company's name for this symbol, or None if it can't be resolved."""
        pass

    @abstractmethod
    def get_dcf_inputs(self, ticker: str) -> DCFInputs:
        """Statement history, balance-sheet figures, market data and (lazily)
        analyst estimates for a DCF valuation."""
        pass
