"""Market source-shaped fixtures exercise real gateway HTTP and strict mappings."""
from copy import deepcopy
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from compat.config import Settings
from compat.errors import APIError
from compat.main import create_app
from compat.market_expansion import HKMasterRequest, IndexMasterRequest, map_response, source_params


@pytest.fixture
def gateway(tmp_path):
    settings = Settings(database=str(tmp_path / 'market.db'), findata_token='internal-findata',
                        client_secret='s' * 40, requests_per_minute=1000)
    seen, overrides = [], {}
    data = {
        '/stock/basic-info': {'source': 'core_instruments', 'items': [
            {'symbol': '000001.SZ', 'code': '000001', 'market': 'SZ', 'name': '平安银行',
             'list_board': '主板', 'currency': 'CNY', 'list_date': '19910403', 'private': 'secret'}]},
        '/stock/adjusted-daily': {'source': 'market', 'items': [
            {'ts_code': '000001.SZ', 'trade_date': '20260105', 'open': 5, 'high': 6, 'low': 4.5, 'close': 5.5,
             'vol': 123, 'amount': 456}], 'adjustment': 'qfq_end_date', 'anchor_date': '20260109',
            'units': {'prices': 'CNY_qfq_end_date', 'vol': '100_shares', 'amount': '1000_CNY'}},
        '/stock/daily-basic': {'source': 'market', 'items': [
            {'ts_code': '000001.SZ', 'trade_date': '20260105', 'total_mv': 123.4, 'circ_mv': 98.7,
             'turnover_rate_f': 2.75, 'turnover_rate': 1.5, 'pe': -2.5, 'pe_ttm': -3.25,
             'pb': 0.5, 'ps': 2.3, 'ps_ttm': 3.4}],
            'units': {'market_value': '10k_CNY', 'shares': '10k_shares', 'ratios': 'percent'}},
        '/stock/valuation': {'source': 'market', 'items': [
            {'ts_code': '000001.SZ', 'trade_date': '20260109', 'pe_ttm': -3.25, 'ps_ttm': 3.4, 'pb': 0.5}],
            'as_of': '20260109', 'units': {'valuation': 'ratio'}},
        '/index/basic-info': {'source': 'core_instruments', 'items': [
            {'symbol': '000300.SH', 'code': '000300', 'market': 'SH', 'name': '沪深300', 'currency': 'CNY'}]},
        '/hk-stock/basic-info': {'source': 'core_instruments', 'items': [
            {'symbol': '00700.HK', 'code': '00700', 'market': 'HK', 'name': '腾讯控股',
             'name_en': 'TENCENT', 'list_date': '20040616', 'currency': 'HKD', 'list_board': '主板'}]},
    }
    data['/market-products/stock_turnover'] = {'source':'open_market_products','product':'stock_turnover','items':[{'stockCode':'000001','date':'2026-01-05','turnover':1.5}]}
    data['/market-products/index_master'] = {'source':'open_market_products','product':'index_master','items':[{'indexCode':'000300','indexName':'沪深300','exchangeCode':'SH','currencyCode':'CNY'}]}
    def respond(request):
        assert request.headers['X-Fin-Data-Token'] == 'internal-findata'
        path = request.url.path.removeprefix('/api/open-data/v1')
        seen.append(request)
        body = deepcopy(overrides.get(path, data[path]))
        body.setdefault('total', len(body['items']))
        body.setdefault('page', int(request.url.params.get('page', 1)))
        body.setdefault('page_size', int(request.url.params.get('page_size', 100)))
        return httpx.Response(200, json=body)
    upstream = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    app = create_app(settings, http_client=upstream)
    with TestClient(app) as client:
        session = app.state.store.create_session({'issuer': settings.sso_origin, 'sub': 'market-user'})
        client.cookies.set('compat_session', session)
        csrf = client.get('/console-api/session').json()['csrf_token']
        created = client.post('/console-api/keys', json={'name': 'Market'}, headers={'X-CSRF-Token': csrf})
        headers = {'apiKey': created.json()['api_key']}
        yield client, headers, seen, data, overrides


def _window(**changes):
    return {'stockCode': '000001.SZ', 'beginDate': '2026-01-05', 'endDate': '2026-01-09', **changes}


