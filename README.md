# Stock Analysis Framework

A comprehensive stock analysis framework with 10 specialized analyzers, multi-method valuation, and interactive dashboard for investment decision making.

## - DISCLAIMER

This is a personal project to analyse stocks for investment. The outputs of this project are not intended as investment advice. Carry out your own research for stock investments.

## 📚 Documentation

- **[USER_GUIDE.md](USER_GUIDE.md)** - How to use the dashboard (START HERE for users)
- **[ARCHITECTURE.md](ARCHITECTURE.md)** - Complete system architecture and technical guide (for developers)
- **[SECURITY.md](SECURITY.md)** - Security policy and best practices
- **[MAKE_PUBLIC_CHECKLIST.md](MAKE_PUBLIC_CHECKLIST.md)** - Pre-publication checklist

## 🚀 Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt
pip install -r requirements_dashboard.txt

# 2. Configure environment
cp .env.example .env
# Edit .env with your API keys and database URL

# 3. Create database
python create_database.py

# 4. Start services
python run_api.py        # API on port 8000
python run_dashboard.py  # Dashboard on port 8501
```

## ✨ Key Features

- **14 Specialized Analyzers**: DCF, Technical, Comparable, AI Insights, News Sentiment, and more
- **Multi-Method Valuation**: Weighted consensus from multiple analysis methods
- **LLM Integration**: OpenAI, Groq, xAI for AI-powered insights
- **Batch Processing**: Analyze 1000+ stocks in 10-15 minutes
- **Interactive Dashboard**: Streamlit-based UI with real-time analysis
- **Professional Integration**: Analyst consensus and news sentiment
- **PostgreSQL Storage**: Comprehensive analysis history

## 📊 Analysis Methods

1. **DCF Analyzer** - Discounted cash flow valuation, with an automatic Base/Bull/Bear/Rate-Shock/Forward-Guidance scenario comparison plus a user-editable custom scenario (dashboard/API only - batch runs compute Base Case only, see [ARCHITECTURE.md](ARCHITECTURE.md))
2. **Comparable Analyzer** - Peer company valuation, with live region-aware peer data blended into the target multiples (dashboard/API only - batch runs use config-only multiples, see [ARCHITECTURE.md](ARCHITECTURE.md))
3. **Technical Analyzer** - Price patterns and indicators
4. **Startup Analyzer** - Early-stage company metrics
5. **AI Insights Analyzer** - LLM-powered analysis
6. **Analyst Consensus** - Professional price targets
7. **News Sentiment** - Real-time news analysis
8. **Business Model** - Revenue and cost structure
9. **Competitive Position** - Market positioning
10. **Management Quality** - Leadership assessment
### Below methods require more work
11. **Financial Health** - Balance sheet analysis
12. **Revenue Stream** - Revenue diversification
13. **Industry Analysis** - Sector trends
14. **Peer Comparison** - Direct benchmarking

## ⚙️ DCF Configuration

The DCF analyzer values most companies with a free cash flow DCF. Banks, insurers and lenders use a residual income model instead (book value plus the value of returns above the cost of equity). Settings live in four places. **Restart the API (and dashboard) after changing any of them**, because a running server keeps the old values.

| What | Where |
|---|---|
| Cost-of-equity formula | `DCF_COST_OF_EQUITY_METHOD` in `.env` |
| Rates, premiums, caps, sector settings, residual income settings | `FinanceConfig` in `src/share_insights_v1/config/config.py` |
| NZ and AU 10-year bond yields | `src/share_insights_v1/config/risk_free_rates.py` |
| Stocks to check by hand | `src/share_insights_v1/config/attention_list.py` |

### Cost of equity formula

```bash
# .env
DCF_COST_OF_EQUITY_METHOD=equity_risk_premium   # default: risk-free rate + beta × 5.5%
# DCF_COST_OF_EQUITY_METHOD=market_return       # risk-free rate + beta × (8% − risk-free rate)
```

The Base Case uses the formula you set. Every DCF also runs the other formula as a separate scenario, so you can compare both.

### Main settings (`FinanceConfig`)

| Setting | Default | Effect |
|---|---|---|
| `equity_risk_premium` | 5.5% | Premium in the fixed-premium formula |
| `risk_free_rate_floor` | 4.0% | Lowest risk-free rate the fixed-premium formula uses |
| `market_return` | 8.0% | Expected market return in the market-return formula |
| `years` | 5 | Years of cash flow forecast before the terminal value |
| `max_terminal_value_ratio` | 1.0 (off) | Caps the share of value that can come from the terminal value; the Bear scenario uses 0.85 |
| `credit_spreads`, `coverage_years` | Damodaran table, 4 years | Cost of debt = risk-free rate + the spread for the credit rating implied by interest cover (operating income ÷ interest, summed over 4 years) |
| `country_tax_rates` | US 21%, AU 30%, NZ 28%, … | Tax rate for the interest tax shield; zero for loss-makers |
| `max_cagr_threshold`, `default_terminal_growth`, `default_ev_ebitda_multiple` | 15%, 2.5%, 12× | Used only for companies whose sector and industry aren't in `industry_configs` |

### Sector and industry settings

`industry_configs` sets three values per sector or industry: a growth cap (`max_cagr`), `terminal_growth`, and an exit `ev_ebitda_multiple`. The analyzer looks up the company's industry first, then its sector, then falls back to the defaults above. Three adjustments follow, in this order:

- **Company type** (`company_type_adjustments`, set by the classifier):

  | Type | Growth cap | Terminal growth | Other |
  |---|---|---|---|
  | Mature profitable | ×1.0 | +0 | DCF confidence shown as High (Medium for every other type) |
  | Growth profitable | ×1.2 | +0.5% | — |
  | Cyclical | ×0.8 | −0.5% | — |
  | Turnaround | ×1.5 | +0 | Sector multiples ×0.8 (EV/EBITDA, P/E, P/S, P/B); 20% off the final DCF value per share |
  | Commodity, REIT, financial | no entry, so sector settings unchanged | | |

  The turnaround ×0.8 applies to the exit multiple only when the sector multiple is used, and to all four multiples in the Comparable analysis.
- **Quality grade:** the growth cap and exit multiple are multiplied by 1.1 for grade A, 1.0 for B, 0.9 for C and 0.8 for D.
- **Limits:** the growth cap stays between 2% and 30%, and terminal growth between 1% and 4%.

For the exit multiple, the analyzer uses the company's own reported EV/EBITDA when it's between 0× and 25×; otherwise it uses the sector multiple.

### Risk-free rate

Companies are discounted at the 10-year government bond yield of the currency they report in.
- **USD and others:** the live US 10-year Treasury yield (`^TNX` on Yahoo).
- **NZD and AUD:** Yahoo has no quote, so the yields are set by hand in `risk_free_rates.py`. Update them from RBNZ table B2 and RBA table F2 after each central bank rate decision, and set `as_of` to the date of the figure. The dashboard shows the source and date next to the DCF, so a stale rate is easy to spot.

### Currency conversion

Some companies report in one currency and trade in another (Sony reports in yen, its US shares trade in USD). Their statements, debt, cash and revenue are converted to the trading currency at the latest Yahoo exchange rate before any valuation. The page shows the rate and its date. If no rate is available, or the price is quoted in pence (London), the DCF and Comparable analyses return an error instead of a misleading value.

### Residual income model (banks, insurers, lenders)

A Financial Services company uses this model when any of these is true:
- its industry is in `residual_income_industries`
- its ticker is in `residual_income_symbols`
- it reports no EBITDA

The rest of the sector (card networks, asset managers, exchanges) uses the normal DCF.

| Setting | Default | Effect |
|---|---|---|
| `excess_return_persistence` | 0.5 | Share of today's return above the cost of equity that lasts into the long run (Bull uses 1.0, Bear 0) |
| `residual_income_years` | 5 | Years over which ROE fades to its long-run level |
| `residual_income_history_years` | 4 | Years of history averaged for ROE and payout (dividends + buybacks) |
| `roe_adjustment` | 0 | Shifts the starting ROE (Bear uses −2 points) |

### Scenarios

The dashboard and API run these alongside the Base Case. Batch runs compute the Base Case only.

| Scenario | DCF | Residual income |
|---|---|---|
| Bull | Growth cap raised to 75% | All of today's excess return lasts |
| Bear | Half the growth cap, terminal growth −1 point, terminal value cap 85% | ROE −2 points, fading to the cost of equity; terminal growth −1 point |
| Rate Shock | Risk-free rate +1 point | Same |
| Other formula | Base Case under the other cost-of-equity formula | Same |
| Forward Guidance | Analyst next-year growth instead of historical growth | Not run |

**Custom scenario:** the DCF panel on Live Analysis has a form for one-off overrides. The API equivalent is `POST /analyze/{ticker}/dcf-scenario` with any of these fields: `max_cagr_threshold`, `default_terminal_growth`, `max_terminal_value_ratio`, `default_ev_ebitda_multiple`, `risk_free_rate_override`, `cost_of_equity_method`, `equity_risk_premium` and `market_return`. Rates are fractions (`0.05` = 5%). Fields left out keep the ticker's Base Case values.

```bash
curl -X POST http://localhost:8000/analyze/AAPL/dcf-scenario \
  -H "Content-Type: application/json" \
  -d '{"default_terminal_growth": 0.02, "risk_free_rate_override": 0.045}'
