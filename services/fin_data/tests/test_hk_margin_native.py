"""Actual public primary tables, verified roles, dates and original units."""
from pathlib import Path
from contextlib import closing
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from core import open_platform_bootstrap as base
from open_products import hk_margin_native as source,supplementary_cache as cache
from routes import open_hk_margin_routes as routes
R=Path(__file__).parent/'fixtures/hk_margin_public'
A={'000877.SZ':{'code':'000877','name':'天山股份'},'920038.BJ':{'code':'920038','name':'森合高科'},'600519.SH':{'code':'600519','name':'贵州茅台'}}
H={'00700.HK':{'code':'00700','name':'腾讯控股'},'02490.HK':{'code':'02490','name':'LC HOLDING'},'03774.HK':{'code':'03774','name':'Fameglow'},'06051.HK':{'code':'06051','name':'有赞科技'}}


def facts(n):
 if n==103:return source.margin_notice((R/'minsheng-20261105.html').read_bytes(),A)[1]
 if n==104:
  return source.sse_targets((R/'sse-finance-20261106.js').read_bytes(),1,A)[1]+source.sse_targets((R/'sse-short-20261106.js').read_bytes(),2,A)[1]
 if n==185:return [r for r in source.hk_share_changes((R/'shares-00700.html').read_bytes(),H['00700.HK']) if r['data']['changeDate']>='2020-01-01']
 if n==174:return source.name_changes((R/'name-after.csv').read_bytes(),(R/'name-before.csv').read_bytes(),{'effective':'2026-09-10','update':'2026-09-04'},{'effective':'2026-09-01'},H)
 if n==175:return source.listing_transfers((R/'transfers-2026.xlsx').read_bytes(),2026,H)
 raise AssertionError(n)


def test_actual_broker_rate_is_percent_not_financing_requirement_or_standard():
 rows=facts(103);row=next(r['data'] for r in rows if r['data']['stockCode']=='920038')
 assert row['conversionRatePct']==50 # standard65, previous company30, not financing130
 assert row['publishDate']=='2026-11-05' and row['publisher']=='民生证券股份有限公司'
 assert 'changeDate' not in row and 'nextChangeDate' not in row
 assert len(rows)==2 # ETF and bond rows not disguised as A shares
 assert next(r for r in rows if r['data']['stockCode']=='000877')['data']['conversionRatePct']==0


def test_actual_sse_targets_are_separate_roles_without_invented_entry_dates():
 rows=facts(104);assert {row['data']['targetType'] for row in rows}=={'1','2'}
 assert len(rows)==2 and all('entryDate' not in row['data'] and 'exitDate' not in row['data'] for row in rows)
 with pytest.raises(ValueError,match='role mismatch'):source.sse_targets((R/'sse-finance-20261106.js').read_bytes(),2,A)
 with pytest.raises(ValueError,match='incomplete|Incomplete'):source.sse_targets('title:"融资买入标的证券一览表",staticDate:"2026-11-06",list:[]'.encode(),1,A)


def test_real_hk_names_do_not_mislabel_etf_or_official_list_update_as_announcement():
 row=facts(174)[0]['data']
 assert row=={'stockCode':'02490','stockNameEnPrev':'LC LOGISTICS','stockNameEn':'LC HOLDING','effectiveDate':'2026-09-10'}
 assert 'announceDate' not in row and 'stockName' not in row
 with pytest.raises(ValueError):source.designated((R/'name-after.csv').read_bytes(),'2026-09-11')


def test_actual_hk_transfer_and_share_units_without_fake_original_gem_code():
 rows=facts(175);assert len(rows)==2
 assert next(r['data'] for r in rows if r['data']['stockCode']=='03774')=={'stockCode':'03774','mainBoardListDate':'2026-06-30'}
 assert all('stockCodePre' not in row['data'] and 'gemLastTradeDate' not in row['data'] for row in rows)
 row=facts(185)[0]['data'];assert row['commonStockNum']==9092640000 and row['pubDate']==row['changeDate']=='2026-10-14'
 assert 'totalNum' not in row and 'hongKongStockNumPrt' not in row
 with pytest.raises(ValueError,match='identity'):source.hk_share_changes((R/'shares-00700.html').read_bytes(),H['02490.HK'])


def test_all_five_real_source_http_and_content_integrity(tmp_path,monkeypatch):
 path=str(tmp_path/'native.db')
 with closing(get_connection(db_path=path)) as conn:
  cache.initialize(conn)
  for n in sorted(source.NUMBERS):
   proof=source.publish(conn,n,facts(n),'real-public-publisher',{'fixture':'real primary source'},as_of='2026-11-06' if n==104 else None)
   assert proof['quality']['observed_at']>0 and 'valid_until' not in proof['quality']
 monkeypatch.setattr(routes,'get_connection',lambda:get_connection(db_path=path))
 app=FastAPI();app.include_router(routes.router)
 with TestClient(app) as client:
  for n,code in [(103,'920038'),(104,'600519'),(174,'02490'),(175,'03774'),(185,'00700')]:
   result=client.get('/api/open-data/v1/hk-margin-native/'+str(n),params={'query_json':json.dumps({'stockCode':code})})
   assert result.status_code==200,result.text
   assert result.json()['total']>0 and result.json()['source']=='native_hk_margin_v1'
  with closing(get_connection(db_path=path)) as conn:
   conn.execute('UPDATE open_supplementary_fact SET payload_json=%s',('{"stockCode":"600519","targetType":"1"}',));conn.commit()
  assert client.get('/api/open-data/v1/hk-margin-native/104',params={'query_json':'{"stockCode":"600519"}'}).status_code==503
