"""Real-source bond cache fixtures through HTTP validation and accounting."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import httpx
import pytest
from fastapi.testclient import TestClient
from compat.config import Settings
from compat.main import create_app

ROOT=Path(__file__).resolve().parents[3]
spec=importlib.util.spec_from_file_location('native_cb_cache',ROOT/'services/fin_data/open_products/cb_cache.py')
cache=importlib.util.module_from_spec(spec);spec.loader.exec_module(cache)


class Cursor:
    def __init__(self,raw):self.raw=raw
    def execute(self,sql,args=()):self.raw.execute(sql.replace('%s','?'),args);return self
    def fetchone(self):
        row=self.raw.fetchone();return dict(row) if row is not None else None
    def fetchall(self):return [dict(row) for row in self.raw.fetchall()]


class Connection:
    def __init__(self):self.raw=sqlite3.connect(':memory:',check_same_thread=False);self.raw.row_factory=sqlite3.Row
    def cursor(self):return Cursor(self.raw.cursor())
    def commit(self):self.raw.commit()
    def rollback(self):self.raw.rollback()


@pytest.fixture
def gateway(tmp_path):
    conn=Connection();cache.initialize(conn)
    facts=json.loads((ROOT/'services/fin_data/tests/fixtures/open-cb-observations-20261105.json').read_text())
    for kind,api in (('basic','cb_basic'),('daily','cb_daily'),('coupons','cb_rate'),('ratings','cb_rating')):
        cache.publish(conn,kind,'110059.SH','2025-01-02' if kind=='daily' else None,'2025-01-03' if kind=='daily' else None,facts[api])
    def upstream(request):
        assert request.headers['X-Fin-Data-Token']=='internal-only'
        params=dict(request.url.params);kind=request.url.path.rsplit('/',1)[1]
        try:body=cache.read(conn,kind,params['codes'].split(','),params.get('start_date'),params.get('end_date'),int(params['page']),int(params['page_size']))
        except LookupError:return httpx.Response(503,json={'code':50301,'error':'product_window_incomplete'})
        return httpx.Response(200,json=body)
    settings=Settings(database=str(tmp_path/'gateway.sqlite'),findata_token='internal-only',requests_per_minute=1000)
    app=create_app(settings,http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    with TestClient(app) as client:
        session=app.state.store.create_session({'issuer':'local-test','sub':'one'})
        principal=app.state.store.session(session)['user']['id'];key=app.state.store.create_key(principal,'local')
        yield client,{'apiKey':key['api_key']},app,principal
    conn.raw.close()


def test_all_five_native_bond_products_and_exact_units(gateway):
    client,headers,app,principal=gateway
    requests=[('/convertibles/basic',{'cbCode':'110059'}),('/bonds/coupons',{'bondCode':'110059'}),
              ('/bonds/ratings',{'bondCode':'110059'}),('/cb/daily',{'cbCode':'110059','beginDate':'2025-01-02','endDate':'2025-01-03'}),
              ('/cb/valuation',{'cbCode':'110059','beginDate':'2025-01-02','endDate':'2025-01-03'})]
    for path,payload in requests:
        response=client.post('/api/compat/v1'+path,json=payload,headers=headers)
        assert response.status_code==200,(path,response.text)
        assert response.json()['totalCount']>0
        if path=='/convertibles/basic':assert response.json()['data'][0]['issueSize']==50000
        if path=='/cb/daily':assert response.json()['data'][-1]['amount']==294929530
    assert app.state.store.usage(principal)['used']==5


def test_unknown_window_is_not_a_success_and_not_charged(gateway):
    client,headers,app,principal=gateway
    response=client.post('/api/compat/v1/cb/daily',json={'cbCode':'110059','beginDate':'2024-01-01','endDate':'2025-01-03'},headers=headers)
    assert response.status_code==503 and response.json()['code']==50301
    assert app.state.store.usage(principal)['used']==0