```

### Checking a valuation

Open **Base Case Workings** under the DCF panel. It sets out the Base Case one step at a time, each result following from the numbers above it:
- **Free cash flow DCF:** discount rate, cash flow forecast, terminal value, value per share.
- **Residual income model:** cost of equity, ROE and payout, residual income forecast, terminal value, value per share.

You can recompute any line by hand to check it.

## 🔧 Technology Stack

- **Backend**: Python 3.8+, FastAPI
- **Database**: PostgreSQL, SQLAlchemy
- **LLM**: OpenAI (GPT-4), Groq (Llama-3), xAI (Grok)
- **Data**: Yahoo Finance, SEC EDGAR
- **Frontend**: Streamlit
- **Processing**: Async/parallel with timeouts

## 📖 For More Information

See **[ARCHITECTURE.md](ARCHITECTURE.md)** for:
- Complete system architecture
- Detailed component documentation
- Analysis flow diagrams
- API reference
- Configuration guide
- Deployment instructions
- Troubleshooting

## 🔒 Security

See **[SECURITY.md](SECURITY.md)** for security policy and best practices.

## 📝 License

MIT License - Copyright (c) 2024 Gaurav Singh

See [LICENSE](LICENSE) file for full details.

## 🤝 Contributing

Contributions are welcome! Please feel free to submit a Pull Request. For major changes, please open an issue first to discuss what you would like to change.

## Architecture Overview

### Core Components

#### 1. Analysis Orchestrator
- **Location**: `src/share_insights_v1/services/orchestration/analysis_orchestrator.py`
- **Purpose**: Central orchestrator managing 14 specialized analyzers
- **Features**: Company type classification, analyzer registration, consensus scoring

#### 2. Specialized Analyzers (14 Total)
- **Location**: `src/share_insights_v1/implementations/analyzers/`
- **DCF Analyzer**: Discounted Cash Flow valuation with free cash flow projections, WACC calculation, and terminal value estimation - runs a Base Case plus automatic Bull/Bear/Rate-Shock scenarios, and supports a user-defined custom scenario via a dedicated fast API endpoint
- **Comparable Analyzer**: Peer company valuation using P/E, P/B, P/S, EV/EBITDA multiples blended with live, region-aware peer data (not just static sector defaults), with peer relative-position and insights
- **Technical Analyzer**: Price pattern analysis with RSI, MACD, Bollinger Bands, Stochastic, ADX indicators and trend identification
- **AI Insights Analyzer**: LLM-powered business analysis combining financial metrics, market position, and growth prospects
- **News Sentiment Analyzer**: Real-time news sentiment analysis with enhanced fact extraction for thesis generation
- **Business Model Analyzer**: Revenue model, cost structure, and business sustainability assessment
- **Competitive Position Analyzer**: Market share, competitive advantages, and Porter's Five Forces analysis
- **Management Quality Analyzer**: Leadership assessment, governance structure, and insider ownership evaluation
- **Financial Health Analyzer**: Balance sheet strength, liquidity ratios, and solvency analysis using SEC EDGAR data
- **Analyst Consensus Analyzer**: Professional analyst price targets, recommendations, and consensus ratings
- **Revenue Stream Analyzer**: Revenue diversification, segment analysis, and growth driver identification
- **Industry Analysis Analyzer**: Sector trends, market dynamics, and competitive landscape evaluation
- **Startup Analyzer**: Early-stage company analysis focusing on growth metrics and burn rate
- **Peer Comparison Analyzer**: Direct peer benchmarking across financial and operational metrics

#### 3. API Layer
- **Location**: `src/share_insights_v1/api/`
- **Framework**: FastAPI with async processing
- **Endpoints**: Single stock analysis, batch processing, configuration
- **Features**: Background job management, CSV upload/download

#### 4. Batch Processing System
- **Batch Analysis Service**: High-volume direct processing
- **Batch Comparison Service**: Multi-method analyst alignment analysis
- **Bullish Convergence Service**: Cross-method convergence identification
- **Performance**: Services layer significantly faster than API for bulk processing

#### 5. Interactive Dashboard
- **Framework**: Streamlit with enhanced UI components
- **Pages**: Batch results, detailed analysis, analyst alignment, bullish convergence, **Live Analysis** (`live_analysis.py` - redesigned single-stock/watchlist real-time analysis, pairs with Historical Analysis; see [ARCHITECTURE.md](ARCHITECTURE.md))
- **Features**: Interactive filtering, watchlist management, real-time API integration, modal dialogs, SVG price charts

#### 6. Professional Thesis Generation
- **Location**: `src/share_insights_v1/dashboard/thesis_workflow.py` (used by the Live Analysis page's Thesis tab)
- **Purpose**: Generate professional-grade investment theses using LLM analysis
- **Features**: Bull case, bear case, and balanced thesis generation with Seeking Alpha quality standards

### Data Flow Architecture

```
Stock Lists (CSV) → Batch Analysis → Method Comparison → Convergence Analysis → Dashboard/API
                         ↓
                  Database Storage
                         ↓
                  PostgreSQL Database
