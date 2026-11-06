"""Frozen fund contracts and runtime source controls for the remaining domain."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from compat import fund_products as f
from compat.errors import APIError
from compat.registry import Operation


def operation(number):
    return Operation(**next(value for value in f.OPERATIONS if value['mapper'] == f'fundp_{number}'))


def test_all_remaining_fund_contracts_match_frozen_directory_and_examples():
    source = json.loads((Path(__file__).parents[1]/'contracts/reference_catalog.json').read_text())
    indexed = {row['number']: row for row in source['operations']}
    assert len(f.OPERATIONS) == 37
    for spec in f.OPERATIONS:
        op = Operation(**spec)
        n = int(op.mapper[6:])
        original = indexed[n]
        assert (op.id, op.method, op.path) == (original['operationId'], original['method'], original['path'])
        schema = original['responseSchema']['properties']['data']
        assert set(op.row.model_fields) <= set(schema.get('items', schema)['properties'])
        if n in f.ADDITIONAL_FIELDS:
            assert set(op.row.model_fields) == f.ADDITIONAL_FIELDS[n]
        request = op.request.model_validate(f.example_for(op))
        assert request is not None
        assert op.coverage == ('partial' if n in f.MARKET | f.NATIVE_COLLECTION else 'source_pending')


def test_public_selector_is_strict_and_rejects_empty_or_both():
    op = operation(272)
    for values in ({'fundCodes': []}, {'fundCodes': ['510300', '510300']},
                   {'fundCode': '510300', 'fundCodes': ['510300']}, {'fundCode': 510300}):
        with pytest.raises(ValueError):
            op.request.model_validate(values)
    assert f.source_params(op, op.request(fundCodes=['510300', '159919'])) == {
        'query_json': '{"fundCodes":["510300","159919"],"pageNum":1,"pageSize":100}'}


def test_realtime_is_object_and_uses_only_actual_snapshot_fields():
    op = operation(226)
    request = op.request(fundCode='159919')
    body = {'source': 'market', 'method_version': 'sz-etf-trade-snapshot-v1', 'page': 1, 'page_size': 100,
            'total': 1, 'items': [{'fundCode': '159919', 'currentPrice': 4.1, 'marketType': 'sz',
                                 'dataTime': '2026-11-05 10:01:05'}]}
    result = f.map_response(op, request, body)
    assert isinstance(result['data'], dict) and result['data']['currentPrice'] == 4.1
    assert 'closePriceYDay' not in result['data'] and 'changeRatio' not in result['data']
    assert op.response_model.model_validate(result)


@pytest.mark.parametrize('value', [True, float('inf'), float('nan'), '1.2'])
def test_premium_numbers_are_strict_and_placeholder_rows_fail(value):
    op = operation(272)
    with pytest.raises(ValueError):
        op.row.model_validate({'fundCode': '510300', 'premiumRate': value})
    with pytest.raises(ValueError):
        op.row.model_validate({'fundCode': '510300', 'fundName': '基金', 'date': '2026-11-05'})


def test_no_fake_pagination_identity_or_missing_method():
    op = operation(272)
    request = op.request(fundCode='510300')
    body = {'source': 'ifund_products', 'method_version': 'same-day-v1', 'page': 1, 'page_size': 100,
            'total': 1, 'items': [{'fundCode': '159919', 'premiumRate': .5}]}
    with pytest.raises(APIError):
        f.map_response(op, request, body)
    body['items'][0]['fundCode'] = '510300'
    body['page'] = 2
    with pytest.raises(APIError):
        f.map_response(op, request, body)
    body['page'] = 1
    body.pop('method_version')
    with pytest.raises(APIError):
        f.map_response(op, request, body)


def test_benchmark_identity_and_paging_types_are_verified():
    op = operation(254)
    request = op.request(benchmarkIndexCode='000300')
    body = {'source': 'ifund_products', 'method_version': ['observed-v1'], 'page': 1, 'page_size': 100,
            'total': 1, 'items': [{'benchmarkIndexCode': '000905', 'closePrice': 1234}]}
    with pytest.raises(APIError):
        f.map_response(op, request, body)
    body['items'][0]['benchmarkIndexCode'] = '000300'
    body['page'] = True
    with pytest.raises(APIError):
        f.map_response(op, request, body)
    body['page'] = 1
    body['method_version'] = 123
    with pytest.raises(APIError):
        f.map_response(op, request, body)


@pytest.mark.parametrize('n,row', [(273, {'fundCode': '110011', 'reportType': 'F'}),
                                  (255, {'fundCode': '110011', 'indexName': '指数'}),
                                  (240, {'fundCode': '110011', 'serialNo': 1})])
def test_report_metadata_cannot_stand_in_for_an_actual_business_measure(n, row):
    with pytest.raises(ValueError):
        operation(n).row.model_validate(row)


def test_nested_frozen_response_fields_are_whitelisted_too():
    op = operation(238)
    with pytest.raises(ValueError):
        op.row.model_validate({'fundCode': '110011', 'changeTypeName': '实际状态变更', 't2': {'private': 'secret'}})


@pytest.mark.parametrize('field', ['pageNum', 'pageSize'])
def test_null_page_is_400_before_source_call_or_quota(tmp_path, field):
    import httpx
    from fastapi.testclient import TestClient
    from compat.config import Settings
    from compat.main import create_app
    calls = []
    def response(request):
        calls.append(request)
        return httpx.Response(500, json={'error': 'must not call source'})
    settings = Settings(database=str(tmp_path/'null-page.db'), client_secret='s'*40)
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(response))
    app = create_app(settings, http_client=upstream)
    with TestClient(app) as http:
        session = app.state.store.create_session({'issuer': settings.sso_origin, 'sub': 'null-page'})
        http.cookies.set('compat_session', session)
        csrf = http.get('/console-api/session').json()['csrf_token']
        key = http.post('/console-api/keys', json={'name': 'test'},
                        headers={'X-CSRF-Token': csrf}).json()['api_key']
        result = http.post('/api/compat/v1'+operation(238).path,
                           json={'fundCode': '110011', field: None}, headers={'apiKey': key})
        assert result.status_code == 400
        assert calls == []
        assert http.get('/console-api/usage').json()['used'] == 0


@pytest.mark.parametrize('sample', json.loads((Path(__file__).parent/'fixtures/fund-final-native-source-20261106.json').read_text()))
def test_actual_authenticated_issuer_sources_pass_final_gateway_fields(sample):
    from compat.registry import OPERATIONS
    op = next(value for value in OPERATIONS if value.mapper == 'fundp_'+str(sample['number']))
    request = op.request.model_validate(sample['request'])
    result = f.map_response(op, request, sample['body'])
    if op.paginated:
        assert result['totalCount'] == sample['body']['total']
    if op.response_model:
        op.response_model.model_validate(result)
    assert result['data']
