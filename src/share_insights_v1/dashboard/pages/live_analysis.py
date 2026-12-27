import os
import sys

import pandas as pd
import streamlit as st

# Add project root to path for absolute imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from src.share_insights_v1.dashboard.thesis_workflow import (
    load_llm_config,
    get_provider_models,
    analyze_watchlist_batch,
    analyze_single_stock,
    display_dcf_details,
    display_ai_insights_details,
    display_news_details,
    display_analyst_consensus_details,
    generate_investment_thesis,
)
from src.share_insights_v1.dashboard.components.disclaimer import show_disclaimer
from src.share_insights_v1.dashboard.components.market_data import get_data_provider
from src.share_insights_v1.dashboard.components.theme import (
    inject_theme_css,
    rec_pill_html,
    rec_pill_class,
    section_label,
    render_kv_table,
    render_price_ladder,
    render_rsi_target_ladder,
)
from src.share_insights_v1.implementations.analyzers.technical_analyzer import project_rsi_target_price_range
from src.share_insights_v1.dashboard.login_page import check_authentication, render_navigation
from src.share_insights_v1.implementations.llm_providers.llm_manager import LLMManager
from src.share_insights_v1.utils.prompt_loader import ThesisPromptLoader
from src.share_insights_v1.services.storage.thesis_storage_service import ThesisStorageService
from src.share_insights_v1.utils.currency import conversion_caption
from src.share_insights_v1.utils.pe_history import percentile_label
from src.share_insights_v1.utils.formatters import format_currency, get_scale_and_label
from src.share_insights_v1.utils.logging import log_page_view
from src.share_insights_v1.utils.income_stmt_helpers import get_revenue_value

AVAILABLE_ANALYZERS = [
    "dcf", "technical", "comparable", "startup",
    "ai_insights", "news_sentiment", "business_model",
    "financial_health", "analyst_consensus", "industry_analysis",
    "competitive_position", "management_quality"
]

# industry_analysis and competitive_position are slow/low-signal enough that
# they shouldn't run by default - still selectable manually from the dropdown.
DEFAULT_ANALYZERS = [a for a in AVAILABLE_ANALYZERS if a not in ("industry_analysis", "competitive_position")]

ANALYZER_LABELS = {
    'dcf': 'DCF Analysis',
    'technical': 'Technical Analysis',
    'comparable': 'Comparable Analysis',
    'startup': 'Startup Analysis',
    'ai_insights': 'AI Insights',
    'analyst_consensus': 'Analyst Consensus',
    'news_sentiment': 'News Sentiment',
    'business_model': 'Business Model',
    'financial_health': 'Financial Health',
    'industry_analysis': 'Industry Analysis',
    'competitive_position': 'Competitive Position',
    'management_quality': 'Management Quality',
}

TAB_GROUPS = {
    "Overview": ["overview"],
    "Valuation": ["dcf", "comparable", "financial_health", "startup"],
    "Market Signals": ["technical", "analyst_consensus"],
    "Qualitative": ["ai_insights", "business_model", "competitive_position",
                     "management_quality", "industry_analysis"],
    "News": ["news_sentiment"],
    "Thesis": [],
}

# Every current analyzer key in AVAILABLE_ANALYZERS has a dedicated entry in
# _LOCAL_DETAIL_RENDERERS below. _render_readable_dict is kept as a defensive
# fallback (auto-formatted label/value pairs instead of a raw st.json() dump)
# for any analyzer added later without one yet, not for a key that hits it today.
_READABLE_DICT_HIDDEN_KEYS = {
    'method', 'applicable', 'recommendation', 'predicted_price', 'confidence',
    'error', 'upside_downside_pct', 'current_price', 'total_equity_value',
}


def _humanize_key(key: str) -> str:
    return key.replace('_', ' ').title()


def _fmt_num(value, decimals=2, suffix="", prefix=""):
    """Round a raw numeric indicator (e.g. RSI 51.559723317858584) to a
    readable precision; passes non-numeric values through as-is.

    Also treats non-finite numbers as unavailable. A ratio computed from a
    near-zero denominator (e.g. forward P/E for a company with ~$0 forward
    EPS) comes back as float('inf'); FastAPI's jsonable_encoder then
    stringifies that to the literal string "Infinity" so the JSON response
    stays valid - confirmed directly for BOT.AX, whose forward_pe arrived as
    the string 'Infinity' and crashed every f"{x:.2f}" site with
    ValueError: Unknown format code 'f' for object of type 'str'. Both the
    raw float and its stringified form are handled here so the UI shows
    "N/A" instead of crashing or printing the raw token.
    """
    import math
    if isinstance(value, (int, float)) and math.isfinite(value):
        return f"{prefix}{value:.{decimals}f}{suffix}"
    if isinstance(value, str) and value.lstrip('-') in ("Infinity", "NaN"):
        return "N/A"
    return value if value is not None else "N/A"


def _render_value_readable(value, depth=0):
    """Render a single value at increasing scan-friendliness: scalars as plain
    text, flat lists as bullets, one level of nested dict as labeled sub-blocks -
    anything deeper falls back to st.json rather than reimplementing a full
    tree view, which is still far more scannable than dumping the whole thing."""
    if isinstance(value, bool):
        st.write("Yes" if value else "No")
    elif isinstance(value, (int, float)):
        st.write(f"{value:,.2f}" if isinstance(value, float) else f"{value:,}")
    elif isinstance(value, str):
        st.write(value)
    elif isinstance(value, list):
        if all(isinstance(v, (str, int, float)) for v in value):
            for v in value:
                st.markdown(f"- {v}")
        else:
            st.json(value)
    elif isinstance(value, dict):
        if depth >= 1:
            st.json(value)
        else:
            for k, v in value.items():
                if v in (None, '', [], {}):
                    continue
                st.markdown(f"**{_humanize_key(k)}**")
                _render_value_readable(v, depth=depth + 1)
    else:
        st.write(str(value))


def _render_readable_dict(data: dict, hidden_keys=_READABLE_DICT_HIDDEN_KEYS):
    """Formats an analyzer's raw result dict as scannable label/value pairs and
    bullet lists instead of raw JSON - short scalar fields in a 2-column grid,
    longer/nested fields as their own labeled section below."""
    scalar_rows = [(k, v) for k, v in data.items()
                   if k not in hidden_keys and v not in (None, '', [], {})
                   and isinstance(v, (str, int, float, bool))]
    complex_items = [(k, v) for k, v in data.items()
                      if k not in hidden_keys and v not in (None, '', [], {})
                      and not isinstance(v, (str, int, float, bool))]

    if scalar_rows:
        render_kv_table([(_humanize_key(k), v) for k, v in scalar_rows], cols=2)

    for key, value in complex_items:
        section_label(_humanize_key(key))
        _render_value_readable(value)


def _render_comparable_details(data: dict, fm: dict = None, ticker: str = ''):
    """Denser replacement for the old display_comparable_details (from the
    retired Thesis Generation Full page), which rendered one st.write() call
    per field (each its own paragraph-spaced block, only 2 per row) and read
    as a long vertical list. Same fields, as kv-tables instead."""
    fm = fm or {}
    multiples = data.get('target_multiples') or {}
    sources = data.get('multiple_sources') or {}

    def _fmt_multiple(val):
        return f"{val:.2f}x" if isinstance(val, (int, float)) else "N/A"

    # Current (actual, present-day) multiples - distinct from the forward-estimated
    # ones below, which are what the comparable-valuation price target is based on,
    # not what the stock is trading at today.
    section_label("Current Valuation Multiples")
    render_kv_table([
        ('P/E', _fmt_multiple(fm.get('pe_ratio'))),
        ('P/S', _fmt_multiple(fm.get('ps_ratio'))),
        ('P/B', _fmt_multiple(fm.get('pb_ratio'))),
        ('EV/EBITDA', _fmt_multiple(fm.get('ev_ebitda_multiple'))),
    ], cols=4)

    def _tagged(key, label):
        val = multiples.get(key)
        tag = " 🔗" if sources.get(key) == 'config+peer_blend' else ""
        return (label, f"{val:.2f}x{tag}" if isinstance(val, (int, float)) else "N/A")

    if multiples:
        section_label("Future Estimated Valuation Multiples")
        render_kv_table([_tagged('pe', 'P/E'), _tagged('ps', 'P/S'),
                          _tagged('pb', 'P/B'), _tagged('ev_ebitda', 'EV/EBITDA')], cols=4)
        if sources:
            st.caption("🔗 = blended with live peer data; otherwise a config-based default")

    peers = data.get('peer_tickers') or []
    if peers:
        section_label("Peer Companies")
        peer_names = data.get('peer_names') or {}
        peer_labels = [f"{t} ({peer_names[t]})" if peer_names.get(t) else t for t in peers[:10]]
        st.write(", ".join(peer_labels))

    peer_averages = data.get('peer_averages') or {}
    if peer_averages:
        section_label("Peer Medians")
        multiple_fields = {'pe_ratio': 'P/E', 'price_to_sales': 'P/S', 'price_to_book': 'P/B', 'ev_ebitda': 'EV/EBITDA'}
        pct_fields = {'roe': 'ROE', 'revenue_growth': 'Revenue Growth', 'profit_margin': 'Profit Margin'}
        pairs = [(label, f"{peer_averages[key]:.2f}x") for key, label in multiple_fields.items() if key in peer_averages]
        pairs += [(label, f"{peer_averages[key] * 100:.1f}%") for key, label in pct_fields.items() if key in peer_averages]
        render_kv_table(pairs, cols=4)

    relative_position = data.get('relative_position') or {}
    if relative_position:
        section_label("Relative Position vs Peers")
        badge = {'Discount': '🟢', 'Premium': '🔴', 'Inline': '⚪', 'Superior': '🟢', 'Below': '🔴'}
        label_map = {'pe_ratio': 'P/E', 'price_to_sales': 'P/S', 'price_to_book': 'P/B',
                     'roe': 'ROE', 'profit_margin': 'Profit Margin'}
        pairs = [(label_map.get(k, k), f"{badge.get(v, '')} {v}") for k, v in relative_position.items()]
        render_kv_table(pairs, cols=3)

    peer_insights = data.get('peer_insights') or []
    if peer_insights:
        section_label("Peer Insights")
        for insight in peer_insights:
            st.markdown(f"- {insight}")

    pe_history = data.get('pe_history')
    if pe_history:
        _render_pe_history(pe_history, ticker)


def _render_pe_history(ph: dict, key: str):
    """The stock's weekly P/E against its own range (utils/pe_history.py).
    Display only: not part of the Comparable value."""
    section_label("P/E vs Its Own History")
    if ph.get('median_pe') is None:
        st.caption(f"Not available: {ph.get('error') or 'not enough history'}")
        return

    current, pct = ph.get('current_pe'), ph.get('current_percentile')
    at_median = ph.get('price_at_median_pe')
    render_kv_table([
        ("P/E today (TTM)", f"{current:.1f}x" if current else "Loss"),
        ("Median P/E", f"{ph['median_pe']:.1f}x"),
        ("Usual range (10th–90th)", f"{ph['p10_pe']:.1f}x – {ph['p90_pe']:.1f}x"),
        ("Percentile today", f"{pct:.0f}% ({percentile_label(pct)})" if pct is not None else "n/a"),
        ("Price at median P/E", f"${at_median:.2f}" if at_median else "n/a"),
        ("History used", f"{ph.get('years', 0):.1f} years"),
    ], cols=2)
    excluded = ph.get('excluded_weeks') or 0
    st.caption(
        "Weekly close over EPS: net income to common shareholders over the year-end share count for each "
        "fiscal year, then Yahoo's trailing twelve months from the latest quarter. Yahoo only has about four "
        "fiscal years, so the range is short and a fast grower's own past multiples come from when it was "
        "growing faster."
        + (f" {excluded} weeks with a loss or a P/E above {ph.get('max_meaningful_pe', 100)}x are left out." if excluded else "")
        + " Display only: not part of the Comparable value."
    )

    chart = ph.get('chart') or {}
    if not chart.get('dates'):
        return
    import plotly.graph_objects as go

    dates = chart['dates']
    cap = ph.get('max_meaningful_pe', 100)
    pe = [v if v is not None and v <= cap else None for v in chart['pe']]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=dates, y=pe, name='P/E (weekly)', line=dict(color='blue', width=2), connectgaps=False))
    for value, name, dash in ((ph['median_pe'], 'Median', 'dash'), (ph['p90_pe'], '90th percentile', 'dot'),
                              (ph['p10_pe'], '10th percentile', 'dot')):
        fig.add_trace(go.Scatter(x=[dates[0], dates[-1]], y=[value, value], name=f"{name} {value:.1f}x", mode='lines',
                                 line=dict(color='orange' if name == 'Median' else 'gray', width=1.5, dash=dash)))
    fig.update_layout(height=340, hovermode='x unified', margin=dict(t=20, b=20),
                      legend=dict(orientation='h', yanchor='bottom', y=1.02, x=0))
    fig.update_yaxes(title_text="P/E")
    st.plotly_chart(fig, use_container_width=True, key=f"la_pe_history_{key}")