```

## Database Storage Flow

### Database Architecture
- **Database**: PostgreSQL (configure via `DATABASE_URL` environment variable)
- **ORM**: SQLAlchemy with declarative models
- **Tables**: `analysis_history`, `portfolios`, `positions`, `trades`, `scenarios`, etc.
- **Example**: `postgresql://user:password@localhost:5432/strategy_framework`
- **Production DB user**: the EC2 deployment connects as a dedicated, least-privilege role (`db_analysis_api_user`) scoped to the `strategy_framework` database, **not** the `postgres` superuser used in local dev. Credentials live only in that environment's `.env` (`DATABASE_URL`), never committed to the repo. If this role's password is ever lost, reset it via `ALTER USER db_analysis_api_user WITH PASSWORD '...'` as the Postgres superuser and update `.env` to match — see [SECURITY.md](SECURITY.md).

### Storage Flow
1. **Analysis Execution**:
   - `AnalysisOrchestrator` → Individual analyzers → Analysis results
   
2. **Database Storage**:
   - `AnalysisStorageService` → `DatabaseService` → PostgreSQL `analysis_history` table
   
3. **Storage Triggers**:
   - **Batch Analysis**: `BatchAnalysisService(save_to_db=True)` 
   - **API Calls**: Dashboard → API endpoints → Storage service
   - **Test Scripts**: Manual execution with storage enabled

