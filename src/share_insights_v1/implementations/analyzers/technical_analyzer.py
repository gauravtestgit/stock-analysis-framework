from typing import Dict, Any
import pandas as pd
import numpy as np
from ...interfaces.analyzer import IAnalyzer
from ...models.company import CompanyType
from ...utils.mean_reversion import analyze_mean_reversion
import pandas_ta as pd_ta

class TechnicalAnalyzer(IAnalyzer):
    """Technical analysis implementation"""
    
    def analyze(self, ticker: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Perform technical analysis"""
        try:
            price_data = data.get('price_data', {})
            hist = price_data.get('price_history')
            financial_metrics = data.get('financial_metrics', {})

            if hist is None or hist.empty:
                return {'error': 'No price history available'}

            # The most recent bar can come back from the data provider with an
            # entirely NaN OHLC row (an incomplete/not-yet-backfilled latest session -
            # confirmed happening for real, not hypothetical: every ticker's history had
            # a fully-NaN trailing row on 2026-09-22). .iloc[-1] elsewhere in this class
            # isn't skipna-aware like .max()/.min(), so a NaN Close here silently
            # corrupts current_price and, via the moving averages' rolling windows
            # ending on the same row, ma_20/ma_50/ma_200 too - cascading into
            # predicted_price and the trend/recommendation logic below. Dropping NaN
            # Close rows once here, before anything reads from hist, protects every
            # calculation in this method and _calculate_support_resistance (which
            # receives this same cleaned hist) in one place instead of patching each
            # individual .iloc[-1]/.rolling() site.
            hist = hist.dropna(subset=['Close'])
            if hist.empty:
                return {'error': 'No price history available'}

            current_price = hist['Close'].iloc[-1]
            # Calculate moving averages - 20/50-day series are kept (not just their
            # latest value) so the trend classification below can check each MA's own
            # slope, not just where price sits relative to it.
            ma_20_series = hist['Close'].rolling(window=20).mean() if len(hist) >= 20 else None
            ma_50_series = hist['Close'].rolling(window=50).mean() if len(hist) >= 50 else None
            ma_20 = ma_20_series.iloc[-1] if ma_20_series is not None else None
            ma_50 = ma_50_series.iloc[-1] if ma_50_series is not None else None
            ma_200 = hist['Close'].rolling(window=200).mean().iloc[-1] if len(hist) >= 200 else None
            
            # Calculate volatility
            volatility = hist['Close'].pct_change().std() * np.sqrt(252)
            
            # Support and resistance levels
            high_52w = hist['High'].max()
            low_52w = hist['Low'].min()
            
            # Calculate professional support/resistance levels
            support_resistance = self._calculate_support_resistance(hist, current_price)
            
            # Volume analysis
            avg_volume = hist['Volume'].mean()
            recent_volume = hist['Volume'].iloc[-10:].mean()
            
            # Determine trend based on Moving averages. Price position relative to a MA
            # is confirmed against that MA's OWN slope (is it still actually rising/
            # falling, not just where price happens to sit against it right now) before
            # calling it a trend - otherwise a bounce above a still-declining MA50 reads
            # as an "Uptrend" even though the average itself, and the broader chart
            # shape, still looks bearish. When a MA's slope can't be judged yet (not
            # enough history for the lookback window), _slope_direction returns None and
            # the slope check is a no-op, so short-history tickers fall back to the
            # original price-position-only behavior rather than losing a trend label.
            price_targets = {}
            predicted_price = current_price
            ma_trend = ''

            ma_50_slope = self._slope_direction(ma_50_series, lookback=10, threshold_pct=0.3) if ma_50_series is not None else None
            ma_20_slope = self._slope_direction(ma_20_series, lookback=5, threshold_pct=0.3) if ma_20_series is not None else None

            if ma_200 is not None and ma_50 is not None:
                # Full trend analysis with all 3 MAs
                if current_price > ma_50 > ma_200 and ma_50_slope != 'down':
                    ma_trend = 'Strong Uptrend'
                    price_targets['short_term'] = current_price * (1 + volatility * 0.5)  # 6-month target
                    predicted_price = price_targets['medium_term'] = current_price * (1 + volatility)  # 12-month target
                elif current_price < ma_50 < ma_200 and ma_50_slope != 'up':
                    ma_trend = 'Strong Downtrend'
                    price_targets['short_term'] = current_price * (1 - volatility * 0.3)
                    predicted_price = price_targets['medium_term'] = max(ma_200, current_price * (1 - volatility * 0.5))
                elif current_price > ma_50 and ma_50_slope != 'down':
                    ma_trend = 'Uptrend'
                    predicted_price = price_targets['short_term'] = current_price * (1 + volatility * 0.5)  # 6-month target
                    price_targets['medium_term'] = current_price * (1 + volatility)  # 12-month target
                elif current_price < ma_50 and ma_50_slope != 'up':
                    ma_trend = 'Downtrend'
                    predicted_price = price_targets['short_term'] = current_price * (1 - volatility * 0.3)
                    price_targets['medium_term'] = max(ma_50, current_price * (1 - volatility * 0.5))
                else:
                    # Price position and MA50's own direction disagree (e.g. price above
                    # a still-falling MA50), or price sits right at MA50 - a genuine
                    # mixed-signal/transitional period rather than a confirmed trend.
                    ma_trend = 'Sideways'
            elif ma_50 is not None:
                # Simple trend analysis with just 50-day MA
                if current_price > ma_50 and ma_50_slope != 'down':
                    ma_trend = 'Short-term Uptrend'
                    predicted_price = price_targets['short_term'] = current_price * (1 + volatility * 0.5)  # 6-month target
                    price_targets['medium_term'] = current_price * (1 + volatility)  # 12-month target
                elif current_price < ma_50 and ma_50_slope != 'up':
                    ma_trend = 'Short-term Downtrend'
                    predicted_price = price_targets['short_term'] = current_price * (1 - volatility * 0.3)
                    price_targets['medium_term'] = max(ma_50, current_price * (1 - volatility * 0.5))
                else:
                    ma_trend = 'Sideways'
            elif ma_20 is not None:
                if current_price > ma_20 and ma_20_slope != 'down':
                    ma_trend = 'Near-term Uptrend'
                    predicted_price = price_targets['short_term'] = current_price * (1 + volatility * 0.5)  # 6-month target
                    price_targets['medium_term'] = current_price * (1 + volatility)  # 12-month target
                elif current_price < ma_20 and ma_20_slope != 'up':
                    ma_trend = 'Near-term Downtrend'
                    predicted_price = price_targets['short_term'] = current_price * (1 - volatility * 0.3)
                    price_targets['medium_term'] = max(ma_20, current_price * (1 - volatility * 0.5))
                else:
                    ma_trend = 'Sideways'
            else:
                ma_trend = 'Insufficient Moving Averages Data'

            # Add support/resistance to price targets
            if support_resistance['resistance_levels']:
                price_targets['breakout_target'] = support_resistance['resistance_levels'][0]
            if support_resistance['support_levels']:
                price_targets['support_level'] = support_resistance['support_levels'][0]

            
            # Calculate technical indicators
            df = hist.copy()
            
            # RSI
            df['rsi'] = pd_ta.rsi(df['Close'], length=14)
            rsi_14 = df['rsi'].iloc[-1] if not df['rsi'].isna().iloc[-1] else None

            # Wilder's smoothed avg gain/loss as of the latest bar - the same
            # running state pd_ta.rsi keeps internally (it isn't exposed on the
            # Series it returns). Recomputed here via ewm(alpha=1/14, adjust=False)
            # rather than pd_ta's own SMA-seeded warm-up, which only differs from
            # this during the first ~14 bars and is already fully decayed away
            # for any ticker with real history - this lets rsi_target_price_range
            # project RSI forward day-by-day from today's actual state instead of
            # just the single rsi_14 number.
            rsi_wilder_state = None
            if rsi_14 is not None and len(df) > 14:
                delta = df['Close'].diff()
                gain = delta.clip(lower=0)
                loss = (-delta).clip(lower=0)
                avg_gain = gain.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
                avg_loss = loss.ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
                rsi_wilder_state = {'avg_gain': float(avg_gain), 'avg_loss': float(avg_loss), 'period': 14}
            
            # MACD
            macd_data = pd_ta.macd(df['Close'])
            macd_line = macd_data['MACD_12_26_9'].iloc[-1] if 'MACD_12_26_9' in macd_data.columns else None
            macd_signal = macd_data['MACDs_12_26_9'].iloc[-1] if 'MACDs_12_26_9' in macd_data.columns else None
            macd_histogram = macd_data['MACDh_12_26_9'].iloc[-1] if 'MACDh_12_26_9' in macd_data.columns else None
            
            # Bollinger Bands - Manual calculation
            if len(df) >= 20:
                sma_20 = df['Close'].rolling(window=20).mean().iloc[-1]
                std_20 = df['Close'].rolling(window=20).std().iloc[-1]
                bb_upper = sma_20 + (std_20 * 2)
                bb_lower = sma_20 - (std_20 * 2)
                bb_middle = sma_20
            else:
                bb_upper = None
                bb_lower = None
                bb_middle = None
            
            # Stochastic
            stoch_data = pd_ta.stoch(df['High'], df['Low'], df['Close'])
            stoch_k = stoch_data['STOCHk_14_3_3'].iloc[-1] if 'STOCHk_14_3_3' in stoch_data.columns else None
            stoch_d = stoch_data['STOCHd_14_3_3'].iloc[-1] if 'STOCHd_14_3_3' in stoch_data.columns else None
            
            # ADX (Average Directional Index) - Trend Strength
            adx_data = pd_ta.adx(df['High'], df['Low'], df['Close'], length=14)
            adx = adx_data['ADX_14'].iloc[-1] if 'ADX_14' in adx_data.columns else None
            di_plus = adx_data['DMP_14'].iloc[-1] if 'DMP_14' in adx_data.columns else None
            di_minus = adx_data['DMN_14'].iloc[-1] if 'DMN_14' in adx_data.columns else None
            
            # ATR (Average True Range) - Volatility
            atr_data = pd_ta.atr(df['High'], df['Low'], df['Close'], length=14)
            atr = atr_data.iloc[-1] if not atr_data.isna().iloc[-1] else None
            atr_percent = (atr / current_price * 100) if atr else None
            
            # Calculate range position and enhanced recommendation
            range_pos = ((current_price - low_52w) / (high_52w - low_52w)) * 100 if high_52w != low_52w else 50
            
            # Enhanced technical signals
            technical_signals = self._analyze_technical_signals({
                'current_price': current_price,
                'ma_20': ma_20, 'ma_50': ma_50, 'ma_200': ma_200,
                'rsi': rsi_14,
                'macd_line': macd_line, 'macd_signal': macd_signal, 'macd_histogram': macd_histogram,
                'bb_upper': bb_upper, 'bb_lower': bb_lower, 'bb_middle': bb_middle,
                'stoch_k': stoch_k, 'stoch_d': stoch_d,
                'range_pos': range_pos,
                'ma_trend': ma_trend,
                'adx': adx, 'di_plus': di_plus, 'di_minus': di_minus,
                'atr': atr, 'atr_percent': atr_percent,
                'beta': financial_metrics.get('beta'),
                'short_percent_of_float': financial_metrics.get('short_percent_of_float'),
                'short_ratio': financial_metrics.get('short_ratio'),
                'shares_short': financial_metrics.get('shares_short'),
                'shares_short_prior_month': financial_metrics.get('shares_short_prior_month'),
            })
            
            recommendation = technical_signals['recommendation']
            
            # Adjust predicted price based on enhanced signals recommendation
            if recommendation in ['Strong Sell', 'Sell']:
                predicted_price = current_price * (1 - volatility * 0.3)  # Bearish target
            elif recommendation in ['Strong Buy', 'Buy']:
                predicted_price = current_price * (1 + volatility * 0.8)  # Bullish target
            else:
                # Hold: small move in the direction of the (weak) net signal, capped well
                # below the Buy/Sell multipliers so a Hold can never out-rank a real Buy
                net_signal = technical_signals['net_signal']
                tilt = 0.1 if net_signal > 0 else -0.1 if net_signal < 0 else 0.0
                predicted_price = current_price * (1 + volatility * tilt)
                
            chart_data = price_data.get('chart_data', {})
            
            # 30-day price fluctuation
            last_30 = hist.tail(30)
            price_30d_high = last_30['High'].max() if len(last_30) > 0 else None
            price_30d_low = last_30['Low'].min() if len(last_30) > 0 else None
            price_30d_fluctuation = ((price_30d_high - price_30d_low) / current_price * 100) if price_30d_high and price_30d_low else None
            
            return {
                'method': 'Technical Analysis',
                'current_price': current_price,
                'predicted_price': predicted_price,
                'price_targets' : price_targets,
                'recommendation': recommendation,
                'ma_20': ma_20,
                'ma_50': ma_50,
                'ma_200': ma_200,
                'trend': ma_trend,
                'volatility_annual': volatility,
                'high_52w': high_52w,
                'low_52w': low_52w,
                'distance_from_high': (current_price - high_52w) / high_52w,
                'distance_from_low': (current_price - low_52w) / low_52w,
                'volume_trend': f"Average Daily Volume: {avg_volume:,.0f}, Trend: " + ('Above Average' if recent_volume > avg_volume * 1.2 else 'Below Average' if recent_volume < avg_volume * 0.8 else 'Normal'),
                'rsi_14': rsi_14,
                'rsi_wilder_state': rsi_wilder_state,
                'macd_line': macd_line,
                'macd_signal': macd_signal,
                'macd_histogram': macd_histogram,
                'bb_upper': bb_upper,
                'bb_lower': bb_lower,
                'bb_middle': bb_middle,
                'stoch_k': stoch_k,
                'stoch_d': stoch_d,
                'adx': adx,
                'di_plus': di_plus,
                'di_minus': di_minus,
                'atr': atr,
                'atr_percent': atr_percent,
                'beta': financial_metrics.get('beta'),
                'short_percent_of_float': financial_metrics.get('short_percent_of_float'),
                'short_ratio': financial_metrics.get('short_ratio'),
                'shares_short': financial_metrics.get('shares_short'),
                'shares_short_prior_month': financial_metrics.get('shares_short_prior_month'),
                'date_short_interest': financial_metrics.get('date_short_interest'),
                'technical_signals': technical_signals,
                'support_resistance': support_resistance,
                'chart_data': chart_data,
                'price_30d_high': price_30d_high,
                'price_30d_low': price_30d_low,
                'price_30d_fluctuation': price_30d_fluctuation,
                # Display only: not part of the signals or the recommendation
                'mean_reversion': self._mean_reversion(price_data.get('long_price_history'), hist),
            }
            
        except Exception as e:
            return {'error': str(e)}
    
    @staticmethod
    def _mean_reversion(long_hist, hist: pd.DataFrame) -> Dict[str, Any]:
        """Mean-reversion bands from the provider's five years of closes when
        it sent them, otherwise the year every other indicator uses. A failure
        here is reported in its own result rather than failing the analysis."""
        try:
            if long_hist is not None and not long_hist.empty and 'Close' in long_hist:
                return analyze_mean_reversion(long_hist['Close'])
            return analyze_mean_reversion(hist['Close'])
        except Exception as e:
            return {'error': str(e)}

    def _slope_direction(self, ma_series: pd.Series, lookback: int, threshold_pct: float) -> str:
        """Direction a moving-average series has moved over its last `lookback` bars -
        'up'/'down' if the change exceeds threshold_pct, 'flat' otherwise, or None when
        there isn't enough history yet to judge (fewer than lookback+1 bars, or the
        bar at -1-lookback still falls inside the rolling window's NaN warm-up period).
        None is deliberate, not an error case: callers treat it as "no slope opinion",
        which keeps the original price-position-only behavior for short-history tickers
        instead of guessing from insufficient data."""
        if ma_series is None or len(ma_series) < lookback + 1:
            return None
        current, prior = ma_series.iloc[-1], ma_series.iloc[-1 - lookback]
        if pd.isna(current) or pd.isna(prior) or prior == 0:
            return None
        change_pct = (current - prior) / prior * 100
        if change_pct > threshold_pct:
            return 'up'
        elif change_pct < -threshold_pct:
            return 'down'
        return 'flat'

    def _analyze_technical_signals(self, indicators: Dict[str, Any]) -> Dict[str, Any]:
        """Enhanced technical analysis with multiple indicators"""
        signals = {'bullish': 0, 'bearish': 0, 'signals': [], 'categories': []}

        def _add(category: str, text: str, points: int = 0):
            """Records a signal string alongside its category ('bullish'/
            'bearish'/'neutral') in signal_categories - a new field, parallel
            to and same length/order as the existing signal_details, added
            without changing signal_details' own shape (list[str]) since
            other pages already consume it as plain strings."""
            if category == 'bullish':
                signals['bullish'] += points
            elif category == 'bearish':
                signals['bearish'] += points
            signals['signals'].append(text)
            signals['categories'].append(category)

        # Moving Average Signals
        if indicators['ma_trend'] == "Strong Uptrend":
            _add('bullish', "Strong MA uptrend", 3)
        elif indicators['ma_trend'] in ["Uptrend", "Short-term Uptrend"]:
            _add('bullish', "MA uptrend", 2)
        elif indicators['ma_trend'] == "Strong Downtrend":
            _add('bearish', "Strong MA downtrend", 3)
        elif indicators['ma_trend'] in ["Downtrend", "Short-term Downtrend"]:
            _add('bearish', "MA downtrend", 2)

        # RSI Signals
        if indicators['rsi'] is not None:
            if indicators['rsi'] < 30:
                _add('bullish', f"RSI oversold ({indicators['rsi']:.1f})", 2)
            elif indicators['rsi'] > 70:
                _add('bearish', f"RSI overbought ({indicators['rsi']:.1f})", 2)
            elif 30 <= indicators['rsi'] <= 50:
                _add('bullish', "RSI bullish zone", 1)
            elif 50 <= indicators['rsi'] <= 70:
                _add('bearish', "RSI bearish zone", 1)

        # MACD Signals
        if indicators['macd_line'] is not None and indicators['macd_signal'] is not None:
            if indicators['macd_line'] > indicators['macd_signal']:
                _add('bullish', "MACD bullish crossover", 2)
            else:
                _add('bearish', "MACD bearish crossover", 2)

            if indicators['macd_histogram'] is not None:
                if indicators['macd_histogram'] > 0:
                    _add('bullish', "MACD histogram positive", 1)
                else:
                    _add('bearish', "MACD histogram negative", 1)

        # Bollinger Bands Signals
        if all(x is not None for x in [indicators['bb_upper'], indicators['bb_lower'], indicators['current_price']]):
            if indicators['current_price'] <= indicators['bb_lower']:
                _add('bullish', "Price at lower Bollinger Band", 2)
            elif indicators['current_price'] >= indicators['bb_upper']:
                _add('bearish', "Price at upper Bollinger Band", 2)

        # Stochastic Signals
        if indicators['stoch_k'] is not None and indicators['stoch_d'] is not None:
            if indicators['stoch_k'] < 20 and indicators['stoch_d'] < 20:
                _add('bullish', "Stochastic oversold", 1)
            elif indicators['stoch_k'] > 80 and indicators['stoch_d'] > 80:
                _add('bearish', "Stochastic overbought", 1)

        # Range Position Signals
        if indicators['range_pos'] < 20:
            _add('bullish', "Near 52-week low", 1)
        elif indicators['range_pos'] > 80:
            _add('bearish', "Near 52-week high", 1)

        # ADX Signals (Trend Strength)
        if indicators.get('adx') is not None:
            adx = indicators['adx']
            di_plus = indicators.get('di_plus')
            di_minus = indicators.get('di_minus')

            if adx > 25:  # Strong trend
                if di_plus and di_minus and di_plus > di_minus:
                    _add('bullish', f"Strong uptrend (ADX {adx:.1f})", 2)
                elif di_plus and di_minus and di_minus > di_plus:
                    _add('bearish', f"Strong downtrend (ADX {adx:.1f})", 2)
            elif adx < 20:  # Weak trend / ranging
                _add('neutral', f"Weak trend/ranging (ADX {adx:.1f})")

        # ATR Signals (Volatility context)
        if indicators.get('atr_percent') is not None:
            atr_pct = indicators['atr_percent']
            if atr_pct > 5:  # High volatility
                _add('neutral', f"High volatility (ATR {atr_pct:.1f}%)")
            elif atr_pct < 2:  # Low volatility
                _add('neutral', f"Low volatility (ATR {atr_pct:.1f}%)")

        # Short Interest Signals - thresholds follow common short-interest-analysis
        # convention (>20% of float is squeeze territory, >10% is elevated; >7 days
        # to cover is considered slow/squeeze-prone). High short interest alongside a
        # high days-to-cover is scored bullish (a crowded short with limited daily
        # volume to exit through is squeeze risk, which moves price up, not down) -
        # high short interest on its own, without that liquidity squeeze setup, is
        # scored as bearish sentiment instead.
        short_pct = indicators.get('short_percent_of_float')
        short_ratio = indicators.get('short_ratio')
        if short_pct is not None:
            if short_pct > 0.20 and short_ratio is not None and short_ratio > 5:
                _add('bullish', f"Short squeeze risk ({short_pct*100:.1f}% of float short, {short_ratio:.1f} days to cover)", 2)
            elif short_pct > 0.10:
                _add('bearish', f"Elevated short interest ({short_pct*100:.1f}% of float)", 1)

        # Short Interest Trend - shares short is only reported ~twice a month, so this
        # compares the two most recent settlement snapshots rather than a rolling window.
        shares_short = indicators.get('shares_short')
        shares_short_prior = indicators.get('shares_short_prior_month')
        if shares_short is not None and shares_short_prior:
            short_change_pct = (shares_short - shares_short_prior) / shares_short_prior * 100
            if short_change_pct > 15:
                _add('bearish', f"Short interest rising ({short_change_pct:+.0f}% vs prior month)", 1)
            elif short_change_pct < -15:
                _add('bullish', f"Short interest falling, likely covering ({short_change_pct:+.0f}% vs prior month)", 1)

        # Beta Signal - beta itself isn't bullish/bearish (it's a volatility multiplier,
        # not a direction), but in a scoring system built to surface attractive buy
        # candidates it's treated as a risk adjustment: a materially below-market-beta
        # stock carries less downside amplification for the same thesis, a materially
        # above-market-beta stock carries more.
        beta = indicators.get('beta')
        if beta is not None:
            if beta > 1.5:
                _add('bearish', f"High beta ({beta:.2f}) - elevated market-relative risk", 1)
            elif beta < 0.7:
                _add('bullish', f"Low beta ({beta:.2f}) - defensive volatility profile", 1)

        # Generate recommendation based on signal strength
        net_signal = signals['bullish'] - signals['bearish']

        if net_signal >= 4:
            recommendation = "Strong Buy"
        elif net_signal >= 2:
            recommendation = "Buy"
        elif net_signal <= -4:
            recommendation = "Strong Sell"
        elif net_signal <= -2:
            recommendation = "Sell"
        else:
            recommendation = "Hold"

        return {
            'recommendation': recommendation,
            'bullish_signals': signals['bullish'],
            'bearish_signals': signals['bearish'],
            'net_signal': net_signal,
            'signal_details': signals['signals'],
            'signal_categories': signals['categories']
        }
    
    def _calculate_support_resistance(self, hist: pd.DataFrame, current_price: float) -> Dict[str, Any]:
        """Calculate professional support and resistance levels"""
        try:
            # 1. Swing highs/lows (local maxima/minima)
            swing_highs = self._find_swing_points(hist['High'], find_peaks=True)
            swing_lows = self._find_swing_points(hist['Low'], find_peaks=False)
            
            # 2. Volume profile (price levels with high volume)
            volume_levels = self._calculate_volume_profile(hist)
            
            # 3. Fibonacci retracements
            fibonacci = self._calculate_fibonacci_levels(hist)
            
            # 4. Pivot points
            pivots = self._calculate_pivot_points(hist)
            
            # 5. Moving average support/resistance
            ma_levels = self._get_ma_support_resistance(hist, current_price)
            
            # Combine and rank support levels
            support_candidates = swing_lows + volume_levels['support'] + ma_levels['support']
            support_levels = self._rank_levels(support_candidates, current_price, is_support=True)
            
            # Combine and rank resistance levels
            resistance_candidates = swing_highs + volume_levels['resistance'] + ma_levels['resistance']
            resistance_levels = self._rank_levels(resistance_candidates, current_price, is_support=False)
            
            return {
                'support_levels': support_levels[:3],  # Top 3
                'resistance_levels': resistance_levels[:3],  # Top 3
                'fibonacci': fibonacci,
                'pivot_points': pivots,
                'volume_clusters': volume_levels['clusters'],
                'swing_lows': swing_lows[:3],
                'swing_highs': swing_highs[:3]
            }
        except Exception as e:
            return {
                'support_levels': [],
                'resistance_levels': [],
                'fibonacci': {},
                'pivot_points': {},
                'volume_clusters': [],
                'swing_lows': [],
                'swing_highs': []
            }
    
    def _find_swing_points(self, series: pd.Series, find_peaks: bool = True, window: int = 5) -> list:
        """Find swing highs or lows using rolling window"""
        swings = []
        for i in range(window, len(series) - window):
            window_data = series.iloc[i-window:i+window+1]
            center_value = series.iloc[i]
            
            if find_peaks:
                if center_value == window_data.max():
                    swings.append(float(center_value))
            else:
                if center_value == window_data.min():
                    swings.append(float(center_value))
        
        # Keep the most prominent swings: the highest peaks for swing highs,
        # the lowest troughs for swing lows. Was `reverse=not find_peaks`,
        # which is backwards - for find_peaks=True that sorts ascending and
        # slices off the 5 SMALLEST peaks, discarding any peak actually near
        # or above the current price (confirmed on KO: with the bug, 2-year
        # swing_highs came back as ~$60-61 even though price is $97.57 and
        # the real 2-year high is $97.83, because those were simply the 5
        # lowest unique peaks in the whole window) - which is what was
        # starving resistance_levels for a stock sitting near a high, and
        # starving support_levels the same way (for swing lows) for a stock
        # sitting near a low.
        return sorted(list(set(swings)), reverse=find_peaks)[:5]
    
    def _calculate_volume_profile(self, hist: pd.DataFrame, num_bins: int = 20) -> Dict[str, list]:
        """Calculate volume profile to find high-volume price levels"""
        try:
            # Create price bins
            price_min, price_max = hist['Low'].min(), hist['High'].max()
            bins = np.linspace(price_min, price_max, num_bins)
            
            # Aggregate volume by price bin
            volume_by_price = {}
            for _, row in hist.iterrows():
                bin_idx = np.digitize(row['Close'], bins) - 1
                if 0 <= bin_idx < len(bins) - 1:
                    price_level = (bins[bin_idx] + bins[bin_idx + 1]) / 2
                    volume_by_price[price_level] = volume_by_price.get(price_level, 0) + row['Volume']
            
            # Find top volume levels
            sorted_levels = sorted(volume_by_price.items(), key=lambda x: x[1], reverse=True)
            top_levels = [price for price, _ in sorted_levels[:5]]
            
            current_price = hist['Close'].iloc[-1]
            support = [p for p in top_levels if p < current_price]
            resistance = [p for p in top_levels if p > current_price]
            
            return {
                'support': support[:2],
                'resistance': resistance[:2],
                'clusters': top_levels[:3]
            }
        except:
            return {'support': [], 'resistance': [], 'clusters': []}
    
    def _calculate_fibonacci_levels(self, hist: pd.DataFrame, lookback: int = 50, swing_window: int = 5) -> Dict[str, float]:
        """Calculate Fibonacci retracement levels anchored to the most recent swing
        high/low, not the raw max/min over the whole lookback window. A choppy lookback
        window can contain several sub-swings (a decline, a bounce, another pullback);
        taking the plain .max()/.min() over all of it anchors the retracement on whichever
        leg happened to have the largest extreme, even if that leg is weeks stale and no
        longer relevant to where price is now. Anchoring on the most recent confirmed
        local high and local low (same rolling-window peak/trough detection as
        _find_swing_points) keeps the retracement tied to the current leg instead."""
        try:
            recent_data = hist.tail(lookback)
            highs = recent_data['High']
            lows = recent_data['Low']
            n = len(recent_data)

            # Scan forward so a later match overwrites an earlier one - we want the most
            # recent confirmed swing point, not just any swing point in the window.
            last_swing_high = None
            last_swing_low = None
            for i in range(swing_window, n - swing_window):
                high_window = highs.iloc[i - swing_window:i + swing_window + 1]
                if highs.iloc[i] == high_window.max():
                    last_swing_high = float(highs.iloc[i])

                low_window = lows.iloc[i - swing_window:i + swing_window + 1]
                if lows.iloc[i] == low_window.min():
                    last_swing_low = float(lows.iloc[i])

            # Fall back to the trailing max/min if no interior swing point could be
            # confirmed (e.g. a short window, or a strong trend with no reversal in it).
            if last_swing_high is None:
                last_swing_high = float(highs.max())
            if last_swing_low is None:
                last_swing_low = float(lows.min())

            swing_high = max(last_swing_high, last_swing_low)
            swing_low = min(last_swing_high, last_swing_low)
            diff = swing_high - swing_low

            return {
                'level_0': float(swing_high),
                'level_23.6': float(swing_high - 0.236 * diff),
                'level_38.2': float(swing_high - 0.382 * diff),
                'level_50.0': float(swing_high - 0.500 * diff),
                'level_61.8': float(swing_high - 0.618 * diff),
                'level_78.6': float(swing_high - 0.786 * diff),
                'level_100': float(swing_low)
            }
        except:
            return {}
    
    def _calculate_pivot_points(self, hist: pd.DataFrame) -> Dict[str, float]:
        """Calculate standard pivot points from recent data"""
        try:
            recent = hist.tail(5)  # Last 5 days
            high = recent['High'].max()
            low = recent['Low'].min()
            # .iloc[-1] is a raw positional lookup, not skipna-aware like .max()/.min() -
            # the most recent bar's Close can legitimately be NaN (an incomplete/lagging
            # latest bar from the data provider), which silently propagates through
            # every pivot value below without raising, so float() never catches it and
            # this would otherwise "succeed" with a dict of NaN - which round-trips
            # through JSON as null and crashes formatting downstream. Treat it the same
            # as any other failure to calculate.
            close = recent['Close'].iloc[-1]
            if pd.isna(high) or pd.isna(low) or pd.isna(close):
                return {}

            pivot = (high + low + close) / 3
            r1 = 2 * pivot - low
            r2 = pivot + (high - low)
            s1 = 2 * pivot - high
            s2 = pivot - (high - low)

            return {
                'pivot': float(pivot),
                'r1': float(r1),
                'r2': float(r2),
                's1': float(s1),
                's2': float(s2)
            }
        except:
            return {}
    
    def _get_ma_support_resistance(self, hist: pd.DataFrame, current_price: float) -> Dict[str, list]:
        """Get moving averages as dynamic support/resistance"""
        support = []
        resistance = []
        
        for period in [20, 50, 200]:
            if len(hist) >= period:
                ma = hist['Close'].rolling(window=period).mean().iloc[-1]
                if ma < current_price:
                    support.append(float(ma))
                elif ma > current_price:
                    resistance.append(float(ma))
        
        return {'support': support, 'resistance': resistance}
    
    def _rank_levels(self, levels: list, current_price: float, is_support: bool, tolerance: float = 0.02) -> list:
        """Rank and filter support/resistance levels by proximity and strength"""
        if not levels:
            return []
        
        # Remove duplicates within tolerance
        unique_levels = []
        for level in sorted(levels):
            if not unique_levels or abs(level - unique_levels[-1]) / unique_levels[-1] > tolerance:
                unique_levels.append(level)
        
        # Filter by position relative to current price
        if is_support:
            filtered = [l for l in unique_levels if l < current_price]
            filtered.sort(reverse=True)  # Closest first
        else:
            filtered = [l for l in unique_levels if l > current_price]
            filtered.sort()  # Closest first
        
        return filtered
    
    def is_applicable(self, company_type: str) -> bool:
        """Technical analysis applies to all company types"""
        return True


def project_rsi_target_price_range(
    current_price: float,
    avg_gain: float,
    avg_loss: float,
    period: int,
    target_rsi_low: float,
    target_rsi_high: float,
    days: int,
) -> Dict[str, Any]:
    """Derive the price range that would move Wilder's RSI into
    [target_rsi_low, target_rsi_high] after `days` trading days.

    RSI depends on the whole path of daily gains/losses, not just the net
    price change, so there's no single price per RSI value for days > 1 -
    many different paths land on the same RSI at different prices. This
    picks one path (a constant daily % return, compounded for `days` days)
    and solves for the return that drives RSI to each target bound, since
    RSI under that path is monotonic in the daily return. The result is a
    "if price moves steadily this way" estimate, not a guaranteed bound.
    """
    if current_price is None or avg_gain is None or avg_loss is None or days < 1:
        return None

    alpha = 1.0 / period

    def final_rsi_and_price(daily_return: float):
        price = current_price
        ag, al = avg_gain, avg_loss
        for _ in range(days):
            new_price = price * (1 + daily_return)
            change = new_price - price
            gain = max(change, 0.0)
            loss = max(-change, 0.0)
            ag = ag * (1 - alpha) + gain * alpha
            al = al * (1 - alpha) + loss * alpha
            price = new_price
        if al <= 1e-9:
            return 100.0, price
        rsi = 100 - 100 / (1 + ag / al)
        return rsi, price

    def solve_for_rsi(target_rsi: float) -> float:
        target_rsi = max(0.5, min(99.5, target_rsi))
        lo_r, hi_r = -0.5, 0.5  # +/-50%/day compounded is far beyond any real path
        for _ in range(50):
            mid = (lo_r + hi_r) / 2
            rsi_mid, _ = final_rsi_and_price(mid)
            if rsi_mid < target_rsi:
                lo_r = mid
            else:
                hi_r = mid
        _, price = final_rsi_and_price((lo_r + hi_r) / 2)
        return price

    price_low, price_high = sorted([solve_for_rsi(target_rsi_low), solve_for_rsi(target_rsi_high)])
    return {
        'price_low': price_low,
        'price_high': price_high,
        'days': days,
        'target_rsi_low': target_rsi_low,
        'target_rsi_high': target_rsi_high,
    }