def _render_technical_details(data: dict, ticker: str, fm: dict):
    """Local, denser replacement for the shared display_technical_details -
    same indicator/range/support-resistance fields as kv-tables instead of
    one st.write() per field across several 3-4 column st.columns() grids,
    same price chart (height trimmed from 900 to 650), and the raw
    st.json(technical_signals) dump replaced with a bullish/bearish count
    summary plus a clean bullet list. Note: signal_details strings aren't
    individually tagged bullish/bearish in the underlying data, so they can't
    be reliably split into two separate lists - only the aggregate counts can."""
    fm = fm or {}
    float_shares = fm.get('float_shares', 0) or 0
    shares_outstanding = fm.get('shares_outstanding', 0) or 0
    float_pct = min((float_shares / shares_outstanding * 100), 100.0) if shares_outstanding > 0 else 0

    section_label("Technical Indicators")
    render_kv_table([
        ("RSI (14)", _fmt_num(data.get('rsi_14'))),
        ("MACD", _fmt_num(data.get('macd_line'))),
        ("MA 20", _fmt_num(data.get('ma_20'))),
        ("MA 50", _fmt_num(data.get('ma_50'))),
        ("MA 200", _fmt_num(data.get('ma_200'))),
        ("ADX", _fmt_num(data.get('adx'))),
        ("ATR %", _fmt_num(data.get('atr_percent'), suffix="%")),
        ("Trend", data.get('trend', 'N/A')),
        ("Volume Trend", data.get('volume_trend', 'N/A')),
        ("BB Upper", f"${data.get('bb_upper', 0) or 0:.2f}"),
        ("BB Middle", f"${data.get('bb_middle', 0) or 0:.2f}"),
        ("BB Lower", f"${data.get('bb_lower', 0) or 0:.2f}"),
    ], cols=4)

    section_label("Range & Float")
    render_kv_table([
        ("30d High", f"${(data.get('price_30d_high', 0) or 0):.2f}"),
        ("30d Low", f"${(data.get('price_30d_low', 0) or 0):.2f}"),
        ("30d Fluctuation", f"{(data.get('price_30d_fluctuation', 0) or 0):.1f}%"),
        ("52w High", f"${(data.get('high_52w', 0) or 0):.2f}"),
        ("52w Low", f"${(data.get('low_52w', 0) or 0):.2f}"),
        ("Volatility (Ann)", f"{(data.get('volatility_annual', 0) or 0) * 100:.1f}%"),
        # N/A rather than 0M when the metric is missing, e.g. a stored past
        # run (company metrics weren't saved with it)
        ("Float Shares", f"{float_shares / 1e6:.0f}M" if float_shares else "N/A"),
        ("Float %", f"{float_pct:.1f}%" if float_shares and shares_outstanding else "N/A"),
        ("Shares Outstanding", f"{shares_outstanding / 1e6:.0f}M" if shares_outstanding else "N/A"),
    ], cols=3)

    short_pct = data.get('short_percent_of_float')
    shares_short = data.get('shares_short')
    shares_short_prior = data.get('shares_short_prior_month')
    short_change_pct = (
        (shares_short - shares_short_prior) / shares_short_prior * 100
        if shares_short is not None and shares_short_prior else None
    )
    section_label("Short Interest & Risk")
    render_kv_table([
        ("Beta", _fmt_num(data.get('beta'))),
        ("Short % of Float", _fmt_num(short_pct * 100 if short_pct is not None else None, decimals=1, suffix="%")),
        ("Days to Cover", _fmt_num(data.get('short_ratio'), decimals=1)),
        ("Shares Short", f"{shares_short / 1e6:.1f}M" if shares_short else "N/A"),
        ("vs Prior Month", _fmt_num(short_change_pct, decimals=0, suffix="%") if short_change_pct is not None else "N/A"),
        ("As of", data.get('date_short_interest') or "N/A"),
    ], cols=3)

    support_resistance = data.get('support_resistance') or {}
    if support_resistance:
        section_label("Support & Resistance")
        support_levels = support_resistance.get('support_levels') or []
        resistance_levels = support_resistance.get('resistance_levels') or []
        level_pairs = [(f"Support S{i}", f"${(lvl or 0):.2f}") for i, lvl in enumerate(support_levels, 1)]
        level_pairs += [(f"Resistance R{i}", f"${(lvl or 0):.2f}") for i, lvl in enumerate(resistance_levels, 1)]
        if level_pairs:
            render_price_ladder(data.get('current_price'), support_levels, resistance_levels)
            render_kv_table(level_pairs, cols=4)
        else:
            st.caption("No support/resistance levels calculated")

        fibonacci = support_resistance.get('fibonacci') or {}
        if fibonacci:
            st.markdown("**Fibonacci Retracement**")
            render_kv_table([(level.replace('level_', ''), f"${(value or 0):.2f}") for level, value in fibonacci.items()], cols=4)

        pivots = support_resistance.get('pivot_points') or {}
        if pivots:
            st.markdown("**Pivot Points**")
            render_kv_table([
                ("Pivot", f"${pivots.get('pivot', 0) or 0:.2f}"),
                ("R1", f"${pivots.get('r1', 0) or 0:.2f}"),
                ("R2", f"${pivots.get('r2', 0) or 0:.2f}"),
                ("S1", f"${pivots.get('s1', 0) or 0:.2f}"),
                ("S2", f"${pivots.get('s2', 0) or 0:.2f}"),
            ], cols=5)

    rsi_state = data.get('rsi_wilder_state') or {}
    if rsi_state and data.get('current_price') is not None:
        section_label("RSI Target Price Range")
        st.caption(
            "Estimated price range needed to move RSI(14) into a target band over N trading days. "
            "RSI depends on the whole path of daily gains/losses, not just the net price change, so "
            "this assumes one path (a constant daily % return) - a choppier path to the same RSI "
            "band can land at a different price."
        )
        col1, col2, col3 = st.columns(3)
        with col1:
            rsi_target_low = st.number_input(
                "Target RSI (low)", min_value=1, max_value=98, value=30, key=f"la_rsi_target_low_{ticker}"
            )
        with col2:
            rsi_target_high = st.number_input(
                "Target RSI (high)", min_value=2, max_value=99, value=70, key=f"la_rsi_target_high_{ticker}"
            )
        with col3:
            rsi_target_days = st.number_input(
                "Trading days ahead", min_value=1, max_value=60, value=5, key=f"la_rsi_target_days_{ticker}"
            )

        if rsi_target_low >= rsi_target_high:
            st.warning("Target RSI (low) must be less than Target RSI (high)")
        else:
            projection = project_rsi_target_price_range(
                data['current_price'], rsi_state['avg_gain'], rsi_state['avg_loss'], rsi_state['period'],
                rsi_target_low, rsi_target_high, int(rsi_target_days),
            )
            if projection:
                render_rsi_target_ladder(
                    data['current_price'], projection['price_low'], projection['price_high'],
                    rsi_target_low, rsi_target_high,
                )
                render_kv_table([
                    (f"Price @ RSI {rsi_target_low:.0f}", f"${projection['price_low']:.2f}"),
                    (f"Price @ RSI {rsi_target_high:.0f}", f"${projection['price_high']:.2f}"),
                ], cols=2)

    mean_reversion = data.get('mean_reversion')
    if mean_reversion:
        _render_mean_reversion(mean_reversion, ticker)

    if ticker:
        try:
            hist = get_data_provider().get_price_history(ticker, period="2y")

            if not hist.empty:
                section_label("Price Chart with Indicators")
                st.caption("Click legend items to show/hide indicators")

                sma_20 = hist['Close'].rolling(window=20).mean()
                std_20 = hist['Close'].rolling(window=20).std()
                bb_upper = sma_20 + (std_20 * 2)
                bb_lower = sma_20 - (std_20 * 2)
                ma_50 = hist['Close'].rolling(window=50).mean()
                ma_200 = hist['Close'].rolling(window=200).mean()

                delta = hist['Close'].diff()
                gain = (delta.where(delta > 0, 0)).rolling(window=14).mean()
                loss = (-delta.where(delta < 0, 0)).rolling(window=14).mean()
                rs = gain / loss
                rsi = 100 - (100 / (1 + rs))

                exp1 = hist['Close'].ewm(span=12, adjust=False).mean()
                exp2 = hist['Close'].ewm(span=26, adjust=False).mean()
                macd = exp1 - exp2
                signal = macd.ewm(span=9, adjust=False).mean()

                import plotly.graph_objects as go
                from plotly.subplots import make_subplots

                fig = make_subplots(rows=4, cols=1, shared_xaxes=True, vertical_spacing=0.08,
                                     row_heights=[0.4, 0.15, 0.225, 0.225],
                                     subplot_titles=('Price with Indicators', 'Volume', 'RSI (14)', 'MACD'))

                fig.add_trace(go.Scatter(x=hist.index, y=hist['Close'], name='Price', line=dict(color='blue', width=2)), row=1, col=1)
                fig.add_trace(go.Scatter(x=hist.index, y=bb_upper, name='BB Upper', line=dict(color='gray', width=1, dash='dot')), row=1, col=1)
                fig.add_trace(go.Scatter(x=hist.index, y=sma_20, name='BB Middle (MA20)', line=dict(color='orange', width=1)), row=1, col=1)
                fig.add_trace(go.Scatter(x=hist.index, y=bb_lower, name='BB Lower', line=dict(color='gray', width=1, dash='dot')), row=1, col=1)
                fig.add_trace(go.Scatter(x=hist.index, y=ma_50, name='MA50', line=dict(color='green', width=1.5)), row=1, col=1)
                fig.add_trace(go.Scatter(x=hist.index, y=ma_200, name='MA200', line=dict(color='red', width=1.5)), row=1, col=1)

                colors = ['red' if hist['Close'].iloc[i] < hist['Open'].iloc[i] else 'green' for i in range(len(hist))]
                fig.add_trace(go.Bar(x=hist.index, y=hist['Volume'], name='Volume', marker_color=colors), row=2, col=1)

                fig.add_trace(go.Scatter(x=hist.index, y=rsi, name='RSI', line=dict(color='purple', width=1.5)), row=3, col=1)
                fig.add_hline(y=70, line_dash="dash", line_color="red", opacity=0.5, row=3, col=1)
                fig.add_hline(y=30, line_dash="dash", line_color="green", opacity=0.5, row=3, col=1)

                fig.add_trace(go.Scatter(x=hist.index, y=macd, name='MACD', line=dict(color='blue', width=1.5)), row=4, col=1)
                fig.add_trace(go.Scatter(x=hist.index, y=signal, name='Signal', line=dict(color='red', width=1.5)), row=4, col=1)

                fig.update_layout(
                    height=650,
                    hovermode='x unified',
                    showlegend=True,
                    legend=dict(yanchor="top", y=1, xanchor="left", x=-0.5, bgcolor="rgba(255,255,255,0.9)", bordercolor="#ddd", borderwidth=1)
                )
                fig.update_yaxes(title_text="Price ($)", row=1, col=1)
                fig.update_yaxes(title_text="Volume", row=2, col=1)
                fig.update_yaxes(title_text="RSI", row=3, col=1)
                fig.update_yaxes(title_text="MACD", row=4, col=1)

                st.plotly_chart(fig, use_container_width=True)
        except Exception as e:
            st.warning(f"Could not load price chart: {str(e)}")

    signals = data.get('technical_signals') or {}
    if signals:
        section_label("Signals")
        net = signals.get('net_signal', 0)
        render_kv_table([
            # bullish_signals/bearish_signals are weighted point totals, not item
            # counts - e.g. a single "Strong MA uptrend" is worth 3 points alone -
            # labeled "Score" rather than "Signals" so that isn't misread as a count.
            ("Bullish Score", f"🟢 {signals.get('bullish_signals', 0)}"),
            ("Bearish Score", f"🔴 {signals.get('bearish_signals', 0)}"),
            ("Net Score", f"{net:+d}" if isinstance(net, int) else net),
        ], cols=3)

        details = signals.get('signal_details') or []
        categories = signals.get('signal_categories') or []
        if details and len(categories) == len(details):
            # signal_categories (technical_analyzer.py) tags each detail string
            # bullish/bearish/neutral - grouped into columns so it's clear which
            # is which, rather than one flat list that reads as if everything's
            # under "bullish" since nothing visually distinguishes them.
            grouped = {'bullish': [], 'bearish': [], 'neutral': []}
            for text, cat in zip(details, categories):
                grouped.setdefault(cat, grouped['neutral']).append(text)
            sig_col1, sig_col2, sig_col3 = st.columns(3)
            for col, cat, icon in ((sig_col1, 'bullish', '🟢'), (sig_col2, 'bearish', '🔴'), (sig_col3, 'neutral', '⚪')):
                with col:
                    st.markdown(f"**{icon} {cat.title()}**")
                    if grouped[cat]:
                        for text in grouped[cat]:
                            st.markdown(f"- {text}")
                    else:
                        st.caption("None")
        elif details:
            # Older/cached result predating signal_categories - fall back to
            # an unclassified flat list rather than erroring.
            for item in details:
                st.markdown(f"- {item}")