### Key Storage Components
- **AnalysisStorageService**: `src/share_insights_v1/services/storage/analysis_storage_service.py`
- **DatabaseService**: `src/share_insights_v1/services/database/database_service.py`
- **Database Models**: `src/share_insights_v1/models/database.py` & `strategy_models.py`
- **Analysis History Table**: Stores comprehensive analysis results with individual method breakdowns

### Storage Configuration
```python
# Enable database storage in batch analysis
batch_service = BatchAnalysisService(save_to_db=True)

# Storage happens automatically via:
# 1. AnalysisStorageService.store_comprehensive_analysis()
# 2. DatabaseService.save_comprehensive_analysis()
# 3. PostgreSQL analysis_history table
```

## LLM Provider Integration

### LLM Configuration & Data Flow

#### 1. LLM Provider Setup
- **Location**: `src/share_insights_v1/implementations/llm_providers/`
- **Providers**: OpenAI (GPT-4), Groq (Llama-3, Mixtral), xAI (Grok)
- **Configuration**: YAML-based provider selection (`config/llm_config.yaml`) with automatic fallback
- **Models**: GPT-4, GPT-4o-mini, Llama-3.1, Llama-3.3, Mixtral-8x7b, Grok-beta

#### 2. LLM Data Flow Architecture
```
Stock Analysis Request → LLM Provider Factory → Selected Provider → Model API
                                ↓
                        Prompt Templates → Context Assembly → Response Processing
                                ↓
                        Analysis Results → JSON Serialization → Dashboard Display
```

