import yfinance as yf
import logging
import threading
import time
import pandas as pd
from typing import Dict, Any, List, Optional, Tuple
from ...config.risk_free_rates import LOCAL_RISK_FREE_RATES
from ...interfaces.data_provider import IDataProvider
from ...models.financial_metrics import FinancialMetrics
from ...models.dcf_inputs import DCFInputs, ForwardEstimates, AnalystEstimate, BenchmarkPriceHistory
from ...utils.rate_limit_tracker import rate_tracker
from ...utils.currency import MINOR_UNITS, CurrencyConversion, convert_statement, unconverted_reason
from ...utils.pe_history import annual_eps, build_pe_history, with_trailing_eps
from ...utils.debug_printer import debug_print
from ...utils.income_stmt_helpers import REVENUE_KEYS, get_ebitda_row
from concurrent.futures import ThreadPoolExecutor, as_completed

# Suppress noisy yfinance/urllib3 logs (HTTP 401, 404, delisted warnings)
logging.getLogger('yfinance').setLevel(logging.CRITICAL)
logging.getLogger('urllib3').setLevel(logging.CRITICAL)
logging.getLogger('peewee').setLevel(logging.CRITICAL)

# get_price_data's long history, for the mean-reversion bands
LONG_PRICE_HISTORY = '5y'

# Yahoo tags dual-class shares' news under only one of the two symbols
# (confirmed: GOOGL's news all comes back tagged 'GOOG', never 'GOOGL').
_DUAL_CLASS_TICKERS = {
    'GOOG': {'GOOGL'},
    'GOOGL': {'GOOG'},
}