_VERDICT_ICON = {'Strong': '🟢', 'Moderate': '🟡', 'Weak': '🔴'}


def _render_mean_reversion(mr: dict, ticker: str):
    """Price against its 200-day average with bands at the stock's typical
    distance ±1σ and ±2σ, and how often past stretches closed
    (utils/mean_reversion.py)."""
    section_label("Mean Reversion (200-day average)")
    if mr.get('error'):
        st.caption(f"Not available: {mr['error']}")
        return

    z = mr.get('z_score') or 0
    bands = mr.get('bands') or {}
    episodes = mr.get('episodes') or {}
    thresholds = episodes.get('thresholds') or {}
    total, reverted = episodes.get('total', 0), episodes.get('reverted', 0)
    half_life = mr.get('half_life_days')
    median_days = episodes.get('median_days_to_revert')
    if abs(z) >= 2:
        stretch = "very stretched " + ("below" if z < 0 else "above")
    elif abs(z) >= 1:
        stretch = "stretched " + ("below" if z < 0 else "above")
    else:
        stretch = "within its usual range"

    render_kv_table([
        ("Price vs 200-day avg", f"{mr['distance_pct'] * 100:+.1f}%"),
        ("Typical distance", f"{mr['typical_distance_pct'] * 100:+.1f}%"),
        ("Z-score", f"{z:+.2f} ({stretch})"),
        # Two $ in one cell would be read as LaTeX, so both are escaped
        ("Usual range (±1σ)", f"\\${bands.get('lower_1', 0):.2f} – \\${bands.get('upper_1', 0):.2f}"),
        ("Gap half-life", f"{half_life:.0f} trading days" if half_life else "No pull back"),
        ("Stretches that closed", f"{reverted} of {total}" + (f" (median {median_days:.0f} days)" if median_days else "")),
        ("Reversion record", f"{_VERDICT_ICON.get(mr.get('verdict'), '⚪')} {mr.get('verdict', 'N/A')}"),
        ("History used", f"{mr.get('years', 0):.1f} years"),
    ], cols=2)

    def _side(label, side):
        s = episodes.get(side) or {}
        ret = s.get('median_forward_return')
        after = f", median {ret * 100:+.1f}% after {thresholds.get('horizon_days', 60)} days" if ret is not None else ""
        return f"{label}: {s.get('reverted', 0)} of {s.get('count', 0)} closed{after}"

    st.caption(
        f"A stretch starts when the z-score reaches ±{thresholds.get('stretched_z', 1.5)} and closes when it's back "
        f"within ±{thresholds.get('reverted_z', 0.5)} inside {thresholds.get('horizon_days', 60)} trading days. "
        f"{_side('Below', 'below')}. {_side('Above', 'above')}. "
        "The typical distance and σ come from the whole period, so past stretches are judged with hindsight. "
        "Display only: not part of the technical signals."
    )

    chart = mr.get('chart') or {}
    if not chart.get('dates'):
        return
    import plotly.graph_objects as go

    dates = chart['dates']
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=dates, y=chart['upper_2'], name='+2σ', line=dict(color='rgba(220,53,69,0.5)', width=1, dash='dot')))
    fig.add_trace(go.Scatter(x=dates, y=chart['lower_2'], name='−2σ', line=dict(color='rgba(40,167,69,0.5)', width=1, dash='dot')))
    fig.add_trace(go.Scatter(x=dates, y=chart['upper_1'], name='+1σ', line=dict(color='rgba(108,117,125,0.6)', width=1)))
    fig.add_trace(go.Scatter(x=dates, y=chart['lower_1'], name='±1σ band', fill='tonexty',
                             fillcolor='rgba(108,117,125,0.12)', line=dict(color='rgba(108,117,125,0.6)', width=1)))
    fig.add_trace(go.Scatter(x=dates, y=chart['mean'], name='200-day avg', line=dict(color='orange', width=1.5, dash='dash')))
    fig.add_trace(go.Scatter(x=dates, y=chart['close'], name='Price (weekly)', line=dict(color='blue', width=2)))
    fig.update_layout(height=380, hovermode='x unified', margin=dict(t=20, b=20),
                      legend=dict(orientation='h', yanchor='bottom', y=1.02, x=0))
    fig.update_yaxes(title_text="Price")
    st.plotly_chart(fig, use_container_width=True, key=f"la_mean_reversion_{ticker}")


def _render_startup_details(data: dict):
    """Local, denser replacement for the shared display_startup_details -
    that function only shows Stage/Runway/Risk Score/Growth Quality and
    drops risk_factors (the actual list of concerns driving the risk score)
    and every revenue/dilution figure entirely. Same underlying analysis
    data, just actually surfaced."""
    section_label("Startup Metrics")
    render_kv_table([
        ("Stage", data.get('stage', 'N/A')),
        ("Cash Runway", f"{(data.get('cash_runway_years', 0) or 0):.1f} years"),
        ("Quarterly Burn Rate", f"${(data.get('quarterly_burn_rate', 0) or 0):,.0f}"),
        ("Risk Score", f"{data.get('risk_score', 0)}/100"),
        ("Confidence", data.get('confidence_level', 'N/A')),
        ("Investment Type", data.get('investment_type', 'N/A')),
    ], cols=3)

    section_label("Revenue & Growth")
    growth_rates = data.get('revenue_growth_rates') or []
    unreliable = data.get('unreliable_revenue_periods', 0) or 0
    render_kv_table([
        ("Current Revenue", f"${(data.get('current_revenue', 0) or 0):,.0f}"),
        ("Median Growth", data.get('median_growth', 'N/A')),
        ("Growth Quality", data.get('growth_quality', 'N/A')),
        ("Revenue Volatility", data.get('revenue_volatility', 'N/A')),
        ("YoY Growth Rates Used", ", ".join(growth_rates) if growth_rates else "None reliable"),
        ("Dilution Rate (Annual)", data.get('dilution_rate_annual') or "N/A"),
    ], cols=3)
    if unreliable:
        st.caption(
            f"⚠️ {unreliable} revenue comparison(s) excluded as unreliable "
            "(isolated near-zero period, likely one-time/non-recurring revenue)"
        )

    section_label("Valuation Projection")
    multiple_breakdown = data.get('revenue_multiple_breakdown') or {}
    render_kv_table([
        ("Implied Value Estimate", f"${(data.get('implied_value_estimate', 0) or 0):,.0f}"),
        ("Projected Revenue (1y)", f"${(data.get('projected_revenue_1yr', 0) or 0):,.0f}"),
        ("Projected Revenue (2y)", f"${(data.get('projected_revenue_2yr', 0) or 0):,.0f}"),
        ("Base Multiple", f"{multiple_breakdown.get('base_multiple', 0):.2f}x"),
        ("Risk Adjustment", f"{multiple_breakdown.get('risk_adjustment', 0):.2f}x"),
        ("Stage Adjustment", f"{multiple_breakdown.get('stage_adjustment', 0):.2f}x"),
    ], cols=3)

    risk_factors = data.get('risk_factors') or []
    if risk_factors:
        section_label("Risk Factors")
        for factor in risk_factors:
            st.markdown(f"- {factor}")