#### 3. LLM Provider Configuration
```bash
# Environment Variables Required (set in .env file)
OPENAI_API_KEY=your_openai_key
GROQ_API_KEY=your_groq_key
XAI_API_KEY=your_xai_key

# Provider Selection (automatic fallback via llm_config.yaml)
# 1. Groq Llama-3.3 (primary - fast and cost-effective)
# 2. OpenAI GPT-4o-mini (fallback)
# 3. xAI Grok-beta (fallback)
# Configuration managed in: src/share_insights_v1/config/llm_config.yaml
```

#### 4. LLM Integration Points
- **AI Insights Analyzer**: `src/share_insights_v1/implementations/analyzers/ai_insights_analyzer.py`
- **News Sentiment Analyzer**: `src/share_insights_v1/implementations/analyzers/news_sentiment_analyzer.py`
- **Thesis Generation**: `src/share_insights_v1/dashboard/thesis_workflow.py`
- **Business Model Analysis**: LLM-powered business model evaluation
- **Management Quality**: LLM-assisted governance and leadership assessment

### Recent Financial Data Fixes (December 2024)

#### 1. JSON Serialization Fix
- **Issue**: Pandas Timestamp objects causing TypeError in JSON serialization
- **Fix**: Modified `yahoo_provider.py` serialize_dataframe function to convert Timestamps to strings
- **Impact**: Resolved API crashes when returning financial data

#### 2. Financial Display Fix
- **Issue**: $0 values showing in financial info cards due to data structure changes
- **Fix**: Updated extraction logic in `thesis_generation_full.py` to handle serialized data format
- **Structure**: Changed from field->date->value to date->field->value format

#### 3. Chart Restoration & Enhancement
- **Added**: Financial charts modal with revenue, income, and cash flow trends
- **Fixed**: Syntax errors in chart generation (incomplete try statements, invalid f-string formats)
- **Enhanced**: Chronological ordering (oldest to newest) using reversed() function
- **Charts**: Blue revenue bars, yellow/green/red income bars, multi-color cash flow bars

#### 4. Modal Enhancement
- **Added**: Maximize/restore functionality for all analysis modals
- **Enhanced**: Better responsive design with proper scaling
- **Fixed**: JavaScript modal management with unique IDs per ticker

## Setup and Installation

### Prerequisites
- Python 3.8+
- Required packages: `pip install -r requirements.txt`
- Dashboard packages: `pip install -r requirements_dashboard.txt`
- **LLM API Keys**: At least one of OpenAI, Anthropic, or Groq API keys

### Environment Configuration
```bash
# Copy .env.example to .env and configure:
cp .env.example .env

# Required: Database connection
DATABASE_URL=postgresql://user:password@localhost:5432/strategy_framework

# Required: At least one LLM provider API key
OPENAI_API_KEY=your_openai_api_key_here
GROQ_API_KEY=your_groq_api_key_here
XAI_API_KEY=your_xai_api_key_here

# Optional: Ollama for local LLM (no API key needed)
# Install Ollama and pull models: ollama pull llama3
```

