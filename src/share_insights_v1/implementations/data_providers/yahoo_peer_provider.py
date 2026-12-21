import math
import re
from concurrent.futures import ThreadPoolExecutor

import yfinance as yf
from typing import Dict, Any, List, Optional, Tuple
from ...interfaces.peer_comparison_provider import PeerComparisonProvider
from ...models.peer_comparison import PeerMetrics

class YahooPeerProvider(PeerComparisonProvider):
    """Yahoo Finance peer comparison data provider"""
    
    def __init__(self):
        # Industry peer mappings for major sectors
        self.industry_peers = {
            'Consumer Electronics': ['AAPL', 'MSFT', 'GOOGL', 'META', 'AMZN'],
            'Software - Application': ['MSFT', 'ORCL', 'CRM', 'ADBE', 'NOW'],
            'Semiconductors': ['NVDA', 'AMD', 'INTC', 'QCOM', 'AVGO'],
            'Biotechnology': ['GILD', 'AMGN', 'BIIB', 'REGN', 'VRTX'],
            'Banks - Regional': ['JPM', 'BAC', 'WFC', 'C', 'USB'],
            'Auto Manufacturers': ['TSLA', 'F', 'GM', 'TM', 'HMC'],
            'Entertainment': ['NFLX', 'DIS', 'CMCSA', 'WBD', 'PARA'],
            'Drug Manufacturers - Specialty & Generic': ['PFE', 'JNJ', 'MRK', 'LLY', 'ABBV']
        }
    
    def get_industry_peers(self, ticker: str, sector: str, industry: str, market_cap: float = 0, market: str = '') -> List[str]:
        """Get list of peer companies in same industry.

        Prefers a live Yahoo screener query scoped to the target's own exchange
        (region) and, when known, its market-cap band - this is what makes
        peers correct for ASX/NZX/etc tickers (rather than defaulting to US
        names) and keeps micro/small-caps from being benchmarked against
        unrelated mega-caps. Falls back to the static table below only if the
        screener query errors out or returns nothing (e.g. thin coverage, API
        changes).
        """
        peers = self._screen_peers(ticker, sector, industry, market_cap, market)
        if peers:
            return peers

        return self._get_static_peers(ticker, sector, industry)

    def _resolve_region(self, ticker: str, market: str) -> str:
        """Determine the Yahoo screener 'region' value for the target.

        Prefers yfinance's own `info['market']` classification (e.g.
        'au_market' -> 'au'), which is correct for any exchange. Only falls
        back to guessing from the ticker suffix when that field wasn't
        supplied (e.g. older data provider, hand-built test fixtures) -
        `info.get('region')` itself is not usable here, it's been observed to
        return 'US' regardless of the company's actual listing.
        """
        if market and market.endswith('_market'):
            return market[:-len('_market')]

        if ticker.endswith('.AX'):
            return 'au'
        elif ticker.endswith('.NZ'):
            return 'nz'
        else:
            return 'us'

    def _screen_peers(self, ticker: str, sector: str, industry: str, market_cap: float, market: str) -> List[str]:
        """Same-region peers from the target's industry, closest in size.

        Industry companies come from Yahoo's screener. It can't search
        industry names containing ' - ' (most of them: 'Software -
        Infrastructure', 'Banks - Regional'), so those come from Yahoo's
        industry page for US stocks, and elsewhere from the sector's
        companies whose own industry matches. Only when the industry gives
        fewer than MIN_PEERS is the set topped up from the sector."""
        ticker_upper = ticker.upper()
        region = self._resolve_region(ticker, market)
        cap_band = (market_cap * 0.2, market_cap * 5) if market_cap and market_cap > 0 else None

        candidates = self._industry_candidates(ticker_upper, sector, industry, region, market_cap, cap_band)
        peers = self._closest_in_size(self._one_listing_per_company(candidates, ticker_upper), market_cap)
        if len(peers) >= self.MIN_PEERS or not sector:
            return peers

        sector_quotes = self._screen(region, 'sector', sector, cap_band) + self._screen(region, 'sector', sector, None)
        chosen = {p.upper() for p in peers}
        extra = [c for c in self._one_listing_per_company(sector_quotes, ticker_upper)
                 if c[0].upper() not in chosen]
        return peers + self._closest_in_size(extra, market_cap)[:self.MIN_PEERS - len(peers)]

    MIN_PEERS = 3
    MAX_PEERS = 5
    SIZE_BAND = 5         # preferred: within 5x of the target's market cap
    MAX_SIZE_RATIO = 30   # never more than 30x larger or smaller

    def _industry_candidates(self, ticker_upper: str, sector: str, industry: str, region: str,
                             market_cap: float, cap_band) -> List[Dict[str, Any]]:
        if not industry:
            return []
        quotes = self._screen(region, 'industry', industry, cap_band) + self._screen(region, 'industry', industry, None)
        if quotes:
            return quotes
        if region == 'us':
            return self._industry_page(industry, ticker_upper, market_cap)
        return self._sector_companies_in_industry(region, sector, industry, cap_band)

    class _Query(yf.EquityQuery):
        """yfinance checks values against its own list, which spells some
        industries differently from Yahoo ('Oil Gas Midstream' where Yahoo
        wants 'Oil & Gas Midstream'), so the check is skipped and Yahoo
        decides."""
        def _validate_eq_operand(self, operand):
            pass

    def _screen(self, region: str, field: str, value: str, cap_band) -> List[Dict[str, Any]]:
        """Screener quotes for region + field == value (Yahoo returns at most
        25, largest first), optionally within a market-cap band."""
        if not value:
            return []
        try:
            filters = [self._Query('eq', ['region', region]), self._Query('eq', [field, value])]
            if cap_band:
                filters += [yf.EquityQuery('gt', ['intradaymarketcap', cap_band[0]]),
                            yf.EquityQuery('lt', ['intradaymarketcap', cap_band[1]])]
            result = yf.screen(yf.EquityQuery('and', filters), count=50,
                               sortField='intradaymarketcap', sortAsc=False)
            return result.get('quotes', []) if result else []
        except Exception:
            return []

    @staticmethod
    def _industry_slug(industry: str) -> str:
        """'Beverages - Non-Alcoholic' -> 'beverages-non-alcoholic',
        'Oil & Gas E&P' -> 'oil-gas-e-p' (Yahoo's industry page keys)."""
        return '-'.join(re.sub(r'[^a-z0-9]+', ' ', industry.lower()).split())

    def _industry_page(self, industry: str, ticker_upper: str, market_cap: float) -> List[Dict[str, Any]]:
        """Up to 50 largest US companies in the industry. Market caps are
        worked out from each one's share of the industry's market cap,
        relative to the target's; a target too small to be listed is taken
        as the size of the smallest listed company."""
        try:
            top = yf.Industry(self._industry_slug(industry)).top_companies
        except Exception:
            return []
        if top is None or top.empty:
            return []
        weights = top['market weight']
        index_upper = [str(i).upper() for i in top.index]
        if ticker_upper in index_upper:
            own = weights.iloc[index_upper.index(ticker_upper)]
        else:
            own = weights.min()
        scale = market_cap / own if market_cap and own else None
        return [{'symbol': str(sym), 'longName': row['name'],
                 'marketCap': row['market weight'] * scale if scale else None}
                for sym, row in top.iterrows()]

    def _sector_companies_in_industry(self, region: str, sector: str, industry: str,
                                      cap_band) -> List[Dict[str, Any]]:
        """The sector's screener results whose own industry matches (one
        info request each, so at most 25, in parallel)."""
        quotes = self._screen(region, 'sector', sector, cap_band) + self._screen(region, 'sector', sector, None)
        seen, unique = set(), []
        for q in quotes:
            if q.get('symbol') and q['symbol'] not in seen:
                seen.add(q['symbol'])
                unique.append(q)
        unique = unique[:25]

        def industry_of(q):
            try:
                return yf.Ticker(q['symbol']).info.get('industry')
            except Exception:
                return None

        with ThreadPoolExecutor(max_workers=5) as pool:
            industries = list(pool.map(industry_of, unique))
        return [q for q, ind in zip(unique, industries) if ind == industry]

    def _closest_in_size(self, candidates: List[Tuple[str, Any]], market_cap: float) -> List[str]:
        """Up to MAX_PEERS symbols. With the target's size known, peers within
        5x of it are used when there are at least MIN_PEERS of them, otherwise
        the closest within 30x (a $2B biotech says little about CSL's $90B
        multiples); closeness is the size ratio, so a company half the size
        counts as close as one twice the size."""
        if not (market_cap and market_cap > 0):
            return [s for s, _ in candidates[:self.MAX_PEERS]]

        def distance(c):
            cap = c[1]
            return abs(math.log(cap / market_cap)) if cap and cap > 0 else float('inf')

        in_band = [c for c in candidates if distance(c) <= math.log(self.SIZE_BAND)]
        pool = (in_band if len(in_band) >= self.MIN_PEERS
                else [c for c in candidates if distance(c) <= math.log(self.MAX_SIZE_RATIO)])
        return [s for s, _ in sorted(pool, key=distance)[:self.MAX_PEERS]]

    @staticmethod
    def _is_otc(quote: Dict[str, Any]) -> bool:
        return quote.get('exchange') == 'PNK' or 'OTC' in (quote.get('fullExchangeName') or '')

    @classmethod
    def _one_listing_per_company(cls, quotes: List[Dict[str, Any]], ticker_upper: str) -> List[Tuple[str, Any]]:
        """(symbol, market cap) for each company, once, in the order given.
        Over-the-counter lines are left out: they are often a second line of
        a company already listed (BABAF for BABA), and Yahoo's figures for
        them are unreliable (Samsung's SSNLF). Of two exchange listings of
        one company the first is kept, and the target's other listings are
        dropped."""
        def company(q):
            return (q.get('longName') or q.get('shortName') or q.get('symbol') or '').strip().lower()

        target = next((company(q) for q in quotes if (q.get('symbol') or '').upper() == ticker_upper), None)
        chosen: Dict[str, Dict[str, Any]] = {}
        for q in quotes:
            symbol = q.get('symbol')
            if not symbol or symbol.upper() == ticker_upper or cls._is_otc(q):
                continue
            name = company(q)
            if (target and name == target) or name in chosen:
                continue
            chosen[name] = q
        return [(q['symbol'], q.get('marketCap')) for q in chosen.values()]

    def _get_static_peers(self, ticker: str, sector: str, industry: str) -> List[str]:
        """Hardcoded peer table used only when the live screener finds nothing"""
        peers = self.industry_peers.get(industry, [])

        # Remove the target ticker from peers (case-insensitive - callers may pass lowercase tickers)
        ticker_upper = ticker.upper()
        peers = [p for p in peers if p.upper() != ticker_upper]

        # If no specific industry mapping, use sector-based approach
        if not peers:
            peers = self._get_sector_peers(sector, ticker)

        return peers[:5]  # Limit to top 5 peers
    
    def get_peer_metrics(self, tickers: List[str]) -> Dict[str, Dict[str, Any]]:
        """Get financial metrics for peer companies"""
        
        peer_data = {}
        
        for ticker in tickers:
            try:
                stock = yf.Ticker(ticker)
                info = stock.info
                
                peer_data[ticker] = {
                    'name': info.get('longName') or info.get('shortName'),
                    'pe_ratio': info.get('trailingPE'),
                    'ev_ebitda': info.get('enterpriseToEbitda'),
                    'price_to_sales': info.get('priceToSalesTrailing12Months'),
                    'price_to_book': info.get('priceToBook'),
                    'roe': info.get('returnOnEquity'),
                    'revenue_growth': info.get('revenueGrowth'),
                    'profit_margin': info.get('profitMargins'),
                    'market_cap': info.get('marketCap')
                }
                self._correct_currency(stock, ticker, info, peer_data[ticker])

            except Exception as e:
                print(f"Error fetching data for {ticker}: {e}")
                peer_data[ticker] = {}
        
        return peer_data
    
    def _correct_currency(self, stock: yf.Ticker, ticker: str, info: Dict, peer: Dict[str, Any]) -> None:
        """Yahoo's EV/EBITDA, P/S and P/B divide a market cap in the trading
        currency by figures in the reporting currency when the two differ
        (BABA: USD price, CNY revenue, so P/S ~7x too low). Recalculate them
        the way YahooFinanceProvider does for the stock being valued; a peer
        that can't be converted keeps only P/E, whose EPS Yahoo already gives
        in the trading currency."""
        conversion = self._fx._get_currency_conversion(info)
        if conversion is None:
            return
        peer['currency_conversion'] = conversion.to_dict()
        peer['ev_ebitda'] = peer['price_to_sales'] = peer['price_to_book'] = None
        if not conversion.rate:
            return
        rate = conversion.rate
        peer['ev_ebitda'] = self._fx._ev_to_ebitda(info, conversion)
        market_cap, revenue = info.get('marketCap'), info.get('totalRevenue')
        if market_cap and revenue and revenue > 0:
            peer['price_to_sales'] = market_cap / (revenue * rate)
        # Yahoo's bookValue is per ordinary share for some ADRs, so book
        # equity comes from the balance sheet (already converted)
        book = self._fx._get_book_equity(stock, ticker, rate)
        if market_cap and book is not None and len(book.dropna()):
            equity = book.dropna().iloc[0]
            peer['price_to_book'] = market_cap / equity if equity > 0 else None

    @property
    def _fx(self):
        """YahooFinanceProvider for its currency helpers; its exchange rates
        are cached per class, so this costs no extra requests."""
        if getattr(self, '_fx_provider', None) is None:
            from .yahoo_provider import YahooFinanceProvider
            self._fx_provider = YahooFinanceProvider()
        return self._fx_provider

    def get_sector_averages(self, sector: str) -> Optional[Dict[str, float]]:
        """Get sector average metrics"""
        
        # Hardcoded sector averages (in practice, would fetch from data provider)
        sector_averages = {
            'Technology': {
                'pe_ratio': 25.0,
                'ev_ebitda': 18.0,
                'price_to_sales': 6.0,
                'price_to_book': 4.0,
                'roe': 0.18,
                'revenue_growth': 0.12,
                'profit_margin': 0.20
            },
            'Healthcare': {
                'pe_ratio': 22.0,
                'ev_ebitda': 15.0,
                'price_to_sales': 4.5,
                'price_to_book': 3.0,
                'roe': 0.15,
                'revenue_growth': 0.08,
                'profit_margin': 0.15
            },
            'Financial Services': {
                'pe_ratio': 12.0,
                'ev_ebitda': 10.0,
                'price_to_sales': 2.5,
                'price_to_book': 1.2,
                'roe': 0.12,
                'revenue_growth': 0.05,
                'profit_margin': 0.25
            },
            'Consumer Cyclical': {
                'pe_ratio': 18.0,
                'ev_ebitda': 12.0,
                'price_to_sales': 1.8,
                'price_to_book': 2.5,
                'roe': 0.14,
                'revenue_growth': 0.06,
                'profit_margin': 0.08
            }
        }
        
        return sector_averages.get(sector)
    
    def _get_sector_peers(self, sector: str, exclude_ticker: str) -> List[str]:
        """Get peers based on sector when industry mapping not available"""
        
        sector_stocks = {
            'Technology': ['AAPL', 'MSFT', 'GOOGL', 'META', 'NVDA', 'ORCL', 'CRM', 'ADBE'],
            'Healthcare': ['JNJ', 'PFE', 'UNH', 'MRK', 'LLY', 'ABBV', 'TMO', 'DHR'],
            'Financial Services': ['JPM', 'BAC', 'WFC', 'C', 'GS', 'MS', 'USB', 'PNC'],
            'Consumer Cyclical': ['AMZN', 'TSLA', 'HD', 'MCD', 'NKE', 'SBUX', 'TGT', 'LOW']
        }
        
        peers = sector_stocks.get(sector, [])
        return [p for p in peers if p.upper() != exclude_ticker.upper()]