def _render_business_model_details(data: dict):
    """Local, denser replacement for the shared display_business_model_details -
    that function only shows type/moat/scalability/strengths/risks and drops
    product_portfolio, competitive_differentiation, and segment_revenue_data
    entirely, even though the analyzer already computes and returns all three."""
    section_label("Business Model")
    recurring_pct = data.get('recurring_percentage')
    render_kv_table([
        ("Type", data.get('business_model_type', 'N/A')),
        ("Primary Revenue Stream", data.get('primary_revenue_stream', 'N/A')),
        ("Revenue Quality", data.get('revenue_quality', 'N/A')),
        # Always a derived/heuristic estimate (weighted by revenue-stream type,
        # e.g. subscription=0.95, product_sales=0.20), never a figure quoted
        # directly from a filing - labeled as such so it isn't read as fact.
        ("Recurring Revenue (est.)", f"{recurring_pct*100:.0f}%" if recurring_pct is not None else "N/A"),
        ("Scalability Score", f"{data.get('scalability_score', 0):.1f}/10"),
        ("Competitive Moat", data.get('competitive_moat', 'N/A')),
    ], cols=3)

    archetype = data.get('archetype') or {}
    archetype_name = archetype.get('company_archetype')
    if archetype_name and archetype_name != 'other':
        confidence = archetype.get('confidence')
        confidence_str = f" (confidence {confidence:.0%})" if isinstance(confidence, (int, float)) else ""
        st.caption(f"**Business Model Archetype:** {archetype_name.replace('_', ' ').title()}{confidence_str}")

    # The classifier already computes a per-segment archetype (e.g. KEX's
    # KMT segment vs. its Distribution and Services segment can land on
    # different archetypes) - this data existed but was never rendered
    # anywhere, so a company with a genuine archetype mix across segments
    # looked identical to one with a single uniform archetype.
    segment_archetypes = archetype.get('segment_archetypes') or []
    if segment_archetypes:
        st.caption("**Segment Archetype Mix:** " + "; ".join(
            f"{seg.get('segment', 'N/A')} — {(seg.get('archetype') or 'other').replace('_', ' ').title()}"
            + (f" ({seg['confidence']:.0%})" if isinstance(seg.get('confidence'), (int, float)) else "")
            for seg in segment_archetypes
        ))

    # The archetype classifier's checklist Q&A (each item's verified
    # quote/status) was computed all along but never shown anywhere in the
    # report - a reader had no way to see what evidence the archetype
    # classification and the driver-label overrides above are actually
    # grounded in.
    checklist = archetype.get('checklist') or []
    if checklist:
        st.markdown("**Archetype Checklist**")
        st.dataframe(
            pd.DataFrame([
                {
                    'Question': item.get('question_id', '').replace('_', ' ').title(),
                    'Required': 'Yes' if item.get('required') else 'No',
                    'Status': item.get('status', ''),
                    'Value': item.get('value', ''),
                    'Quote': (item.get('quotes') or [''])[0],
                }
                for item in checklist
            ]),
            hide_index=True,
            use_container_width=True,
        )

    # Shown either way - an empty list means the checks ran and found
    # nothing, not that nothing ran, so it's worth saying "no issues" too.
    if 'consistency_flags' in data:
        consistency_flags = data.get('consistency_flags') or []
        if consistency_flags:
            st.markdown("**Consistency Checks**")
            for flag in consistency_flags:
                st.caption(f"⚠️ {flag}")
        else:
            st.caption("✅ Consistency checks: no issues found")

    product = data.get('product_portfolio') or {}
    if product:
        section_label("Product Portfolio")
        render_kv_table([
            ("Breadth", product.get('product_breadth', 'N/A')),
            ("Depth", product.get('product_depth', 'N/A')),
            ("Innovation Level", product.get('innovation_level', 'N/A')),
            ("Cross-Selling Potential", product.get('cross_selling_potential', 'N/A')),
        ], cols=4)
        core_products = product.get('core_products') or []
        if core_products:
            st.caption("**Core Products:** " + ", ".join(core_products))
        for label, key in [("Product Strengths", 'product_strengths'), ("Product Weaknesses", 'product_weaknesses')]:
            items = product.get(key) or []
            if items:
                st.markdown(f"**{label}**")
                for item in items:
                    st.markdown(f"- {item}")

    comp = data.get('competitive_differentiation') or {}
    if comp:
        section_label("Competitive Differentiation")
        render_kv_table([
            ("Strategy", comp.get('differentiation_strategy', 'N/A')),
            ("Positioning", comp.get('competitive_positioning', 'N/A')),
            ("Switching Costs", comp.get('switching_costs', 'N/A')),
            ("Brand Strength", comp.get('brand_strength', 'N/A')),
            ("Technology Moat", comp.get('technology_moat', 'N/A')),
        ], cols=3)
        key_competitors = comp.get('key_competitors') or []
        if key_competitors:
            # Older/cached results predate the name+ticker shape and may still
            # be flat strings - handle both rather than erroring on replay.
            competitor_labels = [
                (f"{c['name']} ({c['ticker']})" if c.get('ticker') else c.get('name', 'Unknown'))
                if isinstance(c, dict) else str(c)
                for c in key_competitors
            ]
            st.caption("**Key Competitors:** " + ", ".join(competitor_labels))
        elif comp.get('key_competitors_note'):
            st.caption(f"**Key Competitors:** {comp['key_competitors_note']}")
        for label, key in [
            ("Competitive Advantages", 'competitive_advantages'),
            ("Unique Value Propositions", 'unique_value_propositions'),
            ("Barriers to Entry", 'barriers_to_entry'),
            ("Competitive Threats", 'competitive_threats'),
        ]:
            items = comp.get(key) or []
            if items:
                st.markdown(f"**{label}**")
                for item in items:
                    st.markdown(f"- {item}")

        business_drivers = comp.get('business_drivers') or []
        if business_drivers:
            section_label("Business Drivers")
            _EXPOSURE_LABELS = {
                'cost_headwind': '🔴 Cost Headwind',
                'cost_tailwind': '🟢 Cost Tailwind',
                'revenue_headwind': '🔴 Revenue Headwind',
                'revenue_tailwind': '🟢 Revenue Tailwind',
            }
            for driver in business_drivers:
                name = driver.get('driver_name', 'N/A')
                exposure = driver.get('exposure')
                exposure_label = _EXPOSURE_LABELS.get(exposure, exposure or 'N/A')
                # The plain headwind/tailwind label ignores whether the scan
                # below found the company can actually pass the cost through
                # to customers - confirmed directly on KEX: a driver with a
                # confirmed partial pass-through (an escalation clause) still
                # showed as a flat 🔴 Cost Headwind, same as a driver with no
                # such protection at all. The label is driven by the scan
                # result instead, when one exists.
                pass_through = driver.get('pass_through')
                if pass_through and exposure in ('cost_headwind', 'revenue_headwind'):
                    side = 'cost' if exposure == 'cost_headwind' else 'revenue'
                    strength = pass_through.get('strength')
                    if strength == 'full':
                        exposure_label = f"🟢 {side.capitalize()} headwind, fully recovered"
                    elif strength == 'partial':
                        exposure_label = f"🟡 Short-term {side} headwind, partially recovered"
                    # strength == 'none' means the filing explicitly says this
                    # ISN'T recovered - the plain headwind label already says
                    # that correctly, so it's left as-is.
                # A different real-world mechanism from pass_through above:
                # for branded_staples_franchise, a verified cost_bearer_split
                # answer means a bottling/franchise partner bears the cost
                # directly, not that the company recovers it from customers -
                # mutually exclusive with pass_through in practice (different
                # archetypes), so no precedence conflict between the two.
                cost_bearer = driver.get('cost_bearer')
                if cost_bearer and exposure == 'cost_headwind' and not pass_through:
                    bearer_strength = cost_bearer.get('strength')
                    if bearer_strength == 'full':
                        exposure_label = "🟢 Cost headwind, borne by bottling/franchise partners"
                    elif bearer_strength == 'partial':
                        exposure_label = "🟡 Cost headwind, shared with bottling/franchise partners"
                price = driver.get('current_price')
                pct = driver.get('price_change_3mo_pct')
                ticker_symbol = driver.get('ticker_symbol')
                price_str = (
                    f" · {ticker_symbol}: {_fmt_num(price)} ({pct:+.1f}% / 3mo)"
                    if isinstance(price, (int, float)) and isinstance(pct, (int, float))
                    else ""
                )
                corr = driver.get('correlation_3mo')
                # An actual computed correlation between the stock's and the
                # driver's own 3mo returns - independent of the LLM's stated
                # exposure label, which can be internally inconsistent (e.g.
                # labeled a headwind while described as moving the same way
                # as revenue). Shown so a reader can sanity-check the label
                # against real co-movement rather than trusting it blindly.
                corr_str = f" · corr {corr:+.2f} (3mo)" if isinstance(corr, (int, float)) else ""
                confirm_flag = driver.get('confirmation_flag')
                flag_str = f" ⚠️ {confirm_flag}" if confirm_flag else ""
                st.markdown(f"**{name}** — {exposure_label}{price_str}{corr_str}{flag_str}")
                st.caption(driver.get('relationship', ''))

                consistency_flags = driver.get('consistency_flags') or []
                for flag in consistency_flags:
                    st.caption(f"⚠️ {flag}")

            # Two different situations, shown separately rather than
            # merged - confirmed that merging them was actively confusing:
            # a required checklist item with a real answered value/quote
            # (just not also reflected as a structured driver) used to show
            # up under a heading that said "not found", when it plainly had
            # been found.
            expected_but_not_found = comp.get('expected_but_not_found') or []
            if expected_but_not_found:
                st.markdown("**Required but not found in filing**")
                for item in expected_but_not_found:
                    st.caption(f"⚠️ {item.get('label', '')} — not disclosed anywhere in the filing")

            answered_but_no_driver = comp.get('answered_but_no_driver') or []
            if answered_but_no_driver:
                st.markdown("**Answered in checklist, not shown as a separate driver**")
                for item in answered_but_no_driver:
                    value = item.get('value') or ''
                    quote = item.get('quote') or ''
                    st.caption(f"ℹ️ {item.get('label', '')}: {value} (\"{quote}\")")

    segments = data.get('segment_revenue_data') or {}
    primary_segments = segments.get('primary_segments') or []
    if primary_segments:
        section_label("Revenue Segments")
        render_kv_table([
            (seg.get('segment_name', 'N/A'), f"{seg.get('revenue_percentage', 0):.1f}% · {seg.get('growth_trend', 'N/A')} · {seg.get('margin_profile', 'N/A')} margin")
            for seg in primary_segments
        ], cols=2)
        st.caption(
            f"Diversification: {segments.get('revenue_diversification', 'N/A')} · "
            f"Largest: {segments.get('largest_segment', 'N/A')} · "
            f"Fastest Growing: {segments.get('fastest_growing_segment', 'N/A')}"
        )

    strengths = data.get('strengths') or []
    risks = data.get('risks') or []
    if strengths:
        section_label("Strengths")
        for s in strengths:
            st.markdown(f"- {s}")
    if risks:
        section_label("Risks")
        for r in risks:
            st.markdown(f"- {r}")


def _render_financial_health_details(data: dict):
    """Local renderer for Financial Health - this analyzer key had no dedicated
    renderer at all and fell through to the generic readable-dict fallback.
    Also surfaces the raw cash-flow/debt/revenue-growth figures the analyzer
    computes internally but used to discard, keeping only derived
    Excellent/Good/Poor labels with nothing backing them."""
    section_label("Financial Health")
    render_kv_table([
        ("Overall Grade", data.get('overall_grade', 'N/A')),
        ("Filing Date", data.get('filing_date') or 'N/A'),
        ("Cash Flow", data.get('cash_flow_score', 'N/A')),
        ("Debt", data.get('debt_score', 'N/A')),
        ("Revenue Quality", data.get('revenue_score', 'N/A')),
    ], cols=3)

    capex_intensity = data.get('capex_intensity')
    section_label("Cash Flow")
    render_kv_table([
        ("Operating Cash Flow", format_currency(data['operating_cash_flow']) if data.get('operating_cash_flow') else "N/A"),
        ("Free Cash Flow", format_currency(data['free_cash_flow']) if data.get('free_cash_flow') else "N/A"),
        ("Cash Conversion Ratio", _fmt_num(data.get('cash_conversion_ratio'))),
        ("Capex Intensity", f"{capex_intensity*100:.1f}%" if capex_intensity is not None else "N/A"),
    ], cols=4)

    section_label("Debt")
    render_kv_table([
        ("Total Debt", format_currency(data['total_debt']) if data.get('total_debt') else "N/A"),
        ("Net Debt", format_currency(data['net_debt']) if data.get('net_debt') else "N/A"),
        ("Debt/Equity", _fmt_num(data.get('debt_to_equity'))),
        ("Interest Coverage", _fmt_num(data.get('interest_coverage'), suffix="x")),
    ], cols=4)

    revenue_growth_3yr = data.get('revenue_growth_3yr')
    if revenue_growth_3yr is not None:
        section_label("Revenue")
        render_kv_table([("3-Year Revenue CAGR", f"{revenue_growth_3yr*100:.1f}%")], cols=1)

    strengths = data.get('strengths') or []
    risks = data.get('key_risks') or []
    if strengths:
        section_label("Strengths")
        for s in strengths:
            st.markdown(f"- {s}")
    if risks:
        section_label("Key Risks")
        for r in risks:
            st.markdown(f"- {r}")


def _render_management_quality_details(data: dict):
    """Local renderer for Management Quality - this analyzer key had no
    dedicated renderer at all and fell through to the generic readable-dict
    fallback. Surfaces the actual executive roster (name/title/compensation)
    and the individual governance risk components, which the analyzer
    computes but used to collapse down to a bare executive_count and a single
    blended risk label."""
    section_label("Management Quality")
    insider_pct = data.get('insider_ownership')
    institutional_pct = data.get('institutional_ownership')
    render_kv_table([
        ("Overall Score", f"{data.get('overall_quality_score', 0):.1f}/10"),
        ("Management Quality", data.get('management_quality', 'N/A')),
        ("Governance Risk", data.get('governance_risk', 'N/A')),
        ("Insider Ownership", f"{insider_pct*100:.1f}%" if insider_pct is not None else "N/A"),
        ("Institutional Ownership", f"{institutional_pct*100:.1f}%" if institutional_pct is not None else "N/A"),
    ], cols=3)

    section_label("Governance Risk Breakdown")
    render_kv_table([
        ("Compensation Risk", _fmt_num(data.get('compensation_risk'), decimals=0)),
        ("Board Risk", _fmt_num(data.get('board_risk'), decimals=0)),
        ("Audit Risk", _fmt_num(data.get('audit_risk'), decimals=0)),
        ("Overall Risk Score", _fmt_num(data.get('overall_governance_risk_score'), decimals=0)),
    ], cols=4)
    st.caption("Governance risk components are on a 0 (low risk) to 10 (high risk) scale")

    executives = data.get('executive_profiles') or []
    if executives:
        section_label("Executive Team")
        render_kv_table([
            (e.get('name', 'N/A'), f"{e.get('title', 'N/A')}" + (f" · ${e['total_compensation']:,.0f}" if e.get('total_compensation') else ""))
            for e in executives
        ], cols=1)

    strengths = data.get('strengths') or []
    concerns = data.get('concerns') or []
    insights = data.get('key_insights') or []
    if strengths:
        section_label("Strengths")
        for s in strengths:
            st.markdown(f"- {s}")
    if concerns:
        section_label("Concerns")
        for c in concerns:
            st.markdown(f"- {c}")
    if insights:
        section_label("Key Insights")
        for i in insights:
            st.markdown(f"- {i}")


