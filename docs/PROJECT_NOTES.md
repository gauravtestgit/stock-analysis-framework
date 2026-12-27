# Project notes

Decisions, intended behaviours and parked work that the code and git history
don't explain on their own. Keep entries short, give dates as absolute dates,
and delete an entry once it stops being true.

## Known behaviours (not bugs)

### Batch and interactive runs give different Comparable numbers

The same ticker on the same day can show different **Comparable** values in
the UI (Live Analysis, through `api/service.py`) and in batch runs
(`test_batch_analysis` → `batch_analysis_service_quant.py`). This is
deliberate.

- Batch registers `ComparableAnalyzer(use_peer_comparison=False)` and
  `DCFAnalyzer(run_preset_scenarios=False)`. That cut ~2000-stock ASX runs
  from 6–12 h to ~2.3 h.
- Comparable: batch uses only the static sector multiples from config.
  Interactive blends `(config + peer average) / 2` for each multiple, and
  fills `peer_averages`, `relative_position` and `peer_insights`.
- DCF: the Base Case is the same either way. Batch just skips the four
  extra scenarios (Bull, Bear, Rate Shock, Forward Guidance).
- Effect: the Historical Analysis "Bullish Convergence" table treats every
  method's target as equally reliable, so a stock can cross or miss the 20%
  threshold because of which pipeline made its Comparable value. The owner
  chose to leave the table as it is, with no flag or footnote.

### Single-stock analysis takes about 50 seconds

A single stock and a 4-stock watchlist both take about 50 s. That time is a
floor set by LLM calls that run one after another, not by thread-pool
limits.

- The analyzers run in parallel, so the slowest one sets the pace:
  `business_model_analyzer` makes 5 LLM calls in sequence,
  `ai_insights_analyzer` 4, and `news_sentiment_analyzer` 2 plus scraping.
- `industry_analysis_analyzer` then runs after them (it needs their results)
  and adds 6 more calls in sequence.
- The fix is to run each analyzer's own LLM calls in parallel. The owner
  deferred this on 2026-08-18 because it needs focused testing. Don't start
  it unprompted.
- Untested: above 4 stocks at once, the LLM call volume may hit provider
  rate limits.

### Live Analysis is the analysis page

The old Thesis Generation Full page was deleted on 2026-12-13.
`dashboard/pages/live_analysis.py` is the single-stock and watchlist page.
The shared functions it uses (analyze_single_stock, analyze_watchlist_batch,
the display_*_details renderers, generate_investment_thesis) live in
`dashboard/thesis_workflow.py`. Older docs and changelog entries may still
mention the old page.

Historical Analysis → Individual reuses `render_stock_detail(..., live=False)`
from live_analysis to show stored runs. Stored runs keep every analyzer's
raw output but not the company metrics. Price, sector and name are fetched
fresh, which the page states.

### Foreign reporters are converted to the trading currency

`YahooFinanceProvider` converts reported figures when Yahoo's
`financialCurrency` differs from `currency` (SONY, JD, BHP.AX, XRO.AX).
Helpers are in `utils/currency.py`. Decisions behind it:
- Today's rate is used for every year, so currency moves don't leak into
  growth rates. The risk-free rate stays that of the reporting currency.
- Yahoo's EPS is already in the trading currency; don't convert it again.
  Its EV/EBITDA, P/S and (for some ADRs) book value per share mix currencies
  or share bases, so they are recalculated.
- Converted stocks use `impliedSharesOutstanding`: RIO.AX's
  `sharesOutstanding` covers only the Australian line.
- With no rate, or prices in pence (London), DCF, Comparable and Startup
  return an error instead of a value in the wrong currency.
- Peers get the same treatment (`yahoo_peer_provider.py`): EV/EBITDA, P/S
  and P/B are recalculated, and a peer that can't be converted keeps only
  P/E.

### How Comparable picks peers (Live Analysis only)

- Industry first. Yahoo's screener can't search industry names with " - "
  in them (most: "Software - Infrastructure", "Banks - Diversified"), and
  yfinance wrongly rejects some it can ("Oil & Gas Midstream"). Those come
  from Yahoo's industry page for US stocks, and for ASX/NZX from the
  sector's companies whose own industry matches (adds 3-5 s).
- Over-the-counter lines are left out, one listing per company.
- Up to 5 closest in size: within 5x when 3+ are, otherwise within 30x.
  Topped up from the sector to 3 only when the industry is thinner.
- 30x is a compromise: 20x lost GM for TSLA and PDD for AMZN, 50x kept
  $2-5B biotechs as CSL.AX's peers. AAPL has no industry peer within 30x.
- Peer values are medians, so one outlier (Prosus at 150x) doesn't move them.
- Growth names in a peer set still lift the result: MSFT's software peers
  (PLTR, CRWD, PANW) put its Comparable value at about 2x its price.

### P/E vs its own history (Comparable, Live Analysis only)

Display only; batch runs skip it (`use_pe_history=False`).
- Yahoo's statements have no EPS row and only about 4 fiscal years. EPS is
  net income to common over the year-end share count (already split-adjusted),
  then Yahoo's trailing EPS from the latest quarter, so today's P/E matches
  Yahoo's. Annual EPS alone was up to a year stale (NVDA: 4.94 vs 9.31).
