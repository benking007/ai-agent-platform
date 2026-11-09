"""Whole-market 56-page cadence, atomicity, independent source-tick expiry."""
from contextlib import closing
from copy import deepcopy
from pathlib import Path
import json,time
from urllib.parse import parse_qs,urlsplit
import pytest
import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from core import open_platform_bootstrap as base
from open_products import stock_flow_market as market,stock_signals_native as native,tail_issue_store
from routes import open_stock_signals_routes as route
RAW=json.loads((Path(__file__).parent/'fixtures/stock_signals_public/flow.json').read_text())['data']['diff'][0]
STAMP=RAW['f124']+1

@pytest.fixture
def local(tmp_path,monkeypatch):
 path=str(tmp_path/'flow.db');factory=lambda:get_connection(db_path=path)
 with closing(factory()) as conn:
  base.migrate(conn,mysql=False);market.migrate(conn);tail_issue_store.migrate(conn)
 monkeypatch.setattr(market.time,'time',lambda:STAMP);monkeypatch.setattr(route,'get_connection',factory)
 return factory


def masters(conn,count=5600):
 rows=[{'code':str(600000+i),'symbol':str(600000+i)+'.SH','market':'SH','name':'测试治理证券'+str(i)} for i in range(count)]
 conn.executemany("INSERT INTO core_instruments(code,symbol,market,name,instrument_type,asset_type,is_index,governance_flag,currency) VALUES(%s,%s,%s,%s,'equity','EQUITY',0,'active','CNY')",[(m['code'],m['symbol'],m['market'],m['name']) for m in rows]);conn.commit();return rows


def test_56_page_controlled_whole_market_source_and_http_without_119_processes(local):
 factory=local;calls=[]
 with closing(factory()) as conn:
  selected=masters(conn)
  def fetch(url,client):
   query=parse_qs(urlsplit(url).query);page=int(query['pn'][0]);calls.append(page)
   assert query['fid']==['f12'] and query['po']==['0'] and query['pz']==['100']
   rows=[{**RAW,'f12':r['code'],'f13':1} for r in selected[(page-1)*100:page*100]]
   return {'rc':0,'data':{'total':len(selected),'diff':rows}}
  result=market.collect(conn,None,fetch=fetch)
  assert sorted(calls)==list(range(1,57)) and result['quality']['row_count']==5600
  assert result['quality']['status']=='ready' and result['quality']['valid_until']==RAW['f124']+120
  assert conn.execute('SELECT COUNT(*) n FROM open_stock_flow_generation').fetchone()['n']==1
 app=FastAPI();app.include_router(route.router)
 with TestClient(app) as client:
  result=client.get('/api/open-data/v1/stock-signals-native/31',params={'query_json':'{"stockCode":"600519"}'})
  assert result.status_code==200,result.text
  assert result.json()['items'][0]['stockCode']=='600519'


def test_page_count_duplicates_or_unstable_order_do_not_replace_previous_generation(local):
 with closing(local()) as conn:
  selected=masters(conn,101);raw=[{**RAW,'f12':r['code']} for r in selected]
  market.publish(conn,raw,selected,provider_total=101,now=STAMP)
  before=conn.execute('SELECT generation_id FROM open_stock_flow_generation').fetchone()['generation_id']
  def fetch(url,client):
   n=int(parse_qs(urlsplit(url).query)['pn'][0])
   return {'rc':0,'data':{'total':101 if n==1 else 100,'diff':raw[:100] if n==1 else raw[100:]}}
  with pytest.raises(ValueError,match='count changed'):market.collect(conn,None,fetch=fetch)
  assert conn.execute('SELECT generation_id FROM open_stock_flow_generation').fetchone()['generation_id']==before
  bad=deepcopy(raw);bad[-1]['f12']=bad[0]['f12']
  with pytest.raises(ValueError,match='identity conflict'):market.publish(conn,bad,selected,provider_total=101,now=STAMP)
  assert conn.execute('SELECT generation_id FROM open_stock_flow_generation').fetchone()['generation_id']==before


def test_bad_tick_is_partial_and_new_invalid_generation_never_revives_old_flow(local,monkeypatch):
 with closing(local()) as conn:
  selected=masters(conn,2);raw=[{**RAW,'f12':r['code']} for r in selected]
  market.publish(conn,raw,selected,provider_total=2,now=STAMP)
  changed=deepcopy(raw);changed[1]['f62']='-'
  proof=market.publish(conn,changed,selected,provider_total=2,now=STAMP)
  assert proof['quality']['status']=='partial' and proof['quality']['row_count']==1
  assert market.read(conn,{'stockCode':selected[0]['code']})['total']==1
  with pytest.raises(LookupError):market.read(conn,{'stockCode':selected[1]['code']})
  changed[0]['f124']=RAW['f124']-120
  assert market.publish(conn,changed,selected,provider_total=2,now=STAMP)['quality']['status']=='failed'
  with pytest.raises(LookupError):market.read(conn,{'stockCode':selected[0]['code']})


