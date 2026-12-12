from dataclasses import dataclass, field
from typing import Callable, Optional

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
class DCFInputs:
    """Everything the DCF engine needs, supplied by a data provider so the
    valuation math never talks to a data source directly.

    Annual series are ordered most recent first and keep NaN gaps as reported.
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
    risk_free_rate: Optional[float]       # 10-year treasury yield as a fraction; None if unavailable
    # Analyst estimates cost extra requests and only the forward-guidance
    # scenario uses them, so they're fetched on first access.
    forward_estimates_loader: Callable[[], ForwardEstimates] = field(default=ForwardEstimates, repr=False)
    _forward_estimates: Optional[ForwardEstimates] = field(default=None, init=False, repr=False)

    @property
    def forward_estimates(self) -> ForwardEstimates:
        if self._forward_estimates is None:
            self._forward_estimates = self.forward_estimates_loader()
        return self._forward_estimates