def test_all_seven_operations_work_over_http_and_preserve_units_and_shapes(gateway):
    client, headers, seen, _, _ = gateway
    all_stocks = client.get('/api/compat/v1/stock/all', headers=headers)
    assert all_stocks.status_code == 200, all_stocks.text
    assert all_stocks.json()['data'][0]['stockType'] == 'A股'
    assert all_stocks.json()['totalCount'] == 1
    assert 'secret' not in all_stocks.text

    adjusted = client.post('/api/compat/v1/stock/adjusted-quotes', json=_window(), headers=headers)
    assert adjusted.status_code == 200, adjusted.text
    row = adjusted.json()['data'][0]
    assert row['closePrice'] == 5.5
    assert row['volume'] == 12300 and row['amount'] == 456000
    assert 'prevClosePrice' not in row

    valuation = client.post('/api/compat/v1/stock/val-indicators', json=_window(), headers=headers)
    assert valuation.status_code == 200, valuation.text
    row = valuation.json()['data'][0]
    assert row['marketCap'] == 1234000 and row['marketCapFloat'] == 987000
    assert row['turnoverFree'] == 2.75 and row['pe'] == -3.25 and row['ps'] == 3.4
    assert row['pe'] != -2.5 and row['ps'] != 2.3  # Reference 016 uses TTM, not source static PE/PS.

    turnover = client.post('/api/compat/v1/stock/turnover-rates', json=_window(), headers=headers)
    assert turnover.status_code == 200, turnover.text
    assert turnover.json()['data'] == [{'stockCode': '000001', 'date': '2026-01-05', 'turnover': 1.5}]

    current = client.get('/api/compat/v1/stock/finance/valuation', params={'stockCode': '000001.SZ'}, headers=headers)
    assert current.status_code == 200, current.text
    assert current.json()['data'] == {'stockCode': '000001', 'f2250': '-3.25', 'f2280': '3.4', 'f2290': '0.5'}
    assert isinstance(current.json()['data'], dict)

    index = client.post('/api/compat/v1/index/basic-info', json={'indexCode': '000300.SH'}, headers=headers)
    assert index.status_code == 200, index.text
    assert index.json()['data'][0] == {'indexCode': '000300', 'indexName': '沪深300', 'exchangeCode': 'SH', 'currencyCode': 'CNY'}
    assert 'pageNum' not in index.json()

    hk = client.post('/api/compat/v1/hk-stock/basic-info', json={'stockCodes': ['00700.HK']}, headers=headers)
    assert hk.status_code == 200, hk.text
    assert hk.json()['data'][0]['stockNameEn'] == 'TENCENT'
    assert hk.json()['data'][0]['stockCode'] == '00700'
    assert hk.json()['data'][0]['listDate'] == '2004-06-16'
    assert len(seen) == 7
    assert all(headers['apiKey'] not in str(request.headers) for request in seen)
    assert client.get('/console-api/usage').json()['used'] == 7


@pytest.mark.parametrize('payload', [
    _window(stockCodes=['000001.SZ']),
    _window(beginDate='2019-12-31'),
    _window(beginDate='2026-02-01'),
    _window(beginDate='2020-01-01', endDate='2040-01-01'),
    _window(pageSize=501),
])
def test_unsupported_batch_or_invalid_window_fails_before_upstream(gateway, payload):
    client, headers, seen, _, _ = gateway
    assert client.post('/api/compat/v1/stock/val-indicators', json=payload, headers=headers).status_code == 400
    assert not seen
    assert client.get('/console-api/usage').json()['used'] == 0


def test_hk_and_index_selectors_reject_ambiguous_or_duplicate_inputs():
    with pytest.raises(ValidationError):
        HKMasterRequest(stockCodes=['00700', '00700.HK'])
    with pytest.raises(ValidationError):
        IndexMasterRequest(indexCode='000001', indexCodes=['000300'])
    with pytest.raises(ValidationError):
        IndexMasterRequest(indexCode='00700.HK')
    with pytest.raises(ValidationError):
        HKMasterRequest(stockCodes=[])


@pytest.mark.parametrize('change', [
    {'source': 'mirror'}, {'page': 2}, {'page_size': 101}, {'total': -1},
    {'total': True}, {'items': [{'ts_code': '600000.SH', 'trade_date': '20260105', 'turnover_rate': 1}]},
    {'units': {'ratios': 'fraction'}},
    {'items': [{'ts_code': '000001.SZ', 'trade_date': '20270105', 'turnover_rate': 1}]},
    {'items': [{'ts_code': '000001.SZ', 'trade_date': '20260105', 'turnover_rate': 'NaN'}]},
])
def test_invalid_source_never_counts_as_success(gateway, change):
    client, headers, _, data, overrides = gateway
    body = deepcopy(data['/stock/daily-basic'])
    body.update(change)
    overrides['/stock/daily-basic'] = body
    response = client.post('/api/compat/v1/stock/val-indicators', json=_window(), headers=headers)
    assert response.status_code == 503, response.text
    assert response.json()['code'] == 50302
    assert client.get('/console-api/usage').json()['used'] == 0


