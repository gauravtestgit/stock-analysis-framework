from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

import pandas as pd


@dataclass
class AnalystEstimate:
    """Analyst consensus for the next fiscal year."""
    growth: Optional[float] = None
    average: Optional[float] = None
    analyst_count: Optional[float] = None


@dataclass
class ForwardEstimates:
    eps_next_year: Optional[AnalystEstimate] = None
    revenue_next_year: Optional[AnalystEstimate] = None
    long_term_growth: Optional[float] = None


@dataclass
class BenchmarkPriceHistory:
    """Daily closing prices for a stock and the market index it trades
    against, for regressing beta. Both are timezone-naive date-indexed,
    oldest first; the stock's closes are dividend/split adjusted."""
    stock_close: pd.Series
    benchmark_close: pd.Series
    benchmark_symbol: str


def _no_price_history() -> Optional[BenchmarkPriceHistory]:
    return None


_NOT_LOADED = object()


@dataclass
class DCFInputs:
    """Everything the DCF engine needs, supplied by a data provider so the
    valuation math never talks to a data source directly.

    Annual series are ordered most recent first and keep NaN gaps as reported.
    Money figures are in the currency the shares trade in (see currency_conversion).
    """
    symbol: str
    fcf_row: Optional[pd.Series]          # None when the provider reports no Free Cash Flow line
    ebitda_row: Optional[pd.Series]       # None when the provider reports no EBITDA line
    income_statement: pd.DataFrame        # rows = line items, columns = fiscal year ends
    total_debt: float
    total_cash: float
    shares_outstanding: float
    previous_close: float
    debt_to_equity_pct: float             # as reported: 150 means debt is 1.5x equity
    ev_to_ebitda: Optional[float]
    beta: Optional[float]
    sector: str
    industry: str
    market_cap: float
    risk_free_rate: Optional[float]       # 10-year government bond yield in the reporting currency, as a fraction; None if unavailable
    country: Optional[str] = None         # country of domicile, e.g. 'United States'; sets the tax rate on interest
    dividends_paid_row: Optional[pd.Series] = None  # cash dividends paid per year (reported negative); None if not reported
    share_buybacks_row: Optional[pd.Series] = None  # cash spent buying back common stock per year (reported negative); None if not reported
    # Interest paid per year (positive) and the cash flow section it is reported
    # in: 'operating' (so fcf_row is after interest), 'financing' (fcf_row is
    # before interest) or None when unknown. See dcf_calculator/interest_addback.py.
    interest_paid_row: Optional[pd.Series] = None
    interest_paid_section: Optional[str] = None
    # Book equity is only needed by the residual income model (banks, insurers,
    # lenders), so the balance sheet is fetched on first access. The loader
    # returns common shareholders' equity per year, or None.
    book_equity_loader: Callable[[], Optional[pd.Series]] = field(default=lambda: None, repr=False)
    _book_equity_row: object = field(default=_NOT_LOADED, init=False, repr=False)
    risk_free_rate_source: Optional[str] = None  # where risk_free_rate came from, e.g. 'US 10-year Treasury (^TNX)'
    # Analyst estimates cost extra requests and only the forward-guidance
    # scenario uses them, so they're fetched on first access.
    forward_estimates_loader: Callable[[], ForwardEstimates] = field(default=ForwardEstimates, repr=False)
    _forward_estimates: Optional[ForwardEstimates] = field(default=None, init=False, repr=False)
    # Price history is only needed when there's no usable reported beta, so it
    # is also fetched on first access. The loader returns None when the stock's
    # exchange has no known benchmark index or the data can't be fetched.
    beta_price_history_loader: Callable[[], Optional[BenchmarkPriceHistory]] = field(
        default=_no_price_history, repr=False)
    _beta_price_history: object = field(default=_NOT_LOADED, init=False, repr=False)

    # Set when the company reports in another currency than it trades in
    # (CurrencyConversion.to_dict()). A None rate means it couldn't be converted.
    currency_conversion: Optional[Dict[str, Any]] = None

    @property
    def forward_estimates(self) -> ForwardEstimates:
        if self._forward_estimates is None:
            self._forward_estimates = self.forward_estimates_loader()
        return self._forward_estimates

    @property
    def book_equity_row(self) -> Optional[pd.Series]:
        if self._book_equity_row is _NOT_LOADED:
            self._book_equity_row = self.book_equity_loader()
        return self._book_equity_row

    @property
    def beta_price_history(self) -> Optional[BenchmarkPriceHistory]:
        if self._beta_price_history is _NOT_LOADED:
            self._beta_price_history = self.beta_price_history_loader()
        return self._beta_price_history
