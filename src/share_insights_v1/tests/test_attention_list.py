"""Checks the attention list: lookup, that the orchestrator attaches the note,
that the API response carries it and that the batch CSVs write it. No network.

Run: python -m src.share_insights_v1.tests.test_attention_list
"""
import csv
import os
import tempfile
from unittest import mock

from ..config import attention_list
from ..config.attention_list import attention_note, ATTENTION_LIST
from ..api.models import AnalysisResponse
from ..services.orchestration.analysis_orchestrator import AnalysisOrchestrator
from ..services.batch.batch_analysis_service import BatchAnalysisService
from ..services.batch.batch_analysis_service_quant import BatchAnalysisService as QuantBatchAnalysisService


def check(name, ok, detail=''):
    print(f"{'PASS' if ok else 'FAIL'}  {name} {detail}")
    return ok


def _orchestrate(ticker):
    provider = mock.Mock()
    provider.get_financial_metrics.return_value = {'current_price': 10.0, 'sector': 'Technology', 'industry': 'Software'}
    provider.get_price_data.return_value = {}
    classifier = mock.Mock()
    classifier.classify.return_value = 'mature'
    quality = mock.Mock()
    quality.calculate.return_value = {'grade': 'B'}
    return AnalysisOrchestrator(provider, classifier, quality).analyze_stock(ticker)


def _csv_round_trip(service_cls, result):
    """Write one batch CSV row the way the batch service does and read it back."""
    service = service_cls.__new__(service_cls)  # the CSV helpers need no state
    path = os.path.join(tempfile.mkdtemp(), 'batch.csv')
    service._initialize_csv(path)
    service._append_to_csv(service._extract_csv_data(result['ticker'], result), path)
    service._append_to_csv(service._create_error_row('BAD', 'boom'), path)
    with open(path, newline='', encoding='utf-8') as f:
        return list(csv.DictReader(f))


def main():
    r = []

    # 1. Lookup
    r.append(check('listed ticker returns its reason', attention_note('BRK-B') == ATTENTION_LIST['BRK-B']))
    r.append(check('lookup ignores case and spaces', attention_note(' brk-b ') == ATTENTION_LIST['BRK-B']))
    r.append(check('unlisted ticker -> None', attention_note('AAPL') is None))
    r.append(check('empty ticker -> None', attention_note('') is None and attention_note(None) is None))
    r.append(check('every entry has a reason', all(isinstance(v, str) and v.strip() for v in ATTENTION_LIST.values())))
    r.append(check('keys are upper case', all(k == k.strip().upper() for k in ATTENTION_LIST)))

    # 2. The orchestrator attaches the note but still analyses the stock
    with mock.patch.dict(attention_list.ATTENTION_LIST, {'TEST.AX': 'check me'}):
        res = _orchestrate('TEST.AX')
    r.append(check('listed stock analysed (no error)', 'error' not in res, str(res.get('error', ''))))
    r.append(check('listed stock carries attention_note', res.get('attention_note') == 'check me'))
    res_plain = _orchestrate('AAPL')
    r.append(check('unlisted stock: attention_note None', 'attention_note' in res_plain and res_plain['attention_note'] is None))

    # 3. API response model keeps it
    resp = AnalysisResponse(ticker='BRK-B', company_type='financial', analyses={}, attention_note='check me')
    r.append(check('API response carries attention_note', resp.model_dump()['attention_note'] == 'check me'
                   if hasattr(resp, 'model_dump') else resp.dict()['attention_note'] == 'check me'))
    r.append(check('API response defaults to None',
                   AnalysisResponse(ticker='X', company_type='mature', analyses={}).attention_note is None))

    # 4. Batch CSVs have an Attention column
    result = {'ticker': 'BRK-B', 'financial_metrics': {'current_price': 500.0}, 'analyses': {},
              'final_recommendation': {}, 'company_type': 'financial', 'quality_score': {'grade': 'A'},
              'attention_note': ATTENTION_LIST['BRK-B']}
    for name, cls in (('batch', BatchAnalysisService), ('quant batch', QuantBatchAnalysisService)):
        rows = _csv_round_trip(cls, result)
        r.append(check(f'{name} CSV writes the reason', rows[0].get('Attention') == ATTENTION_LIST['BRK-B']))
        r.append(check(f'{name} CSV error row leaves it blank', rows[1].get('Attention') == '' and rows[1]['Error'] == 'boom'))
        rows = _csv_round_trip(cls, {**result, 'ticker': 'AAPL', 'attention_note': None})
        r.append(check(f'{name} CSV blank when not listed', rows[0].get('Attention') == ''))

    print(f"\n{sum(r)}/{len(r)} passed")
    return all(r)


if __name__ == '__main__':
    raise SystemExit(0 if main() else 1)