def _render_industry_analysis_details(data: dict):
    """Local renderer for Industry Analysis - the shared
    display_industry_analysis_details only showed 4 scalar fields and dumped
    porters_five_forces as a raw st.json(), and ignored industry_insights/
    competitive_analysis/regulatory_analysis/market_catalysts/key_risks
    entirely even though the analyzer computes rich, reasoned detail for
    every one of them. Porter's forces and the LLM sub-analyses can each come
    back in either a full LLM-success shape or a shorter, differently-keyed
    fallback shape (when the LLM call failed) - .get(a) or .get(b) pairs below
    handle both without erroring on whichever one is actually present."""
    section_label("Industry Overview")
    growth_rate = data.get('industry_growth_rate')
    render_kv_table([
        ("Sector", data.get('sector', 'N/A')),
        ("Industry", data.get('industry', 'N/A')),
        ("Outlook", data.get('industry_outlook', 'N/A')),
        ("Competitive Position", data.get('competitive_position', 'N/A')),
        ("Regulatory Risk", data.get('regulatory_risk', 'N/A')),
        ("ESG Score", f"{data.get('esg_score', 0):.1f}/10"),
        ("Market Size", data.get('market_size_estimate', 'N/A')),
        ("Industry Growth Rate", f"{growth_rate*100:.1f}%" if growth_rate is not None else "N/A"),
    ], cols=4)

    porters = data.get('porters_five_forces') or {}
    if porters:
        section_label("Porter's Five Forces")
        st.caption(
            f"Overall Attractiveness: {porters.get('overall_attractiveness', 'N/A')} · "
            f"Profitability Outlook: {porters.get('industry_profitability_outlook', 'N/A')}"
        )
        for key, label in [
            ('supplier_power', 'Supplier Power'), ('buyer_power', 'Buyer Power'),
            ('competitive_rivalry', 'Competitive Rivalry'), ('threat_of_substitutes', 'Threat of Substitutes'),
            ('barriers_to_entry', 'Barriers to Entry'),
        ]:
            force = porters.get(key) or {}
            if not force:
                continue
            st.markdown(f"**{label}: {force.get('level', 'N/A')}**")
            assessment = force.get('detailed_assessment')
            if assessment:
                st.write(assessment)
            for factor in (force.get('key_factors') or force.get('factors') or []):
                st.markdown(f"- {factor}")
            if force.get('impact_on_company'):
                st.caption(f"Impact: {force['impact_on_company']}")
        if porters.get('strategic_implications'):
            st.markdown(f"**Strategic Implications:** {porters['strategic_implications']}")

    industry_insights = data.get('industry_insights') or {}
    if industry_insights:
        section_label("Industry Dynamics")
        if industry_insights.get('outlook_reasoning'):
            st.write(industry_insights['outlook_reasoning'])
        growth_drivers = industry_insights.get('growth_drivers') or []
        if growth_drivers:
            st.markdown("**Growth Drivers**")
            for d in growth_drivers:
                if isinstance(d, dict):
                    st.markdown(f"- **{d.get('driver', 'N/A')}:** {d.get('explanation', '')}")
                else:
                    st.markdown(f"- {d}")
        headwinds = industry_insights.get('headwinds') or []
        if headwinds:
            st.markdown("**Headwinds**")
            for h in headwinds:
                if isinstance(h, dict):
                    st.markdown(f"- **{h.get('headwind', 'N/A')}:** {h.get('explanation', '')}")
                else:
                    st.markdown(f"- {h}")
        dynamics_pairs = [
            (label, industry_insights[key]) for key, label in [
                ('maturity', 'Maturity'), ('cyclicality', 'Cyclicality'),
                ('technology_disruption', 'Tech Disruption'), ('pricing_power', 'Pricing Power'),
                ('capital_intensity', 'Capital Intensity'), ('innovation_pace', 'Innovation Pace'),
            ] if industry_insights.get(key)
        ]
        if dynamics_pairs:
            render_kv_table(dynamics_pairs, cols=3)

    competitive_analysis = data.get('competitive_analysis') or {}
    if competitive_analysis:
        section_label("Competitive Analysis")
        render_kv_table([
            ("Position", competitive_analysis.get('position', 'N/A')),
            ("Market Share", competitive_analysis.get('market_share_estimate', 'N/A')),
            ("Moat Strength", competitive_analysis.get('moat_strength', 'N/A')),
            ("Brand Recognition", competitive_analysis.get('brand_recognition', 'N/A')),
        ], cols=4)
        for label, key in [("Competitive Advantages", 'competitive_advantages'), ("Competitive Disadvantages", 'competitive_disadvantages')]:
            items = competitive_analysis.get(key) or []
            if items:
                st.markdown(f"**{label}**")
                for item in items:
                    st.markdown(f"- {item}")

    regulatory_analysis = data.get('regulatory_analysis') or {}
    if regulatory_analysis:
        section_label("Regulatory Environment")
        if regulatory_analysis.get('detailed_assessment'):
            st.write(regulatory_analysis['detailed_assessment'])
        key_regulations = regulatory_analysis.get('key_regulations') or []
        if key_regulations:
            st.markdown("**Key Regulations**")
            for reg in key_regulations:
                if isinstance(reg, dict):
                    st.markdown(f"- **{reg.get('regulation', 'N/A')}:** {reg.get('impact', '')}")
                else:
                    st.markdown(f"- {reg}")
        policy_risks = regulatory_analysis.get('policy_risks') or []
        if policy_risks:
            st.markdown("**Policy Risks**")
            for pr in policy_risks:
                if isinstance(pr, dict):
                    st.markdown(f"- **{pr.get('risk', 'N/A')}** ({pr.get('probability', 'N/A')}): {pr.get('impact', '')}")
                else:
                    st.markdown(f"- {pr}")

    market_catalysts = data.get('market_catalysts') or []
    if market_catalysts:
        section_label("Market Catalysts")
        for c in market_catalysts:
            st.markdown(f"- {c}")

    key_risks = data.get('key_risks') or []
    if key_risks:
        section_label("Key Risks")
        for r in key_risks:
            st.markdown(f"- {r}")


def _render_competitive_position_details(data: dict):
    """Local renderer for Competitive Position - this analyzer key had no
    dedicated renderer at all and fell through to the generic readable-dict
    fallback. competitive_advantages/competitive_threats were also collapsed
    down to bare type-name strings in the analyzer's own output (fixed
    alongside this renderer) - the strength/description/sustainability
    (advantages) and level/description/timeline (threats) computed internally
    are now exposed as *_detail lists and rendered here."""
    section_label("Competitive Position")
    market_share = data.get('market_share_estimate')
    growth_vs_market = data.get('growth_vs_market')
    render_kv_table([
        ("Overall Score", f"{data.get('overall_position_score', 0):.1f}/10"),
        ("Competitive Strength", data.get('competitive_strength', 'N/A')),
        ("Position Trend", data.get('position_trend', 'N/A')),
        ("Market Share (Est.)", f"{market_share*100:.1f}%" if market_share is not None else "N/A"),
        ("Market Rank (Est.)", data.get('market_rank_estimate') or 'N/A'),
        ("Growth vs Market", f"{growth_vs_market*100:.1f}%" if growth_vs_market is not None else "N/A"),
    ], cols=3)

    advantages = data.get('competitive_advantages_detail') or []
    if advantages:
        section_label("Competitive Advantages")
        for adv in advantages:
            st.markdown(f"**{adv.get('advantage_type', 'N/A')}** · {adv.get('strength', 'N/A')} strength · {(adv.get('sustainability') or 0)*100:.0f}% sustainability")
            if adv.get('description'):
                st.caption(adv['description'])

    threats = data.get('competitive_threats_detail') or []
    if threats:
        section_label("Competitive Threats")
        for t in threats:
            st.markdown(f"**{t.get('threat_type', 'N/A')}** · {t.get('level', 'N/A')} · {t.get('timeline', 'N/A')}")
            if t.get('description'):
                st.caption(t['description'])

    differentiators = data.get('key_differentiators') or []
    risks = data.get('strategic_risks') or []
    if differentiators:
        section_label("Key Differentiators")
        for d in differentiators:
            st.markdown(f"- {d}")
    if risks:
        section_label("Strategic Risks")
        for r in risks:
            st.markdown(f"- {r}")


# Analyzers with a local, denser renderer replacing the shared page's version -
# same underlying analysis data and (for dcf/analyst_consensus/business_model/
# industry_analysis/ai_insights/news_sentiment/startup) the exact same body
# content via the shared page's own inner display_*_details functions, just
# under OUR header instead of display_analyzer_tab's own st.metric one - that
# function bundles its header and body together, so getting a consistent
# Recommendation-pill/Target/Confidence header across every tab means calling
# the inner functions directly rather than the dispatch wrapper (which would
# render its own header a second time). All take (analysis_data, ticker,
# financial_metrics) for a uniform dispatch signature even where an argument
# goes unused.
_LOCAL_DETAIL_RENDERERS = {
    'comparable': lambda data, ticker, fm: _render_comparable_details(data, fm, ticker),
    'technical': _render_technical_details,
    'dcf': lambda data, ticker, fm: display_dcf_details(data, ticker),
    'analyst_consensus': lambda data, ticker, fm: display_analyst_consensus_details(data),
    'business_model': lambda data, ticker, fm: _render_business_model_details(data),
    'industry_analysis': lambda data, ticker, fm: _render_industry_analysis_details(data),
    'ai_insights': lambda data, ticker, fm: display_ai_insights_details(data),
    'news_sentiment': lambda data, ticker, fm: display_news_details(data),
    'startup': lambda data, ticker, fm: _render_startup_details(data),
    'financial_health': lambda data, ticker, fm: _render_financial_health_details(data),
    'management_quality': lambda data, ticker, fm: _render_management_quality_details(data),
    'competitive_position': lambda data, ticker, fm: _render_competitive_position_details(data),
}


# st.expander labels are plain text only (no markdown/HTML rendering), so the
# colored rec-pill badge used everywhere else on this page can't appear in a
# title - a colored emoji is the closest equivalent that's still plain text.
# Keyed off the same la-rec-* classes rec_pill_html uses, so an expander title
# always agrees with what the pill badge inside its own body would show.
_REC_CLASS_EMOJI = {
    'la-rec-strongbuy': '🟢', 'la-rec-buy': '🟢',
    'la-rec-hold': '🟡',
    'la-rec-sell': '🔴', 'la-rec-strongsell': '🔴',
}


def _analyzer_expander_label(analyses, key):
    """Recommendation/Target/Confidence summary for an expander's title
    itself, so it's visible collapsed without needing to open every analyzer
    to compare them."""
    label = ANALYZER_LABELS[key]
    analysis_data = analyses.get(key)
    if not analysis_data or 'error' in analysis_data:
        return label
    target = analysis_data.get('predicted_price', 0) or 0
    rec = analysis_data.get('recommendation', 'N/A')
    conf = analysis_data.get('confidence', 'N/A')
    target_str = _fmt_num(target, prefix="$")
    emoji = _REC_CLASS_EMOJI.get(rec_pill_class(rec), '⚪')
    return f"{label}  —  {emoji} {rec} · {target_str} · {conf}"


def _render_analyzer_tab(ticker, analyses, key, fm, show_header=True, live=True):
    """Consistent Recommendation-pill/Target/Confidence header for every
    analyzer tab (previously only the JSON-fallback and locally-rewritten
    tabs got this; dcf/analyst_consensus/business_model/industry_analysis/
    ai_insights/news_sentiment/startup used display_analyzer_tab's own
    st.metric-based header, which looked different) - then dispatches to
    either a local renderer or the shared inner body-content function.
    show_header=False when the same Recommendation/Target/Confidence is
    already shown in the caller's expander title, to avoid repeating it.
    live=False (a stored past run) gives the renderers no ticker, which
    hides the parts that fetch or compute today's data: the DCF
    custom-scenario form and the technical price chart."""
    analysis_data = analyses.get(key)
    if not analysis_data or 'error' in analysis_data:
        st.info(f"{ANALYZER_LABELS[key]} was not run for this stock" if not analysis_data
                else f"{ANALYZER_LABELS[key]} failed: {analysis_data.get('error', 'Unknown error')}")
        return

    if show_header:
        target = analysis_data.get('predicted_price', 0) or 0
        render_kv_table([
            ("Recommendation", rec_pill_html(analysis_data.get('recommendation', 'N/A'))),
            ("Target Price", _fmt_num(target, prefix="$")),
            ("Confidence", analysis_data.get('confidence', 'N/A')),
        ], cols=3)

    if key in _LOCAL_DETAIL_RENDERERS:
        _LOCAL_DETAIL_RENDERERS[key](analysis_data, ticker if live else None, fm)
    else:
        section_label("Details")
        _render_readable_dict(analysis_data)


