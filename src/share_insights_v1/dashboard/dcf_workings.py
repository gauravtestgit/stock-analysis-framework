"""Step-by-step workings for a DCF or residual income Base Case, laid out so
each number can be checked by hand from the ones above it.

build_workings() turns an analyzer result into sections of
(step, calculation, result) rows plus a projection table; no Streamlit here,
so it can be tested directly. render_workings() in thesis_workflow.py draws them.
Older saved results lack some inputs; those steps show what they can.
"""
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from src.share_insights_v1.utils.currency import conversion_caption


@dataclass
class Section:
    title: str
    rows: List[tuple] = field(default_factory=list)   # (step, calculation, result)
    note: Optional[str] = None
    table: Optional[Dict[str, Any]] = None            # {'columns': [...], 'rows': [[...]]}


# ---------- number formatting ----------

def money(x: Optional[float], decimals: int = 2) -> str:
    """$2,717.40B / $655.15B / $37.76M / $1,234, keeping the sign. Trillions
    stay in billions so a column shares one unit and keeps enough digits to
    check by hand."""
    if x is None:
        return 'n/a'
    sign = '−' if x < 0 else ''
    a = abs(x)
    for size, suffix in ((1e9, 'B'), (1e6, 'M')):
        if a >= size:
            return f"{sign}${a / size:,.{decimals}f}{suffix}"
    return f"{sign}${a:,.0f}"


def per_share(x: Optional[float]) -> str:
    if x is None:
        return 'n/a'
    return f"{'−' if x < 0 else ''}${abs(x):,.2f}"


def pct(x: Optional[float], decimals: int = 2) -> str:
    if x is None:
        return 'n/a'
    return f"{'−' if x < 0 else ''}{abs(x) * 100:.{decimals}f}%"


def count(x: Optional[float]) -> str:
    """Share counts: 14.53B, 845.2M."""
    if x is None:
        return 'n/a'
    for size, suffix in ((1e9, 'B'), (1e6, 'M')):
        if abs(x) >= size:
            return f"{x / size:,.2f}{suffix}"
    return f"{x:,.0f}"


# ---------- shared steps ----------

def _cost_of_equity_rows(dc: Dict) -> List[tuple]:
    rf, beta, ke = dc.get('risk_free_rate'), dc.get('beta'), dc.get('cost_equity')
    rows = []
    rf_note = dc.get('risk_free_rate_source') or ''
    observed = dc.get('risk_free_rate_observed')
    if observed is not None and rf is not None and abs(observed - rf) > 1e-9:
        rf_note = f"{rf_note}; observed {pct(observed)}, floored".lstrip('; ')
    rows.append(('Risk-free rate', rf_note, pct(rf)))
    if beta is not None:
        rows.append(('Beta', dc.get('beta_source') or '', f"{beta:.2f}"))
    if dc.get('cost_of_equity_method') == 'market_return' and dc.get('market_return') is not None:
        calc = f"{pct(rf)} + {beta:.2f} × ({pct(dc['market_return'])} − {pct(rf)})"
    elif None not in (rf, beta, dc.get('equity_risk_premium')):
        calc = f"{pct(rf)} + {beta:.2f} × {pct(dc['equity_risk_premium'])} premium"
    else:
        calc = ''
    rows.append(('Cost of equity', calc, pct(ke)))
    return rows


def _price_rows(result: Dict, model_price: Optional[float]) -> List[tuple]:
    """Analyzer discount (if any) and the comparison with today's price."""
    rows = []
    predicted = result.get('predicted_price')
    if model_price and predicted is not None and abs(predicted - model_price) > 1e-6:
        discount = 1 - predicted / model_price
        rows.append(('Company-type discount', f"{per_share(model_price)} × (1 − {pct(discount, 0)})",
                     per_share(predicted)))
    current = result.get('current_price')
    if current and predicted is not None:
        upside = predicted / current - 1
        rows.append(('vs current price', f"{per_share(predicted)} vs {per_share(current)}",
                     f"{'+' if upside >= 0 else ''}{pct(upside, 1)}"))
    return rows