### API Server
```bash
python run_api.py
```
- Server: http://localhost:8000
- Documentation: http://localhost:8000/docs
- **LLM Status**: Check `/health` endpoint for provider availability

### Dashboard
```bash
python run_dashboard.py
```
- Dashboard: http://localhost:8501
- **Financial Charts**: Available in thesis generation page with modal dialogs

## Analysis Workflow

### Step 1: Batch Analysis
Run comprehensive analysis on stock lists using either services or API:

**Option A: Direct Service (Faster)**
```bash
python src/share_insights_v1/tests/test_batch_analysis.py
```

**Option B: API (Background Processing)**
```bash
python src/share_insights_v1/tests/test_batch_api.py
```

**Input Files:**
- `nasdaq.csv` - NASDAQ listed stocks
- `nyse.csv` - NYSE listed stocks  
- `asx.csv` - ASX listed stocks

**Output:** `batch_analysis_YYYYMMDD_HHMMSS.csv` with comprehensive analysis results

### Step 2: Method Comparison Analysis
Compare valuation methods against professional analyst consensus:

```bash
python src/share_insights_v1/tests/test_batch_comparison.py
```

**Input:** Batch analysis CSV from Step 1
**Output:** 
- Method-specific files: `dcf_aligned.csv`, `technical_divergent.csv`, etc.
- Summary report: `analyst_alignment_YYYYMMDD_HHMMSS_report.txt`

### Step 3: Bullish Convergence Analysis
Identify stocks where multiple methods agree on bullish outlook:

```bash
python src/share_insights_v1/tests/test_bullish_convergence.py
```

**Input:** Method-specific files from Step 2
**Output:** 
- `bullish_convergent_consolidated.csv` - Cross-method convergence analysis
- `bullish_convergent_report.txt` - Summary insights

### Step 4: Interactive Analysis
Use dashboard or API for deeper analysis:

**Dashboard Features:**
- **Batch Results**: Overview of all analyzed stocks with filtering
- **Detailed Analysis**: Individual stock deep-dive with AI insights
- **Analyst Alignment**: Method performance and alignment analysis  
- **Bullish Convergence**: Multi-method agreement identification
- **Watchlist**: Build and analyze custom stock lists
- **Thesis Generation**: Professional investment thesis creation with bull/bear/balanced perspectives
- **Enhanced UI**: Modal dialogs, interactive SVG price charts, maximize/restore functionality

**API Endpoints:**
- `POST /analyze/{ticker}` - Single stock comprehensive analysis
- `POST /batch/upload` - Batch analysis via CSV upload
- `GET /batch/{job_id}/status` - Monitor batch job progress
- `GET /batch/{job_id}/results` - Retrieve batch results

## Key Features

### Multi-Method Valuation
- **6 Core Analysis Methods**: Fundamental, Technical, Valuation, Industry/Competitive, Qualitative, Event-Driven
- **Consensus Scoring**: Weighted recommendations across methods with statistical confidence intervals
- **Quality Adjustment**: Analysis confidence based on data completeness and reliability metrics
- **Cross-Validation**: Multiple method convergence analysis for high-conviction identification

### Analyst Alignment Analysis
- **Alignment Categories**: Investment_Aligned, Precise_Aligned, Moderate_Aligned, Divergent
- **Performance Metrics**: Method-specific alignment rates and deviation scores
- **Bullish Convergence**: Identification of high-conviction opportunities

### Interactive Dashboard
- **Real-time Filtering**: Dynamic analysis based on user criteria
- **Watchlist Management**: Build and analyze custom stock portfolios
- **Batch Processing**: Analyze entire watchlists with progress tracking
- **Visual Analytics**: Interactive SVG price charts and metrics for quick decision making
- **Enhanced Modals**: Maximize/restore functionality with detailed analysis views
- **Horizontal Card Layout**: Streamlined analysis display with expandable details

