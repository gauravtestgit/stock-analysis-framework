"""Checks the DCF custom-scenario form's risk-free rate: always editable,
starts at the Base Case rate, sends no override when left alone and the
entered rate when changed. Renders the form with Streamlit's AppTest and
captures the API request. No network.

Run: python -m src.share_insights_v1.tests.test_dcf_custom_scenario_form
"""
from streamlit.testing.v1 import AppTest

from ..dashboard.thesis_workflow import custom_risk_free_override


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def _app():
    import streamlit as st
    from unittest import mock
    from src.share_insights_v1.dashboard import thesis_workflow

    response = mock.Mock(status_code=200)
    response.json.return_value = {'scenario': {}}

    def fake_post(url, json=None):
        st.session_state['sent'] = json
        return response

    with mock.patch.object(thesis_workflow.requests, 'post', side_effect=fake_post):
        thesis_workflow.display_dcf_custom_scenario_form('TEST', st.session_state.get('base_dc'))


def _render(base_dc):
    at = AppTest.from_function(_app, default_timeout=30)
    at.session_state['base_dc'] = base_dc
    at.run()
    return at


def _submit(at):
    next(b for b in at.button if 'Run Custom' in b.label).click().run()
    return at.session_state['sent']


def test_helper(results):
    results.append(check('unchanged rate -> no override', custom_risk_free_override(4.88, 0.0488) is None))
    results.append(check('rounding noise -> no override', custom_risk_free_override(4.88, 0.048812) is None))
    results.append(check('changed rate -> fraction', abs(custom_risk_free_override(5.5, 0.0488) - 0.055) < 1e-12))
    results.append(check('no Base Case rate -> always sent', abs(custom_risk_free_override(4.5, None) - 0.045) < 1e-12))
    results.append(check('zero is a valid override', custom_risk_free_override(0.0, 0.0488) == 0.0))


def test_form(results):
    at = _render({'risk_free_rate': 0.0488, 'risk_free_rate_source': 'US 10-year Treasury (^TNX)'})
    results.append(check('renders without errors', not at.exception, f"{[e.value for e in at.exception]}"))
    rf = at.number_input(key='dcf_custom_rf_TEST')
    results.append(check('rate field is editable', not rf.disabled))
    results.append(check('starts at the Base Case rate', abs(rf.value - 4.88) < 1e-9, f"{rf.value}"))
    results.append(check('help names the source', 'US 10-year Treasury' in (rf.help or '')))
    results.append(check('no override checkbox', len(at.checkbox) == 0))

    sent = _submit(at)
    results.append(check('untouched: no override sent', sent['risk_free_rate_override'] is None))

    at.number_input(key='dcf_custom_rf_TEST').set_value(5.5).run()
    sent = _submit(at)
    results.append(check('changed: entered rate sent', abs(sent['risk_free_rate_override'] - 0.055) < 1e-12,
                         f"{sent['risk_free_rate_override']}"))
    results.append(check('other fields still sent', 'default_terminal_growth' in sent and 'cost_of_equity_method' in sent))

    # Older results without the rate: starts at the config default, and any
    # submitted value counts as an override
    at = _render({})
    rf = at.number_input(key='dcf_custom_rf_TEST')
    results.append(check('no Base Case rate: starts at config default', abs(rf.value - 4.5) < 1e-9, f"{rf.value}"))
    sent = _submit(at)
    results.append(check('no Base Case rate: value sent', abs(sent['risk_free_rate_override'] - 0.045) < 1e-12))


def main():
    results = []
    test_helper(results)
    test_form(results)
    print(f"\n{sum(results)}/{len(results)} passed")


if __name__ == '__main__':
    main()