def _discount_factor(rate: float, year: int) -> float:
    return 1 / (1 + rate) ** year


# ---------- FCF DCF ----------

def _dcf_sections(result: Dict) -> List[Section]:
    dc = result.get('dcf_calculations', {})
    wacc = dc.get('wacc')
    years = dc.get('projection_years') or len(dc.get('projected_free_cash_flows') or []) or 5
    sections = []

    # 1. Discount rate
    s = Section('1. Discount rate (WACC)', _cost_of_equity_rows(dc))
    rf, kd = dc.get('risk_free_rate'), dc.get('cost_of_debt')
    if kd is not None:
        spread = dc.get('credit_spread')
        cover = dc.get('interest_coverage')
        why = f"{dc.get('credit_rating', '')}, interest cover {cover:.1f}×" if cover is not None \
            else f"{dc.get('credit_rating', '')}, interest cover not reported"
        calc = f"{pct(rf)} + {pct(spread)} spread ({why})" if spread is not None else ''
        s.rows.append(('Cost of debt', calc, pct(kd)))
        tax = dc.get('tax_rate')
        basis = (dc.get('tax_basis') or '').replace('statutory:', 'statutory, ').replace('_', ' ')
        s.rows.append(('After tax', f"{pct(kd)} × (1 − {pct(tax, 1)}) ({basis})" if tax is not None else '',
                       pct(dc.get('after_tax_cost_of_debt'))))
    wd = dc.get('debt_weight')
    if wd is not None:
        we = dc.get('equity_weight', 1 - wd)
        s.rows.append(('WACC', f"{pct(we, 1)} × {pct(dc.get('cost_equity'))} + {pct(wd, 1)} × "
                               f"{pct(dc.get('after_tax_cost_of_debt'))} ({dc.get('debt_weight_basis', '')} weights)",
                       pct(wacc)))
    else:
        s.rows.append(('WACC', '', pct(wacc)))
    sections.append(s)

    # 2. Cash flow forecast
    fcfs = dc.get('projected_free_cash_flows') or []
    pvs = dc.get('present_value_free_cash_flows') or []
    g = dc.get('fcf_cagr')
    base = dc.get('base_fcf')
    params = result.get('parameters_used', {})
    s = Section(f'2. Free cash flow forecast ({years} years)')
    growth = f"{pct(g)} a year" if g is not None else 'n/a'
    cap = params.get('max_cagr')
    if base is not None and base < 0:
        s.note = (f"Latest FCF {money(base)} (negative): losses shrink by {growth} "
                  f"(FCF × (1 − growth)^year). Each year is discounted at WACC {pct(wacc)}.")
    else:
        s.note = (f"Latest FCF {money(base)} grows {growth} (historical growth"
                  f"{f', capped at {cap}' if cap else ''}). Each year is discounted at WACC {pct(wacc)}.")
    addback = dc.get('interest_addback') or {}
    if addback.get('applied'):
        s.rows.append(('Reported FCF', 'operating cash flow − capex; interest paid is already taken out',
                       money(addback.get('reported_fcf'))))
        s.rows.append(('Add back interest', f"{money(addback.get('interest_paid'))} interest paid × "
                                            f"(1 − {pct(addback.get('tax_rate'), 1)})",
                       money(addback.get('amount'))))
        s.rows.append(('FCF before interest', 'what the whole business produces; debt is subtracted in step 4',
                       money(base)))
    elif addback.get('reason'):
        s.note += f" Free cash flow is not adjusted for interest: {addback['reason']}."
    rows = []
    for t, (fcf, pv) in enumerate(zip(fcfs, pvs), 1):
        rows.append([str(t), money(fcf), f"{_discount_factor(wacc, t):.4f}" if wacc is not None else 'n/a', money(pv)])
    rows.append(['Total', '', '', money(dc.get('pv_fcf'))])
    s.table = {'columns': ['Year', 'FCF', '1 ÷ (1 + WACC)^year', 'Present value'], 'rows': rows}
    sections.append(s)

    # 3. Terminal value
    s = Section(f'3. Terminal value (end of year {years})')
    tg = dc.get('terminal_growth')
    tv_pg = dc.get('terminal_value_pg')
    fcf_n = dc.get('fcf_future')
    if tv_pg:
        tg_text = pct(tg) if tg is not None else 'g'
        s.rows.append(('Perpetuity growth', f"FCF {money(fcf_n)} × (1 + {tg_text}) ÷ ({pct(wacc)} − {tg_text})",
                       money(tv_pg)))
    else:
        s.rows.append(('Perpetuity growth', f"not used: final-year FCF {money(fcf_n)} is not positive", '—'))
    tv_mult = dc.get('terminal_value_ebitda_multiple')
    mult = dc.get('ev_ebitda_multiple_used')
    ebitda_n = dc.get('ebitda_future')
    if tv_mult and tv_mult > 0:
        detail = ''
        if dc.get('base_ebitda') is not None and dc.get('ebitda_cagr') is not None:
            detail = f" (latest {money(dc['base_ebitda'])}, {pct(dc['ebitda_cagr'])} a year)"
        reported = dc.get('ev_ebitda_multiple')
        basis = dc.get('ev_ebitda_multiple_basis')
        mult_note = ''
        if basis == 'capped' and reported is not None:
            mult_note = f"; reported {reported:.1f}× capped at {mult:.0f}×"
        elif reported is not None and mult is not None and abs(reported - mult) > 1e-6:
            # older stored runs replaced a multiple above 25x with the sector's
            mult_note = (f"; reported {reported:.1f}× is above 25×, so the sector multiple is used"
                         if reported > 0 else "; no usable reported multiple, so the sector multiple is used")
        s.rows.append(('Exit multiple', f"EBITDA {money(ebitda_n)}{detail} × {mult:.1f}×{mult_note}", money(tv_mult)))
    else:
        s.rows.append(('Exit multiple', f"not used: final-year EBITDA {money(ebitda_n)} is not positive", '—'))
    avg = dc.get('average_terminal_value')
    if tv_pg and tv_mult and tv_pg > 0 and tv_mult > 0:
        s.rows.append(('Average', f"({money(tv_pg)} + {money(tv_mult)}) ÷ 2", money(avg)))
    else:
        s.rows.append(('Terminal value', 'the one method available', money(avg)))
    s.rows.append(('Present value', f"{money(avg)} × {_discount_factor(wacc, years):.4f}" if wacc is not None else '',
                   money(dc.get('pv_terminal_value'))))
    factor = dc.get('terminal_adjustment_factor')
    adjusted = dc.get('adjusted_terminal_value')
    if factor is not None and factor < 1 - 1e-9:
        cap_ratio = dc.get('max_terminal_value_ratio')
        calc = (f"terminal capped at {pct(cap_ratio, 0)} of value: PV of FCF {money(dc.get('pv_fcf'))} × "
                f"{pct(cap_ratio, 0)} ÷ {pct(1 - cap_ratio, 0)}") if cap_ratio else 'terminal value capped'
        s.rows.append(('Capped', calc, money(adjusted)))
    ratio = dc.get('terminal_ratio')
    if ratio is not None:
        s.note = f"{pct(ratio, 0)} of enterprise value comes from the terminal value (before any cap)."
    gap = dc.get('terminal_method_gap') or {}
    if gap.get('ratio'):
        s.rows.append(('Methods compared', f"exit {money(tv_mult)} ÷ perpetuity {money(tv_pg)}; the exit value "
                                           f"assumes {pct(gap.get('implied_growth'), 1)} growth forever "
                                           f"vs {pct(tg, 1)} in the perpetuity method",
                       f"{gap['ratio']:.1f}×"))
        if gap.get('flag'):
            side = ('The exit multiple implies much faster growth than the perpetuity method'
                    if gap['flag'] == 'exit_high' else
                    'The exit multiple implies much slower growth than the perpetuity method')
            warning = (f"⚠️ The two methods disagree ({gap['ratio']:.1f}×). {side}, so the average hides "
                       f"an uncertain value; confidence is lowered one step.")
            s.note = f"{warning} {s.note or ''}".strip()
    sections.append(s)

    # 4. Value per share
    s = Section('4. Value per share')
    s.rows.append(('Enterprise value', f"PV of FCF {money(dc.get('pv_fcf'))} + PV of terminal {money(adjusted)}",
                   money(dc.get('enterprise_value'))))
    debt, cash = dc.get('total_debt'), dc.get('total_cash')
    s.rows.append(('Net debt', f"debt {money(debt)} − cash {money(cash)}" if None not in (debt, cash) else '',
                   money(dc.get('adjusted_debt'))))
    s.rows.append(('Equity value', 'enterprise value − net debt', money(dc.get('equity_value'))))
    model_price = dc.get('original_share_price', dc.get('share_price'))
    shares = dc.get('shares_outstanding')
    if not shares and model_price:
        shares = dc.get('equity_value', 0) / model_price
    s.rows.append(('Per share', f"{money(dc.get('equity_value'))} ÷ {count(shares)} shares", per_share(model_price)))
    if dc.get('risk_discount'):
        s.rows.append(('Turnaround risk discount', f"{per_share(model_price)} × (1 − {pct(dc['risk_discount'], 0)})",
                       per_share(dc.get('share_price'))))
    s.rows += _price_rows(result, dc.get('share_price'))
    sections.append(s)
    return sections