class YahooFinanceProvider(IDataProvider):
    """Yahoo Finance data provider implementation"""

    # Exchange rates are shared by every instance (batch runs analyse thousands
    # of stocks) and refreshed hourly
    _FX_TTL_SECONDS = 3600
    _fx_cache: Dict[Tuple[str, str], Tuple[float, str, float]] = {}  # pair -> (rate, as_of, fetched at)
    _fx_lock = threading.Lock()

    def _get_exchange_rate(self, from_currency: str, to_currency: str) -> Tuple[Optional[float], Optional[str]]:
        """(units of to_currency per unit of from_currency, date of the rate),
        or (None, None). A failed refresh falls back to the last rate fetched."""
        key = (from_currency, to_currency)
        with self._fx_lock:
            cached = self._fx_cache.get(key)
            if cached and time.time() - cached[2] < self._FX_TTL_SECONDS:
                return cached[0], cached[1]
            for symbol, inverted in ((f'{from_currency}{to_currency}=X', False),
                                     (f'{to_currency}{from_currency}=X', True)):
                try:
                    closes = self.get_close_history(symbol, '1mo').dropna()
                except Exception as e:
                    debug_print(f"Exchange rate {symbol} unavailable: {e}")
                    continue
                if closes.empty or closes.iloc[-1] <= 0:
                    continue
                rate = float(closes.iloc[-1])
                rate = 1 / rate if inverted else rate
                as_of = str(closes.index[-1])[:10]
                self._fx_cache[key] = (rate, as_of, time.time())
                return rate, as_of
            return (cached[0], cached[1]) if cached else (None, None)

    def _get_currency_conversion(self, info: Dict) -> Optional[CurrencyConversion]:
        """How to get this company's reported figures into its trading
        currency, or None when they're already in it."""
        reports, trades = info.get('financialCurrency'), info.get('currency')
        if not reports or not trades or reports == trades:
            return None
        if trades in MINOR_UNITS:
            return CurrencyConversion(
                reports, trades, problem=f"prices quoted in hundredths of a {MINOR_UNITS[trades]} aren't supported")
        rate, as_of = self._get_exchange_rate(reports, trades)
        if not rate:
            return CurrencyConversion(reports, trades, problem='no exchange rate available')
        return CurrencyConversion(reports, trades, rate=rate, as_of=as_of)

    @staticmethod
    def _shares_outstanding(info: Dict, conversion: Optional[CurrencyConversion]):
        """Shares to divide whole-company figures by. For companies listed
        abroad Yahoo's sharesOutstanding can cover one line of stock only
        (RIO.AX: the Australian line, under a quarter of the group), so
        converted stocks use the count its market cap is based on."""
        shares = info.get('sharesOutstanding', 0)
        if conversion and conversion.rate:
            return info.get('impliedSharesOutstanding') or shares
        return shares

    @staticmethod
    def _ev_to_ebitda(info: Dict, conversion: Optional[CurrencyConversion]) -> Optional[float]:
        """Yahoo's EV/EBITDA adds debt in the reporting currency to a market
        cap in the trading currency, so it's recalculated for converted stocks."""
        if not (conversion and conversion.rate):
            return info.get('enterpriseToEbitda')
        ebitda, market_cap = info.get('ebitda'), info.get('marketCap')
        if not ebitda or not market_cap:
            return None
        net_debt = (info.get('totalDebt') or 0) - (info.get('totalCash') or 0)
        return (market_cap + net_debt * conversion.rate) / (ebitda * conversion.rate)

    def _convert_metrics(self, metrics: Dict[str, Any], info: Dict, conversion: CurrencyConversion,
                         book_equity: Optional[float]) -> None:
        """Put get_financial_metrics' reported figures in the trading currency,
        in place. Statements and the figures read from them (free cash flow,
        total assets) are converted already; EPS comes from Yahoo converted."""
        rate = conversion.rate
        for key in ('ebitda', 'total_revenue', 'net_income', 'total_debt', 'total_cash'):
            metrics[key] = (metrics.get(key) or 0) * rate
        shares, price = metrics['shares_outstanding'] or 0, metrics['current_price'] or 0
        market_cap = metrics.get('market_cap') or 0
        metrics['cash_per_share'] = metrics['total_cash'] / shares if shares else 0
        metrics['enterprise_value'] = market_cap + metrics['total_debt'] - metrics['total_cash'] if market_cap else 0
        metrics['ev_ebitda_multiple'] = self._ev_to_ebitda(info, conversion)
        metrics['ps_ratio'] = (market_cap / metrics['total_revenue']
                               if market_cap and metrics['total_revenue'] > 0 else None)
        # Yahoo's bookValue is per ordinary share for some ADRs (TM, TSM)
        # rather than per ADR, so it's worked out from the balance sheet
        if book_equity is not None and shares:
            metrics['book_value_per_share'] = book_equity / shares
            metrics['pb_ratio'] = price / metrics['book_value_per_share'] if price and book_equity > 0 else None

    def get_revenue_trend(self, stock: yf.Ticker, info: Dict = None, rate: Optional[float] = None) -> Dict:
        """Get revenue trend from yfinance - optimized with parallel DataFrame fetching.
        `rate` converts every money figure into the trading currency."""
        
        # Parallel DataFrame fetching
        def fetch_dataframe(attr_name):
            return getattr(stock, attr_name)
        
        with ThreadPoolExecutor(max_workers=5) as executor:
            # Submit all DataFrame fetch operations in parallel
            future_to_attr = {
                executor.submit(fetch_dataframe, 'quarterly_income_stmt'): 'quarterly_income',
                executor.submit(fetch_dataframe, 'income_stmt'): 'annual_income',
                executor.submit(fetch_dataframe, 'cashflow'): 'cashflow',
                executor.submit(fetch_dataframe, 'quarterly_cashflow'): 'quarterly_cashflow',
                executor.submit(fetch_dataframe, 'quarterly_financials'): 'quarterly_financials',
                executor.submit(fetch_dataframe, 'financials'): 'annual_financials',
                executor.submit(fetch_dataframe, 'balance_sheet'): 'annual_balance_sheet'
            }
            
            # Collect results as they complete
            dataframes = {}
            for future in as_completed(future_to_attr):
                attr_name = future_to_attr[future]
                try:
                    dataframes[attr_name] = convert_statement(future.result(), rate)
                except Exception as e:
                    print(f"Error fetching {attr_name}: {e}")
                    dataframes[attr_name] = None
        
        # Extract DataFrames
        quarterly_income = dataframes.get('quarterly_income')
        annual_income = dataframes.get('annual_income')
        cashflow = dataframes.get('cashflow')
        quarterly_cashflow = dataframes.get('quarterly_cashflow')
        quarterly_financials = dataframes.get('quarterly_financials')
        annual_financials = dataframes.get('annual_financials')
        annual_balance_sheet = dataframes.get('annual_balance_sheet')

        # Extract revenue data (serialize DataFrames to dicts for JSON compatibility)
        def serialize_dataframe(df):
            if df is None or df.empty:
                return {}
            df_dict = df.to_dict()
            serialized = {}
            for row_key, row_data in df_dict.items():
                serialized[str(row_key)] = {str(col_key): (str(value) if hasattr(value, 'strftime') else value) for col_key, value in row_data.items()}
            return serialized
        
        revenue_data = {
            'quarterly_income_stmt': serialize_dataframe(quarterly_income),
            'annual_income_stmt': serialize_dataframe(annual_income),
            'quarterly_financial_stmt': serialize_dataframe(quarterly_financials),
            'annual_financial_stmt': serialize_dataframe(annual_financials),
            'cashflow': serialize_dataframe(cashflow),
            'quarterly_cashflow': serialize_dataframe(quarterly_cashflow),
            'annual_balance_sheet': serialize_dataframe(annual_balance_sheet)
        }
    
        # Annual revenue
        if annual_income is not None and not annual_income.empty:
            annual_revenue_key = next((k for k in REVENUE_KEYS if k in annual_income.index), None)
            if annual_revenue_key:
                annual_revenue = annual_income.loc[annual_revenue_key].dropna()
                revenue_data['annual_revenue'] = {str(k): v for k, v in annual_revenue.to_dict().items()}

                # Calculate growth rates
                revenue_values = annual_revenue.values
                if len(revenue_values) >= 2:
                    recent_growth = (revenue_values[0] - revenue_values[1]) / revenue_values[1] * 100
                    revenue_data['recent_annual_growth'] = recent_growth

        # Quarterly revenue
        quarterly_revenue_key = next((k for k in REVENUE_KEYS if k in quarterly_income.index), None) if quarterly_income is not None and not quarterly_income.empty else None
        if quarterly_revenue_key:
            quarterly_revenue = quarterly_income.loc[quarterly_revenue_key].dropna()
            revenue_data['quarterly_revenue'] = {str(k): v for k, v in quarterly_revenue.to_dict().items()}
            
            # Calculate QoQ growth
            revenue_values = quarterly_revenue.values
            if len(revenue_values) >= 2:
                qoq_growth = (revenue_values[0] - revenue_values[1]) / revenue_values[1] * 100
                revenue_data['recent_quarterly_growth'] = qoq_growth
        
        # Method 3: From info (current metrics) - use passed info parameter
        if info is None:
            info = stock.info
        revenue_data['current_revenue'] = info.get('totalRevenue', 0)
        revenue_data['revenue_growth'] = info.get('revenueGrowth', 0)
        revenue_data['current_net_income'] = info.get('netIncomeToCommon', 0)
        if rate:
            for key in ('current_revenue', 'current_net_income'):
                revenue_data[key] = (revenue_data[key] or 0) * rate
        revenue_data['quarterly_revenue_growth'] = info.get('quarterlyRevenueGrowth', 0)

        # info['revenueGrowth'] is Yahoo's YoY growth for the single most recent
        # reported quarter, not an annual figure - surface which quarter that is
        # (and the year-ago quarter it's measured against, when Yahoo actually
        # has one) so callers can label the number honestly instead of implying
        # a full-year calculation.
        quarterly_revenue = revenue_data.get('quarterly_revenue') or {}
        if quarterly_revenue:
            from datetime import datetime
            latest_q = max(quarterly_revenue.keys())
            revenue_data['revenue_growth_quarter'] = latest_q
            try:
                latest_dt = datetime.strptime(latest_q, '%Y-%m-%d %H:%M:%S')
                prior_q = next(
                    (d for d in quarterly_revenue
                     if d != latest_q and 350 <= (latest_dt - datetime.strptime(d, '%Y-%m-%d %H:%M:%S')).days <= 380),
                    None
                )
                revenue_data['revenue_growth_prior_year_quarter'] = prior_q
            except ValueError:
                revenue_data['revenue_growth_prior_year_quarter'] = None

        return revenue_data
    
    def get_financial_metrics(self, ticker: str) -> Dict[str, Any]:
        """Get financial metrics from Yahoo Finance"""
        try:
            rate_tracker.track_request(ticker)
            stock = yf.Ticker(ticker)
            info = stock.info
            conversion = self._get_currency_conversion(info)
            rate = conversion.rate if conversion else None
            revenue_data = self.get_revenue_trend(stock, info, rate)
            cashflow = convert_statement(stock.cashflow, rate)

            fcf = 0
            if not cashflow.empty and 'Free Cash Flow' in cashflow.index:
                fcf_data = cashflow.loc['Free Cash Flow'].dropna()
                if len(fcf_data) > 0:
                    fcf = fcf_data.iloc[0]

            # info (the quote-summary endpoint) has no balance-sheet fields
            # at all, not even under a differently-cased key - confirmed
            # directly: no key containing "asset" exists in info for any
            # ticker checked. BusinessModelAnalyzer's asset_turnover needed
            # this and had no real total_assets to divide by, silently
            # falling back to a denominator of 1 and returning total_revenue
            # itself (a dollar figure) as if it were a ratio.
            total_assets = 0
            book_equity = None  # only needed for converted stocks
            try:
                balance_sheet = convert_statement(stock.balance_sheet, rate)
                if rate:
                    equity_row = self._first_row(balance_sheet, ('Common Stock Equity', 'Stockholders Equity'))
                    if equity_row is not None and not equity_row.dropna().empty:
                        book_equity = float(equity_row.dropna().iloc[0])
                if not balance_sheet.empty and 'Total Assets' in balance_sheet.index:
                    assets_data = balance_sheet.loc['Total Assets'].dropna()
                    if len(assets_data) > 0:
                        total_assets = assets_data.iloc[0]
            except Exception as e:
                debug_print(f"[YAHOO_DEBUG] Could not fetch total_assets for {ticker}: {e}")

            # Extract dividend information
            dividends = stock.dividends
            dividend_info = {
                'dividend_yield': info.get('dividendYield', 0),
                'dividend_rate': info.get('dividendRate', 0),
                'payout_ratio': info.get('payoutRatio', 0),
                'ex_dividend_date': info.get('exDividendDate'),
                'five_year_avg_dividend_yield': info.get('fiveYearAvgDividendYield', 0),
                'trailing_annual_dividend_rate': info.get('trailingAnnualDividendRate', 0),
                'trailing_annual_dividend_yield': info.get('trailingAnnualDividendYield', 0)
            }
            
            # Get recent dividend history
            if not dividends.empty:
                recent_dividends = dividends.tail(12)  # Last 12 dividend payments
                dividend_info['recent_dividends'] = {str(k): v for k, v in recent_dividends.to_dict().items()}
                dividend_info['last_dividend_amount'] = dividends.iloc[-1] if len(dividends) > 0 else 0
                dividend_info['last_dividend_date'] = str(dividends.index[-1]) if len(dividends) > 0 else None

            # Debug: Print available price fields for ETFs
            price_fields = ['currentPrice', 'regularMarketPrice', 'navPrice', 'previousClose', 'ask', 'bid', 'open']
            available_prices = {field: info.get(field) for field in price_fields if info.get(field)}
            # print(f"Yahoo Provider - Available price fields for {ticker}: {available_prices}")
            
            # Forward-looking financial metrics (not analyst opinions)
            forward_metrics = {
                'forward_pe': info.get('forwardPE', 0),
                'forward_eps': info.get('forwardEps', 0) or info.get('epsForward', 0),
                'current_year_eps': info.get('epsCurrentYear', 0),
                'earnings_quarterly_growth': info.get('earningsQuarterlyGrowth', 0),
                'earnings_timestamp': info.get('earningsTimestamp'),
                'earnings_date': None
            }
            
            # Convert earnings timestamp to readable date
            if forward_metrics['earnings_timestamp']:
                from datetime import datetime
                forward_metrics['earnings_date'] = datetime.fromtimestamp(forward_metrics['earnings_timestamp']).strftime('%Y-%m-%d')

            # Short interest is exchange-reported on a settlement cycle (roughly twice a
            # month), not daily like price/volume - date_short_interest is the as-of date
            # this data was last updated, so callers can tell a "stale-looking" value from
            # an actual data gap.
            date_short_interest = None
            if info.get('dateShortInterest'):
                from datetime import datetime
                date_short_interest = datetime.fromtimestamp(info['dateShortInterest']).strftime('%Y-%m-%d')

            metrics = {
                'market_cap': info.get('marketCap', 0),
                'sector': info.get('sector', ''),
                'industry': info.get('industry', ''),
                'market': info.get('market', ''),
                'fund_family': info.get('fundFamily', ''),
                'category': info.get('category', ''),
                'quote_type': info.get('quoteType', ''),
                'long_name': info.get('longName', ''),
                'business_summary': info.get('longBusinessSummary', ''),
                'enterprise_value': info.get('enterpriseValue', 0),
                'ev_ebitda_multiple': info.get('enterpriseToEbitda', 0),
                'ebitda': info.get('ebitda', 0) or 0,
                'total_revenue': info.get('totalRevenue', 0),
                'net_income': info.get('netIncomeToCommon', 0),
                'current_revenue': f"${revenue_data.get('current_revenue'):,.2f}",
                # Was revenue_data['revenue_growth'] (= info['revenueGrowth']), which despite
                # the 'yearly_' name is Yahoo's single-most-recent-quarter YoY growth, not an
                # annual figure - a steadily declining annual revenue trend could (and did, for
                # MEOH) show a large positive "yearly_revenue_growth" driven entirely by one
                # quarter's comparison. recent_annual_growth is the real FY-over-FY calc from
                # the annual income statement; /100 converts it from percentage-points to the
                # same 0-1 fraction convention every consumer of this field already expects.
                'yearly_revenue_growth': (
                    revenue_data['recent_annual_growth'] / 100
                    if revenue_data.get('recent_annual_growth') is not None else None
                ),
                'quarterly_revenue_growth': revenue_data.get('quarterly_revenue_growth'),
                'calculated_annual_growth': revenue_data.get('recent_annual_growth', 0),
                'calculated_quarterly_growth': revenue_data.get('recent_quarterly_growth', 0),
                'revenue_growth_quarter': revenue_data.get('revenue_growth_quarter'),
                'revenue_growth_prior_year_quarter': revenue_data.get('revenue_growth_prior_year_quarter'),
                'revenue_data_statements': revenue_data,  # Include full revenue trend data
                'free_cash_flow': fcf,
                'total_debt': info.get('totalDebt', 0) or 0,
                'total_cash': info.get('totalCash', 0) or 0,
                'total_assets': total_assets,
                'shares_outstanding': self._shares_outstanding(info, conversion),
                'float_shares': info.get('floatShares', 0),
                'current_price': info.get('currentPrice') or info.get('regularMarketPrice') or info.get('navPrice') or info.get('previousClose') or info.get('ask') or info.get('bid') or 0,
                'beta': info.get('beta', 1.0),
                'short_percent_of_float': info.get('shortPercentOfFloat'),
                'short_ratio': info.get('shortRatio'),
                'shares_short': info.get('sharesShort'),
                'shares_short_prior_month': info.get('sharesShortPriorMonth'),
                'date_short_interest': date_short_interest,
                'pe_ratio': info.get('trailingPE'),
                'pb_ratio': info.get('priceToBook'),
                'ps_ratio': info.get('priceToSalesTrailing12Months'),
                'trailing_eps': info.get('trailingEps', 0),
                'forward_eps': info.get('forwardEps', 0),
                'peg_ratio': info.get('pegRatio'),
                'roe': info.get('returnOnEquity'),
                'roa': info.get('returnOnAssets'),
                'debt_to_equity': info.get('debtToEquity', 0) / 100 if info.get('debtToEquity') else 0,
                'current_ratio': info.get('currentRatio'),
                'revenue_growth': info.get('revenueGrowth'),
                'earnings_growth': info.get('earningsGrowth'),
                'dividend_yield': info.get('dividendYield'),
                'payout_ratio': info.get('payoutRatio'),
                'dividend_info': dividend_info,  # Include full dividend data
                'profit_margin': info.get('profitMargins', 0) * 100,
                'quick_ratio': info.get('quickRatio', 0),
                'book_value_per_share': info.get('bookValue', 0),
                'cash_per_share': info.get('totalCashPerShare', 0),                
                'fifty_two_week_high': info.get('fiftyTwoWeekHigh'),
                'fifty_two_week_low': info.get('fiftyTwoWeekLow'),
                # Add forward metrics to financial_metrics
                **forward_metrics,
                # Set when the company reports in another currency than it
                # trades in; None for everything else
                'currency_conversion': conversion.to_dict() if conversion else None,
            }
            if rate:
                self._convert_metrics(metrics, info, conversion, book_equity)
            return metrics
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), ticker)
            return {'error': str(e)}
    
    def get_price_data(self, ticker: str) -> Dict[str, Any]:
        """Get price and technical data"""
        try:
            rate_tracker.track_request(ticker)
            stock = yf.Ticker(ticker)
            # One fetch for both: five years for the mean-reversion bands, and
            # the last year, which every other indicator (52-week range,
            # volatility, support and resistance) is based on.
            long_hist = stock.history(period=LONG_PRICE_HISTORY)
            hist = (long_hist[long_hist.index > long_hist.index[-1] - pd.DateOffset(years=1)]
                    if not long_hist.empty else long_hist)

            # Get last 30 days for chart
            from datetime import datetime, timedelta
            end_date = datetime.now()
            start_date = end_date - timedelta(days=30)
            chart_hist = stock.history(start=start_date, end=end_date)
            
            chart_data = {}
            if not chart_hist.empty:
                chart_data = {
                    'prices': chart_hist['Close'].tolist(),
                    'dates': [date.strftime('%m/%d') for date in chart_hist.index]
                }
            
            return {
                'price_history': hist,
                'long_price_history': long_hist,
                'current_price': hist['Close'].iloc[-1] if not hist.empty else None,
                'volume': hist['Volume'].iloc[-1] if not hist.empty else None,
                'chart_data': chart_data
            }
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), ticker)
            return {'error': str(e)}
    
    def get_professional_analyst_data(self, ticker: str) -> Dict:
        """Fetch ONLY analyst opinions and price targets (not financial metrics)"""
        data = {}
        try:
            rate_tracker.track_request(ticker)
            stock = yf.Ticker(ticker)
            info = stock.info
            
            # Price targets (analyst opinions)
            data['target_price'] = info.get('targetMeanPrice', 0)
            data['target_high'] = info.get('targetHighPrice', 0)
            data['target_low'] = info.get('targetLowPrice', 0)
            data['target_median_price'] = info.get('targetMedianPrice', 0)
            
            # Analyst recommendations
            data['recommendation'] = info.get('recommendationMean')
            data['recommendation_key'] = info.get('recommendationKey')
            data['analyst_count'] = info.get('numberOfAnalystOpinions', 0)
            
            # Growth estimates (analyst projections)
            data['earnings_growth'] = info.get('earningsGrowth', 0)
            data['revenue_growth'] = info.get('revenueGrowth', 0)
            
            # Recent upgrades/downgrades with dated price targets
            try:
                upgrades_df = stock.upgrades_downgrades
                if upgrades_df is not None and not upgrades_df.empty:
                    recent = upgrades_df.head(10)
                    data['recent_ratings'] = []
                    for date_idx, row in recent.iterrows():
                        data['recent_ratings'].append({
                            'date': str(date_idx)[:10],
                            'firm': row.get('Firm', 'N/A'),
                            'to_grade': row.get('ToGrade', 'N/A'),
                            'from_grade': row.get('FromGrade', 'N/A'),
                            'action': row.get('Action', 'N/A'),
                            'price_target_action': row.get('priceTargetAction', 'N/A'),
                            'current_price_target': row.get('currentPriceTarget', None),
                            'prior_price_target': row.get('priorPriceTarget', None)
                        })
                    # Latest rating date
                    data['latest_rating_date'] = str(upgrades_df.index[0])[:10]
            except Exception:
                data['recent_ratings'] = []
            
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), ticker)
            data = {}
        
        return data
    
    def get_management_data(self, ticker: str) -> Dict[str, Any]:
        """Get management data from Yahoo Finance"""
        try:
            rate_tracker.track_request(ticker)
            stock = yf.Ticker(ticker)
            info = stock.info
            
            # Extract available management-related data
            management_data = {
                'company_officers': info.get('companyOfficers', []),
                'governance_epoch_date': info.get('governanceEpochDate'),
                'compensation_risk': info.get('compensationRisk'),
                'shareholder_rights_risk': info.get('shareHolderRightsRisk'),
                'board_risk': info.get('boardRisk'),
                'audit_risk': info.get('auditRisk'),
                'overall_risk': info.get('overallRisk'),
                'held_percent_insiders': info.get('heldPercentInsiders'),
                'held_percent_institutions': info.get('heldPercentInstitutions'),
                'float_shares': info.get('floatShares'),
                'shares_outstanding': info.get('sharesOutstanding'),
                'implied_shares_outstanding': info.get('impliedSharesOutstanding')
            }
            
            # Process company officers data
            officers_summary = []
            for officer in management_data.get('company_officers', [])[:5]:  # Top 5 officers
                officers_summary.append({
                    'name': officer.get('name', 'N/A'),
                    'title': officer.get('title', 'N/A'),
                    'age': officer.get('age'),
                    'total_pay': officer.get('totalPay'),
                    'exercised_value': officer.get('exercisedValue'),
                    'unexercised_value': officer.get('unexercisedValue')
                })
            
            return {
                'ticker': ticker,
                'management_data': management_data,
                'officers_summary': officers_summary,
                'data_source': 'Yahoo Finance'
            }

        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), ticker)
            return {'error': str(e)}

    def get_news(self, ticker: str, limit: int) -> List[Dict[str, Any]]:
        """Uses yf.Search rather than Ticker.news, which started returning an
        empty list for every ticker around early October 2026 (a Yahoo-side
        endpoint change, confirmed against a yfinance GitHub issue with the
        same workaround). Search is a general search, not scoped to one
        ticker, so results are filtered on Yahoo's own relatedTickers tags."""
        # yf.Search doesn't match a full exchange-suffixed ticker (confirmed:
        # 'ANZ.AX', 'CBA.AX', 'BHP.AX', 'FPH.NZ' all return zero results) - it
        # needs the bare base symbol. relatedTickers still uses the full
        # suffixed form, so only the query is stripped.
        search_query = ticker.rsplit('.', 1)[0] if '.' in ticker else ticker
        try:
            rate_tracker.track_request(ticker)
            # Over-fetch since some results get filtered out below
            news = yf.Search(search_query, news_count=limit * 3).news or []
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), ticker)
            raise

        accepted_tickers = {ticker.upper()} | _DUAL_CLASS_TICKERS.get(ticker.upper(), set())

        # Cross-exchange dual listings have the same gap (confirmed: ANZ.NZ's
        # news all comes back tagged 'ANZ.AX'). Accept the same base symbol on a
        # different suffix - but only when it's ALSO suffixed, otherwise this
        # would match an unrelated bare ticker (confirmed: NZX's 'FPH' collides
        # with NYSE-listed Five Point Holdings, tagged bare 'FPH').
        ticker_base = ticker.upper().rsplit('.', 1)[0] if '.' in ticker.upper() else None

        def _is_relevant(n):
            related = n.get('relatedTickers') or []
            if accepted_tickers & set(related):
                return True
            if ticker_base:
                return any('.' in r and r.rsplit('.', 1)[0] == ticker_base for r in related)
            return False

        relevant = [n for n in news if _is_relevant(n)]
        if news and not relevant:
            debug_print(f"No news found for {ticker} after relatedTickers filtering")
        relevant.sort(key=lambda n: n.get('providerPublishTime') or 0, reverse=True)

        return [{
            'title': n.get('title', 'No title'),
            'publisher': n.get('publisher', 'Unknown'),
            'url': n.get('link', ''),
            'published_at': n.get('providerPublishTime'),
        } for n in relevant[:limit]]

    def get_close_history(self, symbol: str, period: str) -> pd.Series:
        try:
            rate_tracker.track_request(symbol)
            hist = yf.Ticker(symbol).history(period=period)
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), symbol)
            raise
        return hist['Close'] if 'Close' in hist.columns else pd.Series(dtype=float)

    def get_company_name(self, symbol: str) -> Optional[str]:
        try:
            rate_tracker.track_request(symbol)
            info = yf.Ticker(symbol).info
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), symbol)
            raise
        return info.get('longName') or info.get('shortName') or None

    _OHLCV = ['Open', 'High', 'Low', 'Close', 'Volume']

    def get_price_history(self, symbol: str, period: Optional[str] = None,
                          start: Optional[Any] = None, end: Optional[Any] = None) -> pd.DataFrame:
        try:
            rate_tracker.track_request(symbol)
            if start is not None or end is not None:
                hist = yf.Ticker(symbol).history(start=start, end=end)
            else:
                hist = yf.Ticker(symbol).history(period=period or '1y')
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), symbol)
            raise
        if hist.empty:
            return pd.DataFrame(columns=self._OHLCV)
        hist = hist[[c for c in self._OHLCV if c in hist.columns]].copy()
        if hist.index.tz is not None:
            hist.index = hist.index.tz_localize(None)
        hist.index.name = 'Date'
        return hist

    def get_current_price(self, symbol: str) -> Optional[float]:
        try:
            rate_tracker.track_request(symbol)
            stock = yf.Ticker(symbol)
            info = stock.info
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), symbol)
            debug_print(f"Error getting price for {symbol}: {e}")
            return None
        # navPrice covers ETFs/funds, which often lack currentPrice
        price = (info.get('currentPrice') or info.get('regularMarketPrice') or
                 info.get('navPrice') or info.get('previousClose') or
                 info.get('ask') or info.get('bid') or info.get('open'))
        if not price:
            try:
                hist = stock.history(period='1d')
                if not hist.empty:
                    price = hist['Close'].iloc[-1]
            except Exception:
                pass
        return float(price) if price else None

    def get_annual_statements(self, symbol: str) -> Dict[str, pd.DataFrame]:
        try:
            rate_tracker.track_request(symbol)
            stock = yf.Ticker(symbol)
            income = stock.income_stmt
            cashflow = stock.cashflow
            conversion = self._get_currency_conversion(stock.info)
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), symbol)
            raise
        if conversion:
            income = convert_statement(income, conversion.rate)
            cashflow = convert_statement(cashflow, conversion.rate)
        return {
            'income_statement': income if income is not None else pd.DataFrame(),
            'cashflow': cashflow if cashflow is not None else pd.DataFrame(),
        }

    # Prices for the P/E history; the statements only reach back about four years
    _PE_PRICE_HISTORY = '5y'

    def get_pe_history(self, ticker: str) -> Dict[str, Any]:
        try:
            rate_tracker.track_request(ticker)
            stock = yf.Ticker(ticker)
            info = stock.info
            income = stock.income_stmt
            balance_sheet = stock.balance_sheet
            close = stock.history(period=self._PE_PRICE_HISTORY)['Close']
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), ticker)
            return {'error': str(e)}

        conversion = self._get_currency_conversion(info)
        problem = unconverted_reason(conversion.to_dict() if conversion else None)
        if problem:
            return {'error': problem}
        rate = conversion.rate if conversion else 1.0
        net_income = self._first_row(income, ('Net Income Common Stockholders', 'Net Income'))
        shares = self._first_row(balance_sheet, ('Ordinary Shares Number', 'Share Issued'))
        points = annual_eps(net_income, shares, rate, self._traded_units_per_share(info, shares))
        # Yahoo's trailing EPS is already in the trading currency
        quarter = info.get('mostRecentQuarter')
        points = with_trailing_eps(points, pd.Timestamp(quarter, unit='s') if quarter else None,
                                   info.get('trailingEps'))
        return build_pe_history(close, points)

    @staticmethod
    def _traded_units_per_share(info: Dict, shares: Optional[pd.Series]) -> float:
        """Balance-sheet shares → the unit the price is for. Yahoo counts
        ordinary shares while an ADR's price covers several (BP: 6, TSM: 5,
        JD: 2) and BRK-B's balance sheet counts A shares, so the counts are
        scaled to the share count behind the market cap. Within 0.8-1.25 of it
        they're left alone, so buybacks since the year end don't move them."""
        if shares is None or shares.dropna().empty:
            return 1.0
        latest = float(shares.dropna().iloc[0])
        price = info.get('currentPrice') or info.get('regularMarketPrice')
        traded = (info.get('marketCap') / price if info.get('marketCap') and price
                  else info.get('impliedSharesOutstanding'))
        if not traded or latest <= 0:
            return 1.0
        ratio = traded / latest
        return 1.0 if 0.8 <= ratio <= 1.25 else ratio

    def get_dcf_inputs(self, ticker: str) -> DCFInputs:
        stock = yf.Ticker(ticker)
        try:
            rate_tracker.track_request(ticker)
            info = stock.info
            cashflow = stock.cashflow
            income_stmt = stock.income_stmt
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), ticker)
            raise

        conversion = self._get_currency_conversion(info)
        rate = conversion.rate if conversion else None
        cashflow = convert_statement(cashflow, rate)
        income_stmt = convert_statement(income_stmt, rate)

        fcf_row = None
        if cashflow is not None and not cashflow.empty and 'Free Cash Flow' in cashflow.index:
            fcf_row = cashflow.loc['Free Cash Flow']
        try:
            ebitda_row = get_ebitda_row(income_stmt)
        except KeyError:
            ebitda_row = None
        dividends_paid_row = self._first_row(cashflow, ('Cash Dividends Paid', 'Common Stock Dividend Paid'))
        share_buybacks_row = self._first_row(cashflow, ('Common Stock Payments', 'Repurchase Of Capital Stock'))
        interest_paid_row, interest_paid_section = self._interest_paid(
            cashflow, income_stmt, us_gaap=info.get('country') == 'United States')

        # Cash flows are discounted at the yield of the currency they're reported in
        risk_free_rate, risk_free_rate_source = self._get_risk_free_rate(
            info.get('financialCurrency') or info.get('currency'))

        return DCFInputs(
            symbol=info.get('symbol') or ticker,
            fcf_row=fcf_row,
            ebitda_row=ebitda_row,
            income_statement=income_stmt if income_stmt is not None else pd.DataFrame(),
            total_debt=(info.get('totalDebt', 0) or 0) * (rate or 1),
            total_cash=(info.get('totalCash', 0) or 0) * (rate or 1),
            shares_outstanding=self._shares_outstanding(info, conversion),
            previous_close=info.get('previousClose', 0),
            # Yahoo leaves this out, or sends None, when book equity is negative
            debt_to_equity_pct=info.get('debtToEquity') or 0,
            ev_to_ebitda=self._ev_to_ebitda(info, conversion),
            beta=info.get('beta'),
            sector=info.get('sector', ''),
            industry=info.get('industry', ''),
            market_cap=info.get('marketCap', 0),
            risk_free_rate=risk_free_rate,
            country=info.get('country'),
            dividends_paid_row=dividends_paid_row,
            share_buybacks_row=share_buybacks_row,
            interest_paid_row=interest_paid_row,
            interest_paid_section=interest_paid_section,
            book_equity_loader=lambda: self._get_book_equity(stock, ticker, rate),
            risk_free_rate_source=risk_free_rate_source,
            forward_estimates_loader=lambda: self._get_forward_estimates(stock, ticker, rate),
            beta_price_history_loader=lambda: self._get_beta_price_history(ticker, info.get('market')),
            currency_conversion=conversion.to_dict() if conversion else None,
        )

    @staticmethod
    def _interest_paid(cashflow: Optional[pd.DataFrame], income_stmt: Optional[pd.DataFrame],
                       us_gaap: bool = False) -> Tuple[Optional[pd.Series], Optional[str]]:
        """(interest paid per year as positive amounts, cash flow section it's
        reported in). IFRS lets a company report interest paid under operating
        or financing; Yahoo names the rows accordingly:
          'Interest Paid Cfo' / 'Interest Paid Direct' -> operating
          'Interest Paid Cff'                           -> financing
          'Interest Paid Supplemental Data' only        -> operating: a separate
              disclosure is the US GAAP pattern, which requires interest
              paid in operating cash flow
          no row at all, US company (us_gaap)        -> operating, from the
              income statement's interest expense (KO, MSFT)
        Years missing from an operating figure fall back to the income
        statement's interest expense. (None, None) when nothing is reported."""
        has_expense = (income_stmt is not None and not income_stmt.empty
                       and 'Interest Expense' in income_stmt.index)
        if cashflow is None or cashflow.empty:
            return None, None

        def reported(name: str) -> Optional[pd.Series]:
            if name not in cashflow.index:
                return None
            row = cashflow.loc[name]
            return row.abs() if row.notna().any() else None

        row = reported('Interest Paid Cfo')
        if row is None:
            row = reported('Interest Paid Direct')
        if row is None and reported('Interest Paid Cff') is not None:
            return reported('Interest Paid Cff'), 'financing'
        if row is None:
            if 'Interest Paid Supplemental Data' in cashflow.index:
                row = cashflow.loc['Interest Paid Supplemental Data'].abs()
            elif us_gaap and has_expense:
                row = pd.Series(float('nan'), index=cashflow.columns)
            else:
                return None, None

        if has_expense:
            expense = income_stmt.loc['Interest Expense'].abs().reindex(row.index)
            row = row.fillna(expense)
        return row, 'operating'

    @staticmethod
    def _first_row(df: Optional[pd.DataFrame], keys) -> Optional[pd.Series]:
        """The first of `keys` present in a statement, or None."""
        if df is None or df.empty:
            return None
        for key in keys:
            if key in df.index:
                return df.loc[key]
        return None

    def _get_book_equity(self, stock: yf.Ticker, ticker: str, rate: Optional[float] = None) -> Optional[pd.Series]:
        """Common shareholders' equity per fiscal year end, most recent first
        (excludes preferred equity, so it matches net income to common)."""
        try:
            rate_tracker.track_request(ticker)
            balance_sheet = convert_statement(stock.balance_sheet, rate)
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), ticker)
            debug_print(f"Balance sheet unavailable for {ticker}: {e}")
            return None
        return self._first_row(balance_sheet, ('Common Stock Equity', 'Stockholders Equity'))

    # Broad market index for each Yahoo `info['market']`, used as the
    # benchmark when regressing beta from prices. Markets not listed get no
    # price-based beta rather than a comparison against the wrong market.
    _BETA_BENCHMARKS = {
        'us_market': '^GSPC',   # S&P 500
        'au_market': '^AXJO',   # S&P/ASX 200
        'nz_market': '^NZ50',   # S&P/NZX 50
    }

    def _get_beta_price_history(self, ticker: str, market: Optional[str]) -> Optional[BenchmarkPriceHistory]:
        benchmark = self._BETA_BENCHMARKS.get(market)
        if not benchmark:
            debug_print(f"No beta benchmark index for {ticker} (market={market})")
            return None
        try:
            stock_close = self.get_price_history(ticker, period='2y')['Close']
            benchmark_close = self.get_price_history(benchmark, period='2y')['Close']
        except Exception as e:
            debug_print(f"Price history for beta unavailable for {ticker}: {e}")
            return None
        if stock_close.empty or benchmark_close.empty:
            return None
        return BenchmarkPriceHistory(stock_close, benchmark_close, benchmark)

    def _get_risk_free_rate(self, currency: Optional[str]) -> Tuple[Optional[float], Optional[str]]:
        """10-year government bond yield for the reporting currency, and where
        it came from. Yahoo has no NZ or AU yield quote, so NZD and AUD use the
        hand-maintained table in config/risk_free_rates.py; every other
        currency uses the live US 10-year Treasury (^TNX, quoted in percent)."""
        manual = LOCAL_RISK_FREE_RATES.get(currency)
        if manual:
            return manual.rate, f"{manual.source} (manual, as of {manual.as_of})"
        try:
            rate_tracker.track_request('^TNX')
            return yf.Ticker('^TNX').info['previousClose'] / 100, 'US 10-year Treasury (^TNX)'
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), '^TNX')
            return None, None

    def _get_forward_estimates(self, stock: yf.Ticker, ticker: str, rate: Optional[float] = None) -> ForwardEstimates:
        def _num(value):
            return None if value is None or pd.isna(value) else float(value)

        def _next_year(attr: str) -> Optional[AnalystEstimate]:
            try:
                rate_tracker.track_request(ticker)
                df = getattr(stock, attr)
                if df is None or df.empty or '+1y' not in df.index:
                    return None
                row = df.loc['+1y']
                return AnalystEstimate(
                    growth=_num(row.get('growth')),
                    average=_num(row.get('avg')),
                    analyst_count=_num(row.get('numberOfAnalysts')),
                )
            except Exception as e:
                rate_tracker.check_rate_limit_error(str(e), ticker)
                debug_print(f"Forward estimate lookup failed for {attr}: {e}")
                return None

        long_term_growth = None
        try:
            rate_tracker.track_request(ticker)
            growth_df = stock.growth_estimates
            if growth_df is not None and not growth_df.empty and 'LTG' in growth_df.index:
                long_term_growth = _num(growth_df.loc['LTG'].get('stockTrend'))
        except Exception as e:
            rate_tracker.check_rate_limit_error(str(e), ticker)
            debug_print(f"Long-term growth estimate lookup failed: {e}")

        eps, revenue = _next_year('earnings_estimate'), _next_year('revenue_estimate')
        if rate:
            # Revenue estimates are in the reporting currency. EPS estimates
            # are in either (SONY: USD, JD: CNY) with nothing to say which, so
            # only their growth is kept.
            if revenue and revenue.average is not None:
                revenue.average *= rate
            if eps:
                eps.average = None

        return ForwardEstimates(
            eps_next_year=eps,
            revenue_next_year=revenue,
            long_term_growth=long_term_growth,
        )