def _render_financial_charts(revenue_data_statements, ticker=None):
    """Local reimplementation of the shared display_financial_charts_modal's
    chart-data prep (not called here to avoid its own st.expander wrapper) -
    same 3 bar charts, rendered inside a popover instead of a permanently
    expandable block.

    Also shows the current (most recent, possibly still in-progress)
    financial year broken into its reported interim periods, so a company's
    latest quarter/half isn't invisible just because its annual report hasn't
    closed yet. AU/NZ tickers (.AX/.NZ) report half-yearly rather than
    quarterly, and Yahoo's quarterly_* coverage for them is often sparse
    (sometimes zero entries, sometimes one stale one) - this plots whatever
    interim periods Yahoo actually has past the last annual close, labeled by
    cadence, and degrades to a clear "not available" caption otherwise rather
    than an empty or misleading chart."""
    revenue_data, gross_income_data, net_income_data = [], [], []
    operating_cf_data, free_cf_data, years = [], [], []

    annual_revenue = revenue_data_statements.get('annual_revenue', {})
    annual_income = revenue_data_statements.get('annual_income_stmt', {})
    cashflow_data = revenue_data_statements.get('cashflow', {})

    if annual_revenue:
        for date_str in reversed(sorted(annual_revenue.keys())):
            years.append(date_str[:4])
            revenue_data.append(annual_revenue.get(date_str, 0))
            if annual_income and date_str in annual_income:
                income_data = annual_income[date_str]
                gross_income_data.append(income_data.get('Gross Profit', 0) or 0)
                net_income_data.append(income_data.get('Net Income', 0) or 0)
            else:
                gross_income_data.append(0)
                net_income_data.append(0)
            if cashflow_data and date_str in cashflow_data:
                cf_data = cashflow_data[date_str]
                op_cf = (cf_data.get('Operating Cash Flow', 0) or cf_data.get('Total Cash From Operating Activities', 0) or
                         cf_data.get('Cash Flowsfromusedin Operating Activities Direct', 0) or cf_data.get('OperatingCashFlow', 0) or 0)
                free_cf = cf_data.get('Free Cash Flow', 0) or cf_data.get('FreeCashFlow', 0) or 0
                operating_cf_data.append(op_cf)
                free_cf_data.append(free_cf)
            else:
                operating_cf_data.append(0)
                free_cf_data.append(0)

    if not years:
        st.caption("No historical data available for charts.")
        return

    rev_max = max([abs(v) for v in revenue_data]) if revenue_data else 0
    rev_scale, rev_label = get_scale_and_label(rev_max)
    income_max = max([abs(v) for v in gross_income_data + net_income_data]) if (gross_income_data or net_income_data) else 0
    income_scale, income_label = get_scale_and_label(income_max)
    cf_max = max([abs(v) for v in operating_cf_data + free_cf_data]) if (operating_cf_data or free_cf_data) else 0
    cf_scale, cf_label = get_scale_and_label(cf_max)

    chart_col1, chart_col2, chart_col3 = st.columns(3)
    with chart_col1:
        st.markdown(f"**Revenue ({rev_label})**")
        st.bar_chart(pd.DataFrame({'Year': years, 'Revenue': [r / rev_scale for r in revenue_data]}).set_index('Year'),
                     height=200)
    with chart_col2:
        st.markdown(f"**Income ({income_label})**")
        st.bar_chart(pd.DataFrame({
            'Year': years,
            'Gross': [g / income_scale for g in gross_income_data],
            'Net': [n / income_scale for n in net_income_data],
        }).set_index('Year'), height=200)
    with chart_col3:
        st.markdown(f"**Cash Flow ({cf_label})**")
        st.bar_chart(pd.DataFrame({
            'Year': years,
            'Operating': [o / cf_scale for o in operating_cf_data],
            'Free': [f / cf_scale for f in free_cf_data],
        }).set_index('Year'), height=200)

    latest_annual_date = max(annual_revenue.keys()) if annual_revenue else None
    is_au_nz = bool(ticker) and ticker.upper().endswith(('.AX', '.NZ'))
    cadence_label = "Half-Yearly" if is_au_nz else "Quarterly"

    quarterly_income = revenue_data_statements.get('quarterly_income_stmt', {})
    quarterly_cashflow = revenue_data_statements.get('quarterly_cashflow', {})

    interim_dates = sorted(
        d for d in set(quarterly_income.keys()) | set(quarterly_cashflow.keys())
        if latest_annual_date is None or d > latest_annual_date
    )

    section_label(f"{cadence_label} — Current Financial Year So Far")

    # Yahoo's TTM totalRevenue/netIncomeToCommon (from .info, a separate
    # quote-summary endpoint) sometimes already reflect a newer period than
    # quarterly_income_stmt has broken out yet - no discrete interim
    # line-items, but the trailing totals themselves have moved, which is
    # worth surfacing even when there's nothing to chart below (common for
    # AU/NZ half-yearly reporters).
    def _ttm_caption(label, ttm_value, latest_annual_value):
        if not ttm_value or not latest_annual_value:
            return
        scale, unit = get_scale_and_label(max(abs(ttm_value), abs(latest_annual_value)))
        pct_diff = (ttm_value - latest_annual_value) / latest_annual_value * 100
        st.caption(
            f"**TTM {label}:** ${ttm_value / scale:,.1f}{unit} "
            f"(vs FY{latest_annual_date[:4]} Annual: ${latest_annual_value / scale:,.1f}{unit}, {pct_diff:+.1f}% vs last annual) "
            f"— Yahoo's trailing-12-month total, which can already include a period not yet broken out below."
        )

    latest_annual_revenue = annual_revenue.get(latest_annual_date) if (annual_revenue and latest_annual_date) else None
    _ttm_caption("Revenue", revenue_data_statements.get('current_revenue') or 0, latest_annual_revenue)

    latest_annual_income = annual_income.get(latest_annual_date, {}) if (annual_income and latest_annual_date) else {}
    latest_annual_net_income = latest_annual_income.get('Net Income')
    _ttm_caption("Net Income", revenue_data_statements.get('current_net_income') or 0, latest_annual_net_income)

    if not interim_dates:
        st.caption(f"No {cadence_label.lower()} data available yet from Yahoo Finance for the current financial year.")
        return

    i_revenue, i_gross, i_net, i_op_cf, i_free_cf, i_labels = [], [], [], [], [], []
    for date_str in interim_dates:
        i_labels.append(date_str[:7])  # YYYY-MM - unambiguous regardless of fiscal calendar
        inc = quarterly_income.get(date_str, {})
        i_revenue.append(get_revenue_value(inc))
        i_gross.append(inc.get('Gross Profit', 0) or 0)
        i_net.append(inc.get('Net Income', 0) or 0)
        cf = quarterly_cashflow.get(date_str, {})
        i_op_cf.append(cf.get('Operating Cash Flow', 0) or cf.get('Total Cash From Operating Activities', 0) or
                       cf.get('Cash Flowsfromusedin Operating Activities Direct', 0) or cf.get('OperatingCashFlow', 0) or 0)
        i_free_cf.append(cf.get('Free Cash Flow', 0) or cf.get('FreeCashFlow', 0) or 0)

    i_rev_scale, i_rev_label = get_scale_and_label(max([abs(v) for v in i_revenue]) if i_revenue else 0)
    i_income_scale, i_income_label = get_scale_and_label(max([abs(v) for v in i_gross + i_net]) if (i_gross or i_net) else 0)
    i_cf_scale, i_cf_label = get_scale_and_label(max([abs(v) for v in i_op_cf + i_free_cf]) if (i_op_cf or i_free_cf) else 0)

    i_col1, i_col2, i_col3 = st.columns(3)
    with i_col1:
        st.markdown(f"**Revenue ({i_rev_label})**")
        st.bar_chart(pd.DataFrame({'Period': i_labels, 'Revenue': [r / i_rev_scale for r in i_revenue]}).set_index('Period'),
                     height=200)
    with i_col2:
        st.markdown(f"**Income ({i_income_label})**")
        st.bar_chart(pd.DataFrame({
            'Period': i_labels,
            'Gross': [g / i_income_scale for g in i_gross],
            'Net': [n / i_income_scale for n in i_net],
        }).set_index('Period'), height=200)
    with i_col3:
        st.markdown(f"**Cash Flow ({i_cf_label})**")
        st.bar_chart(pd.DataFrame({
            'Period': i_labels,
            'Operating': [o / i_cf_scale for o in i_op_cf],
            'Free': [f / i_cf_scale for f in i_free_cf],
        }).set_index('Period'), height=200)

    # This year's quarters so far (as few as 1 if we're early in the FY)
    # paired against the full previous calendar year's quarters - not a
    # trailing "last 4 dates" window, which would silently drop the previous
    # year's not-yet-lapped quarters (e.g. sitting in Q3 of the current year
    # would only pull Q4/Q1/Q2/Q3, missing the prior year's Q4 entirely).
    # Quarters are paired across years by reporting month, since a company's
    # fiscal quarters recur on the same month every year regardless of
    # calendar-year boundaries. One grouped bar chart, 2 colors per quarter
    # position, instead of a separate revenue chart + YoY% chart - some
    # tickers (e.g. MEOH) have gaps in quarterly_income_stmt that leave a
    # year's quarter missing; that bar just reads 0.
    quarterly_revenue_all = revenue_data_statements.get('quarterly_revenue', {})
    if quarterly_revenue_all:
        section_label("Quarterly Revenue — This Year vs Last Year")
        all_dates = sorted(quarterly_revenue_all.keys())
        current_year = int(all_dates[-1][:4])
        previous_year = current_year - 1

        current_by_month = {d[5:7]: quarterly_revenue_all[d] for d in all_dates if int(d[:4]) == current_year}
        previous_by_month = {d[5:7]: quarterly_revenue_all[d] for d in all_dates if int(d[:4]) == previous_year}
        months = sorted(set(current_by_month) | set(previous_by_month))

        # st.bar_chart (Vega-Lite underneath) sorts the x-axis alphabetically by
        # label text, not by row order - a plain "Feb"/"May"/"Aug"/"Nov" label
        # would render as Aug, Feb, May, Nov. Prefixing with the zero-padded
        # month number keeps alphabetical sort equal to chronological sort.
        q_labels = [f"{m}-{pd.Timestamp(f'2001-{m}-01').strftime('%b')}" for m in months]
        current_vals = [current_by_month.get(m) for m in months]
        prior_vals = [previous_by_month.get(m) for m in months]

        all_vals = [v for v in current_vals + prior_vals if v]
        if all_vals:
            q_scale, q_rev_label = get_scale_and_label(max(abs(v) for v in all_vals))
            st.markdown(f"**Quarterly Revenue ({q_rev_label})**")
            st.bar_chart(pd.DataFrame({
                'Quarter': q_labels,
                f'{current_year}': [v / q_scale if v else 0 for v in current_vals],
                f'{previous_year}': [v / q_scale if v else 0 for v in prior_vals],
            }).set_index('Quarter'), height=240, stack=False)  # side-by-side bars, not stacked on top of each other
            st.caption(f"Each quarter-end month pairs {current_year}'s revenue with {previous_year}'s. A bar reads 0 where Yahoo doesn't have that year's quarter.")


def _financial_figures_pairs(fm):
    """Revenue/Gross Income/Net Income/Op CF/Free CF plus Gross/Operating/Net
    margins (all derived from the same annual income statement figures above
    them) as kv-table pairs (not rendered directly) so they can be prepended
    as the first row of the main metrics table instead of living in their own
    separately-aligned table - two kv-tables with different column counts
    never line up column-for-column."""
    revenue_data_statements = fm.get('revenue_data_statements') or {}
    annual_income = revenue_data_statements.get('annual_income_stmt', {})
    cashflow_data = revenue_data_statements.get('cashflow', {})

    latest_revenue = latest_gross_income = latest_operating_income = latest_net_income = 0
    if annual_income:
        latest_year = list(annual_income.keys())[0]
        annual_data = annual_income[latest_year]
        latest_revenue = get_revenue_value(annual_data)
        latest_gross_income = annual_data.get('Gross Profit', 0) or 0
        latest_operating_income = annual_data.get('Operating Income', 0) or 0
        latest_net_income = annual_data.get('Net Income', 0) or 0

    # Margins as % of the same annual revenue figure above (not yfinance's separate
    # TTM profitMargins field) so these line up with the dollar figures shown
    # alongside them instead of silently mixing reporting periods.
    def _margin_pct(value):
        return f"{value / latest_revenue * 100:.1f}%" if latest_revenue else "N/A"

    latest_op_cf = latest_free_cf = 0
    if cashflow_data:
        latest_cf_date = list(cashflow_data.keys())[0]
        cf_data = cashflow_data[latest_cf_date]
        latest_op_cf = (cf_data.get('Operating Cash Flow', 0) or cf_data.get('Total Cash From Operating Activities', 0) or
                         cf_data.get('Cash Flowsfromusedin Operating Activities Direct', 0) or cf_data.get('OperatingCashFlow', 0) or 0)
        latest_free_cf = cf_data.get('Free Cash Flow', 0) or cf_data.get('FreeCashFlow', 0) or 0

    return [
        ("Revenue", format_currency(latest_revenue)),
        ("Gross Income", format_currency(latest_gross_income)),
        ("Net Income", format_currency(latest_net_income)),
        ("Op Cash Flow", format_currency(latest_op_cf)),
        ("Free Cash Flow", format_currency(latest_free_cf)),
        ("Gross Margin", _margin_pct(latest_gross_income)),
        ("Operating Margin", _margin_pct(latest_operating_income)),
        ("Net Margin", _margin_pct(latest_net_income)),
    ]


def _render_methods_table(analyses):
    """Sleeker replacement for the plain st.dataframe methods summary - a real
    HTML table (like the kv tables elsewhere on this page) instead of
    Streamlit's canvas-rendered grid, so it matches the page's density/style
    rather than bringing its own toolbar/scrollbar chrome."""
    rows = [
        (k.replace('_', ' ').title(), rec_pill_html(v.get('recommendation', 'N/A')),
         f"${v.get('predicted_price', 0) or 0:.2f}", v.get('confidence', 'N/A'))
        for k, v in analyses.items() if isinstance(v, dict)
    ]
    if not rows:
        return
    header = ''.join(f'<th>{h}</th>' for h in ("Method", "Recommendation", "Target Price", "Confidence"))
    body = ''.join(
        '<tr>' + ''.join(f'<td>{cell}</td>' for cell in row) + '</tr>'
        for row in rows
    )
    st.markdown(f'<table class="la-table"><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>',
                unsafe_allow_html=True)


