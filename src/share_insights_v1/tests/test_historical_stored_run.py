"""Checks Historical Analysis's stored-run view: the service rebuilds a run in
the live /analyze shape, and Live Analysis's stock-detail view renders it in
stored-run mode (no Thesis tab, no DCF custom-scenario form, reduced
Overview) while the live mode keeps them. No network, no database.

Run: python -m src.share_insights_v1.tests.test_historical_stored_run
"""
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from streamlit.testing.v1 import AppTest

from ..services.storage import historical_analysis_service as has


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return bool(ok)


RUN_DATE = datetime(2026, 10, 18, 20, 46)


def _row(analysis_type, raw, rec='Buy', target=0.0, current=100.0, confidence='Medium'):
    return SimpleNamespace(analysis_type=analysis_type, raw_data=raw, recommendation=rec, target_price=target,
                           current_price=current, confidence=confidence, analysis_date=RUN_DATE)


ROWS = [
    _row('dcf', {'method': 'DCF Analysis', 'recommendation': 'Strong Sell', 'predicted_price': 80.0,
                 'confidence': 'Medium', 'upside_downside_pct': -20.0, 'dcf_calculations': {}, 'scenarios': {}},
         rec='Strong Sell', target=80.0),
    _row('technical', {'recommendation': 'Buy', 'predicted_price': 115.0, 'confidence': 'N/A',
                       'rsi_14': 55.0, 'current_price': 100.0}, target=115.0),
    _row('analyst_consensus', {'recommendation': 'Buy', 'predicted_price': 120.0, 'confidence': 'High',
                               'num_analysts': 30}, target=120.0),
    _row('final_recommendation', {'final_recommendation': {'recommendation': 'Hold', 'target_price': 105.0,
                                                           'confidence': 'Low'},
                                  'company_type': 'growth_profitable'}, rec='Hold', target=105.0),
]


def _service_run(rows, ticker='TEST', conversion=None):
    query = mock.Mock()
    query.filter.return_value.all.return_value = rows
    session = mock.Mock()
    session.query.return_value = query
    with mock.patch.object(has, 'SessionLocal', return_value=session), \
         mock.patch.object(has, '_fetch_live_classification',
                           return_value=('Technology', 'Software', 'B', 'Test Corp', conversion)):
        return has.HistoricalAnalysisService().get_analysis_run(ticker, 'abc')


def test_service(results):
    run = _service_run(ROWS)
    results.append(check('analyses keyed by type', set(run['analyses']) == {'dcf', 'technical', 'analyst_consensus'}))
    results.append(check('analysis raw_data kept whole', run['analyses']['dcf']['predicted_price'] == 80.0))
    results.append(check('final recommendation', run['final_recommendation'] ==
                         {'recommendation': 'Hold', 'target_price': 105.0, 'confidence': 'Low'}))
    results.append(check('company type', run['company_type'] == 'growth_profitable'))
    results.append(check('run price and today\'s classification in financial_metrics',
                         run['financial_metrics'] == {'current_price': 100.0, 'sector': 'Technology',
                                                      'industry': 'Software', 'long_name': 'Test Corp'}))
    results.append(check('flagged partial', run['financial_metrics_partial'] is True and run['quality_grade'] == 'B'))
    results.append(check('run date', run['analysis_date'] == RUN_DATE))
    results.append(check('attention note looked up', 'attention_note' in run and run['attention_note'] is None))
    results.append(check('attention-listed ticker gets its note', _service_run(ROWS, 'BRK-B')['attention_note']))

    # Runs saved before currency conversion existed
    conv = {'from_currency': 'JPY', 'to_currency': 'USD', 'rate': 0.0062, 'as_of': '2026-12-18', 'problem': None}
    note = _service_run(ROWS, conversion=conv)['attention_note'] or ''
    results.append(check('unconverted stored run is flagged', 'JPY' in note and 'saved before' in note))
    converted_rows = [_row('dcf', {'predicted_price': 80.0, 'dcf_calculations': {'currency_conversion': conv}})]
    results.append(check('converted stored run is not flagged',
                         _service_run(converted_rows, conversion=conv)['attention_note'] is None))
    results.append(check('run without valuations is not flagged',
                         _service_run(ROWS[1:], conversion=conv)['attention_note'] is None))

    # A run saved without its final_recommendation raw_data falls back to the row
    bare_final = ROWS[:3] + [_row('final_recommendation', None, rec='Sell', target=90.0, confidence='High')]
    run = _service_run(bare_final)
    results.append(check('final from row when raw_data missing', run['final_recommendation'] ==
                         {'recommendation': 'Sell', 'target_price': 90.0, 'confidence': 'High'}))
    results.append(check('no final row at all', _service_run(ROWS[:3])['final_recommendation'] == {}))
    results.append(check('unknown run -> None', _service_run([]) is None))


def _app():
    import streamlit as st
    from unittest import mock
    from src.share_insights_v1.dashboard.pages import live_analysis
    from src.share_insights_v1.dashboard.components.theme import inject_theme_css
    inject_theme_css()
    with mock.patch.object(live_analysis, 'render_generate_thesis_section',
                           lambda ticker, data: st.markdown('THESIS SECTION')):
        live_analysis.render_stock_detail('TEST', st.session_state['run'], live=st.session_state['live'])


def _render(run, live):
    at = AppTest.from_function(_app, default_timeout=60)
    at.session_state['run'] = run
    at.session_state['live'] = live
    at.run()
    return at


def test_render(results):
    run = _service_run(ROWS)
    run['analysis_date'] = str(run['analysis_date'])

    at = _render(run, live=False)
    tabs = [t.label for t in at.tabs]
    text = ' '.join(m.value for m in at.markdown) + ' '.join(c.value for c in at.caption)
    results.append(check('stored run renders without errors', not at.exception, f"{[e.value for e in at.exception]}"))
    results.append(check('stored run: no Thesis tab', tabs == ['Overview', 'Valuation', 'Market Signals', 'Qualitative', 'News'],
                         f"{tabs}"))
    results.append(check('stored run: no custom scenario form', not any('Run Custom' in b.label for b in at.button)))
    results.append(check('stored run: overview says metrics weren\'t saved', "weren't saved with past runs" in text))
    results.append(check('stored run: header shows company name and run target', 'Test Corp' in text and '$105.00' in text))
    results.append(check('stored run: today\'s quality grade labelled', 'Quality Grade (today):** B' in text))
    results.append(check('stored run: missing float shown as N/A', 'Float Shares' in text and '0M' not in text))

    at = _render(run, live=True)
    tabs = [t.label for t in at.tabs]
    results.append(check('live renders without errors', not at.exception, f"{[e.value for e in at.exception]}"))
    results.append(check('live: Thesis tab kept', tabs[-1] == 'Thesis', f"{tabs}"))
    results.append(check('live: custom scenario form kept', any('Run Custom' in b.label for b in at.button)))


def main():
    results = []
    test_service(results)
    test_render(results)
    print(f"\n{sum(results)}/{len(results)} passed")


if __name__ == '__main__':
    main()