def test_generation_checks_all_rows_before_pagination_and_source_tick_cannot_be_renewed(local,monkeypatch):
 with closing(local()) as conn:
  selected=masters(conn,2);raw=[{**RAW,'f12':r['code']} for r in selected]
  market.publish(conn,raw,selected,provider_total=2,now=STAMP)
  conn.execute('UPDATE open_stock_flow_snapshot SET payload_json=%s WHERE stock_code=%s',('{"stockCode":"600001"}',selected[1]['code']));conn.commit()
  with pytest.raises(LookupError,match='integrity'):market.read(conn,{'stockCode':selected[0]['code']})
  market.publish(conn,raw,selected,provider_total=2,now=STAMP)
  monkeypatch.setattr(market.time,'time',lambda:RAW['f124']+120)
  with pytest.raises(LookupError,match='expired'):market.read(conn,{'stockCode':selected[0]['code']})


def test_duplicate_000018_delisted_and_invalid_prefix_never_crashes_flow_collection(local):
 from core.open_platform_bootstrap import ensure_core_instruments_integrity
 with closing(local()) as conn:
  conn.execute("INSERT INTO core_instruments(code,symbol,market,name,list_status,instrument_type,asset_type,is_index,governance_flag,currency) VALUES('000018','000018.SH','SH','上港集箱(退)','L','equity','EQUITY',0,'active','CNY')")
  conn.execute("INSERT INTO core_instruments(code,symbol,market,name,list_status,instrument_type,asset_type,is_index,governance_flag,currency) VALUES('000018','000018.SZ','SZ','神城A退(退)','L','equity','EQUITY',0,'active','CNY')")
  conn.execute("INSERT INTO core_instruments(code,symbol,market,name,list_status,instrument_type,asset_type,is_index,governance_flag,currency) VALUES('600519','600519.SH','SH','贵州茅台','L','equity','EQUITY',0,'active','CNY')")
  conn.commit()
  raw_all=native.master_rows(conn)
  assert len(raw_all)==3 and len({r['code'] for r in raw_all})==2
  def fetch(url,client):
   return {'rc':0,'data':{'total':1,'diff':[{**RAW,'f12':'600519','f13':1}]}}
  result=market.collect(conn,None,fetch=fetch)
  assert result['quality']['status']=='ready' and result['quality']['row_count']==1
  sh_row=dict(conn.execute("SELECT governance_flag,list_status FROM core_instruments WHERE symbol='000018.SH'").fetchone())
  sz_row=dict(conn.execute("SELECT governance_flag,list_status FROM core_instruments WHERE symbol='000018.SZ'").fetchone())
  assert sh_row['governance_flag']=='quarantine'
  assert sz_row['governance_flag']=='unclassified' and sz_row['list_status']=='D'
  # Re-running integrity migration is idempotent and enforces uk_instruments_code_market
  stats=ensure_core_instruments_integrity(conn)
  assert stats['unique_index_ensured']==1
  with pytest.raises(Exception):
   conn.execute("INSERT INTO core_instruments(code,symbol,market,name,instrument_type,asset_type,is_index,governance_flag,currency) VALUES('600519','600519_DUP.SH','SH','重复茅台','equity','EQUITY',0,'active','CNY')")


def test_cross_market_same_numeric_code_resolves_by_full_ts_code(local):
 with closing(local()) as conn:
  m_sh={'code':'600018','symbol':'600018.SH','market':'SH','name':'上港集团'}
  m_sz={'code':'600018','symbol':'600018.SZ','market':'SZ','name':'深港测试'}
  raw=[{**RAW,'f12':'600018','f13':1,'f14':'上港集团'},{**RAW,'f12':'600018','f13':0,'f14':'深港测试'}]
  proof=market.publish(conn,raw,[m_sh,m_sz],provider_total=2,now=STAMP)
  assert proof['quality']['status']=='ready' and proof['quality']['row_count']==2
  assert market.read(conn,{'stockCode':'600018.SH'})['items'][0]['stockName']=='上港集团'
  assert market.read(conn,{'stockCode':'600018.SZ'})['items'][0]['stockName']=='深港测试'
  with pytest.raises(ValueError,match='Ambiguous'):
   market.read(conn,{'stockCode':'600018'})

