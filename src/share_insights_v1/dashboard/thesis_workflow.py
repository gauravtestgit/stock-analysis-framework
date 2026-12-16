"""Single-stock/watchlist analysis, analyzer detail panels and investment-thesis
generation used by the Live Analysis page. Moved here from the retired Thesis
Generation Full page, which was the only place they lived."""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import pandas as pd
import requests
import streamlit as st
import yaml
from dotenv import load_dotenv

from src.share_insights_v1.implementations.llm_providers.llm_manager import LLMManager
from src.share_insights_v1.utils.prompt_loader import ThesisPromptLoader
from src.share_insights_v1.dashboard.components.market_data import get_data_provider
from src.share_insights_v1.dashboard.dcf_workings import build_workings, settings_line, to_markdown
from src.share_insights_v1.config.config import (
    FinanceConfig, COST_OF_EQUITY_ERP, COST_OF_EQUITY_MARKET_RETURN, COST_OF_EQUITY_ENV_VAR,
)
from src.share_insights_v1.utils.logging import (
    log_batch_analysis_start,
    log_batch_analysis_complete,
    log_api_call,
    log_api_response,
    log_error,
)

load_dotenv()


def load_llm_config():
    """Load LLM configuration from config file"""
    try:
        config_path = os.path.join(os.path.dirname(__file__), '..', 'config', 'llm_config.yaml')
        with open(config_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f)
        return config.get('llm_providers', [])
    except Exception as e:
        st.error(f"Failed to load LLM config: {e}")
        return []

def get_provider_models(providers_config, provider_name):
    """Get models for a specific provider"""
    for provider in providers_config:
        if provider['name'] == provider_name:
            return provider.get('models', [])
    return []

def analyze_watchlist_batch(watchlist, selected_analyzers=None, llm_manager=None, max_news_articles=5):
    """Analyze all stocks in watchlist with selected analyzers in parallel"""
    import uuid
    
    results = {}
    progress_bar = st.progress(0)
    status_text = st.empty()
    
    # Track batch timing
    batch_start = time.time()
    
    # Get LLM configuration from session state
    llm_provider = None
    llm_model = None
    if 'thesis_llm_provider' in st.session_state and 'thesis_llm_model' in st.session_state:
        llm_provider = st.session_state.thesis_llm_provider
        llm_model = st.session_state.thesis_llm_model
    
    # Parallel execution with balanced workers for performance and cost
    max_workers = min(len(watchlist), 4)  # Balanced for performance and cost
    
    # Log batch analysis start
    log_batch_analysis_start(
        watchlist=watchlist,
        analyzers=selected_analyzers or [],
        metadata={
            'max_workers': max_workers,
            'llm_provider': llm_provider,
            'llm_model': llm_model,
            'max_news_articles': max_news_articles
        }
    )
    status_text.text(f"Starting parallel analysis of {len(watchlist)} stocks with {max_workers} workers...")
    
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        # Submit all analysis tasks - let orchestrator generate stock_analysis_id
        future_to_ticker = {
            executor.submit(analyze_single_stock_api, ticker, selected_analyzers, llm_provider, llm_model, max_news_articles): ticker
            for ticker in watchlist
        }
        
        # Collect results as they complete
        completed = 0
        for future in as_completed(future_to_ticker):
            ticker, result = future.result()
            results[ticker] = result
            completed += 1
            
            # Update progress
            progress_bar.progress(completed / len(watchlist))
            status_text.text(f"Completed {completed}/{len(watchlist)} stocks ({ticker})")
    
    batch_end = time.time()
    total_batch_time = batch_end - batch_start
    
    # Log batch analysis complete
    successful = len([r for r in results.values() if 'error' not in r])
    failed = len(results) - successful
    
    log_batch_analysis_complete(
        stock_count=len(watchlist),
        success_count=successful,
        failed_count=failed,
        duration=total_batch_time,
        metadata={
            'max_workers': max_workers,
            'avg_time_per_stock': total_batch_time / len(watchlist) if watchlist else 0
        }
    )
    
    status_text.text(f"Parallel batch analysis complete! Total time: {total_batch_time:.2f}s")
    
    # Add batch timing to results
    batch_timing = {
        'total_batch_time': round(total_batch_time, 2),
        'stocks_analyzed': len(watchlist),
        'avg_time_per_stock': round(total_batch_time / len(watchlist), 2) if watchlist else 0,
        'parallel_workers': max_workers
    }
    
    # Store batch results in session state
    st.session_state.batch_results = results
    st.session_state.batch_timing = batch_timing
    st.session_state.batch_watchlist = watchlist
    
    # Debug: Print batch_analysis_id availability for each ticker
    print("\n🔍 DEBUG: Batch analysis ID availability:")
    for ticker, data in results.items():
        if 'error' not in data:
            batch_id = data.get('batch_analysis_id')
            print(f"  {ticker}: {batch_id if batch_id else 'MISSING'}")
        else:
            print(f"  {ticker}: ERROR - {data['error']}")
    print("")
    
    # Set flag to indicate batch just completed
    st.session_state.batch_just_completed = True
    
    # Don't call display_batch_results here - let the rerun handle it
    # display_batch_results(results, batch_timing)
    
    # Clear progress indicators before rerun
    progress_bar.empty()
    status_text.empty()

def analyze_single_stock_api(ticker, selected_analyzers=None, llm_provider=None, llm_model=None, max_news_articles=5):
    """Analyze a single stock via API - helper function for parallel execution"""
    from src.share_insights_v1.utils.logging import generate_request_id, set_request_id
    
    # Generate unique request ID for this ticker analysis
    request_id = generate_request_id()
    set_request_id(request_id)
    
    try:
        stock_start = time.time()
        
        endpoint = f"http://localhost:8000/analyze/{ticker}"
        request_data = {"ticker": ticker}
        if selected_analyzers:
            request_data["enabled_analyzers"] = selected_analyzers
        if llm_provider:
            request_data["llm_provider"] = llm_provider
        if llm_model:
            request_data["llm_model"] = llm_model
        if max_news_articles != 5:  # Only include if different from default
            request_data["max_news_articles"] = max_news_articles
        
        # Log API call with request ID
        log_api_call(
            endpoint=endpoint,
            method='POST',
            ticker=ticker,
            metadata={
                'request_id': request_id,
                'analyzers': selected_analyzers,
                'llm_provider': llm_provider,
                'llm_model': llm_model
            }
        )
        
        # Send request ID in headers for API to use
        headers = {'X-Request-ID': request_id}
        response = requests.post(endpoint, json=request_data, headers=headers)
        stock_end = time.time()
        
        if response.status_code == 200:
            # Log successful API response
            log_api_response(
                endpoint=endpoint,
                status_code=response.status_code,
                duration=stock_end - stock_start,
                success=True,
                metadata={'ticker': ticker, 'request_id': request_id}
            )
            data = response.json()
            
            # Debug: Show what API actually returned
            print(f"🔍 DEBUG: API response keys for {ticker}: {list(data.keys())}")
            
            # Debug: Check financial_metrics content
            if 'financial_metrics' in data:
                fm = data['financial_metrics']
                print(f"🔍 DEBUG: financial_metrics keys: {list(fm.keys()) if fm else 'None'}")
                print(f"🔍 DEBUG: trailing_eps={fm.get('trailing_eps')} (type: {type(fm.get('trailing_eps'))}), forward_eps={fm.get('forward_eps')} (type: {type(fm.get('forward_eps'))}), shares_outstanding={fm.get('shares_outstanding')} (type: {type(fm.get('shares_outstanding'))}), float_shares={fm.get('float_shares')} (type: {type(fm.get('float_shares'))})")  
            else:
                print(f"⚠️ WARNING: No financial_metrics in API response for {ticker}")
            
            data['dashboard_timing'] = {
                'total_request_time': round(stock_end - stock_start, 2),
                'orchestrator_time': data.get('execution_time_seconds', 0),
                'analyses_count': data.get('analyses_count', 0)
            }
            # Ensure batch_analysis_id is available for thesis linking
            if 'batch_analysis_id' not in data:
                print(f"⚠️ WARNING: No batch_analysis_id returned for {ticker} (request_id: {request_id})")
            else:
                print(f"✅ DEBUG: batch_analysis_id found for {ticker}: {data['batch_analysis_id']} (request_id: {request_id})")
            return ticker, data
        else:
            # Log failed API response
            log_api_response(
                endpoint=endpoint,
                status_code=response.status_code,
                duration=stock_end - stock_start,
                success=False,
                error=response.text,
                metadata={'ticker': ticker, 'request_id': request_id}
            )
            return ticker, {"error": response.text}
    except Exception as e:
        # Log error
        log_error(
            error_type='API_CALL_EXCEPTION',
            error_message=str(e),
            page='thesis_generation',
            metadata={'ticker': ticker, 'endpoint': endpoint, 'request_id': request_id if 'request_id' in locals() else 'unknown'}
        )
        return ticker, {"error": str(e)}

_DCF_SCENARIO_LABELS = {
    'base_case': 'Base Case',
    'bull_high_growth': 'Bull (High Growth)',
    'bear': 'Bear',
    'rate_shock_100bps': 'Rate Shock (+100bps)',
    # Only one of these two appears: whichever formula the Base Case isn't using
    'coe_market_return': 'Market Return Formula',
    'coe_equity_risk_premium': 'Fixed Premium Formula',
    'forward_guidance': 'Forward Guidance',
    'custom': 'Custom',
}

_DCF_SCENARIO_ORDER = ['base_case', 'bull_high_growth', 'bear', 'rate_shock_100bps',
                       'coe_market_return', 'coe_equity_risk_premium', 'forward_guidance', 'custom']

_COE_METHOD_NAMES = {
    COST_OF_EQUITY_ERP: 'fixed equity risk premium formula',
    COST_OF_EQUITY_MARKET_RETURN: 'market return formula',
}

def _format_cost_of_equity(dc):
    """'10.82% (4.93% + 1.07 × 5.50%)' from a scenario's dcf_calculations;
    older results without the breakdown show just the rate."""
    cost_equity = dc.get('cost_equity')
    if cost_equity is None:
        return 'N/A'
    rf, beta, premium = dc.get('risk_free_rate'), dc.get('beta'), dc.get('equity_risk_premium')
    if None in (rf, beta, premium):
        return f"{cost_equity:.2%}"
    return f"{cost_equity:.2%} ({rf:.2%} + {beta:.2f} × {premium:.2%})"

