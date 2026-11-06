"""Real native whole-market producer and price/IOPV/time isolation."""
from contextlib import closing
from datetime import datetime,timezone,timedelta
from copy import deepcopy
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from core import open_platform_bootstrap as base
from open_products import etf_realtime as source,tail_issue_store
from routes import open_fund_market_routes as route

STAMP=datetime(2026,11,6,10,25,tzinfo=timezone(timedelta(hours=8))).timestamp()
RAW={'ts_code':'159919.SZ','trade_time':'2026-11-06 10:24:55','price':4.123,'iopv':4.456,'pre_iopv':4.4,'vol':100,'num':2,'amount':412.3,'buy_num':0,'buy_vol':0,'sell_num':0,'sell_vol':0}

@pytest.fixture
def factory(tmp_path,monkeypatch):
 path=str(tmp_path/'rt.db');get=lambda:get_connection(db_path=path)
 with closing(get()) as conn:
  base.migrate(conn,mysql=False);source.migrate(conn);tail_issue_store.migrate(conn)
  for code,market in [('159919','SZ'),('159920','SZ'),('510300','SH')]:
   conn.execute("INSERT INTO core_instruments(symbol,code,name,market,asset_type,instrument_type,currency,is_index,governance_flag) VALUES(%s,%s,%s,%s,'ETF','fund','CNY',0,'active')",(code+'.'+market,code,'基金'+code,market))
  conn.commit()
 monkeypatch.setattr(route,'get_connection',get)
 class Clock(datetime):
  @classmethod
  def now(cls,tz=None):return cls.fromtimestamp(STAMP,tz=tz)
 monkeypatch.setattr(route,'datetime',Clock)
 return get


def test_producer_uses_price_not_iopv_and_serves_strict_native_http(factory):
 rows=[RAW,{**RAW,'ts_code':'159920.SZ'}]
 with closing(factory()) as conn:
  result=source.publish(conn,rows,now=STAMP)
  assert result['quality']['status']=='ready'
  assert result['quality']['observed_at']==STAMP and result['quality']['valid_until']==STAMP+30
 app=FastAPI();app.include_router(route.router)
 with TestClient(app) as client:
  response=client.get('/api/open-data/v1/fund-market/226',params={'fund_code':'159919'})
  assert response.status_code==200,response.text
  assert response.json()['items'][0]['currentPrice']==4.123
  assert response.json()['items'][0]['currentPrice']!=4.456
  assert client.get('/api/open-data/v1/fund-market/226',params={'fund_code':'510300'}).status_code==503
  with closing(factory()) as conn:
   conn.execute('UPDATE rt_etf_iopv_snapshot SET price=9 WHERE ts_code=%s',('159919.SZ',));conn.commit()
  assert client.get('/api/open-data/v1/fund-market/226',params={'fund_code':'159919'}).status_code==503


def test_stale_bad_or_unclassified_rows_never_prevent_fresh_valid_fact(factory):
 rows=[RAW,{**RAW,'ts_code':'159920.SZ','price':None},{**RAW,'ts_code':'159001.SZ'}]
 with closing(factory()) as conn:
  result=source.publish(conn,rows,now=STAMP)
  assert result['quality']['status']=='partial' and result['quality']['row_count']==1
  assert conn.execute('SELECT COUNT(*) n FROM open_tail_source_issue').fetchone()['n']==2
  stored=conn.execute("SELECT trade_time,price,fetched_at,session_date FROM rt_etf_iopv_snapshot WHERE ts_code='159919.SZ'").fetchone()
  source.verify(conn,'159919.SZ',stored,now=STAMP+29)
  with pytest.raises(ValueError,match='expired'):source.verify(conn,'159919.SZ',stored,now=STAMP+30)
  result=source.publish(conn,[{**RAW,'trade_time':'2026-11-06 10:22:00'},{**RAW,'ts_code':'159920.SZ','price':0}],now=STAMP)
  assert result['quality']['status']=='failed' and result['quality']['row_count']==0
  assert conn.execute('SELECT COUNT(*) n FROM rt_etf_iopv_snapshot').fetchone()['n']==0


def test_complete_identity_is_checked_before_replacing_previous_snapshot(factory):
 with closing(factory()) as conn:
  source.publish(conn,[RAW,{**RAW,'ts_code':'159920.SZ'}],now=STAMP)
  for rows in ([RAW,RAW],[RAW,{**RAW,'ts_code':'600519.SH'}],[]):
   with pytest.raises(ValueError):source.publish(conn,rows,now=STAMP)
   assert conn.execute('SELECT COUNT(*) n FROM rt_etf_iopv_snapshot').fetchone()['n']==2
  altered={**RAW,'price':True}
  with pytest.raises(ValueError):source.parse(altered,{'symbol':'159919.SZ'},STAMP)
  altered={**RAW,'trade_time':'2026-11-06 10:26:00'}
  with pytest.raises(LookupError):source.parse(altered,{'symbol':'159919.SZ'},STAMP)


def test_tick_deadline_can_expire_before_fetch_deadline_and_proof_loss_fails(factory):
 with closing(factory()) as conn:
  result=source.publish(conn,[{**RAW,'trade_time':'2026-11-06 10:23:40'},{**RAW,'ts_code':'159920.SZ'}],now=STAMP)
  assert result['quality']['valid_until']==STAMP+10
  row=conn.execute("SELECT trade_time,price,fetched_at,session_date FROM rt_etf_iopv_snapshot WHERE ts_code='159919.SZ'").fetchone()
  with pytest.raises(ValueError,match='expired'):source.verify(conn,'159919.SZ',row,now=STAMP+10)
  conn.execute("DELETE FROM open_etf_realtime_proof WHERE ts_code='159920.SZ'");conn.commit()
  with pytest.raises(ValueError,match='integrity'):source.verify(conn,'159919.SZ',row,now=STAMP+1)


def test_official_worker_uses_one_full_market_request_without_per_fund_fanout(factory,monkeypatch):
 import httpx
 from open_products import etf_realtime_worker as worker
 calls=[]
 def response(request):
  body=json.loads(request.content);calls.append(body)
  assert body['api_name']=='rt_etf_sz_iopv' and body['params']=={}
  fields=list(source.FIELDS)
  return httpx.Response(200,json={'code':0,'data':{'fields':fields,'items':[[row.get(f) for f in fields] for row in [RAW,{**RAW,'ts_code':'159920.SZ'}]]}})
 monkeypatch.setattr(source.time,'time',lambda:STAMP)
 with closing(factory()) as conn, httpx.Client(transport=httpx.MockTransport(response)) as client:
  result=worker.collect(conn,'local-test-placeholder',client)
 assert len(calls)==1 and result['quality']['row_count']==2