### Professional Thesis Generation
- **LLM-Powered Analysis**: Advanced prompts generating Seeking Alpha quality investment theses
- **Multiple Perspectives**: Bull case, bear case, and balanced investment analysis
- **Structured Format**: Professional sections including Investment Thesis Summary, Business Overview, Financial Analysis, Valuation Assessment, and Risk Analysis
- **Actionable Insights**: Clear investment recommendations with supporting rationale
- **Financial Charts**: Interactive revenue, income, and cash flow trend visualization
- **Enhanced Modals**: Maximize/restore functionality with comprehensive financial data display

### Professional Integration
- **Analyst Consensus**: Integration with professional analyst targets
- **News Sentiment**: Real-time news impact on stock recommendations
- **Quality Scoring**: Data quality assessment and confidence intervals

## File Structure

```
src/share_insights_v1/
├── api/                    # FastAPI endpoints and services
├── services/
│   ├── orchestration/      # Main analysis orchestrator
│   ├── analyzers/          # Individual analysis methods (including AI insights)
│   └── batch/              # Batch processing services
├── implementations/
│   ├── analyzers/          # 14 specialized analyzers
│   │   ├── dcf_analyzer.py
│   │   ├── comparable_analyzer.py
│   │   ├── technical_analyzer.py
│   │   ├── ai_insights_analyzer.py
│   │   ├── news_sentiment_analyzer.py
│   │   ├── business_model_analyzer.py
│   │   ├── competitive_position_analyzer.py
│   │   ├── management_quality_analyzer.py
│   │   ├── financial_health_analyzer.py
│   │   ├── analyst_consensus_analyzer.py
│   │   ├── industry_analysis_analyzer.py
│   │   ├── startup_analyzer.py
│   │   └── peer_comparison_analyzer.py
│   ├── llm_providers/      # LLM provider implementations
│   │   ├── openai_provider.py      # OpenAI GPT integration
│   │   ├── groq_provider.py        # Groq Llama/Mixtral integration
│   │   ├── xai_provider.py         # xAI Grok integration
│   │   └── llm_manager.py          # Provider management and fallback
│   └── data_providers/
│       ├── yahoo_provider.py       # Yahoo Finance data (with JSON serialization fixes)
│       ├── sec_edgar_provider.py   # SEC EDGAR financial data
│       └── yahoo_peer_provider.py  # Peer comparison data
├── dashboard/              # Streamlit dashboard components
│   ├── thesis_workflow.py  # Analysis calls, analyzer detail panels and thesis generation used by Live Analysis
│   └── pages/
│       ├── live_analysis.py           # Real-time single-stock/watchlist analysis + thesis generation
│       └── ...             # Other dashboard pages
├── models/                 # Data models and schemas
├── resources/              # Input data and analysis outputs
└── tests/                  # Test scripts and validation
```

## Performance Characteristics

- **Single Stock Analysis**: 2-5 seconds per stock
- **Batch Processing**: ~2000 stocks in ~2.2-2.4 hours (2 threads) - batch runs skip DCF's extra scenarios and live peer comparison (Base Case / config-only multiples instead) to keep this reasonable at full-exchange scale; see [ARCHITECTURE.md](ARCHITECTURE.md) for the trade-off
- **API Processing**: Background jobs with status tracking
- **Memory Efficiency**: Incremental CSV writing for large datasets
- **Scalability**: Horizontal scaling via multiple API instances

## Output Formats

### Analysis Results
- **CSV Format**: Structured data for further analysis
- **JSON API**: Real-time programmatic access
- **Interactive Dashboard**: Visual exploration and filtering

### Key Metrics
- **Price Targets**: Method-specific fair value estimates
- **Recommendations**: Buy/Hold/Sell with confidence scores
- **Alignment Scores**: Agreement with professional analysts
- **Quality Grades**: Data reliability and analysis confidence

## Known Limitations