def display_dcf_details(data, ticker=None):
    """Display DCF analysis details: a scenario comparison table (Base Case plus the
    automatic Bull/Bear/Rate-Shock scenarios, and a Custom scenario if the user has
    run one), the Base Case worked step by step, and a form to run a custom scenario."""
    scenarios = dict(data.get('scenarios', {}))

    if ticker:
        custom_result = st.session_state.get('dcf_custom_scenarios', {}).get(ticker)
        if custom_result:
            scenarios['custom'] = custom_result

    if scenarios:
        st.markdown("### 🎯 Scenario Comparison")
        rows = []
        for key in _DCF_SCENARIO_ORDER:
            s = scenarios.get(key)
            if not s:
                continue
            label = _DCF_SCENARIO_LABELS.get(key, key)
            if 'error' in s:
                rows.append({'Scenario': label, 'Predicted Price': 'N/A', 'Upside/Downside': 'N/A',
                             'Recommendation': f"Error: {s['error']}", 'Confidence': 'N/A',
                             'Cost of Equity': 'N/A', 'Terminal Value Ratio': 'N/A'})
                continue
            dc = s.get('dcf_calculations', {})
            terminal_ratio = dc.get('terminal_ratio')
            rows.append({
                'Scenario': label,
                'Predicted Price': f"${s.get('predicted_price', 0) or 0:.2f}",
                'Upside/Downside': f"{s.get('upside_downside_pct', 0) or 0:+.1f}%",
                'Recommendation': s.get('recommendation', 'N/A'),
                'Confidence': s.get('confidence', 'N/A'),
                'Cost of Equity': _format_cost_of_equity(dc),
                'Terminal Value Ratio': f"{terminal_ratio:.0%}" if terminal_ratio is not None else 'N/A',
            })
        if rows:
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
            base_dc = scenarios.get('base_case', {}).get('dcf_calculations', {})
            if base_dc.get('valuation_model') == 'residual_income':
                st.caption(
                    "Valued with a residual income model, as for banks, insurers and lenders: "
                    f"book value ({base_dc['book_value_per_share']:.2f}/share) plus the present value of "
                    f"returns above the cost of equity. Recent ROE {base_dc['roe_recent']:.1%} "
                    f"({base_dc['roe_years']} yr avg) fades to {base_dc['long_run_roe']:.1%} over "
                    f"{len(base_dc.get('projection', []))} years; payout (dividends + buybacks) {base_dc['payout_ratio']:.0%}. Bull keeps today's excess "
                    "return in full; Bear cuts ROE by 2 points and fades it to the cost of equity. "
                    "Growth, EV/EBITDA and terminal-value-cap inputs in the custom scenario don't apply."
                )
            base_method = base_dc.get('cost_of_equity_method')
            if base_method:
                rf_source = base_dc.get('risk_free_rate_source')
                rf_note = f" Risk-free rate: {rf_source}." if rf_source else ""
                st.caption(
                    f"Base Case cost of equity uses the {_COE_METHOD_NAMES.get(base_method, base_method)} "
                    f"(set by {COST_OF_EQUITY_ENV_VAR}). Fixed premium: risk-free rate + beta × premium. "
                    f"Market return: risk-free rate + beta × (market return − risk-free rate).{rf_note}"
                )

    forward_guidance_scenario = scenarios.get('forward_guidance', {})
    fg = forward_guidance_scenario.get('dcf_calculations', {}).get('forward_guidance', {})
    if fg:
        st.markdown("### 📡 Analyst Forward Guidance")
        st.caption("Next-year (+1y) consensus estimates used by the Forward Guidance scenario. "
                   "Revenue growth is used as the FCF growth proxy, EPS growth as the EBITDA "
                   "growth proxy - yfinance has no direct forward FCF/EBITDA estimate.")
        fg_col1, fg_col2, fg_col3 = st.columns(3)
        with fg_col1:
            eps_growth = fg.get('eps_growth_next_year')
            st.metric("EPS Growth (Next Year)", f"{eps_growth:+.1%}" if eps_growth is not None else "N/A")
            eps_est = fg.get('eps_estimate_next_year')
            st.metric("EPS Estimate (Next Year)", f"${eps_est:.2f}" if eps_est is not None else "N/A")
        with fg_col2:
            rev_growth = fg.get('revenue_growth_next_year')
            st.metric("Revenue Growth (Next Year)", f"{rev_growth:+.1%}" if rev_growth is not None else "N/A")
            rev_est = fg.get('revenue_estimate_next_year')
            st.metric("Revenue Estimate (Next Year)", f"${rev_est/1e9:.2f}B" if rev_est is not None else "N/A")
        with fg_col3:
            eps_analysts = fg.get('eps_analysts_count')
            rev_analysts = fg.get('revenue_analysts_count')
            st.metric("Analysts (EPS / Revenue)",
                     f"{eps_analysts if eps_analysts is not None else 'N/A'} / {rev_analysts if rev_analysts is not None else 'N/A'}")
            ltg = fg.get('long_term_growth_estimate')
            if ltg is not None:
                st.metric("Long-Term Growth Estimate", f"{ltg:+.1%}")
        if (fg.get('eps_analysts_count') is not None and fg['eps_analysts_count'] < 2) or \
           (fg.get('revenue_analysts_count') is not None and fg['revenue_analysts_count'] < 2):
            st.caption("⚠️ Thin analyst coverage on at least one estimate - the Forward Guidance "
                      "scenario falls back to historical CAGR for that metric rather than using it.")

    with st.expander("Base Case Workings"):
        render_dcf_workings(data)

    if ticker:
        display_dcf_custom_scenario_form(ticker, data.get('dcf_calculations', {}))

def render_dcf_workings(data):
    """The Base Case worked step by step, each result following from the
    numbers above it, so it can be checked by hand."""
    sections = build_workings(data)
    if not sections:
        st.info("No DCF calculation details available")
        return
    st.caption(settings_line(data))
    for section in sections:
        st.markdown(f"**{section.title}**")
        if section.rows:
            st.markdown(to_markdown([list(r) for r in section.rows], ['Step', 'Calculation', 'Result'],
                                    right_aligned=(2,)))
        if section.table:
            cols = section.table['columns']
            st.markdown(to_markdown(section.table['rows'], cols, right_aligned=tuple(range(1, len(cols)))))
        if section.note:
            st.caption(section.note.replace('$', '\\$'))

def custom_risk_free_override(entered_pct, base_rate):
    """The risk_free_rate_override to send for the rate entered in the form
    (in %), or None when it still equals the Base Case rate - leaving the
    field untouched keeps the Base Case behaviour, including the floor."""
    if base_rate is not None and abs(entered_pct - base_rate * 100) < 0.005:
        return None
    return entered_pct / 100


def display_dcf_custom_scenario_form(ticker, base_dc=None):
    """Let the user tweak DCF assumptions and run a one-off scenario against just
    the DCF analyzer (fast - no other analyzers, no LLM calls, no DB writes).

    The cost-of-equity formula choice and its input live outside the form so
    changing the formula swaps which input shows straight away - nothing
    inside a form reruns until submit. Everything else, the risk-free rate
    included, stays inside the form so adjusting it doesn't trigger a rerun
    on every keystroke/spinner click. The risk-free rate is always editable
    and starts at the rate the Base Case used (base_dc is its
    dcf_calculations); a changed rate is used as entered.
    """
    st.markdown("### 🛠️ Custom Scenario")

    defaults = FinanceConfig()
    base_dc = base_dc or {}
    base_rf = base_dc.get('risk_free_rate')
    rf_source = base_dc.get('risk_free_rate_source')
    method_labels = {
        COST_OF_EQUITY_ERP: "Fixed equity risk premium",
        COST_OF_EQUITY_MARKET_RETURN: "Expected market return",
    }
    coe_col1, coe_col2 = st.columns(2)
    with coe_col1:
        coe_method = st.radio(
            "Cost of equity formula", options=list(method_labels),
            format_func=method_labels.get,
            index=list(method_labels).index(defaults.cost_of_equity_method),
            key=f"dcf_custom_coe_method_{ticker}",
            help=(
                "Fixed premium: risk-free rate + beta × premium. The live risk-free rate is "
                f"floored at {defaults.risk_free_rate_floor:.1%}.\n\n"
                "Market return: risk-free rate + beta × (market return − risk-free rate). "
                "The premium shrinks as rates rise, and for beta above 1 a higher "
                "risk-free rate lowers the cost of equity."
            ),
        )
    with coe_col2:
        if coe_method == COST_OF_EQUITY_MARKET_RETURN:
            custom_coe_input = st.number_input(
                "Expected Market Return (%)", min_value=0.0, max_value=25.0,
                value=defaults.market_return * 100, step=0.1,
                key=f"dcf_custom_market_return_{ticker}"
            )
        else:
            custom_coe_input = st.number_input(
                "Equity Risk Premium (%)", min_value=0.0, max_value=15.0,
                value=defaults.equity_risk_premium * 100, step=0.1,
                key=f"dcf_custom_erp_{ticker}"
            )

    if base_rf is not None:
        rf_help = (f"Starts at the Base Case rate ({base_rf:.2%}"
                   + (f", {rf_source}" if rf_source else "") + "). "
                   "A changed rate is used as entered, without the "
                   f"{defaults.risk_free_rate_floor:.1%} floor.")
    else:
        rf_help = ("A changed rate is used as entered, without the "
                   f"{defaults.risk_free_rate_floor:.1%} floor.")
    rf_start = round((base_rf if base_rf is not None else defaults.risk_free_rate) * 100, 2)

    with st.form(key=f"dcf_custom_form_{ticker}"):
        custom_rf = st.number_input(
            "Risk-Free Rate (%)", min_value=0.0, max_value=15.0, value=rf_start,
            step=0.05, format="%.2f", key=f"dcf_custom_rf_{ticker}", help=rf_help
        )
        col1, col2 = st.columns(2)
        with col1:
            custom_max_cagr = st.number_input(
                "Max CAGR Threshold (%)", min_value=0.0, max_value=None, value=15.0, step=1.0,
                key=f"dcf_custom_cagr_{ticker}",
                help="No upper limit - this is for exploring scenarios, including deliberately extreme ones."
            )
            custom_terminal_growth = st.number_input(
                "Terminal Growth (%)", min_value=0.0, max_value=10.0, value=2.5, step=0.1,
                key=f"dcf_custom_tg_{ticker}"
            )
        with col2:
            custom_terminal_ratio = st.number_input(
                "Terminal Value Ratio Cap (%)", min_value=10.0, max_value=100.0, value=100.0, step=5.0,
                key=f"dcf_custom_tr_{ticker}",
                help="Caps how much of the valuation can come from terminal value. 100% = disabled (Base Case default)."
            )
            custom_ev_ebitda = st.number_input(
                "EV/EBITDA Exit Multiple", min_value=1.0, max_value=50.0, value=12.0, step=0.5,
                key=f"dcf_custom_ev_{ticker}"
            )

        submitted = st.form_submit_button("Run Custom Scenario")

    if submitted:
        overrides = {
            "max_cagr_threshold": custom_max_cagr / 100,
            "default_terminal_growth": custom_terminal_growth / 100,
            "max_terminal_value_ratio": (custom_terminal_ratio / 100) if custom_terminal_ratio < 100 else None,
            "default_ev_ebitda_multiple": custom_ev_ebitda,
            "risk_free_rate_override": custom_risk_free_override(custom_rf, base_rf),
            "cost_of_equity_method": coe_method,
        }
        if coe_method == COST_OF_EQUITY_MARKET_RETURN:
            overrides["market_return"] = custom_coe_input / 100
        else:
            overrides["equity_risk_premium"] = custom_coe_input / 100
        with st.spinner("Running custom DCF scenario..."):
            try:
                endpoint = f"http://localhost:8000/analyze/{ticker}/dcf-scenario"
                response = requests.post(endpoint, json=overrides)
                if response.status_code == 200:
                    if 'dcf_custom_scenarios' not in st.session_state:
                        st.session_state.dcf_custom_scenarios = {}
                    st.session_state.dcf_custom_scenarios[ticker] = response.json()['scenario']
                    st.success("Custom scenario computed")
                    st.rerun()
                else:
                    st.error(f"Custom scenario failed: {response.text}")
            except Exception as e:
                st.error(f"Error connecting to API: {str(e)}")