# ---------- residual income ----------

def _residual_income_sections(result: Dict) -> List[Section]:
    dc = result.get('dcf_calculations', {})
    ke = dc.get('cost_equity')
    g = dc.get('terminal_growth')
    projection = dc.get('projection') or []
    years = len(projection)
    sections = [Section('1. Cost of equity', _cost_of_equity_rows(dc))]

    # 2. Starting point
    s = Section('2. Returns and payout')
    s.rows.append(('Book equity', f"latest common equity ({per_share(dc.get('book_value_per_share'))} a share)",
                   money(dc.get('book_value'))))
    if dc.get('roe_basis') == 'ending_equity':
        roe_calc = 'net income ÷ year-end equity (only one year reported)'
    else:
        roe_calc = f"net income ÷ opening equity, summed over {dc.get('roe_years')} years"
    s.rows.append(('Recent ROE', roe_calc, pct(dc.get('roe_recent'))))
    start, recent = dc.get('roe_start'), dc.get('roe_recent')
    if start is not None and recent is not None and abs(start - recent) > 1e-9:
        s.rows.append(('Starting ROE', f"{pct(recent)} {'+' if start > recent else '−'} {pct(abs(start - recent))} adjustment",
                       pct(start)))
    s.rows.append(('Payout', '(dividends + buybacks) ÷ net income, same years', pct(dc.get('payout_ratio'), 1)))
    lr, persistence = dc.get('long_run_roe'), dc.get('excess_return_persistence')
    if start is not None and ke is not None and start > ke:
        lr_calc = f"{pct(ke)} + {pct(persistence, 0)} × ({pct(start)} − {pct(ke)})"
    else:
        lr_calc = 'ROE below the cost of equity recovers to it'
    s.rows.append(('Long-run ROE', lr_calc, pct(lr)))
    sections.append(s)

    # 3. Projection
    s = Section(f'3. Residual income forecast ({years} years)')
    s.note = (f"ROE fades in a straight line to the long-run ROE. Residual income = (ROE − {pct(ke)}) × opening book; "
              f"book grows by ROE × (1 − {pct(dc.get('payout_ratio'), 1)} payout).")
    rows = [[str(p['year']), pct(p['roe']), money(p['opening_book_value']), money(p['residual_income']),
             money(p['pv_residual_income'])] for p in projection]
    rows.append(['Total', '', '', '', money(dc.get('pv_residual_income'))])
    s.table = {'columns': ['Year', 'ROE', 'Opening book', 'Residual income', 'Present value'], 'rows': rows}
    sections.append(s)

    # 4. Terminal value
    s = Section(f'4. Terminal value (after year {years})')
    book_next = dc.get('terminal_book_value')
    if book_next is None and projection:
        last = projection[-1]
        book_next = last['opening_book_value'] * (1 + last['roe'] * (1 - (dc.get('payout_ratio') or 0)))
    s.rows.append(('Terminal value', f"({pct(lr)} − {pct(ke)}) × book {money(book_next)} ÷ ({pct(ke)} − {pct(g)})",
                   money(dc.get('terminal_value'))))
    if ke is not None and years:
        s.rows.append(('Present value', f"{money(dc.get('terminal_value'))} × {_discount_factor(ke, years):.4f}",
                       money(dc.get('pv_terminal_value'))))
    ratio = dc.get('terminal_ratio')
    if ratio is not None:
        s.note = f"{pct(ratio, 0)} of the value comes from the terminal value."
    sections.append(s)

    # 5. Value per share
    s = Section('5. Value per share')
    s.rows.append(('Equity value', f"book {money(dc.get('book_value'))} + PV of residual income "
                                   f"{money(dc.get('pv_residual_income'))} + PV of terminal {money(dc.get('pv_terminal_value'))}",
                   money(dc.get('equity_value'))))
    price = dc.get('share_price')
    shares = dc.get('shares_outstanding') or (dc.get('equity_value', 0) / price if price else None)
    s.rows.append(('Per share', f"{money(dc.get('equity_value'))} ÷ {count(shares)} shares", per_share(price)))
    if dc.get('implied_price_to_book') is not None:
        s.rows.append(('Price to book', f"{per_share(price)} ÷ {per_share(dc.get('book_value_per_share'))}",
                       f"{dc['implied_price_to_book']:.2f}×"))
    s.rows += _price_rows(result, price)
    sections.append(s)
    return sections