### News Data Freshness (yfinance API)
- **Issue**: For small-cap stocks, yfinance may return stale/cached news that doesn't match Yahoo Finance website
- **Cause**: yfinance library uses a different API endpoint than the website with slower update cycles
- **Impact**: Small-cap stocks may show news from weeks/months ago instead of latest articles
- **Workaround**: None available - this is a yfinance library limitation
- **Note**: Large-cap stocks (AAPL, MSFT, etc.) typically have fresher news data

## Recent Updates & Fixes (August 2026)

### New "Live Analysis" Dashboard Page
- **Added**: `live_analysis.py` - a redesigned real-time analysis page (single-stock or watchlist-batch), pairing with the existing "Historical Analysis" page. Built as a new page reusing `thesis_generation_full.py`'s business logic via direct import, rather than modifying that page in place - it stays in production during the transition.
- **UX changes**: collapsible Configure section (collapses automatically once results exist), a native interactive summary table (row selection) instead of a hand-rolled button list, the old page's 13 flat analyzer tabs collapsed into 5 grouped tabs plus a dedicated Thesis tab, and a persistent LLM provider/model row.
- **Visual changes**: label/value pairs render as compact HTML tables instead of boxed `st.metric` cards (avoids long labels/values getting clipped), secondary content (full business summary, financial charts) uses a popover instead of an always-expanded section, and all expanders share a consistent "top accent stripe" style.
- **Fixed**: a UTF-8 decoding bug in `load_llm_config()` that mangled the LLM provider icons (e.g. Groq's 🚀) on Windows.

### Batch Analysis Performance
- **Issue**: batch runs across a full exchange (e.g. ~2000 ASX tickers) had roughly doubled in runtime (from ~2.2-2.4 hours to ~6-12 hours) and were failing frequently, especially on ASX/NYSE.
- **Cause**: the DCF analyzer's automatic Bull/Bear/Rate-Shock/Forward-Guidance scenarios and the comparable analyzer's live peer screening/fetching - both genuinely valuable for one-at-a-time interactive analysis - were also running unconditionally for every stock in a batch run, adding up to ~12 extra yfinance calls per stock for data (DCF scenario detail, peer tickers/relative position) the batch CSV output never actually reads.
- **Fix**: `BatchAnalysisService` now registers `DCFAnalyzer(run_preset_scenarios=False)` and `ComparableAnalyzer(use_peer_comparison=False)`, so batch runs compute DCF Base Case and config-only comparable multiples only. The dashboard/API path is unchanged and keeps the full scenario/peer-comparison behavior. See [ARCHITECTURE.md](ARCHITECTURE.md) for details.

## Recent Updates & Fixes (December 2024)

### LLM Provider Integration
- **Multi-Provider Support**: OpenAI, Anthropic, Groq, and Ollama with automatic fallback
- **Environment Configuration**: Secure API key management with .env support
- **Provider Factory Pattern**: Centralized LLM provider management and selection
- **Error Handling**: Robust fallback chain for provider failures

### Financial Data & Visualization
- **JSON Serialization**: Fixed Pandas Timestamp serialization errors in Yahoo Finance provider
- **Data Structure**: Updated financial data extraction to handle serialized format (date->field->value)
- **Interactive Charts**: Added revenue, income, and cash flow trend visualization in modals
- **Chart Ordering**: Chronological display (oldest to newest) for better trend analysis
- **Modal Enhancement**: Maximize/restore functionality for detailed financial analysis

### Dashboard Improvements
- **Syntax Fixes**: Resolved incomplete try statements and invalid f-string format specifiers
- **Responsive Design**: Better modal scaling and layout management
- **Financial Cards**: Enhanced display with proper data extraction and error handling
- **Chart Legends**: Color-coded legends for income and cash flow chart interpretation

### Technical Debt Resolution
- **Error Handling**: Comprehensive exception handling in financial data processing
- **Code Quality**: Fixed syntax errors and improved code maintainability
- **Data Validation**: Better handling of missing or malformed financial data
- **Performance**: Optimized chart generation and modal rendering

This framework provides end-to-end stock analysis capabilities from bulk processing to detailed individual analysis, with professional-grade alignment validation, LLM-powered insights, and interactive exploration tools.