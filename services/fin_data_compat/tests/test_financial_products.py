"""End-to-end gateway -> strict source -> real SQLite financial facts."""
import importlib.util
import os
from pathlib import Path
import sys
import httpx
import pytest
from fastapi.testclient import TestClient
from compat.config import Settings
from compat.main import create_app
from compat.financial_products import OPERATIONS, FIELDS

@pytest.fixture
def gateway(tmp_path,monkeypatch):
    os.environ.setdefault('DB_TYPE','sqlite')
    source=Path(__file__).resolve().parents[2]/'fin_data'
    sys.path.insert(0,str(source))
    spec=importlib.util.spec_from_file_location('financial_source_fixture',source/'tests/test_open_fundamental_products.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    context=module.product.__wrapped__(tmp_path,monkeypatch); source_http,_=next(context)
    seen=[]
    def respond(request):
        assert request.headers['X-Fin-Data-Token']=='internal-token'
        seen.append(request)
        result=source_http.get(request.url.path,params=dict(request.url.params))
        return httpx.Response(result.status_code,json=result.json())
    settings=Settings(database=str(tmp_path/'gateway.db'),findata_token='internal-token',client_secret='s'*40,requests_per_minute=1000)
    upstream=httpx.AsyncClient(transport=httpx.MockTransport(respond));app=create_app(settings,http_client=upstream)
    try:
        with TestClient(app) as http:
            session=app.state.store.create_session({'issuer':settings.sso_origin,'sub':'financial-tests'})
            http.cookies.set('compat_session',session); csrf=http.get('/console-api/session').json()['csrf_token']
            key=http.post('/console-api/keys',json={'name':'financial'},headers={'X-CSRF-Token':csrf}).json()['api_key']
            yield http,{'apiKey':key},seen
    finally:
        try:next(context)
        except StopIteration:pass
        sys.path.remove(str(source))

@pytest.mark.parametrize('spec',OPERATIONS,ids=lambda spec:spec['mapper'])
def test_every_financial_product_is_callable_with_real_facts(gateway,spec):
    http,headers,seen=gateway;number=int(spec['mapper'].split('_')[1]); path='/api/compat/v1'+spec['path']
    if spec['method']=='GET':
        params={'stockCode':'600519.SH'}
        if number in {70,72,74,77}:params['type']='1'
        if number==78:params.update(type='indu3',key='f2030')
        result=http.get(path,params=params,headers=headers)
    else:
        payload={'stockCode':'600519.SH'}
        if 'beginDate' in spec['request'].model_fields:payload.update(beginDate='2024-01-01',endDate='2025-12-31')
        result=http.post(path,json=payload,headers=headers)
    assert result.status_code==200,result.text
    body=result.json();rows=[body['data']] if isinstance(body['data'],dict) else body['data']
    assert rows
    for row in rows:
        assert row['stockCode']=='600519'
        assert set(row)<=set(spec['row'].model_fields)
        assert any(row.get(field) is not None for field in FIELDS[number] if field not in {'isConsolidated','isAdjusted','sourceName','year','latestReportPeriod','auditReportDate'})
    assert seen[-1].url.path=='/api/open-data/v1'+spec['source_path']
    assert seen[-1].url.params['product']==str(number)
    assert http.get('/console-api/usage').json()['used']==1


def test_absence_does_not_consume_quota_or_succeed_as_code_only(gateway):
    http,headers,_=gateway
    result=http.post('/api/compat/v1/stock/financial-indicators-profitab',json={'stockCode':'600519.SH','beginDate':'2020-01-01','endDate':'2020-12-31'},headers=headers)
    assert result.status_code==503 and result.json()['code']==50301
    assert http.get('/console-api/usage').json()['used']==0


def test_every_financial_example_validates_without_mutating_reference():
    from compat.financial_products import example_for
    from compat.registry import OPERATIONS as registry
    for op in registry:
        if op.mapper.startswith('fundamental_'):assert op.request.model_validate(example_for(op))


def test_industry_mapper_rejects_forged_or_partial_peer_denominator():
    from compat.financial_products import map_response
    from compat.registry import OPERATIONS as registry
    from compat.errors import APIError
    op=next(op for op in registry if op.mapper=='fundamental_78')
    request=op.request(stockCode='600519.SH',type='indu3',key='f2030')
    base={'items':[{'stockCode':'600519','industryCode':'710401','year':'2025','type':'0112','value':'40'}],
          'total':1,'page':1,'page_size':500,'symbol':'600519.SH','product':78,'source':'fundamental_products',
          'method_version':'financial-facts-v1','industry_method_version':'complete-sw-financial-v1',
          'members':['600519.SH','600570.SH'],'coverage':[{'industryCode':'710401','constituents':2,'valid_metric_count':2}],
          'units':{'amount':'CNY','ratios':'percent_where_named_pct','per_share':'CNY_per_share'}}
    with pytest.raises(APIError):map_response(op,request,base)
    base['coverage'][0].update(constituents=1,valid_metric_count=1)
    base['members']=['600519.SH']
    assert map_response(op,request,base)['data'][0]['value']=='40'
    base['items'][0]['stockCode']='000001'
    with pytest.raises(APIError):map_response(op,request,base)