- Balance-sheet counts are ordinary shares, so they're scaled to the count
  behind the market cap when the two differ by more than 0.8-1.25x: ADRs that
  report in USD (BP 6 shares, HSBC and TSM 5) and BRK-B (A shares).
- P/E above 100x counts like a loss. A range needs 2 years of usable weeks:
  BP, with near-zero 2024-25 earnings, gets none.
- Growth stocks look cheap against their own past (NVDA median 46x, today
  15x), because the past multiples came from faster growth.

### DCF values free cash flow before interest

Free cash flow is discounted at WACC and net debt is subtracted, so the DCF
adds after-tax interest back to Yahoo's "Free Cash Flow" (operating cash flow
minus capex) when interest paid sits inside operating cash flow. Before
2026-12-21 lenders were counted twice; KMI went from $19.02 to $26.13.
`dcf_calculator/interest_addback.py` does it; the provider decides the section:
- "Interest Paid Cfo" / "Interest Paid Direct" (most ASX/NZX), or a US
  company (US GAAP puts interest in operating): added back.
- "Interest Paid Cff" (TLS.AX, ORG.AX, TSM, SAP): already before interest,
  nothing added.
- Not added when the latest year has no figure (AAPL), or interest paid is
  over 5x the income statement's interest expense (a lending arm: TM, GM).
- Known gap: F and DE have lending arms the 5x check doesn't catch. Their
  DCFs were already unreliable because the lending arm's debt is subtracted.
- QAN.AX falls when its FCF turns slightly positive: the engine then averages
  in a tiny perpetuity value instead of using the exit multiple alone.

### Mean-reversion bands (Technical tab, display only)

- `get_price_data` fetches 5 years once. `price_history` is still the last
  year, so the 52-week range, volatility and other indicators are unchanged.
- What's tested is the distance from the 200-day average, ln(price / average),
  not the price itself. Bands sit at the stock's typical distance ±1σ and ±2σ,
  so a stock that usually trades above its average isn't called stretched.
- The record counts stretches (|z| ≥ 1.5) that got back within 0.5σ inside
  60 trading days. It needs 5 stretches to give a verdict, and σ comes from the
  whole period, so it describes past behaviour; it isn't a backtest.
- Live check (2026-12-27): KO, CBA.AX, BHP.AX and AAPL strong (half-life of the
  gap 40–47 days); YUMC and FPH.NZ weak. Stocks with under ~2 years of prices
  get a message instead.

## Parked work (wait for the owner's go-ahead)

### DCF growth path (parked 2026-12-16)

Tested on 16 live stocks after the company-type fix (#115):
- Flat 5-year growth (current) sits between the two alternatives. Kept.
- Fading to terminal growth within 5 years: growth stocks fall 20–37% (MSFT
  Hold → Strong Sell). Too harsh.
- Holding 5 years, then fading over 5 more: growth stocks mostly rise (UBER
  +37%, F +81% to Strong Buy). Only sensible together with lower growth caps
  and no turnaround ×1.5.

Proposed, not built:
- Give every company type the same terminal growth (drop
  `terminal_growth_adjustment`; moves values 2–4%).
- Replace the stacked turnaround adjustments with one: the ×1.5 cap,
  multiples ×0.8, the 20% discount, the 30% cut in `cagr_calculations` and
  the engine risk discount.

Found, not fixed:
- `calculate_average_growth_rate` caps each year's growth at `default` (5%).
- `GrowthCalculator._handle_cyclical_growth` and `_apply_growth_constraints`
  are never called.

Leaving these as they are costs little: growth stocks come out about 1–4%
high and cyclicals 3–6% low, with no recommendation changes in the test.
Don't change the growth path without recalibrating the caps.

### Merge business_model_analyzer's LLM calls (requested 2026-11-02)

`business_model_analyzer.py` makes 5 LLM calls in sequence that resend
similar context. They were split when the completion limit was about 2048
tokens. All providers now allow 8000 (`MAX_COMPLETION_TOKENS` in
`interfaces/llm_provider.py`). Before merging the calls, measure the combined
completion tokens against 8000. Reasoning tokens on open-ended fields are
large and hard to predict (915 of 2048 on one Porter's Five Forces call).

### RSI target price range

Merged. The calculator on the Technical tab solves for a constant daily
return that takes Wilder's RSI(14) into the target band. Because every day
moves the same way, the band narrows as the day count grows (price $150,
RSI ≈ 50, target 30–70: ±$17 at 1 day, ±$0.3 at 80 days). This is a known
limit of the model.

Two follow-ups are scoped but not built:
1. **Bootstrap** (~2 h): resample the stock's own daily returns, simulate
   thousands of N-day paths, and report the 10th–90th percentile prices of
   the paths that end inside the target RSI band. Weakness: it ignores
   momentum in real returns.
2. **Backtest view** (~2.5 h): for each date over the past ~2 years, predict
   a band with the current model and compare it with the real price N days
   later. Report the hit rate. Build it as a separate panel.