def test_snapshot_requires_real_ratios_and_consistent_observation_date(gateway):
    client, headers, _, data, overrides = gateway
    body = deepcopy(data['/stock/valuation'])
    body['items'][0].update(pe_ttm=None, ps_ttm=None, pb=None)
    overrides['/stock/valuation'] = body
    response = client.get('/api/compat/v1/stock/finance/valuation', params={'stockCode': '000001'}, headers=headers)
    assert response.status_code == 503 and response.json()['code'] == 50301
    body = deepcopy(data['/stock/valuation'])
    body['as_of'] = '20260108'
    overrides['/stock/valuation'] = body
    response = client.get('/api/compat/v1/stock/finance/valuation', params={'stockCode': '000001'}, headers=headers)
    assert response.status_code == 503 and response.json()['code'] == 50302


def test_adjusted_prices_require_anchor_and_unambiguous_units(gateway):
    client, headers, _, data, overrides = gateway
    for change in ({'anchor_date': '20260104'}, {'anchor_date': '20260201'},
                   {'adjustment': 'unknown'}, {'units': {'prices': 'CNY_qfq_end_date', 'vol': 'shares', 'amount': 'CNY'}}):
        body = deepcopy(data['/stock/adjusted-daily'])
        body.update(change)
        overrides['/stock/adjusted-daily'] = body
        response = client.post('/api/compat/v1/stock/adjusted-quotes', json=_window(), headers=headers)
        assert response.status_code == 503, response.text
        assert response.json()['code'] == 50302


def test_valuation_series_static_only_is_not_a_verified_ttm_result(gateway):
    client, headers, _, data, overrides = gateway
    body = deepcopy(data['/stock/daily-basic'])
    row = body['items'][0]
    row.update(total_mv=None, circ_mv=None, turnover_rate_f=None, pe_ttm=None, ps_ttm=None, pb=None)
    assert row['pe'] is not None and row['ps'] is not None
    overrides['/stock/daily-basic'] = body
    response = client.post('/api/compat/v1/stock/val-indicators', json=_window(), headers=headers)
    assert response.status_code == 503 and response.json()['code'] == 50301
    assert client.get('/console-api/usage').json()['used'] == 0


def test_valuation_series_does_not_fall_back_to_static_when_ttm_is_absent(gateway):
    client, headers, _, data, overrides = gateway
    body = deepcopy(data['/stock/daily-basic'])
    body['items'][0].update(pe_ttm=None, ps_ttm=None)
    overrides['/stock/daily-basic'] = body
    response = client.post('/api/compat/v1/stock/val-indicators', json=_window(), headers=headers)
    assert response.status_code == 200, response.text
    assert 'pe' not in response.json()['data'][0] and 'ps' not in response.json()['data'][0]
    assert response.json()['data'][0]['pb'] == 0.5


def test_observed_reference_016_ratios_match_pit_ttm_not_static_or_unpublished_q3(gateway):
    """Real sample validates meaning; it is never used as a production fallback."""
    evidence = json.loads((Path(__file__).parent / 'fixtures/investoday_observations_20261105.json').read_text())['ttm']
    observation = evidence['valuation']
    as_of = date.fromisoformat(observation['date'][:10])
    available = {row['reportPeriodEnd'][:10]: row for row in evidence['reports']
                 if date.fromisoformat(row['publishDate'][:10]) <= as_of}
    assert max(available) == '2026-06-30'
    q3 = next(row for row in evidence['reports'] if row['reportPeriodEnd'].startswith('2026-09-30'))
    assert q3['publishDate'].startswith('2026-10-31') and '2026-09-30' not in available
    annual, previous_half, current_half = (available[period] for period in ('2025-12-31', '2025-06-30', '2026-06-30'))
    market_cap = Decimal(str(observation['marketCap']))
    def rolling_ratio(metric):
        denominator = (Decimal(str(annual[metric])) - Decimal(str(previous_half[metric]))
                       + Decimal(str(current_half[metric])))
        return market_cap / denominator
    pe_ttm = rolling_ratio('netProfitParent')
    ps_ttm = rolling_ratio('totalOperatingRevenue')
    assert float(pe_ttm) == pytest.approx(21.36916286, abs=1e-8)
    assert float(ps_ttm) == pytest.approx(10.04497429, abs=1e-8)
    assert float(pe_ttm) == pytest.approx(observation['pe'], abs=0.00005)
    assert float(ps_ttm) == pytest.approx(observation['ps'], abs=0.0005)
    static_pe = market_cap / Decimal(str(annual['netProfitParent']))
    static_ps = market_cap / Decimal(str(annual['totalOperatingRevenue']))
    assert float(static_pe) != pytest.approx(observation['pe'], abs=0.00005)
    assert float(static_ps) != pytest.approx(observation['ps'], abs=0.0005)

    client, headers, _, data, overrides = gateway
    body = deepcopy(data['/stock/daily-basic'])
    body['items'][0].update(ts_code='600519.SH', trade_date='20261030',
                            pe=float(static_pe), ps=float(static_ps), pe_ttm=float(pe_ttm), ps_ttm=float(ps_ttm))
    overrides['/stock/daily-basic'] = body
    response = client.post('/api/compat/v1/stock/val-indicators',
                           json=_window(stockCode='600519.SH', beginDate='2026-10-30', endDate='2026-10-30'), headers=headers)
    assert response.status_code == 200, response.text
    row = response.json()['data'][0]
    assert row['pe'] == pytest.approx(observation['pe'], abs=0.00005)
    assert row['ps'] == pytest.approx(observation['ps'], abs=0.0005)
    assert row['pb'] == 0.5


