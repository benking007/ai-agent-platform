"""Real gateway handlers and schemas against controlled source responses."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from compat import main,mapping,market_products as products
from compat.config import Settings
from compat.errors import APIError
from compat.registry import OPERATIONS,Operation


@pytest.fixture
def gateway(tmp_path,monkeypatch):
    operations=[Operation(**spec) for spec in products.OPERATIONS]
    monkeypatch.setattr(main,'OPERATIONS',operations)
    monkeypatch.setattr(mapping,'EXPANSIONS',[products])
    responses={};seen=[]
    def respond(request):
        product=request.url.path.rsplit('/',1)[-1]
        assert request.headers['X-Fin-Data-Token']=='reviewed-internal-source'
        assert 'apiKey' not in request.headers
        seen.append(request)
        body=deepcopy(responses[product])
        body.setdefault('source','open_market_products');body.setdefault('product',product)
        body.setdefault('total',len(body.get('items',[])))
        body.setdefault('page',int(request.url.params['page']))
        body.setdefault('page_size',int(request.url.params['page_size']))
        return httpx.Response(200,json=body)
    app=main.create_app(Settings(database=str(tmp_path/'gateway.db'),findata_token='reviewed-internal-source',requests_per_minute=1000),http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    with TestClient(app) as client:
        session=app.state.store.create_session({'issuer':'test','sub':'market-products-user'})
        client.cookies.set('compat_session',session)
        csrf=client.get('/console-api/session').json()['csrf_token']
        key=client.post('/console-api/keys',json={'name':'Market'},headers={'X-CSRF-Token':csrf}).json()['api_key']
        yield client,{'apiKey':key},responses,seen,operations


def test_native_holder_and_block_trade_units_use_the_public_contract(gateway):
    client,headers,responses,seen,_=gateway
    responses['stock_holders']={'items':[{'stockCode':'600570','stockName':'恒生电子','publishDate':'2026-10-31','endDate':'2026-09-30','holderCount':200000}]}
    response=client.post('/api/compat/v1/stock/holder-cnt',json={'stockCode':'600570','beginDate':'2026-09-01','endDate':'2026-10-31'},headers=headers)
    assert response.status_code==200,response.text
    assert response.json()['data'][0]['holderCount']==200000
    responses['stock_block']={'items':[{'stockCode':'600570','date':'2026-10-30','tradePrice':86.95,'tradeVolume':9.49,'marginShortBalance':825.16,'internal':'not public'}]}
    response=client.post('/api/compat/v1/stock/block-trades',json={'stockCode':'600570','beginDate':'2026-10-01','endDate':'2026-10-31'},headers=headers)
    assert response.status_code==200,response.text
    assert response.json()['data'][0]['tradeVolume']==9.49
    assert response.json()['data'][0]['marginShortBalance']==825.16
    assert 'internal' not in response.text
    assert len(seen)==2


def test_single_realtime_is_an_object_but_extended_batch_uses_reference_outer_page(gateway):
    client,headers,responses,_,_=gateway
    row={'stockCode':'000001','stockName':'银行','marketType':'sz','currentPrice':11,'closePriceYDay':10,'changeRatio':.1,'dealStockAmount':12300,'dealMoney':135300,'dataTime':'2026-10-30 10:00:00'}
    responses['stock_realtime']={'items':[row]}
    single=client.get('/api/compat/v1/stock-quote/realtime',params={'stockCode':'000001'},headers=headers)
    assert single.status_code==200,single.text
    assert isinstance(single.json()['data'],dict) and single.json()['data']['dealStockAmount']==12300
    responses['stock_realtime_ext']={'items':[{**row,'dealStockAmount':123}]}
    batch=client.post('/api/compat/v1/stock-quote/realtime-ext',json={'stockCodes':['000001']},headers=headers)
    assert batch.status_code==200,batch.text
    assert batch.json()['data'][0]['dealStockAmount']==123
    assert batch.json()['hasNextPage'] is False and batch.json()['totalCount']==1


def test_entity_output_is_literal_not_an_invented_semantic_prediction(gateway):
    client,headers,responses,seen,_=gateway
    responses['entities']={'items':[{'type':'stock','source':'value','entities':[{'code':'600570','name':'恒生电子','type':'stock','source':'value','level':0,'reason':'股票代码精确匹配','correlation':'1.0'}],'code':'600570','name':'恒生电子','correlation':1}]}
    response=client.post('/api/compat/v1/entity-recognition',json={'input':'分析600570'},headers=headers)
    assert response.status_code==200,response.text
    assert response.json()['data']['entities'][0]['code']=='600570'
    assert json.loads(seen[-1].url.params['filters'])=={'input':'分析600570'}


def test_industry_selector_is_not_sent_as_an_unsupported_generic_filter():
    specification=next(s for s in products.OPERATIONS if s['path']=='/industry/quote')
    op=Operation(**specification)
    request=op.request(industryCode='490000',beginDate='2026-10-01',endDate='2026-10-31')
    params=products.source_params(op,request)
    assert params['codes']=='490000' and json.loads(params['filters'])=={}


@pytest.mark.parametrize('poison',[
 {'source':'other'}, {'total':True}, {'page':2}, {'page_size':501},
 {'items':[{'stockCode':'000001','date':'2026-10-30','tradePrice':10}]},
 {'items':[{'stockCode':'600570','date':'2026-10-30','tradePrice':True}]},
 {'items':[{'stockCode':'600570','date':'2027-10-30','tradePrice':10}]},
])
def test_protocol_poison_never_becomes_success_or_consumed_quota(gateway,poison):
    client,headers,responses,_,_=gateway
    responses['stock_block']={'items':[{'stockCode':'600570','date':'2026-10-30','tradePrice':10}],**poison}
    before=client.get('/console-api/usage').json()['used']
    result=client.post('/api/compat/v1/stock/block-trades',json={'stockCode':'600570','beginDate':'2026-10-01','endDate':'2026-10-31'},headers=headers)
    assert result.status_code==503,result.text
    assert client.get('/console-api/usage').json()['used']==before


def test_every_declared_adapter_stays_inside_reference_identity_and_field_set():
    reference={x['number']:x for x in products.REFERENCE}
    for spec in products.OPERATIONS:
        number=products.BY_MAPPER[spec['mapper']][0];entry=reference[number]
        assert (spec['method'],spec['path'],spec['id'])==(entry['method'],entry['path'],entry['operationId'])
        request_fields={x['path'] for x in entry['requestFields']}|{p['name'] for p in entry['parameters']}
        assert set(spec['request'].model_fields)<=request_fields
        prefix='data.' if entry['responseSchema']['properties']['data'].get('type')=='object' else 'data[].'
        assert set(spec['row'].model_fields)<={f['path'].removeprefix(prefix) for f in entry['responseFields'] if f['path'].startswith(prefix)}
        spec['response_model'].model_json_schema()


def test_numeric_status_enums_remain_integers_in_actual_http(gateway):
    client,headers,responses,_,_=gateway
    responses['stock_core_managers']={'items':[{'stockCode':'600570','personName':'甲','positionCode':1,'positionStatus':1,'positionName':'董事长'}]}
    result=client.post('/api/compat/v1/stock/core-mgmt-chg',json={'stockCode':'600570'},headers=headers)
    assert result.status_code==200,result.text
    assert result.json()['data'][0]['positionCode']==1
    responses['stock_limit_status']={'items':[{'stockCode':'600570','date':'2026-10-30','limitFlag':0,'keepLimitUpDays':0,'keepLimitDownDays':0}]}
    result=client.post('/api/compat/v1/stock/limit-up-down',json={'stockCode':'600570','beginDate':'2026-10-01','endDate':'2026-10-31'},headers=headers)
    assert result.status_code==200,result.text
    assert result.json()['data'][0]['limitFlag']==0


def test_valuation_factors_require_explicit_batch_and_do_not_publish_unproven_dividend_units(gateway):
    client,headers,responses,seen,_=gateway
    assert client.post('/api/compat/v1/stock/valuation-factors',json={},headers=headers).status_code==400
    assert not seen
    responses['stock_valuation_factors']={'items':[{'stockCode':'600570','stockName':'恒生电子','publishDate':'2026-10-30 00:00:00','peMry':10,'peTtm':20,'psMry':5,'psTtm':7,'pb':1,'dividendYieldTtm':3.74}]}
    result=client.post('/api/compat/v1/stock/valuation-factors',json={'stockCodes':['600570'],'beginDate':'2026-10-01','endDate':'2026-10-31'},headers=headers)
    assert result.status_code==200,result.text
    assert result.json()['data'][0]['peTtm']==20 and 'dividendYieldTtm' not in result.json()['data'][0]


def test_identity_only_response_is_not_billed_as_a_success(gateway):
    client,headers,responses,_,_=gateway
    responses['stock_block']={'items':[{'stockCode':'600570','date':'2026-10-30'}]}
    result=client.post('/api/compat/v1/stock/block-trades',json={'stockCode':'600570','beginDate':'2026-10-01','endDate':'2026-10-31'},headers=headers)
    assert result.status_code==503
    assert client.get('/console-api/usage').json()['used']==0


def test_all_native_examples_and_overrides_are_valid_against_the_actual_schema():
    for spec in products.OPERATIONS:
        op=Operation(**spec)
        op.request.model_validate(products.example_for(op))


def test_unsupported_screen_algorithms_reject_before_the_source(gateway):
    client,headers,_,seen,_=gateway
    for path,body in [('/stock/price-patterns',{'date':'2026-10-30','patternCodes':['1']}),('/stock/volume-price-signals',{'date':'2026-10-30','signalCodes':['5']})]:
        # Use authoritative paths below rather than relying on wording aliases.
        number=87 if 'pattern' in path else 88
        actual=next(spec['path'] for spec in products.OPERATIONS if products.BY_MAPPER[spec['mapper']][0]==number)
        assert client.post('/api/compat/v1'+actual,json=body,headers=headers).status_code==400
    assert not seen


def test_incomplete_public_page_is_a_protocol_error_not_a_success(gateway):
    client,headers,responses,_,_=gateway
    responses['stock_block']={'items':[{'stockCode':'600570','date':'2026-10-30','tradePrice':10}],'total':2}
    result=client.post('/api/compat/v1/stock/block-trades',json={'stockCode':'600570','beginDate':'2026-10-01','endDate':'2026-10-31'},headers=headers)
    assert result.status_code==503 and client.get('/console-api/usage').json()['used']==0


def test_merged_quote_cannot_return_a_different_stock(gateway):
    client,headers,responses,_,_=gateway
    responses['stock_realtime_merged']={'items':[{'stockRealQuote':{'stockCode':'000001','currentPrice':10}}]}
    result=client.get('/api/compat/v1/stock-quote/realtime-merge',params={'stockCode':'600570'},headers=headers)
    assert result.status_code==503 and client.get('/console-api/usage').json()['used']==0


def test_industry_constituents_page_the_stocks_and_preserve_complete_summary(gateway):
    client,headers,responses,seen,_=gateway
    responses['industry_members_realtime']={'items':[{'stockCode':'000001','stockName':'银行','currentPrice':10,'changeRatio':.1}], 'industry':{'industryCode':'490000','industryName':'银行','price':3000,'stockAmount':3,'industryAmount':3,'stockUpAmount':2,'stockDownAmount':1,'stockBxAmount':0},'total':3}
    result=client.get('/api/compat/v1/industry-quote/stock-realtime',params={'industryCode':'490000','page':2,'pageSize':1},headers=headers)
    assert result.status_code==200,result.text
    body=result.json()
    assert body['totalCount']==3 and body['page']==2 and body['pages']==3 and body['hasNextPage'] and not body['lastPage']
    assert body['data'][0]['stockRealQuotes'][0]['stockCode']=='000001' and len(body['data'])==1
    assert seen[-1].url.params['page']=='2'
    responses['industry_members_realtime']['industry']['stockUpAmount']=1
    result=client.get('/api/compat/v1/industry-quote/stock-realtime',params={'industryCode':'490000','page':2,'pageSize':1},headers=headers)
    assert result.status_code==503


def test_executive_changes_preserve_original_fields_and_reject_wrong_execution_day(gateway):
    client,headers,responses,_,_=gateway
    row={'stockCode':'603267','stockName':'鸿远电子','managerName':'郑红','holderName':'郑红',
         'changeDate':'2026-11-03','sharesChange':287000,'avgPrice':34.8327,'ann_date':'20261104'}
    responses['stock_executive_changes']={'items':[row]}
    request={'stockCode':'603267','beginDate':'2026-11-03','endDate':'2026-11-03'}
    response=client.post('/api/compat/v1/stock/exec-shrhld-chg',headers=headers,json=request)
    assert response.status_code==200,response.text
    assert response.json()['data'][0]=={k:v for k,v in row.items() if k!='ann_date'}
    assert client.get('/console-api/usage').json()['used']==1
    responses['stock_executive_changes']['items'][0]['changeDate']='2026-11-04'
    response=client.post('/api/compat/v1/stock/exec-shrhld-chg',headers=headers,json=request)
    assert response.status_code==503 and response.json()['code']==50302
    assert client.get('/console-api/usage').json()['used']==1