def display_ai_insights_details(data):
    """Display AI insights details"""
    st.markdown("### 🤖 AI Assessment")

    ai_insights = data.get('ai_insights', {})
    revenue_trends = data.get('revenue_trends', {})

    if ai_insights:
        ai_html = ""

        # Investment thesis - the narrative synthesis, shown first since it's the
        # actual reasoning (the old version only showed single-word categorical
        # labels here: Market Position/Growth Prospects/Competitive Advantage/
        # Management Quality - all removed, they duplicated dedicated analyzers
        # elsewhere and never explained *why*).
        thesis = ai_insights.get('investment_thesis')
        if thesis:
            ai_html += '<div style="margin-bottom: 20px; padding: 15px; border-left: 3px solid #17a2b8; background: #f8f9fa;">'
            ai_html += '<h6 style="margin: 0 0 8px 0; color: #17a2b8;">Investment Thesis</h6>'
            ai_html += f'<p style="margin: 3px 0; font-size: 0.9em; color: #000;">{thesis}</p>'
            stance = ai_insights.get('qualitative_stance', 'N/A')
            conviction = ai_insights.get('conviction', 'N/A')
            ai_html += f'<p style="margin: 8px 0 0 0; font-size: 0.85em; color: #555;">Stance: <strong>{stance}</strong> &nbsp;|&nbsp; Conviction: <strong>{conviction}</strong></p>'
            ai_html += '</div>'

        # Key strengths
        strengths = ai_insights.get('key_strengths', [])
        if strengths:
            ai_html += '<div style="margin-bottom: 20px; padding: 15px; border-left: 3px solid #28a745; background: #f8f9fa;">'
            ai_html += '<h6 style="margin: 0 0 8px 0; color: #28a745;">Key Strengths</h6>'
            for strength in strengths:
                ai_html += f'<p style="margin: 3px 0; font-size: 0.9em; color: #000;">• {strength}</p>'
            ai_html += '</div>'

        # Key risks
        risks = ai_insights.get('key_risks', [])
        if risks:
            ai_html += '<div style="margin-bottom: 20px; padding: 15px; border-left: 3px solid #dc3545; background: #f8f9fa;">'
            ai_html += '<h6 style="margin: 0 0 8px 0; color: #dc3545;">Key Risks</h6>'
            for risk in risks:
                ai_html += f'<p style="margin: 3px 0; font-size: 0.9em; color: #000;">• {risk}</p>'
            ai_html += '</div>'

        # Revenue trend commentary
        trend_commentary = revenue_trends.get('trend_commentary')
        if trend_commentary:
            ai_html += '<div style="margin-bottom: 20px; padding: 15px; border-left: 3px solid #6c757d; background: #f8f9fa;">'
            ai_html += f'<h6 style="margin: 0 0 8px 0; color: #6c757d;">Revenue Trend: {revenue_trends.get("trend_assessment", "N/A")}</h6>'
            ai_html += f'<p style="margin: 3px 0; font-size: 0.9em; color: #000;">{trend_commentary}</p>'
            ai_html += '</div>'

        st.markdown(f'<div style="max-height: 500px; overflow-y: auto; padding: 10px; border: 1px solid #ddd; border-radius: 5px; background: #fff;">{ai_html}</div>', unsafe_allow_html=True)
    else:
        st.info("No AI insights available")

def display_news_details(data):
    """Display news sentiment details"""
    st.markdown("### 📰 News Analysis")
    
    col1, col2, col3 = st.columns(3)
    with col1:
        st.metric("Sentiment Score", f"{data.get('overall_sentiment_score', 0):.2f}")
    with col2:
        st.metric("Articles Analyzed", data.get('news_count', 0))
    with col3:
        st.metric("Recommendation", data.get('recommendation', 'N/A'))
    
    recent_news = data.get('recent_news', [])
    if recent_news:
        st.markdown("### 📰 Recent Articles")
        news_html = ""
        for i, article in enumerate(recent_news[:5], 1):
            news_html += f"""<div style="margin-bottom: 20px; padding: 15px; border-left: 3px solid #007acc; background: #f8f9fa;">
                <h6 style="margin: 0 0 8px 0; color: #007acc;">Article {i}: {article.get('title', 'No title')}</h6>
                <p style="margin: 5px 0; font-size: 0.9em; color: #000;"><strong>Source:</strong> {article.get('source', 'Unknown')} | <strong>Date:</strong> {article.get('date', 'N/A')} | <strong>Sentiment:</strong> {article.get('sentiment_score', 0):.2f}</p>
                {f'<p style="margin: 5px 0; font-size: 0.85em; color: #000;"><a href="{article["url"]}" target="_blank" style="color: #007acc;">🔗 Read Article</a></p>' if article.get('url') else ''}
                {f'<p style="margin: 8px 0; font-size: 0.9em; color: #000;">{article["summary"][:200]}...</p>' if article.get('summary') else ''}
            """
            enhanced_facts = article.get('enhanced_facts')
            if enhanced_facts and any(enhanced_facts.values()):
                news_html += '<div style="background: #e8f4fd; padding: 10px; margin: 8px 0; border-radius: 5px;"><p style="margin: 0 0 5px 0; font-weight: bold; color: #0066cc;">🎯 Key Facts:</p>'
                if enhanced_facts.get('lead_fact'):
                    news_html += f'<p style="margin: 3px 0; font-size: 0.9em; color: #000;">• {enhanced_facts["lead_fact"]}</p>'
                if enhanced_facts.get('quantitative_evidence'):
                    news_html += f'<p style="margin: 3px 0; font-size: 0.9em; color: #000;">• {enhanced_facts["quantitative_evidence"]}</p>'
                if enhanced_facts.get('verbatim_quote'):
                    news_html += f'<p style="margin: 3px 0; font-size: 0.9em; font-style: italic; color: #000;">• "{enhanced_facts["verbatim_quote"]}"</p>'
                news_html += '</div>'
            news_html += '</div>'
        
        st.markdown(f'<div style="max-height: 500px; overflow-y: auto; padding: 10px; border: 1px solid #ddd; border-radius: 5px; background: #fff;">{news_html}</div>', unsafe_allow_html=True)

def display_analyst_consensus_details(data):
    """Display analyst consensus details"""
    st.markdown("### 👥 Analyst Ratings")
    
    col1, col2, col3, col4 = st.columns(4)
    with col1:
        st.metric("Consensus Target", f"${data.get('predicted_price', 0) or 0:.2f}")
    with col2:
        st.metric("High Target", f"${data.get('target_high', 0) or 0:.2f}")
    with col3:
        st.metric("Low Target", f"${data.get('target_low', 0) or 0:.2f}")
    with col4:
        st.metric("Latest Rating", data.get('latest_rating_date', 'N/A'))
    
    st.write(f"**Number of Analysts:** {data.get('num_analysts', 0)}")
    
    # Recent ratings table
    recent_ratings = data.get('recent_ratings', [])
    if recent_ratings:
        st.markdown("### 📋 Recent Analyst Actions")
        ratings_data = []
        for r in recent_ratings:
            target_str = f"${r['current_price_target']:.2f}" if r.get('current_price_target') else 'N/A'
            prior_str = f"${r['prior_price_target']:.2f}" if r.get('prior_price_target') else 'N/A'
            ratings_data.append({
                'Date': r.get('date', 'N/A'),
                'Firm': r.get('firm', 'N/A'),
                'Action': r.get('action', 'N/A'),
                'Rating': r.get('to_grade', 'N/A'),
                'PT Action': r.get('price_target_action', 'N/A'),
                'Target': target_str,
                'Prior Target': prior_str
            })
        st.dataframe(pd.DataFrame(ratings_data), use_container_width=True, hide_index=True)