def test_module_fallthrough_does_not_capture_other_domains():
    op = SimpleNamespace(mapper='fund')
    assert map_response(op, None, None) is None
    assert source_params(op, None) is None


def test_cross_market_same_numeric_code_distinguished_and_batch_accepted(gateway):
    from compat.financial_expansion import FinancialRequest
    from compat.financial_products import RankRequest, AnnualRevenueRequest
    from compat.market_aggregates import IndexFinance
    from compat.market_consensus import ConsensusRequest

    # 1. Batch dedup accepts ["000018.SH", "000018.SZ"] while still rejecting true duplicates
    assert FinancialRequest(stockCodes=['000018.SH', '000018.SZ']).stockCodes == ['000018.SH', '000018.SZ']
    assert RankRequest(stockCodes=['000018.SH', '000018.SZ']).stockCodes == ['000018.SH', '000018.SZ']
    assert AnnualRevenueRequest(stockCodes=['000018.SH', '000018.SZ']).stockCodes == ['000018.SH', '000018.SZ']
    assert IndexFinance(indexCodes=['000018.SH', '000018.SZ']).indexCodes == ['000018.SH', '000018.SZ']
    assert ConsensusRequest(stockCodes=['000018.SH', '000018.SZ']).stockCodes == ['000018.SH', '000018.SZ']

    with pytest.raises(ValidationError):
        FinancialRequest(stockCodes=['000018.SH', '000018.SH'])
    with pytest.raises(ValidationError):
        FinancialRequest(stockCodes=['000018', '000018.SZ'])

    client, headers, _, _, overrides = gateway
    # 2. /api/compat/v1/stock/basic-info distinguishes 000018.SH and 000018.SZ and populates exchangeCode
    overrides['/stock/basic-info'] = {
        'source': 'core_instruments',
        'items': [
            {'symbol': '000018.SH', 'code': '000018', 'market': 'SH', 'name': '上港测试', 'list_board': '主板', 'currency': 'CNY', 'list_date': '20000101'},
            {'symbol': '000018.SZ', 'code': '000018', 'market': 'SZ', 'name': '深城测试', 'list_board': '主板', 'currency': 'CNY', 'list_date': '19920616'},
        ],
    }
    res_batch = client.post('/api/compat/v1/stock/basic-info', json={'stockCodes': ['000018.SH', '000018.SZ']}, headers=headers)
    assert res_batch.status_code == 200, res_batch.text
    rows = res_batch.json()['data']
    assert len(rows) == 2
    assert {(r['stockCode'], r['exchangeCode'], r['stockName']) for r in rows} == {
        ('000018', 'SH', '上港测试'),
        ('000018', 'SZ', '深城测试'),
    }
    assert all(r.get('exchangeCode') in {'SH', 'SZ'} for r in rows)

    # 3. Bare 000018 request returning multiple markets is rejected as ambiguous (400) rather than silently merged
    res_ambig = client.post('/api/compat/v1/stock/basic-info', json={'stockCode': '000018'}, headers=headers)
    assert res_ambig.status_code == 400
    assert res_ambig.json()['code'] == 40001

    # 4. Suffixed request rejects wrong-market row from upstream
    overrides['/stock/basic-info'] = {
        'source': 'core_instruments',
        'items': [
            {'symbol': '000018.SZ', 'code': '000018', 'market': 'SZ', 'name': '深城测试', 'list_board': '主板', 'currency': 'CNY', 'list_date': '19920616'},
        ],
    }
    res_wrong_mkt = client.post('/api/compat/v1/stock/basic-info', json={'stockCode': '000018.SH'}, headers=headers)
    assert res_wrong_mkt.status_code == 503