def _render_overview_compact(ticker, data, analyses):
    """Local replacement for display_overview_tab (not called here) - denser
    layout in a fixed order: company info, summary (with a lightweight
    "read more" popover), charts up front, then the metrics tables and the
    per-analyzer methods summary."""
    fm = data.get('financial_metrics') or {}

    st.markdown(
        f"**Company Type:** {data.get('company_type', 'N/A')}  ·  "
        f"**Sector:** {fm.get('sector', 'N/A')}  ·  **Industry:** {fm.get('industry', 'N/A')}"
    )

    summary = fm.get('business_summary') or ''
    if summary:
        preview = summary if len(summary) <= 280 else summary[:280].rsplit(' ', 1)[0] + '…'
        st.markdown(f"**Summary:** {preview}")
        if len(summary) > 280:
            with st.container(key="la_summary_popover_wrap"):
                with st.popover("Read full summary ›"):
                    st.write(summary)

    revenue_data_statements = fm.get('revenue_data_statements') or {}
    if revenue_data_statements:
        section_label("Charts")
        _render_financial_charts(revenue_data_statements, ticker)

    market_cap = fm.get('market_cap') or 0
    roe = fm.get('roe')
    # Yahoo's info.revenueGrowth: YoY change for ONE specific quarter, not a
    # trailing-year figure - label it with that quarter so it isn't read as
    # an annual number (see yearly_revenue_growth below for the real annual calc).
    revenue_growth = fm.get('revenue_growth')
    revenue_growth_quarter = fm.get('revenue_growth_quarter')
    revenue_growth_label = "Revenue Growth (Qtr YoY)"
    if revenue_growth_quarter:
        revenue_growth_label += f" as of {revenue_growth_quarter[:7]}"
    yearly_revenue_growth = fm.get('yearly_revenue_growth')
    div_yield = (fm.get('dividend_info') or {}).get('dividend_yield') or 0

    dividend_info = fm.get('dividend_info') or {}
    forward_pe = fm.get('forward_pe') or 0
    forward_eps = fm.get('forward_eps') or 0
    current_eps = fm.get('current_year_eps') or 0
    payout_ratio = dividend_info.get('payout_ratio') or 0
    div_rate = dividend_info.get('dividend_rate') or 0
    earnings_date = fm.get('earnings_date', 'N/A')
    target_median = (analyses.get('analyst_consensus') or {}).get('target_median_price') or 0

    # Yahoo provides PEG (info['pegRatio'], already surfaced as fm['peg_ratio'])
    # but not PEGY - it has no such field. PEGY = P/E / (growth% + yield%) is
    # derived here using the same growth rate implied by Yahoo's own PEG
    # (growth% = P/E / PEG) rather than a separately-sourced growth figure, so
    # the two ratios stay consistent with each other. Falls back to N/A
    # whenever PEG itself is unavailable (e.g. PTRN has no pegRatio) since
    # there's then no implied growth rate to adjust for yield.
    pe_ratio = fm.get('pe_ratio')
    peg_ratio = fm.get('peg_ratio')
    pegy_ratio = None
    if isinstance(pe_ratio, (int, float)) and isinstance(peg_ratio, (int, float)) and peg_ratio:
        implied_growth_pct = pe_ratio / peg_ratio
        denom = implied_growth_pct + div_yield
        if denom:
            pegy_ratio = pe_ratio / denom

    section_label("Metrics")
    render_kv_table(_financial_figures_pairs(fm) + [
        ("Market Cap", format_currency(market_cap) if market_cap else "N/A"),
        ("P/E Ratio", fm.get('pe_ratio', 'N/A')),
        ("Forward P/E", _fmt_num(forward_pe)),
        ("PEG Ratio", _fmt_num(peg_ratio)),
        ("PEGY Ratio", _fmt_num(pegy_ratio)),
        ("ROE", f"{roe*100:.1f}%" if isinstance(roe, (int, float)) else "N/A"),
        ("Revenue Growth (Annual)", f"{yearly_revenue_growth*100:.1f}%" if isinstance(yearly_revenue_growth, (int, float)) else "N/A"),
        (revenue_growth_label, f"{revenue_growth*100:.1f}%" if isinstance(revenue_growth, (int, float)) else "N/A"),
        ("Forward EPS", _fmt_num(forward_eps, prefix="$")),
        ("Current EPS", _fmt_num(current_eps, prefix="$")),
        ("Dividend Yield", _fmt_num(div_yield, suffix="%")),
        ("Annual Div Rate", _fmt_num(div_rate, prefix="$")),
        ("Payout Ratio", _fmt_num(payout_ratio, decimals=1, suffix="%")),
        ("Debt/Equity", fm.get('debt_to_equity', 'N/A')),
        ("Current Ratio", fm.get('current_ratio', 'N/A')),
        ("Target Median", _fmt_num(target_median, prefix="$")),
        ("Next Earnings", earnings_date if earnings_date and earnings_date != 'N/A' else "N/A"),
    ], cols=3)

    section_label("Analysis Summary")
    _render_methods_table(analyses)


def render_llm_selector(providers_config):
    """Persistent LLM provider/model row - writes into the exact session_state
    keys the reused business logic (analyze_*, generate_investment_thesis)
    already reads: thesis_llm_manager / thesis_llm_provider / thesis_llm_model."""
    st.subheader("🤖 LLM Provider")
    col1, col2 = st.columns(2)

    with col1:
        provider_options = [(p['name'], f"{p['display_name']} {p['icon']}")
                             for p in providers_config if os.getenv(p['api_key_env'])]
        if provider_options:
            selected_provider_name = st.selectbox(
                "Provider:",
                options=[p[0] for p in provider_options],
                format_func=lambda x: next(p[1] for p in provider_options if p[0] == x),
                key="la_provider_selector"
            )
        else:
            st.error("No LLM providers available (missing API keys)")
            selected_provider_name = None

    with col2:
        if selected_provider_name:
            models = get_provider_models(providers_config, selected_provider_name)
            if models:
                selected_model = st.selectbox(
                    "Model:",
                    options=[m['name'] for m in models],
                    format_func=lambda x: next(f"{m['display_name']} ({m['name']})" for m in models if m['name'] == x),
                    key="la_model_selector"
                )
            else:
                st.error(f"No models available for {selected_provider_name}")
                selected_model = None
        else:
            selected_model = None

    if selected_provider_name and selected_model:
        try:
            shared_llm_manager = LLMManager(use_plugin_system=True)
            shared_llm_manager.set_primary_provider(selected_provider_name, selected_model)
            st.session_state.thesis_llm_manager = shared_llm_manager
            st.session_state.thesis_llm_provider = selected_provider_name
            st.session_state.thesis_llm_model = selected_model
            st.caption(f"✅ Using {selected_provider_name} / {selected_model}")
        except Exception as e:
            st.error(f"Failed to initialize LLM provider: {e}")
            st.session_state.thesis_llm_manager = LLMManager()
            st.session_state.thesis_llm_provider = None
            st.session_state.thesis_llm_model = None
    else:
        st.session_state.thesis_llm_manager = LLMManager()
        st.session_state.thesis_llm_provider = None
        st.session_state.thesis_llm_model = None


def render_configure_section():
    """Collapsible configure/run section. Collapses automatically once results
    exist, since expanded=not has_results is re-evaluated on every rerun."""
    from watchlist_component import get_watchlist

    watchlist = get_watchlist()
    has_results = bool(st.session_state.get('batch_results') or st.session_state.get('thesis_analysis_data'))

    if st.session_state.get('la_mode') == "Single Stock" and st.session_state.get('thesis_ticker'):
        st.markdown(f'<span class="la-mode-pill">📍 Single Stock · {st.session_state.thesis_ticker}</span>', unsafe_allow_html=True)
    elif watchlist:
        st.markdown(f'<span class="la-mode-pill">📋 Watchlist · {len(watchlist)} stocks</span>', unsafe_allow_html=True)

    with st.container(key="la_expander_configure"), st.expander("⚙️ Analysis Settings", expanded=not has_results):
        # Pinned at the top so the primary action is reachable without scrolling
        # past mode/analyzer settings below. Reads the batch analyzer/news-option
        # widgets' last known values from session_state (same keys those widgets
        # use further down) since this fires independently of the mode radio.
        if st.button("Analyze All Watchlist Stocks", key="la_analyze_batch", disabled=not watchlist):
            batch_analyzers = st.session_state.get("la_batch_analyzers", DEFAULT_ANALYZERS)
            batch_web_scraping = st.session_state.get("la_batch_scrape", False)
            batch_llm_sentiment = st.session_state.get("la_batch_llm_sent", False)
            batch_max_news_articles = st.session_state.get("la_batch_news_n", 7)
            if not st.session_state.get('thesis_llm_provider') or not st.session_state.get('thesis_llm_model'):
                st.error("Please select LLM provider and model first")
            elif not batch_analyzers:
                st.error("Please select at least one analyzer")
            else:
                st.session_state.batch_news_options = {
                    'enable_web_scraping': batch_web_scraping,
                    'enable_llm_sentiment': batch_llm_sentiment,
                    'max_news_articles': batch_max_news_articles
                }
                analyze_watchlist_batch(watchlist, batch_analyzers, st.session_state.thesis_llm_manager, batch_max_news_articles)
                st.rerun()

        mode = st.radio("Analysis Mode:", ["Watchlist Batch", "Single Stock"], horizontal=True, key="la_mode")

        if mode == "Single Stock":
            ticker = st.text_input("Enter Stock Ticker:", value="AAPL").upper()

            st.markdown("**News Sentiment Options**")
            col1, col2, col3 = st.columns(3)
            with col1:
                enable_web_scraping = st.checkbox("Enable Web Scraping", value=True, key="la_single_scrape")
            with col2:
                enable_llm_sentiment = st.checkbox("Enable LLM Sentiment", value=True, key="la_single_llm_sent")
            with col3:
                max_news_articles = st.number_input("Max News Articles", min_value=1, max_value=20, value=5, key="la_single_news_n")

            selected_analyzers = st.multiselect(
                "Analyzers to run:", AVAILABLE_ANALYZERS, default=DEFAULT_ANALYZERS, key="la_single_analyzers"
            )

            if st.button("🔍 Analyze Stock", key="la_analyze_single"):
                if not st.session_state.get('thesis_llm_provider') or not st.session_state.get('thesis_llm_model'):
                    st.error("Please select LLM provider and model first")
                elif not selected_analyzers:
                    st.error("Please select at least one analyzer")
                elif not ticker:
                    st.error("Please enter a ticker")
                else:
                    st.session_state.news_options = {
                        'enable_web_scraping': enable_web_scraping,
                        'enable_llm_sentiment': enable_llm_sentiment,
                        'max_news_articles': max_news_articles
                    }
                    analyze_single_stock(ticker, selected_analyzers, st.session_state.thesis_llm_manager, max_news_articles)
                    st.rerun()

        else:  # Watchlist Batch
            if not watchlist:
                st.info("No stocks in watchlist. Add stocks using the sidebar.")
            else:
                st.write(f"**Watchlist ({len(watchlist)} stocks):** {', '.join(watchlist)}")

                st.markdown("**News Sentiment Options**")
                col1, col2, col3 = st.columns(3)
                with col1:
                    batch_web_scraping = st.checkbox("Enable Web Scraping (Batch)", value=False, key="la_batch_scrape")
                with col2:
                    batch_llm_sentiment = st.checkbox("Enable LLM Sentiment (Batch)", value=False, key="la_batch_llm_sent")
                with col3:
                    batch_max_news_articles = st.number_input("Max News Articles (Batch)", min_value=1, max_value=20, value=7, key="la_batch_news_n")

                batch_analyzers = st.multiselect(
                    "Analyzers to run:", AVAILABLE_ANALYZERS, default=DEFAULT_ANALYZERS, key="la_batch_analyzers"
                )

    return mode


def _close_stock_detail_dialog():
    st.session_state.la_open_ticker_dialog = None


