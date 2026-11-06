"""Mixed original contracts preserve URL/body placement and reject ambiguity."""
from dataclasses import replace
from fastapi.testclient import TestClient
import httpx
from compat.config import Settings
from compat.registry import OPERATIONS
from compat import main


def test_mixed_post_transport_schema_and_ambiguity(tmp_path, monkeypatch):
    op=replace(next(item for item in OPERATIONS if item.path=='/stock/basic-info'),query_fields=('stockCode',))
    monkeypatch.setattr(main,'OPERATIONS',[op])
    calls=[]
    def source(request):
        calls.append(dict(request.url.params))
        return httpx.Response(503,json={'error':'product_window_incomplete'})
    app=main.create_app(Settings(database=str(tmp_path/'db'),findata_token='isolated-source'),http_client=httpx.AsyncClient(transport=httpx.MockTransport(source)))
    with TestClient(app) as client:
        token=app.state.store.create_session({'issuer':'https://id.example','sub':'mixed'})
        key=app.state.store.create_key(app.state.store.session(token)['user']['id'],'test')['api_key']
        path='/api/compat/v1/stock/basic-info'
        headers={'apiKey':key}
        response=client.post(path,params={'stockCode':'600519'},json={'pageSize':5},headers=headers)
        assert response.status_code==503 and calls[0]['stock_code']=='600519'
        for query,body in [({'stockCode':'600519','unexpected':'x'},{}),({'stockCode':'600519'},{'stockCode':'600519'}),([('stockCode','600519'),('stockCode','000001')],{})]:
            assert client.post(path,params=query,json=body,headers=headers).status_code==400
        assert len(calls)==1
        contract=client.get('/openapi.json').json()['paths'][path]['post']
        assert contract['parameters'][0]['name']=='stockCode'
        assert 'stockCode' not in contract['requestBody']['content']['application/json']['schema']['properties']
