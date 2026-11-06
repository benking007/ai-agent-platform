"""Fresh independent catalogs; no legacy crawler, honest source windows."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime,timezone,timedelta
import json,time
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core import open_platform_bootstrap as base,open_announcement_catalog as catalog
from core.db_connection import get_connection
from open_products import research_native as research,text_native as text
from routes import open_text_product_routes as route,open_research_product_routes as rr
R=Path(__file__).parent/'fixtures/remaining_public'

@pytest.fixture
def source(tmp_path,monkeypatch):
 path=str(tmp_path/'text.db');factory=lambda:get_connection(db_path=path)
 with closing(factory()) as conn:
  base.migrate(conn,mysql=False);catalog.migrate(conn);research.migrate(conn)
  conn.execute("INSERT INTO core_instruments(symbol,code,name,instrument_type,asset_type,market,is_index,governance_flag,currency) VALUES('600519.SH','600519','贵州茅台','equity','EQUITY','SH',0,'active','CNY')");conn.commit()
  master=dict(conn.execute("SELECT id,symbol,code,name,market FROM core_instruments").fetchone())
  raw=json.loads((R/'research_em').read_text());reports=[research.normalize(row,master,raw['currentYear']) for row in raw['data']]
  research.publish(conn,master,reports,[],'2020-01-01','2026-11-06',evidence=raw,reports_complete=True)
  catalog.collect(conn,'2026-11-05',call=lambda api,**params:[{'ts_code':'600519.SH','ann_date':'20261105','title':'真实公告标题','url':'https://static.cninfo.com.cn/finalpage/2026-11-05/1234567890.PDF'}])
  text.publish_news(conn,[{'newsId':'ths:123','date':'2026-11-06 10:00:00','title':'贵州茅台公开消息','summary':'公司发布原文消息'}],'2026-11-06 06:00:00','2026-11-06 12:00:00')
 monkeypatch.setattr(route,'get_connection',factory);monkeypatch.setattr(rr,'get_connection',factory)
 app=FastAPI();app.include_router(route.router);app.include_router(rr.router)
 with TestClient(app) as http:yield http,factory


def test_new_empty_database_has_reports_publishers_news_and_announcements_without_old_crawlers(source):
 http,factory=source
 for kind,params in [('research',{'stock_code':'600519'}),('institutions',{}),('news',{}),('announcements',{'stock_code':'600519'})]:
  response=http.get('/api/open-data/v1/text-products/'+kind,params=params)
  assert response.status_code==200,(kind,response.text)
  assert response.json()['total']>0
  assert response.json()['method_version']=='verified-native-text-catalog-v2'
 dictionary=http.get('/api/open-data/v1/text-products/institutions').json()
 assert dictionary['coverage']['global_publisher_inventory'] is False
 response=http.get('/api/open-data/v1/research-products/161',params={'query_json':'{"stockCode":"600519"}'})
 assert response.status_code==200,response.text
 assert response.json()['items'][0]['entityCode']=='600519'
 assert response.json()['items'][0]['newsId']=='ths:123'
 with closing(factory()) as conn:
  tables={r['name'] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
  assert 'text_news_flash' not in tables and 'text_research_report' not in tables


def test_source_window_filters_paging_and_stable_platform_announcement_id(source):
 http,factory=source
 uri='/api/open-data/v1/text-products/'
 assert http.get(uri+'news',params={'start':'2026-11-06 05:59:59'}).status_code==503
 assert http.get(uri+'news',params={'end':'2026-11-06 12:00:01'}).status_code==503
 assert http.get(uri+'news',params={'title':'不存在'}).json()['total']==0
 assert http.get(uri+'news',params={'stock_code':'600519'}).status_code==400
 assert http.get(uri+'research',params={'stock_code':'600519.SZ'}).status_code==400
 response=http.get(uri+'research',params={'stock_code':'600519','page_size':2,'page':2});body=response.json()
 assert response.status_code==200 and len(body['items'])==2 and body['total']==54
 announcement=http.get(uri+'announcements',params={'stock_code':'600519'}).json()['items'][0]
 assert type(announcement['announcementId']) is int and announcement['guid']=='1234567890'
 assert http.get(uri+'announcements',params={'stock_code':'600519','record_id':announcement['announcementId']}).json()['total']==1
 assert http.get(uri+'announcements',params={'stock_code':'600519','start':'2026-11-04','end':'2026-11-05'}).status_code==503


def test_latest_corrupt_or_expired_native_generation_never_returns_old_legacy_rows(source):
 http,factory=source;uri='/api/open-data/v1/text-products/'
 with closing(factory()) as conn:
  conn.execute('UPDATE open_text_news_batch SET valid_until=0');conn.commit()
 assert http.get(uri+'news').status_code==503
 assert http.get('/api/open-data/v1/research-products/161',params={'query_json':'{"stockCode":"600519"}'}).status_code==503
 with closing(factory()) as conn:
  conn.execute('DELETE FROM open_text_research_index WHERE guid=(SELECT guid FROM open_text_research_index LIMIT 1)');conn.commit()
 assert http.get(uri+'research',params={'stock_code':'600519'}).status_code==503
 assert http.get(uri+'institutions').status_code==503
 with closing(factory()) as conn:
  conn.execute("UPDATE open_announcement_catalog_fact SET title='篡改'");conn.commit()
 assert http.get(uri+'announcements').status_code==503


def test_real_publisher_index_backfill_is_bounded_restartable_and_verified(source):
 from open_products.text_catalog_worker import backfill
 http,factory=source
 with closing(factory()) as conn:
  conn.execute('DELETE FROM open_text_research_index');conn.commit()
  assert backfill(conn,limit=1)=={'complete':False,'next_cursor':'600519','processed':54}
  assert backfill(conn,after='600519',limit=1)['complete']
 assert http.get('/api/open-data/v1/text-products/research',params={'stock_code':'600519'}).status_code==200


def test_missing_subordinate_index_cannot_escape_to_unverified_legacy(source):
 http,factory=source
 with closing(factory()) as conn:
  conn.execute('DROP TABLE open_text_research_index')
  conn.execute('CREATE TABLE text_research_report(id INTEGER,title TEXT,summary_json TEXT,institution TEXT)');conn.commit()
 assert http.get('/api/open-data/v1/text-products/institutions').status_code==503