def build_workings(result: Dict) -> List[Section]:
    """Sections for a Base Case analyzer result (top level of the DCF result)."""
    dc = result.get('dcf_calculations') or {}
    if not dc:
        return []
    sections = (_residual_income_sections(result) if dc.get('valuation_model') == 'residual_income'
                else _dcf_sections(result))
    converted = conversion_caption(dc.get('currency_conversion'))
    if converted:
        sections[0].note = ' '.join(filter(None, (converted, sections[0].note)))
    return sections


def settings_line(result: Dict) -> str:
    """One line with the sector settings the Base Case used."""
    p = result.get('parameters_used') or {}
    where = ' / '.join(x for x in (p.get('sector'), p.get('industry')) if x)
    if p.get('model', '').startswith('Residual income'):
        parts = [f"{p.get('forecast_years')} forecast years", f"{p.get('excess_return_persistence')} of excess return kept long run",
                 f"terminal growth {p.get('terminal_growth')}"]
        if p.get('roe_adjustment'):
            parts.append(f"ROE adjustment {p['roe_adjustment']}")
    else:
        cap = p.get('max_terminal_value_ratio')
        parts = [f"growth cap {p.get('max_cagr')}", f"terminal growth {p.get('terminal_growth')}",
                 f"terminal value cap {'off' if cap in (None, '100%') else cap}"]
    quality = p.get('quality_adjustment')
    return (f"Settings for {where}{f' (quality {quality})' if quality else ''}: " + ', '.join(parts) + '.'
            if where else ', '.join(parts) + '.')


def to_markdown(rows: List[List[str]], columns: List[str], right_aligned=()) -> str:
    """A markdown table; columns whose index is in right_aligned line up on
    the right (numbers). $ is escaped so Streamlit doesn't read it as LaTeX."""
    def cell(v):
        return str(v).replace('|', '/').replace('$', '\\$')
    lines = ['| ' + ' | '.join(cell(c) for c in columns) + ' |',
             '|' + '|'.join('---:' if i in right_aligned else '---' for i in range(len(columns))) + '|']
    lines += ['| ' + ' | '.join(cell(v) for v in r) + ' |' for r in rows]
    return '\n'.join(lines)