@st.dialog("📊 Stock Detail", width="large", on_dismiss=_close_stock_detail_dialog)
def _render_stock_detail_dialog(ticker, successful_results):
    """Full stock detail (all 6 tabs, via render_stock_detail) in a closable
    modal instead of an inline panel - st.dialog defaults to dismissible=True
    (a native close control the user can always reach; on_dismiss clears the
    open-dialog flag below when it's used, covering the "closable so it can't
    hang" need without a separate Close button taking up space), and the
    try/except is extra insurance so an error deep inside one tab's rendering
    can't leave the popup stuck open with no way out.

    Previous/Next step through the same watchlist ordering shown in the
    table, reusing the open-ticker session_state flag and a plain st.rerun()
    (same mechanism the ticker-click uses) rather than recursing into this
    function directly, so it survives the same way an inner st.rerun()
    (e.g. from the DCF custom-scenario form) does."""
    tickers = list(successful_results.keys())
    idx = tickers.index(ticker)

    nav_col1, nav_col2, nav_col3 = st.columns([1, 3, 1])
    with nav_col1:
        prev_label = f"◀ {tickers[idx - 1]}" if idx > 0 else "◀ Prev"
        if st.button(prev_label, key=f"la_dialog_prev_{ticker}", disabled=idx == 0, use_container_width=True):
            st.session_state.la_open_ticker_dialog = tickers[idx - 1]
            st.rerun()
    with nav_col2:
        st.markdown(
            f'<div style="text-align:center; color:var(--la-ink-faint); font-size:0.8rem; padding-top:8px;">'
            f'{idx + 1} of {len(tickers)}</div>',
            unsafe_allow_html=True,
        )
    with nav_col3:
        next_label = f"{tickers[idx + 1]} ▶" if idx < len(tickers) - 1 else "Next ▶"
        if st.button(next_label, key=f"la_dialog_next_{ticker}", disabled=idx == len(tickers) - 1, use_container_width=True):
            st.session_state.la_open_ticker_dialog = tickers[idx + 1]
            st.rerun()

    try:
        render_stock_detail(ticker, successful_results[ticker])
    except Exception as e:
        st.error(f"Couldn't render {ticker}'s detail: {e}")


def render_summary_table(successful_results):
    """Link-based summary table (replaces the old st.dataframe row-selector) -
    a canvas-rendered dataframe's cells can't hold a clickable element that
    calls back into Python, so each ticker is its own link-styled button that
    opens the full detail in a modal instead of always rendering inline below
    the table. Keeps the table itself clean regardless of how many stocks are
    analyzed, at the cost of the native dataframe's built-in column sorting.

    Which ticker's dialog is open is tracked in session_state rather than
    just calling _render_stock_detail_dialog() directly from the button click:
    some content inside the dialog (e.g. the DCF custom-scenario form) calls a
    raw st.rerun() after submitting, which restarts the whole script - on that
    fresh run this button's own click-state has already reset to False, so
    without a persisted flag the dialog would never reopen and would appear to
    just close itself on every inner action."""
    header_cols = st.columns([1, 1, 1, 1, 1.4, 1])
    for col, label in zip(header_cols, ["Ticker", "Price", "Target", "Upside %", "Recommendation", "Confidence"]):
        col.markdown(f'<div class="la-linktable-h">{label}</div>', unsafe_allow_html=True)

    for ticker, data in successful_results.items():
        fm = data.get('financial_metrics') or {}
        rec = data.get('final_recommendation') or {}
        current_price = fm.get('current_price') or 0
        target_price = rec.get('target_price') or 0
        upside = ((target_price - current_price) / current_price * 100) if current_price and target_price else None
        upside_html = (
            f'<span class="{"la-upside-pos" if upside >= 0 else "la-upside-neg"}">{upside:+.1f}%</span>'
            if upside is not None else 'N/A'
        )

        row_cols = st.columns([1, 1, 1, 1, 1.4, 1])
        with row_cols[0]:
            with st.container(key=f"la_ticker_link_{ticker}"):
                if st.button(ticker, key=f"la_open_{ticker}", use_container_width=True):
                    st.session_state.la_open_ticker_dialog = ticker
        row_cols[1].markdown(f'<div class="la-linktable-c">{_fmt_num(current_price, prefix="$")}</div>', unsafe_allow_html=True)
        row_cols[2].markdown(f'<div class="la-linktable-c">{_fmt_num(target_price, prefix="$")}</div>', unsafe_allow_html=True)
        row_cols[3].markdown(f'<div class="la-linktable-c">{upside_html}</div>', unsafe_allow_html=True)
        row_cols[4].markdown(f'<div class="la-linktable-c">{rec_pill_html(rec.get("recommendation", "N/A"))}</div>', unsafe_allow_html=True)
        row_cols[5].markdown(f'<div class="la-linktable-c">{rec.get("confidence", "N/A")}</div>', unsafe_allow_html=True)

    flagged = [t for t, d in successful_results.items() if d.get('attention_note')]
    if flagged:
        st.caption(f"⚠️ Check manually: {', '.join(flagged)}. Open a stock to see why.")

    open_ticker = st.session_state.get('la_open_ticker_dialog')
    if open_ticker and open_ticker in successful_results:
        _render_stock_detail_dialog(open_ticker, successful_results)


def _render_overview_stored_run(data, analyses):
    """Overview for a stored past run (Historical Analysis). Company metrics,
    charts and the business summary weren't saved with past runs, so this
    shows what was: company type and the per-analyzer summary."""
    fm = data.get('financial_metrics') or {}
    grade = data.get('quality_grade')
    st.markdown(
        f"**Company Type:** {data.get('company_type') or 'N/A'}  ·  "
        f"**Sector:** {fm.get('sector') or 'N/A'}  ·  **Industry:** {fm.get('industry') or 'N/A'}"
        + (f"  ·  **Quality Grade (today):** {grade}" if grade else "")
    )
    st.caption("Company metrics and charts weren't saved with past runs. "
               "Run the stock in Live Analysis to see today's figures.")
    section_label("Analysis Summary")
    _render_methods_table(analyses)


def render_stock_detail(ticker, data, live=True):
    """Header metrics + 5 grouped category tabs (replaces the old 13 flat tabs).

    live=False renders a stored past run (Historical Analysis): the Overview
    shows only what was saved, the Thesis tab is left out, and the analyzer
    tabs hide the parts that fetch or compute today's data (see
    _render_analyzer_tab)."""
    fm = data.get('financial_metrics') or {}
    rec = data.get('final_recommendation') or {}
    analyses = data.get('analyses') or {}
    company_name = fm.get('long_name') or ''

    current_price = fm.get('current_price') or 0
    target_price = rec.get('target_price') or 0
    _prices_numeric = isinstance(current_price, (int, float)) and isinstance(target_price, (int, float))
    upside = ((target_price - current_price) / current_price * 100) if _prices_numeric and current_price and target_price else None
    upside_html = (
        f'<span class="{"la-upside-pos" if upside >= 0 else "la-upside-neg"}">{upside:+.1f}%</span>'
        if upside is not None else 'N/A'
    )

    col1, col2 = st.columns([1, 2])
    with col1:
        st.markdown(
            f'<span class="la-ticker-mono" style="font-size:1.3rem;">{ticker}</span>'
            f'<br><span style="color:var(--la-ink-muted); font-size:0.85rem;">{company_name}</span>',
            unsafe_allow_html=True
        )
    with col2:
        render_kv_table([
            ("Current Price", _fmt_num(current_price, prefix="$")),
            ("Target Price", _fmt_num(target_price, prefix="$")),
            ("Upside", upside_html),
            ("Recommendation", rec_pill_html(rec.get("recommendation", "N/A"))),
        ], cols=2)

    st.caption(f"Confidence: {rec.get('confidence', 'N/A')}")
    converted = conversion_caption(
        fm.get('currency_conversion')
        # Stored runs have no financial metrics, but their valuations record it
        or ((analyses.get('dcf') or {}).get('dcf_calculations') or {}).get('currency_conversion')
        or (analyses.get('comparable') or {}).get('currency_conversion'))
    if converted:
        st.caption(converted)
    if data.get('attention_note'):
        st.warning(f"**Check manually before relying on this.** {data['attention_note']}")

    group_names = [g for g in TAB_GROUPS if live or g != "Thesis"]
    tabs = st.tabs(group_names)
    for tab, group_name in zip(tabs, group_names):
        with tab:
            if group_name == "Overview":
                if live:
                    _render_overview_compact(ticker, data, analyses)
                else:
                    _render_overview_stored_run(data, analyses)
                continue

            if group_name == "Thesis":
                render_generate_thesis_section(ticker, data)
                continue

            present = [k for k in TAB_GROUPS[group_name] if k in analyses]
            if not present:
                st.caption("No analyzers from this group were run.")
            elif len(present) == 1:
                _render_analyzer_tab(ticker, analyses, present[0], fm, live=live)
            else:
                for k in present:
                    with st.container(key=f"la_expander_{k}"), st.expander(_analyzer_expander_label(analyses, k)):
                        _render_analyzer_tab(ticker, analyses, k, fm, show_header=False, live=live)


def render_generate_thesis_section(ticker, data):
    """Thesis generation as its own tab (next to News) rather than a button
    that reveals a panel - always visible, no extra click needed. Thesis-type
    dropdown is file-driven (ThesisPromptLoader), same source of truth as the
    old page. save_thesis_to_database resolves batch_analysis_id straight from
    session_state (batch_results / thesis_analysis_data), so as long as those
    keys stay populated by the reused analyze_* functions, saving here links
    correctly without needing to pass anything extra through."""
    prompt_loader = ThesisPromptLoader()
    available_prompts = prompt_loader.list_available_prompts()
    if not available_prompts:
        st.warning("No thesis prompt templates found.")
        return
    display_names = {p: p.replace('_', ' ').title() for p in available_prompts}

    col1, col2 = st.columns([3, 1])
    with col1:
        prompt_key = st.selectbox(
            "Thesis Style:", available_prompts,
            format_func=lambda k: display_names[k],
            key=f"la_thesis_type_{ticker}"
        )
    with col2:
        generate_clicked = st.button("Generate", key=f"la_generate_{ticker}")

    if generate_clicked:
        if not st.session_state.get('thesis_llm_provider') or not st.session_state.get('thesis_llm_model'):
            st.error("Please select LLM provider and model first")
        else:
            generate_investment_thesis(ticker, data, display_names[prompt_key], st.session_state.thesis_llm_manager, show_prompt=True)

    history = ThesisStorageService().get_thesis_history(ticker, limit=5)
    if history:
        section_label("Recent Theses")
        for h in history:
            created = h['created_at']
            label = f"{h['thesis_type'].replace('_', ' ').title()} — {created:%Y-%m-%d %H:%M}" if created else h['thesis_type']
            with st.expander(label):
                st.caption(f"LLM: {h.get('llm_provider', 'N/A')} / {h.get('llm_model', 'N/A')}")
                content = h.get('content', '')
                st.write(content[:500] + ("…" if len(content) > 500 else ""))


def show_live_analysis_page():
    if not check_authentication():
        st.switch_page("pages/login_page.py")
        return

    render_navigation()
    inject_theme_css()

    st.title("📈 Live Analysis")
    show_disclaimer()
    st.markdown("*Run real-time analysis - single ticker or watchlist batch*")

    log_page_view('live_analysis', metadata={'mode': 'initial_load'})

    from watchlist_component import render_watchlist_header
    render_watchlist_header()

    providers_config = load_llm_config()
    render_llm_selector(providers_config)

    st.markdown("---")
    mode = render_configure_section()

    st.markdown("---")

    if mode == "Watchlist Batch" and st.session_state.get('batch_results'):
        batch_results = st.session_state.batch_results
        # batch_results is keyed in completion order (analyze_watchlist_batch collects
        # via as_completed(), not submission order), so the table would otherwise jump
        # around run to run based on which stock's analysis happened to finish first.
        # batch_watchlist preserves the order tickers were actually entered in - reorder
        # by that instead, falling back to raw dict order if it's missing (e.g. stale
        # session state from before this ordering existed).
        ordered_tickers = st.session_state.get('batch_watchlist') or list(batch_results.keys())
        ordered_tickers = [t for t in ordered_tickers if t in batch_results] + \
            [t for t in batch_results if t not in ordered_tickers]
        successful_results = {t: batch_results[t] for t in ordered_tickers if 'error' not in batch_results[t]}
        failed_tickers = [t for t in ordered_tickers if 'error' in batch_results[t]]

        if not successful_results:
            st.warning("All stocks in the last batch run failed.")
        else:
            st.subheader(f"📊 Results ({len(successful_results)} stocks)")
            batch_timing = st.session_state.get('batch_timing')
            if batch_timing:
                render_kv_table([
                    ("Total Batch Time", f"{batch_timing['total_batch_time']}s"),
                    ("Avg Time/Stock", f"{batch_timing['avg_time_per_stock']}s"),
                    ("Parallel Workers", batch_timing.get('parallel_workers', 'N/A')),
                ], cols=3)
            render_summary_table(successful_results)
            if failed_tickers:
                st.caption(f"Failed: {', '.join(failed_tickers)}")

    elif mode == "Single Stock" and st.session_state.get('thesis_analysis_data') and st.session_state.get('thesis_ticker'):
        ticker = st.session_state.thesis_ticker
        data = st.session_state.thesis_analysis_data
        render_stock_detail(ticker, data)


if __name__ == "__main__":
    show_live_analysis_page()