def analyze_single_stock(ticker, selected_analyzers=None, llm_manager=None, max_news_articles=5):
    """Analyze a single stock with selected analyzers"""
    with st.spinner(f"Analyzing {ticker}..."):
        try:
            # Measure analysis time
            analysis_start = time.time()
            
            endpoint = f"http://localhost:8000/analyze/{ticker}"
            
            # Prepare request data with selected analyzers
            request_data = {"ticker": ticker}
            if selected_analyzers:
                request_data["enabled_analyzers"] = selected_analyzers
            if max_news_articles != 5:  # Only include if different from default
                request_data["max_news_articles"] = max_news_articles
            
            response = requests.post(endpoint, json=request_data)
            analysis_end = time.time()
            total_request_time = analysis_end - analysis_start
            
            if response.status_code == 200:
                data = response.json()
                
                # Add timing info to data
                data['dashboard_timing'] = {
                    'total_request_time': round(total_request_time, 2),
                    'orchestrator_time': data.get('execution_time_seconds', 0),
                    'analyses_count': data.get('analyses_count', 0)
                }
                
                # Add timestamp for thesis generation verification
                data['timestamp'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                
                st.success(f"Analysis completed in {total_request_time:.2f}s!")
                
                # Store analysis data for thesis generation
                st.session_state.thesis_analysis_data = data
                st.session_state.thesis_ticker = ticker
                
            else:
                st.error(f"Failed to analyze {ticker}: {response.text}")
        except Exception as e:
            st.error(f"Error connecting to API: {str(e)}")

def get_current_price(ticker):
    """Get current stock price from the data provider"""
    return get_data_provider().get_current_price(ticker)

def generate_investment_thesis(ticker, analysis_data, thesis_type, llm_manager=None, show_prompt=False, return_response=False, previous_output=""):
    """Generate investment thesis based on analysis data"""
    print(f"[GEN-INV-THESIS]: Return Response: {return_response}")
    with st.spinner(f"Generating {thesis_type.lower()} thesis for {ticker}..."):
        try:
            # Extract key data points
            final_rec = analysis_data.get('final_recommendation', {})
            analyses = analysis_data.get('analyses', {})
            
            # Build enhanced thesis components
            thesis_components = extract_enhanced_thesis_components(ticker, analysis_data, analyses)
            
            # Generate thesis with unified LLM enhancement
            thesis, prompt_used = generate_unified_thesis(ticker, thesis_components, thesis_type, llm_manager, return_prompt=True, previous_output=previous_output)
            
            # Display prompt if requested
            if show_prompt and prompt_used:
                display_prompt_used(prompt_used)
            
            # Always display the generated thesis
            display_generated_thesis(ticker, thesis, thesis_type)
            
            # Return response if requested (for storage in blind test workflow)
            print(f"[GEN-INV-THESIS]: Return Response: {return_response}")
            # print(f"[GEN-INV-THESIS]: Thesis: {thesis}")
            if return_response:
                return thesis
            
        except Exception as e:
            st.error(f"Error generating thesis: {str(e)}")
            if return_response:
                return None

def extract_enhanced_thesis_components(ticker, analysis_data, analyses):
    """Extract enhanced thesis components with cross-method analysis"""
    
    # Get base components
    components = extract_thesis_components(ticker, analysis_data, analyses)
    
    # Add analyses to components for use in thesis generation
    components['analyses'] = analyses
    
    # Add financial metrics from analysis_data
    components['financial_metrics'] = analysis_data.get('financial_metrics', {})
    
    # Extract and calculate financial performance data
    components['financial_performance'] = extract_financial_performance_data(ticker, components['financial_metrics'])
    
    # Add industry analysis data
    if 'industry_analysis' in analyses:
        industry_data = analyses['industry_analysis']
        components['industry_analysis'] = {
            'industry_outlook': industry_data.get('industry_outlook', 'Neutral'),
            'competitive_position': industry_data.get('competitive_position', 'Average'),
            'market_catalysts': industry_data.get('market_catalysts', []),
            'porters_five_forces': industry_data.get('porters_five_forces', {}),
            'regulatory_risk': industry_data.get('regulatory_risk', 'Medium'),
            'esg_score': industry_data.get('esg_score', 5.0),
            'industry_insights': industry_data.get('industry_insights', {}),
            'competitive_analysis': industry_data.get('competitive_analysis', {})
        }
        
        # Extract industry-specific strengths and risks
        industry_insights = industry_data.get('industry_insights', {})
        components['strengths'].extend(industry_insights.get('growth_drivers', [])[:3])
        components['risks'].extend(industry_insights.get('headwinds', [])[:3])
        
        # Add competitive advantages from industry analysis
        comp_analysis = industry_data.get('competitive_analysis', {})
        components['strengths'].extend(comp_analysis.get('competitive_advantages', [])[:2])
        components['risks'].extend(comp_analysis.get('competitive_disadvantages', [])[:2])
    
    # Add cross-method valuation analysis
    components['cross_method_analysis'] = reconcile_valuation_methods(components['valuation_methods'])
    
    # Extract catalysts with timeframes
    components['key_catalysts'] = extract_catalysts_with_timeframes(analyses)
    
    # Generate investment narrative
    components['investment_narrative'] = generate_investment_narrative(analyses, components)
    
    return components

def extract_financial_performance_data(ticker, financial_metrics):
    """Extract and calculate financial performance metrics and growth rates"""
    
    performance_data = {
        'current_metrics': {},
        'growth_analysis': {},
        'profitability_trends': {},
        'financial_health': {}
    }
    
    # Current market metrics
    performance_data['current_metrics'] = {
        'current_price': financial_metrics.get('current_price', 0),
        'market_cap': financial_metrics.get('market_cap', 0),
        'pe_ratio': financial_metrics.get('pe_ratio', 0),
        'ps_ratio': financial_metrics.get('ps_ratio', 0),
        'pb_ratio': financial_metrics.get('pb_ratio', 0),
        'enterprise_value': financial_metrics.get('enterprise_value', 0)
    }
    
    # Growth metrics
    performance_data['growth_analysis'] = {
        'revenue_growth': financial_metrics.get('yearly_revenue_growth', 0),
        'earnings_growth': financial_metrics.get('earnings_growth', 0),
        'revenue_growth_quarterly': financial_metrics.get('revenue_growth', 0),
        'total_revenue': financial_metrics.get('total_revenue', 0)
    }
    
    # Profitability metrics
    performance_data['profitability_trends'] = {
        'roe': financial_metrics.get('roe', 0),
        'roa': financial_metrics.get('roa', 0),
        'gross_margin': financial_metrics.get('gross_margin', 0),
        'operating_margin': financial_metrics.get('operating_margin', 0),
        'net_margin': financial_metrics.get('net_margin', 0)
    }
    
    # Financial health metrics
    performance_data['financial_health'] = {
        'debt_to_equity': financial_metrics.get('debt_to_equity', 0),
        'current_ratio': financial_metrics.get('current_ratio', 0),
        'quick_ratio': financial_metrics.get('quick_ratio', 0),
        'cash_per_share': financial_metrics.get('cash_per_share', 0),
        'free_cash_flow': financial_metrics.get('free_cash_flow', 0)
    }
    
    # Get historical financial data for growth calculations
    try:
        # First try to use existing revenue trend data if available
        revenue_data_statements = financial_metrics.get('revenue_data_statements')
        
        if revenue_data_statements and isinstance(revenue_data_statements, dict):
            # Use existing financial statements data from Yahoo provider
            income_stmt = revenue_data_statements.get('annual_income_stmt')
            cashflow = revenue_data_statements.get('cashflow')
        else:
            statements = get_data_provider().get_annual_statements(ticker)
            income_stmt = statements['income_statement']
            cashflow = statements['cashflow']
        
        if not income_stmt.empty and len(income_stmt.columns) >= 2:
            # Calculate revenue growth from historical data
            latest_revenue = income_stmt.loc['Total Revenue', income_stmt.columns[0]] if 'Total Revenue' in income_stmt.index else 0
            previous_revenue = income_stmt.loc['Total Revenue', income_stmt.columns[1]] if 'Total Revenue' in income_stmt.index else 0
            
            if previous_revenue and previous_revenue != 0:
                historical_revenue_growth = ((latest_revenue - previous_revenue) / previous_revenue) * 100
                performance_data['growth_analysis']['historical_revenue_growth'] = historical_revenue_growth
            
            # Calculate net income growth
            latest_net_income = income_stmt.loc['Net Income', income_stmt.columns[0]] if 'Net Income' in income_stmt.index else 0
            previous_net_income = income_stmt.loc['Net Income', income_stmt.columns[1]] if 'Net Income' in income_stmt.index else 0
            
            if previous_net_income and previous_net_income != 0:
                net_income_growth = ((latest_net_income - previous_net_income) / previous_net_income) * 100
                performance_data['growth_analysis']['net_income_growth'] = net_income_growth
        
        if not cashflow.empty and len(cashflow.columns) >= 2:
            # Calculate cash flow growth
            latest_operating_cf = 0
            previous_operating_cf = 0
            
            if 'Operating Cash Flow' in cashflow.index:
                latest_operating_cf = cashflow.loc['Operating Cash Flow', cashflow.columns[0]]
                previous_operating_cf = cashflow.loc['Operating Cash Flow', cashflow.columns[1]] if len(cashflow.columns) > 1 else 0
            elif 'Cash Flowsfromusedin Operating Activities Direct' in cashflow.index:
                latest_operating_cf = cashflow.loc['Cash Flowsfromusedin Operating Activities Direct', cashflow.columns[0]]
                previous_operating_cf = cashflow.loc['Cash Flowsfromusedin Operating Activities Direct', cashflow.columns[1]] if len(cashflow.columns) > 1 else 0
            
            if previous_operating_cf and previous_operating_cf != 0:
                operating_cf_growth = ((latest_operating_cf - previous_operating_cf) / previous_operating_cf) * 100
                performance_data['growth_analysis']['operating_cf_growth'] = operating_cf_growth
    
    except Exception as e:
        # If yfinance data unavailable, use existing metrics
        pass
    
    return performance_data

def reconcile_valuation_methods(valuation_methods):
    """Analyze discrepancies between valuation methods"""
    
    targets = [v.get('target_price', 0) for v in valuation_methods.values() if v.get('target_price', 0) > 0]
    if not targets:
        return {'consensus_strength': 'No Data', 'valuation_spread': 0, 'average_target': 0}
    
    avg_target = sum(targets) / len(targets)
    max_target = max(targets)
    min_target = min(targets)
    spread = ((max_target - min_target) / avg_target) * 100 if avg_target > 0 else 0
    
    # Analyze recommendation consensus
    recommendations = [v.get('recommendation', '') for v in valuation_methods.values()]
    buy_signals = sum(1 for r in recommendations if r in ['Buy', 'Strong Buy'])
    total_methods = len([r for r in recommendations if r != 'N/A'])
    
    return {
        'average_target': avg_target,
        'valuation_spread': spread,
        'consensus_strength': 'High' if spread < 20 else 'Medium' if spread < 40 else 'Low',
        'buy_consensus': buy_signals / total_methods if total_methods > 0 else 0,
        'method_agreement': f"{buy_signals}/{total_methods} methods bullish"
    }

def extract_catalysts_with_timeframes(analyses):
    """Extract growth catalysts with time horizons"""
    
    catalysts = {'short_term': [], 'medium_term': [], 'long_term': []}
    
    # Extract from AI insights
    if 'ai_insights' in analyses:
        ai_data = analyses['ai_insights'].get('ai_insights', {})
        catalysts['medium_term'].extend(ai_data.get('growth_drivers', []))
        catalysts['long_term'].append(ai_data.get('competitive_advantage', 'N/A'))
    
    # Extract from news sentiment
    if 'news_sentiment' in analyses:
        news_data = analyses['news_sentiment']
        catalysts['short_term'].extend(news_data.get('key_developments', [])[:3])
    
    return catalysts

def generate_investment_narrative(analyses, components):
    """Generate investment narrative from analysis data"""
    
    cross_analysis = components.get('cross_method_analysis', {})
    consensus_strength = cross_analysis.get('consensus_strength', 'Medium')
    
    if consensus_strength == 'High':
        narrative = f"Strong valuation consensus across methods supports investment thesis."
    elif consensus_strength == 'Medium':
        narrative = f"Moderate valuation agreement suggests balanced risk-reward profile."
    else:
        narrative = f"Valuation methods show divergence, requiring careful risk assessment."
    
    # Add sentiment context
    sentiment = components.get('market_sentiment', {}).get('sentiment_rating', 'Neutral')
    narrative += f" Market sentiment is {sentiment.lower()}, providing additional context for timing."
    
    return narrative

def extract_thesis_components(ticker, analysis_data, analyses):
    """Extract key components for thesis generation"""
    
    components = {
        'ticker': ticker,
        'final_recommendation': analysis_data.get('final_recommendation', {}),
        'company_type': analysis_data.get('company_type', 'Unknown'),
        'strengths': [],
        'risks': [],
        'catalysts': [],
        'valuation_methods': {},
        'financial_health': {},
        'competitive_position': {},
        'market_sentiment': {}
    }
    
    # Extract from AI Insights
    if 'ai_insights' in analyses:
        ai_data = analyses['ai_insights']
        ai_insights = ai_data.get('ai_insights', {})
        components['strengths'].extend(ai_insights.get('key_strengths', []))
        components['risks'].extend(ai_insights.get('key_risks', []))
        components['competitive_position'] = {
            'qualitative_stance': ai_insights.get('qualitative_stance', 'N/A'),
            'conviction': ai_insights.get('conviction', 'N/A'),
            'investment_thesis': ai_insights.get('investment_thesis', 'N/A')
        }
    
    # Extract from Business Model (including segment revenue data)
    if 'business_model' in analyses:
        bm_data = analyses['business_model']
        components['strengths'].extend(bm_data.get('strengths', []))
        components['risks'].extend(bm_data.get('risks', []))
        
        # Add product portfolio and competitive differentiation data
        components['product_portfolio'] = bm_data.get('product_portfolio', {})
        components['competitive_differentiation'] = bm_data.get('competitive_differentiation', {})
        
        # Extract segment revenue data from business model analyzer
        components['segment_revenue_data'] = bm_data.get('segment_revenue_data', {})
    
    # Extract valuation data
    valuation_methods = ['dcf', 'technical', 'comparable', 'analyst_consensus']
    for method in valuation_methods:
        if method in analyses:
            method_data = analyses[method]
            components['valuation_methods'][method] = {
                'recommendation': method_data.get('recommendation', 'N/A'),
                'target_price': method_data.get('predicted_price', 0),
                'confidence': method_data.get('confidence', 'N/A')
            }
    
    # Extract news sentiment
    if 'news_sentiment' in analyses:
        news_data = analyses['news_sentiment']
        components['market_sentiment'] = {
            'sentiment_score': news_data.get('overall_sentiment_score', 0),
            'sentiment_rating': news_data.get('sentiment_rating', 'Neutral'),
            'key_developments': news_data.get('key_developments', []),
            'news_count': news_data.get('news_count', 0),
            'recent_news': news_data.get('recent_news', [])  # Add recent_news with URLs
        }
    
    return components

def prepare_standardized_prompt_data(ticker, components, analyses, financial_metrics, target_price, current_price_str, dcf_calculation_details, startup_calculation_details):
    """Prepare standardized prompt data for all thesis types"""
    
    # Ensure market_sentiment is never None
    if not components.get('market_sentiment'):
        components['market_sentiment'] = {}
    
    # Get cross-analysis data
    cross_analysis = components.get('cross_method_analysis', {})
    
    # Extract financial performance data
    financial_perf = components.get('financial_performance', {})
    growth_analysis = financial_perf.get('growth_analysis', {})
    
    # Calculate segment info
    segment_data = components.get('segment_revenue_data', {})
    segment_info = ""
    if segment_data and segment_data.get('primary_segments'):
        try:
            segments = segment_data['primary_segments']
            segment_breakdown = ", ".join([f"{seg['segment_name']}: {seg['revenue_percentage']:.1f}% ({seg['growth_trend']})" for seg in segments[:3]])
            segment_info = f"\n- Revenue segments: {segment_breakdown}"
            segment_info += f"\n- Largest segment: {segment_data.get('largest_segment', 'N/A')}"
            segment_info += f"\n- Fastest growing: {segment_data.get('fastest_growing_segment', 'N/A')}"
            segment_info += f"\n- Diversification: {segment_data.get('revenue_diversification', 'Medium')}"
        except (ValueError, TypeError, KeyError):
            segment_info = "\n- Segment data: Formatting error"
    
    # Extract analyst consensus data
    analyst_data = analyses.get('analyst_consensus', {}) if analyses else {}
    analyst_consensus_target = f"${analyst_data.get('predicted_price', 0) or 0:.2f}"
    analyst_target_high = f"${analyst_data.get('target_high', 0) or 0:.2f}"
    analyst_target_low = f"${analyst_data.get('target_low', 0) or 0:.2f}"
    analyst_target_mean = analyst_data.get('target_price', 0) or 0
    target_median_price = analyst_data.get('target_median_price', 0) or 0
    analyst_count = analyst_data.get('analyst_count', 0) or 0
    
    # Forward-looking metrics
    forward_pe = analyst_data.get('forward_pe', 0) or financial_metrics.get('forward_pe', 0) or 0
    current_year_eps = analyst_data.get('current_year_eps', 0) or 0
    next_year_eps = analyst_data.get('next_year_eps', 0) or 0
    next_quarter_eps = analyst_data.get('next_quarter_eps', 0) or 0
    long_term_growth_rate = analyst_data.get('long_term_growth_rate', 0) or 0
    earnings_quarterly_growth = analyst_data.get('earnings_quarterly_growth', 0) or financial_metrics.get('earnings_quarterly_growth', 0) or 0
    eps_revisions_up = analyst_data.get('eps_revisions_up', 0) or 0
    eps_revisions_down = analyst_data.get('eps_revisions_down', 0) or 0
    earnings_surprise = analyst_data.get('earnings_surprise', 0) or 0
    earnings_surprise_pct = analyst_data.get('earnings_surprise_pct', 0) or 0
    earnings_date = analyst_data.get('earnings_date', 'N/A') or 'N/A'
    forward_dividend_rate = analyst_data.get('forward_dividend_rate', 0) or financial_metrics.get('dividend_rate', 0) or 0
    forward_dividend_yield = analyst_data.get('forward_dividend_yield', 0) or financial_metrics.get('dividend_yield', 0) or 0
    
    # Helper function to format numeric values
    def fmt_num(val, default='N/A'):
        if val is None or val == 'N/A':
            return default
        if isinstance(val, (int, float)):
            return f"{val:.2f}" if isinstance(val, float) else str(val)
        return str(val)
    
    # Helper function to format large numbers with commas
    def fmt_large(val, default='0'):
        if val is None or val == 'N/A' or val == 0:
            return default
        if isinstance(val, (int, float)):
            return f"{val:,.0f}"
        return str(val)
    
    # Standardized data dictionary with proper formatting
    return {
        'ticker': ticker,
        'company_type': components.get('company_type', 'Unknown'),
        'target_price': target_price,
        'current_price_str': current_price_str,
        'analyst_consensus_target': analyst_consensus_target,
        'analyst_target_high': analyst_target_high,
        'analyst_target_low': analyst_target_low,
        'analyst_target_mean': fmt_num(analyst_target_mean),
        'target_median_price': fmt_num(target_median_price),
        'analyst_count': analyst_count,
        'forward_pe': fmt_num(forward_pe),
        'current_year_eps': fmt_num(current_year_eps),
        'next_year_eps': fmt_num(next_year_eps),
        'next_quarter_eps': fmt_num(next_quarter_eps),
        'long_term_growth_rate': fmt_num(long_term_growth_rate * 100 if isinstance(long_term_growth_rate, (int, float)) else 0),
        'earnings_quarterly_growth': fmt_num(earnings_quarterly_growth * 100 if isinstance(earnings_quarterly_growth, (int, float)) else 0),
        'eps_revisions_up': eps_revisions_up,
        'eps_revisions_down': eps_revisions_down,
        'earnings_surprise': fmt_num(earnings_surprise),
        'earnings_surprise_pct': fmt_num(earnings_surprise_pct * 100 if isinstance(earnings_surprise_pct, (int, float)) else 0),
        'earnings_date': earnings_date,
        'forward_dividend_rate': fmt_num(forward_dividend_rate),
        'forward_dividend_yield': fmt_num(forward_dividend_yield),
        'market_cap': fmt_large(financial_metrics.get('market_cap', 0)),
        'enterprise_value': fmt_large(financial_metrics.get('enterprise_value', 0)),
        'beta': fmt_num(financial_metrics.get('beta')),
        'pe_ratio': fmt_num(financial_metrics.get('pe_ratio')),
        'ps_ratio': fmt_num(financial_metrics.get('ps_ratio')),
        'pb_ratio': fmt_num(financial_metrics.get('pb_ratio')),
        'ev_ebitda_multiple': fmt_num(financial_metrics.get('ev_ebitda_multiple')),
        'gross_margin': fmt_num(financial_metrics.get('gross_margin', 0) * 100 if isinstance(financial_metrics.get('gross_margin', 0), (int, float)) else 0),
        'operating_margin': fmt_num(financial_metrics.get('operating_margin', 0) * 100 if isinstance(financial_metrics.get('operating_margin', 0), (int, float)) else 0),
        'net_margin': fmt_num(financial_metrics.get('net_margin', 0) * 100 if isinstance(financial_metrics.get('net_margin', 0), (int, float)) else 0),
        'roe': fmt_num(financial_metrics.get('roe', 0) * 100 if isinstance(financial_metrics.get('roe', 0), (int, float)) else 0),
        'roa': fmt_num(financial_metrics.get('roa', 0) * 100 if isinstance(financial_metrics.get('roa', 0), (int, float)) else 0),
        'revenue_growth': fmt_num(financial_metrics.get('revenue_growth', 0) * 100 if isinstance(financial_metrics.get('revenue_growth', 0), (int, float)) else 0),
        'earnings_growth': fmt_num(financial_metrics.get('earnings_growth', 0) * 100 if isinstance(financial_metrics.get('earnings_growth', 0), (int, float)) else 0),
        'debt_to_equity': fmt_num(financial_metrics.get('debt_to_equity')),
        'current_ratio': fmt_num(financial_metrics.get('current_ratio')),
        'quick_ratio': fmt_num(financial_metrics.get('quick_ratio')),
        'free_cash_flow': fmt_large(financial_metrics.get('free_cash_flow', 0)),
        'cash_per_share': fmt_num(financial_metrics.get('cash_per_share')),
        'book_value_per_share': fmt_num(financial_metrics.get('book_value_per_share')),
        'dividend_yield': fmt_num(financial_metrics.get('dividend_yield')),
        'payout_ratio': fmt_num(financial_metrics.get('payout_ratio')),
        'total_revenue': fmt_large(financial_metrics.get('total_revenue', 0)),
        'latest_net_income': fmt_large(financial_metrics.get('latest_net_income', 0)),
        'latest_operating_income': fmt_large(financial_metrics.get('latest_operating_income', 0)),
        'latest_gross_profit': fmt_large(financial_metrics.get('latest_gross_profit', 0)),
        'latest_operating_cf': fmt_large(financial_metrics.get('latest_operating_cf', 0)),
        'latest_capital_expenditures': fmt_large(financial_metrics.get('latest_capital_expenditures', 0)),
        'trailing_eps': fmt_num(financial_metrics.get('trailing_eps')),
        'forward_eps': fmt_num(financial_metrics.get('forward_eps')),
        'shares_outstanding': fmt_large(financial_metrics.get('shares_outstanding')),
        'float_shares': fmt_large(financial_metrics.get('float_shares')),
        'industry': financial_metrics.get('industry', 'N/A'),
        'sector': financial_metrics.get('sector', 'N/A'),
        'segment_info': segment_info,
        'net_income_growth': fmt_num(growth_analysis.get('net_income_growth', 0)),
        'operating_cf_growth': fmt_num(growth_analysis.get('operating_cf_growth', 0)),
        'dcf_calculation_details': dcf_calculation_details,
        'startup_calculation_details': startup_calculation_details,
        'average_target': cross_analysis.get('average_target', 0),
        'consensus_strength': cross_analysis.get('consensus_strength', 'Medium'),
        'method_agreement': cross_analysis.get('method_agreement', 'Mixed'),
        'strengths': ', '.join([str(s) for s in components['strengths'][:5]]),
        'risks': ', '.join([str(r) for r in components['risks'][:5]]),
        'key_developments': ', '.join([str(d) for d in components['market_sentiment'].get('key_developments', [])]),
        'sentiment_rating': components['market_sentiment'].get('sentiment_rating', 'Neutral'),
        'news_count': components['market_sentiment'].get('news_count', 0),
        'news_sources_with_urls': ', '.join([f"{article.get('source', 'Unknown')}: {article.get('title', 'No title')[:40]}... ({article.get('url', 'No URL')}) - Facts: {(article.get('enhanced_facts') or {}).get('lead_fact', 'No structured facts')}" for article in components['market_sentiment'].get('recent_news', []) if article]),
        'industry_outlook': components.get('industry_analysis', {}).get('industry_outlook', 'Neutral'),
        'competitive_position': components.get('industry_analysis', {}).get('competitive_position', 'Average'),
        'regulatory_risk': components.get('industry_analysis', {}).get('regulatory_risk', 'Medium'),
        'esg_score': components.get('industry_analysis', {}).get('esg_score', 5.0),
        'business_segments': ', '.join([seg.get('segment_name', 'N/A') if isinstance(seg, dict) else str(seg) for seg in components.get('segment_revenue_data', {}).get('primary_segments', [])]),
        'revenue_breakdown': ', '.join([f"{seg.get('segment_name', 'N/A')} ({seg.get('revenue_percentage', 0):.1f}%)" if isinstance(seg, dict) else str(seg) for seg in components.get('segment_revenue_data', {}).get('primary_segments', [])]),
        'data_source': components.get('segment_revenue_data', {}).get('data_source', 'N/A'),
        'revenue_diversification': components.get('segment_revenue_data', {}).get('revenue_diversification', 'N/A'),
        'TOTAL_REVENUE': f"${financial_metrics.get('total_revenue', 0):,.0f}" if financial_metrics.get('total_revenue') else "$0",
        'enhanced_news_facts': json.dumps([{
            'title': article.get('title', ''),
            'url': article.get('url', ''),
            'lead_fact': article.get('enhanced_facts', {}).get('lead_fact', ''),
            'quantitative_evidence': article.get('enhanced_facts', {}).get('quantitative_evidence', ''),
            'business_mechanism': article.get('enhanced_facts', {}).get('business_mechanism', ''),
            'verbatim_quote': article.get('enhanced_facts', {}).get('verbatim_quote', '')
        } for article in components['market_sentiment'].get('recent_news', []) if article and article.get('enhanced_facts')], indent=2),
        'business_summary': financial_metrics.get('business_summary', 'No business summary available'),
    }

def generate_segment_revenue_table(segment_data, total_revenue):
    """Generate pre-calculated segment revenue table for prompt"""
    if not segment_data or not segment_data.get('primary_segments'):
        return "No segment data available"
    
    segments = segment_data['primary_segments']
    table_rows = []
    
    for seg in segments:
        # Ensure seg is a dictionary, not a string
        if isinstance(seg, dict):
            segment_name = seg.get('segment_name', 'Unknown')
            percentage = seg.get('revenue_percentage', 0)
            revenue_amount = (percentage / 100) * total_revenue if total_revenue else 0
            revenue_millions = revenue_amount / 1_000_000  # Convert to millions
            growth_trend = seg.get('growth_trend', 'Unknown')
            
            table_rows.append(f"| {segment_name} | ${revenue_millions:,.0f} | {percentage:.1f}% | {growth_trend} | Core | Medium |")
        else:
            # Handle case where seg is not a dictionary
            table_rows.append(f"| {str(seg)} | $0 | 0.0% | Unknown | Core | Medium |")
    
    return "\n".join(table_rows)

def generate_unified_thesis(ticker, components, thesis_type, llm_manager=None, return_prompt=False, previous_output=""):
    """Generate unified investment thesis with scenario-specific focus using external prompt templates"""
    
    try:
        # Use provided LLM manager or create new one
        if llm_manager is None:
            llm_manager = LLMManager()
        
        # Initialize prompt loader
        prompt_loader = ThesisPromptLoader()
        
        # Extract analyses from components (they should be available there)
        analyses = components.get('analyses', {})
        
        # Extract current price from analysis data
        current_price = None
        if 'financial_metrics' in components:
            current_price = components['financial_metrics'].get('current_price')
        
        if not current_price:
            current_price = get_current_price(ticker) or 0
        
        current_price_str = f"${current_price:.2f}" if current_price else "Unable to obtain current price"
        
        # Get recommendation and cross-analysis data
        final_rec = components['final_recommendation']
        cross_analysis = components['cross_method_analysis']
        target_price = final_rec.get('target_price', 0)
        
        # Extract financial performance data
        financial_perf = components.get('financial_performance', {})
        current_metrics = financial_perf.get('current_metrics', {})
        growth_analysis = financial_perf.get('growth_analysis', {})
        profitability = financial_perf.get('profitability_trends', {})
        financial_health = financial_perf.get('financial_health', {})
        print('[GEN-INV-THESIS]: retrieved basic metrics')
        # Extract comprehensive financial metrics from analysis data
        financial_metrics = components.get('financial_metrics', {})
        
        # Extract actual financial statement values from revenue_data_statements
        revenue_data_statements = financial_metrics.get('revenue_data_statements', {})
        
        # Get latest financial values from the serialized data structure
        latest_net_income = 0
        latest_gross_profit = 0
        latest_operating_income = 0
        latest_operating_cf = 0
        latest_capital_expenditures = 0
        latest_total_revenue = 0
        
        # Extract from annual income statement (most recent year) for margin calculations
        annual_income = revenue_data_statements.get('annual_income_stmt', {})
        if annual_income:
            latest_year = list(annual_income.keys())[0]  # Most recent year
            annual_data = annual_income[latest_year]
            latest_total_revenue = annual_data.get('Total Revenue', 0) or 0
            latest_gross_profit = annual_data.get('Gross Profit', 0) or 0
            latest_net_income = annual_data.get('Net Income', 0) or 0
            latest_operating_income = annual_data.get('Operating Income', 0) or 0
        
        # Calculate margins from annual data
        calculated_gross_margin = (latest_gross_profit / latest_total_revenue) if latest_total_revenue > 0 else 0
        calculated_operating_margin = (latest_operating_income / latest_total_revenue) if latest_total_revenue > 0 else 0
        calculated_net_margin = (latest_net_income / latest_total_revenue) if latest_total_revenue > 0 else 0
        
        # Extract from quarterly income statement (most recent quarter) as fallback
        quarterly_income = revenue_data_statements.get('quarterly_income_stmt', {})
        if quarterly_income and latest_total_revenue == 0:
            latest_quarter = list(quarterly_income.keys())[0]  # Most recent quarter
            quarter_data = quarterly_income[latest_quarter]
            latest_net_income = quarter_data.get('Net Income', 0) or 0
            latest_gross_profit = quarter_data.get('Gross Profit', 0) or 0
            latest_operating_income = quarter_data.get('Operating Income', 0) or 0
        
        # Extract from cash flow data (most recent period)
        cashflow_data = revenue_data_statements.get('cashflow', {})
        if cashflow_data:
            latest_cf_date = list(cashflow_data.keys())[0]  # Most recent date
            cf_data = cashflow_data[latest_cf_date]
            latest_operating_cf = (cf_data.get('Operating Cash Flow') or 
                                 cf_data.get('Cash Flowsfromusedin Operating Activities Direct') or 
                                 cf_data.get('Operating Cash Flow') or 0)
            latest_capital_expenditures = abs(cf_data.get('Capital Expenditures', 0) or 0)  # Make positive for display
        
        # Combine all financial data for comprehensive prompt
        all_financial_data = {
            'market_cap': financial_metrics.get('market_cap', current_metrics.get('market_cap', 0)),
            'pe_ratio': financial_metrics.get('pe_ratio', current_metrics.get('pe_ratio', 'N/A')),
            'ps_ratio': financial_metrics.get('ps_ratio', current_metrics.get('ps_ratio', 'N/A')),
            'pb_ratio': financial_metrics.get('pb_ratio', current_metrics.get('pb_ratio', 'N/A')),
            'enterprise_value': financial_metrics.get('enterprise_value', current_metrics.get('enterprise_value', 0)),
            'ev_ebitda_multiple': financial_metrics.get('ev_ebitda_multiple', 'N/A'),
            'roe': financial_metrics.get('roe', profitability.get('roe', 0)),
            'roa': financial_metrics.get('roa', profitability.get('roa', 0)),
            'debt_to_equity': financial_metrics.get('debt_to_equity', financial_health.get('debt_to_equity', 0)),
            'current_ratio': financial_metrics.get('current_ratio', financial_health.get('current_ratio', 0)),
            'quick_ratio': financial_metrics.get('quick_ratio', financial_health.get('quick_ratio', 0)),
            'gross_margin': calculated_gross_margin or financial_metrics.get('gross_margin', profitability.get('gross_margin', 0)),
            'operating_margin': calculated_operating_margin or financial_metrics.get('operating_margin', profitability.get('operating_margin', 0)),
            'net_margin': calculated_net_margin or financial_metrics.get('net_margin', profitability.get('net_margin', 0)),
            'revenue_growth': financial_metrics.get('revenue_growth', growth_analysis.get('revenue_growth', 0)),
            'earnings_growth': financial_metrics.get('earnings_growth', growth_analysis.get('earnings_growth', 0)),
            'free_cash_flow': financial_metrics.get('free_cash_flow', financial_health.get('free_cash_flow', 0)),
            'cash_per_share': financial_metrics.get('cash_per_share', financial_health.get('cash_per_share', 0)),
            'total_revenue': financial_metrics.get('total_revenue', growth_analysis.get('total_revenue', 0)),
            'latest_net_income': latest_net_income,
            'latest_operating_income': latest_operating_income,
            'latest_gross_profit': latest_gross_profit,
            'latest_operating_cf': latest_operating_cf,
            'latest_capital_expenditures': latest_capital_expenditures,
            'trailing_eps': financial_metrics.get('trailing_eps', 'N/A'),
            'forward_eps': financial_metrics.get('forward_eps', 'N/A'),
            'shares_outstanding': financial_metrics.get('shares_outstanding') or 0,
            'float_shares': financial_metrics.get('float_shares') or 0,
            'industry': financial_metrics.get('industry', 'N/A'),
            'sector': financial_metrics.get('sector', 'N/A'),
            'beta': financial_metrics.get('beta', 'N/A'),
            'dividend_yield': financial_metrics.get('dividend_yield', 'N/A'),
            'payout_ratio': financial_metrics.get('payout_ratio', 'N/A'),
            'dividend_info': financial_metrics.get('dividend_info', {}),
            'book_value_per_share': financial_metrics.get('book_value_per_share', 'N/A'),
            'price_to_sales_ttm': financial_metrics.get('price_to_sales_ttm', 'N/A'),
            'price_to_book_mrq': financial_metrics.get('price_to_book_mrq', 'N/A'),
            'return_on_assets': financial_metrics.get('return_on_assets', 'N/A'),
            'return_on_equity': financial_metrics.get('return_on_equity', 'N/A'),
            'business_summary': financial_metrics.get('business_summary', 'No business summary available')
        }
        print('[GEN-INV-THESIS]: Combined all financial data')
        # Convert display name back to prompt type dynamically
        prompt_type = thesis_type.lower().replace(' ', '_')
        
        # Extract segment revenue data and format for prompt
        segment_data = components.get('segment_revenue_data', {})
        segment_info = ""
        if segment_data and segment_data.get('primary_segments'):
            try:
                segments = segment_data['primary_segments']
                # Ensure all segments are properly formatted as strings
                segment_list = []
                for seg in segments[:3]:
                    if isinstance(seg, dict) and 'segment_name' in seg:
                        segment_list.append(f"{seg['segment_name']}: {seg.get('revenue_percentage', 0):.1f}% ({seg.get('growth_trend', 'Unknown')})")
                    else:
                        segment_list.append(str(seg))
                segment_breakdown = ", ".join(segment_list)
                segment_info = f"\n- Revenue segments: {segment_breakdown}"
                segment_info += f"\n- Largest segment: {segment_data.get('largest_segment', 'N/A')}"
                segment_info += f"\n- Fastest growing: {segment_data.get('fastest_growing_segment', 'N/A')}"
                segment_info += f"\n- Diversification: {segment_data.get('revenue_diversification', 'Medium')}"
                
                # Add operating income data if available
                if segment_data.get('total_operating_income'):
                    segment_info += f"\n- Total operating income: ${segment_data['total_operating_income']:,.0f}"
                    # Calculate operating margin if both revenue and operating income available
                    total_revenue = segment_data.get('total_revenue', 0)
                    if total_revenue > 0:
                        operating_margin = (segment_data['total_operating_income'] / total_revenue) * 100
                        segment_info += f"\n- Operating margin: {operating_margin:.1f}%"
            except (ValueError, TypeError, KeyError):
                segment_info = "\n- Segment data: Formatting error"
        
        # Extract DCF calculation details if available
        dcf_calculation_details = ""
        if 'dcf' in analyses:
            dcf_data = analyses['dcf']
            dcf_calcs = dcf_data.get('dcf_calculations', {})
            params = dcf_data.get('parameters_used', {})
            
            if dcf_calcs:
                try:
                    dcf_calculation_details = f"""
        
        **DCF CALCULATION VALIDATION:**
        - WACC (Weighted Average Cost of Capital): {dcf_calcs.get('wacc', 'N/A'):.2%} 
        - FCF CAGR (Free Cash Flow Growth): {dcf_calcs.get('fcf_cagr', 'N/A'):.2%}
        - EBITDA CAGR: {dcf_calcs.get('ebitda_cagr', 'N/A'):.2%}
        - Terminal Growth Rate: {params.get('terminal_growth', 'N/A')}
        - EV/EBITDA Multiple Used: {dcf_calcs.get('ev_ebitda_multiple', 'N/A'):.1f}x
        - Terminal Value (Perpetual Growth): ${dcf_calcs.get('terminal_value_pg', 0):,.0f}
        - Terminal Value (EBITDA Multiple): ${dcf_calcs.get('terminal_value_ebitda_multiple', 0):,.0f}
        - Present Value of FCF: ${dcf_calcs.get('pv_fcf', 0):,.0f}
        - Present Value of Terminal Value: ${dcf_calcs.get('pv_terminal_value', 0):,.0f}
        - Enterprise Value: ${dcf_calcs.get('enterprise_value', 0):,.0f}
        - Equity Value: ${dcf_calcs.get('equity_value', 0):,.0f}
        - Terminal Value Dominance: {dcf_calcs.get('terminal_ratio', 0):.1%}
        - DCF Confidence Level: {dcf_calcs.get('confidence', 'N/A')}
        - Sector/Industry Adjustments: {params.get('sector', 'N/A')} / {params.get('industry', 'N/A')}
        - Quality Grade Adjustment: {params.get('quality_adjustment', 'N/A')}
        - Max CAGR Threshold: {params.get('max_cagr', 'N/A')}
        """
                except (ValueError, TypeError, KeyError):
                    dcf_calculation_details = "\n\n**DCF CALCULATION VALIDATION:** Data formatting error"
        
        # Extract startup analysis calculation details if available
        startup_calculation_details = ""
        if 'startup' in analyses:
            startup_data = analyses['startup']
            revenue_multiple = startup_data.get('revenue_multiple_breakdown', {})
            
            if revenue_multiple:
                try:
                    startup_calculation_details = f"""
        
        **STARTUP VALUATION CALCULATION VALIDATION:**
        - Current Revenue: ${startup_data.get('current_revenue', 0):,.0f}
        - Median Revenue Growth Rate: {startup_data.get('median_growth', 'N/A')}
        - Revenue Volatility: {startup_data.get('revenue_volatility', 'N/A')}
        - Cash Runway: {startup_data.get('cash_runway_years', 0):.1f} years
        - Quarterly Burn Rate: ${startup_data.get('quarterly_burn_rate', 0):,.0f}
        - Growth Quality Assessment: {startup_data.get('growth_quality', 'N/A')}
        - Company Stage: {startup_data.get('stage', 'N/A')}
        - Base Revenue Multiple: {revenue_multiple.get('base_multiple', 'N/A'):.1f}x
        - Risk Adjustment Factor: {revenue_multiple.get('risk_adjustment', 'N/A'):.2f}
        - Stage Adjustment Factor: {revenue_multiple.get('stage_adjustment', 'N/A'):.2f}
        - Final Revenue Multiple: {revenue_multiple.get('final_multiple', 'N/A'):.1f}x
        - Risk Score (0-100): {startup_data.get('risk_score', 'N/A')}/100
        - Projected Revenue (1Y): ${startup_data.get('projected_revenue_1yr', 0):,.0f}
        - Projected Revenue (2Y): ${startup_data.get('projected_revenue_2yr', 0):,.0f}
        - Implied Enterprise Value: ${startup_data.get('implied_value_estimate', 0):,.0f}
        - Investment Risk Level: {startup_data.get('confidence_level', 'N/A')}
        """
                except (ValueError, TypeError, KeyError):
                    startup_calculation_details = "\n\n**STARTUP VALUATION CALCULATION VALIDATION:** Data formatting error"
        
        # Generate segment revenue table for product portfolio catalyst prompt
        segment_revenue_table = generate_segment_revenue_table(
            components.get('segment_revenue_data', {}), 
            all_financial_data.get('total_revenue', 0)
        )
        
        # Prepare standardized prompt data
        prompt_data = prepare_standardized_prompt_data(
            ticker, components, analyses, all_financial_data, 
            target_price, current_price_str, dcf_calculation_details, startup_calculation_details
        )
        
        # Add segment revenue data for product portfolio catalyst prompt
        prompt_data['SEGMENT_REVENUE_DATA'] = segment_revenue_table
        
        # Add technical analysis details
        technical_analysis_details = ""
        if 'technical' in analyses:
            tech_data = analyses['technical']
            technical_analysis_details = f"""
        
        **TECHNICAL ANALYSIS DETAILS:**
        - Current Trend: {tech_data.get('trend', 'N/A')}
        - RSI (14-day): {tech_data.get('rsi_14', 'N/A')}
        - Moving Averages: MA20: {tech_data.get('ma_20', 'N/A')}, MA50: {tech_data.get('ma_50', 'N/A')}, MA200: {tech_data.get('ma_200', 'N/A')}
        - MACD Signal: Line: {tech_data.get('macd_line', 'N/A')}, Signal: {tech_data.get('macd_signal', 'N/A')}
        - Volume Trend: {tech_data.get('volume_trend', 'N/A')}
        - Support/Resistance: Support: {tech_data.get('support_level', 'N/A')}, Resistance: {tech_data.get('resistance_level', 'N/A')}
        - Technical Recommendation: {tech_data.get('recommendation', 'N/A')}
        - Technical Target Price: ${tech_data.get('predicted_price', 0) or 0:.2f}
        - Momentum Indicators: {tech_data.get('momentum_analysis', 'N/A')}
        """
        
        # Add comparable analysis details
        comparable_analysis_details = ""
        if 'comparable' in analyses:
            comp_data = analyses['comparable']
            peer_tickers = comp_data.get('peer_tickers', [])
            target_multiples = comp_data.get('target_multiples', {})
            comparable_analysis_details = f"""
        
        **COMPARABLE COMPANY ANALYSIS DETAILS:**
        - Peer Companies: {', '.join(peer_tickers[:5]) if peer_tickers else 'N/A'}
        - Target P/E Multiple: {target_multiples.get('pe', 'N/A')}x
        - Target P/S Multiple: {target_multiples.get('ps', 'N/A')}x
        - Target P/B Multiple: {target_multiples.get('pb', 'N/A')}x
        - Target EV/EBITDA Multiple: {target_multiples.get('ev_ebitda', 'N/A')}x
        - Comparable Recommendation: {comp_data.get('recommendation', 'N/A')}
        - Comparable Target Price: ${comp_data.get('predicted_price', 0) or 0:.2f}
        - Peer Valuation Premium/Discount: {comp_data.get('valuation_premium', 'N/A')}
        - Industry Multiple Range: {comp_data.get('industry_multiple_range', 'N/A')}
        """
        
        # Add analyst consensus details
        analyst_consensus_details = ""
        if 'analyst_consensus' in analyses:
            analyst_data = analyses['analyst_consensus']
            
            # Format recent ratings for prompt
            recent_ratings = analyst_data.get('recent_ratings', [])
            ratings_text = '\n'.join([
                f"        - {r.get('date', 'N/A')}: {r.get('firm', 'N/A')} - {r.get('to_grade', 'N/A')}"
                f"{' | $' + f"{r['current_price_target']:.2f}" if r.get('current_price_target') else ''}"
                f"{' (' + r.get('price_target_action', '') + ')' if r.get('price_target_action') and r.get('price_target_action') != 'N/A' else ''}"
                for r in recent_ratings[:5]
            ]) if recent_ratings else '        - No recent ratings available'
            
            analyst_consensus_details = f"""
        
        **ANALYST CONSENSUS DETAILS:**
        - Consensus Target Price: ${analyst_data.get('predicted_price', 0) or 0:.2f}
        - Target Price High: ${analyst_data.get('target_high', 0) or 0:.2f}
        - Target Price Low: ${analyst_data.get('target_low', 0) or 0:.2f}
        - Number of Analysts: {analyst_data.get('num_analysts', 0)}
        - Consensus Recommendation: {analyst_data.get('recommendation', 'N/A')}
        - Latest Rating Date: {analyst_data.get('latest_rating_date', 'N/A')}
        - Recent Analyst Actions:
{ratings_text}
        """
        
        # Add the analysis details to prompt data
        prompt_data['technical_analysis_details'] = technical_analysis_details
        prompt_data['comparable_analysis_details'] = comparable_analysis_details
        prompt_data['analyst_consensus_details'] = analyst_consensus_details
        prompt_data['previous_output'] = previous_output or ""
        
        # Load and format the appropriate prompt template
        prompt = prompt_loader.format_prompt(prompt_type, **prompt_data)
        
        # Print the formatted prompt to terminal for debugging
        print("\n" + "="*80)
        print(f"FORMATTED PROMPT FOR {ticker} - {thesis_type}")
        print("="*80)
        print(prompt)
        print("="*80 + "\n")
        
        llm_response = llm_manager.generate_response(prompt)
        
        # Show error if LLM returns empty/short response instead of silent fallback
        if not llm_response or len(llm_response.strip()) < 100:
            st.error(f"❌ LLM returned empty or insufficient response for {ticker} ({thesis_type})")
            st.error(f"Response length: {len(llm_response.strip()) if llm_response else 0} chars")
            st.error(f"Raw response: {repr(llm_response[:200]) if llm_response else 'None'}")
            st.error(f"Prompt length: {len(prompt):,} chars (~{len(prompt)//4:,} tokens)")
            if return_prompt:
                return None, prompt
            return None
        
        if return_prompt:
            return llm_response, prompt
        return llm_response
        
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        st.error(f"❌ Thesis generation failed for {ticker} ({thesis_type}): {str(e)}")
        st.error(f"Error details: {error_details}")
        
        if return_prompt:
            return None, None
        return None

def display_prompt_used(prompt):
    """Display the prompt that was passed to the LLM"""
    
    st.subheader("🔍 LLM Prompt Used")
    
    with st.expander("View Full Prompt Sent to LLM", expanded=False):
        st.markdown(
            f"""
            <div style="
                background-color: #f8f9fa;
                padding: 15px;
                border: 1px solid #dee2e6;
                border-radius: 5px;
                margin: 10px 0;
                font-family: 'Courier New', monospace;
                font-size: 12px;
                line-height: 1.4;
                max-height: 500px;
                max-width: 100%;
                overflow-y: auto;
                overflow-x: hidden;
                white-space: pre-wrap;
                word-wrap: break-word;
                overflow-wrap: break-word;
                word-break: break-word;
                box-sizing: border-box;
            ">
                {prompt}
            </div>
            """,
            unsafe_allow_html=True
        )
        
        # Show prompt statistics
        word_count = len(prompt.split())
        char_count = len(prompt)
        st.caption(f"📊 Prompt Statistics: {word_count:,} words, {char_count:,} characters")

@st.fragment
def save_thesis_fragment(ticker, thesis, thesis_type):
    """Fragment for save thesis button to prevent full page refresh"""
    save_key = f"save_{ticker}_{thesis_type.replace(' ', '_')}"
    saved_key = f"saved_{save_key}"
    
    # Show different button state if already saved
    if st.session_state.get(saved_key, False):
        st.success("✅ Thesis Saved")
    else:
        if st.button("💾 Save Thesis", key=save_key):
            success = save_thesis_to_database(ticker, thesis, thesis_type)
            if success:
                st.session_state[saved_key] = True
                st.rerun(scope="fragment")

def display_generated_thesis(ticker, thesis, thesis_type):
    """Display the generated investment thesis"""
    
    print(f"🔍 DEBUG: display_generated_thesis called for {ticker} - {thesis_type}")
    
    # Store thesis in session state for button actions
    thesis_key = f"thesis_{ticker}_{thesis_type.replace(' ', '_')}"
    st.session_state[thesis_key] = thesis
    print(f"🔍 DEBUG: Stored thesis in session state with key: {thesis_key}")
    
    st.subheader(f"📝 Generated {thesis_type} for {ticker}")
    
    # Display thesis using Streamlit's native markdown
    st.markdown(thesis)
    
    # Add action buttons
    col1, col2, col3 = st.columns(3)
    
    print(f"🔍 DEBUG: About to create save button for {ticker}")
    
    with col1:
        save_thesis_fragment(ticker, thesis, thesis_type)
    
    with col2:
        if st.button("📄 Export PDF"):
            st.info("PDF export functionality coming soon!")
    
    with col3:
        history_key = f"history_{ticker}_{thesis_type.replace(' ', '_')}"
        if st.button("📊 View History", key=history_key):
            show_thesis_history(ticker)

def save_thesis_to_database(ticker, thesis, thesis_type):
    """Save generated thesis to database"""
    print(f"🔍 DEBUG: save_thesis_to_database called with ticker={ticker}, type={thesis_type}")
    
    try:
        print("🔍 DEBUG: Importing ThesisStorageService...")
        from src.share_insights_v1.services.storage.thesis_storage_service import ThesisStorageService
        
        # Get LLM provider info from session state
        llm_provider = st.session_state.get('thesis_llm_provider')
        llm_model = st.session_state.get('thesis_llm_model')
        
        print(f"🔍 DEBUG: LLM Provider: {llm_provider}, Model: {llm_model}")
        
        # Convert thesis type to database format
        db_thesis_type = thesis_type.lower().replace(' ', '_')
        print(f"🔍 DEBUG: DB thesis type: {db_thesis_type}")
        
        # Get batch_analysis_id - try multiple sources in order of preference
        batch_analysis_id = None
        
        # Debug: Show what's available in session state
        print(f"🔍 DEBUG: Session state keys: {list(st.session_state.keys())}")
        if 'batch_results' in st.session_state:
            print(f"🔍 DEBUG: Batch results tickers: {list(st.session_state.batch_results.keys())}")
            if ticker in st.session_state.batch_results:
                batch_data = st.session_state.batch_results[ticker]
                print(f"🔍 DEBUG: {ticker} data keys: {list(batch_data.keys())}")
        
        # 1. First try to get from the specific ticker's batch results
        if 'batch_results' in st.session_state and ticker in st.session_state.batch_results:
            batch_data = st.session_state.batch_results[ticker]
            batch_analysis_id = batch_data.get('batch_analysis_id')
            print(f"🔍 DEBUG: Found batch_analysis_id from batch_results[{ticker}]: {batch_analysis_id}")
        
        # 2. If not found, try from single stock analysis data
        if not batch_analysis_id and 'thesis_analysis_data' in st.session_state:
            thesis_data = st.session_state.thesis_analysis_data
            batch_analysis_id = thesis_data.get('batch_analysis_id')
            print(f"🔍 DEBUG: Found batch_analysis_id from thesis_analysis_data: {batch_analysis_id}")
        
        # 3. If still not found, check if the ticker matches the current analysis ticker
        if not batch_analysis_id and 'thesis_ticker' in st.session_state:
            current_ticker = st.session_state.get('thesis_ticker')
            if current_ticker == ticker and 'thesis_analysis_data' in st.session_state:
                thesis_data = st.session_state.thesis_analysis_data
                batch_analysis_id = thesis_data.get('batch_analysis_id')
                print(f"🔍 DEBUG: Found batch_analysis_id from current analysis ticker match: {batch_analysis_id}")
        
        print(f"🔍 DEBUG: Using batch_analysis_id directly: {batch_analysis_id}")
        
        # If no batch_analysis_id found, warn but still save thesis without linking
        if not batch_analysis_id:
            print(f"🔍 DEBUG: No batch_analysis_id found for {ticker} - thesis will be saved without analysis linking")
            st.warning(f"⚠️ No analysis record found for {ticker}. Thesis will be saved but not linked to analysis data.")
        
        print("🔍 DEBUG: Creating storage service...")
        storage_service = ThesisStorageService()
        
        print("🔍 DEBUG: Calling store_thesis...")
        thesis_id = storage_service.store_thesis(
            ticker=ticker,
            thesis_type=db_thesis_type,
            content=thesis,
            llm_provider=llm_provider,
            llm_model=llm_model,
            prompt_template=f"{db_thesis_type}_prompt.txt",
            previous_thesis_id=None,
            batch_analysis_id=batch_analysis_id  # Use UUID directly
        )
        
        print(f"🔍 DEBUG: Returned thesis_id: {thesis_id}")
        
        if thesis_id:
            if batch_analysis_id:
                st.success(f"✅ Thesis saved to database (ID: {thesis_id}) and linked to analysis batch {batch_analysis_id}")
            else:
                st.success(f"✅ Thesis saved to database (ID: {thesis_id}) - no analysis link available")
            return True
        else:
            st.error("❌ Failed to save thesis to database")
            return False
            
    except Exception as e:
        print(f"🔍 DEBUG: Exception occurred: {type(e).__name__}: {str(e)}")
        import traceback
        print(f"🔍 DEBUG: Traceback: {traceback.format_exc()}")
        st.error(f"❌ Database save error: {str(e)}")
        return False

def show_thesis_history(ticker):
    """Show thesis history for a ticker"""
    try:
        from src.share_insights_v1.services.storage.thesis_storage_service import ThesisStorageService
        
        storage_service = ThesisStorageService()
        history = storage_service.get_thesis_history(ticker, limit=5)
        
        if history:
            st.subheader(f"📈 Thesis History for {ticker}")
            for i, thesis in enumerate(history):
                with st.expander(f"{thesis['thesis_type'].replace('_', ' ').title()} - {thesis['created_at'].strftime('%Y-%m-%d %H:%M')}"):
                    st.write(f"**LLM:** {thesis['llm_provider']} - {thesis['llm_model']}")
                    st.write(thesis['content'][:500] + "..." if len(thesis['content']) > 500 else thesis['content'])
        else:
            st.info(f"No thesis history found for {ticker}")
            
    except Exception as e:
        st.error(f"Error loading thesis history: {str(e)}")
