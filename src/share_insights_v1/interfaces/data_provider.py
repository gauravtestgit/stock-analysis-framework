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

    @abstractmethod
    def get_price_history(self, symbol: str, period: Optional[str] = None,
                          start: Optional[Any] = None, end: Optional[Any] = None) -> pd.DataFrame:
        """Daily bars with columns Open, High, Low, Close, Volume, indexed by a
        timezone-naive date index named 'Date', oldest first. Give either
        `period` ('1d', '5d', '1mo', '3mo', '6mo', '1y', '2y', '5y', 'max') or a
        `start`/`end` range (end exclusive). Empty DataFrame if no data."""
        pass

    @abstractmethod
    def get_current_price(self, symbol: str) -> Optional[float]:
        """Latest available price (live if trading, else last close), or None."""
        pass

    def get_pe_history(self, ticker: str) -> Dict[str, Any]:
        """Weekly P/E over the years the provider has annual results for, in
        the trading currency (see utils/pe_history.build_pe_history for the
        keys). Not abstract: providers without the data return an error."""
        return {'error': 'P/E history is not available from this data provider'}

    @abstractmethod
    def get_annual_statements(self, symbol: str) -> Dict[str, pd.DataFrame]:
        """{'income_statement': df, 'cashflow': df} - annual statements with
        line items as the index and one column per fiscal-year-end date, most
        recent first. Missing statements are empty DataFrames."""
        pass
