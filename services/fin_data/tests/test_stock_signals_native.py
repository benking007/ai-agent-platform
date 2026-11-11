"""Real snapshot freshness and producer-grade/date separation."""
from pathlib import Path
import json,time
from copy import deepcopy
from contextlib import closing
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from open_products import stock_signals_native as source,supplementary_cache as cache
from routes import open_stock_signals_routes as routes
R=Path(__file__).parent/'fixtures/stock_signals_public'
MASTER={'symbol':'600519.SH','code':'600519','market':'SH','name':'贵州茅台'}


def load(name):return json.loads((R/name).read_text())


def test_actual_flow_uses_ulist_context_source_time_not_history_or_stock_get_field():
 body=load('flow.json');stamp=body['data']['diff'][0]['f124']
 rows=source.flow_rows(body,[MASTER],now=stamp+1)
 assert rows[0][1]['mainNetInflow']==rows[0][1]['largeNetInflow']==rows[0][1]['superLargeNetInflow']==0
 with pytest.raises(LookupError):source.flow_rows(body,[MASTER],now=stamp+121)
 with pytest.raises(LookupError):source.flow_rows(body,[MASTER],now=stamp-1)
 altered=deepcopy(body);altered['data']['diff'][0]['f62']=100
 with pytest.raises(ValueError,match='large plus'):source.flow_rows(altered,[MASTER],now=stamp+1)
 altered=deepcopy(body);altered['data']['diff'][0]['f66']=True
 with pytest.raises(ValueError):source.flow_rows(altered,[MASTER],now=stamp+1)


def test_actual_esg_does_not_combine_different_periods_or_invent_publication_date():
 updated,row=source.esg_latest(load('total.json'),load('dimensions.json'),MASTER)
 assert updated=='2026-09-24' and row['esgScore']==95.5 and row['esgLevel']=='AAA' and row['dataSource']==1
 assert 'publishDate' not in row and 'environmentScore' not in row and 'socialScore' not in row
 detail=load('dimensions.json');detail['data']['date']='2026/09/24'
 _,joined=source.esg_latest(load('total.json'),detail,MASTER)
 assert joined['environmentScore']==82.7 and joined['socialScore']==87.7 and joined['governanceScore']==92.1
 with pytest.raises(LookupError):source.validate_query(93,{'stockCode':'600519','dataSource':2})
 with pytest.raises(ValueError,match='publication date'):source.validate_query(93,{'stockCode':'600519','dataSource':1,'beginDate':'2026-01-01'})


def test_http_actual_source_never_expires_and_unknown_msci_fail_closed(tmp_path,monkeypatch):
 path=str(tmp_path/'signals.db');stamp=load('flow.json')['data']['diff'][0]['f124'];clock=[stamp+1]
 monkeypatch.setattr(source.time,'time',lambda:clock[0])
 with closing(get_connection(db_path=path)) as conn:
  cache.initialize(conn);proof=source.publish_flow(conn,load('flow.json'),[MASTER],now=stamp+1)
  assert proof['quality']['observed_at']==stamp and proof['quality']['valid_until']==stamp+120
  assert conn.execute('SELECT valid_until FROM open_supplementary_batch').fetchone()['valid_until']==stamp+120
  source.publish_esg(conn,load('total.json'),load('dimensions.json'),MASTER)
 monkeypatch.setattr(routes,'get_connection',lambda:get_connection(db_path=path));app=FastAPI();app.include_router(routes.router)
 with TestClient(app) as client:
  endpoint='/api/open-data/v1/stock-signals-native/'
  assert client.get(endpoint+'31',params={'query_json':'{"stockCode":"600519"}'}).status_code==200
  r=client.get(endpoint+'93',params={'query_json':'{"stockCode":"600519","dataSource":1}'});assert r.status_code==200
  assert 'publishDate' not in r.json()['items'][0]
  assert client.get(endpoint+'93',params={'query_json':'{"stockCode":"600519","dataSource":2}'}).status_code==503
  clock[0]=stamp+86400
  assert client.get(endpoint+'31',params={'query_json':'{"stockCode":"600519"}'}).status_code==200


def test_latest_only_products_keep_every_version_and_serve_latest_past_ttl(tmp_path,monkeypatch):
 path=str(tmp_path/'bounded.db');body=load('flow.json');stamp=body['data']['diff'][0]['f124'];clock=[stamp+1]
 monkeypatch.setattr(source.time,'time',lambda:clock[0])
 with closing(get_connection(db_path=path)) as conn:
  cache.initialize(conn)
  for _ in range(5):
   source.publish_flow(conn,body,[MASTER],now=clock[0]);clock[0]+=.01
  assert conn.execute('SELECT COUNT(*) n FROM open_supplementary_batch').fetchone()['n']==5
  assert conn.execute('SELECT COUNT(*) n FROM open_supplementary_fact').fetchone()['n']==5
  clock[0]=stamp+121
  assert cache.read(conn,31,{'stockCode':'600519'})['total']==1


def test_latest_only_read_ignores_the_version_budget(tmp_path,monkeypatch):
 path=str(tmp_path/'many.db');body=load('flow.json');stamp=body['data']['diff'][0]['f124'];clock=[stamp+1]
 monkeypatch.setattr(source.time,'time',lambda:clock[0])
 with closing(get_connection(db_path=path)) as conn:
  cache.initialize(conn)
  source.publish_flow(conn,body,[MASTER],now=clock[0])
  row=dict(conn.execute('SELECT * FROM open_supplementary_batch').fetchone())
  for index in range(2100):
   conn.execute('INSERT INTO open_supplementary_batch VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                ('old'+str(index),row['product_id'],row['scope_kind'],row['scope_key'],row['window_start'],row['window_end'],row['source_name'],
                 row['method_version'],row['evidence_hash'],row['units_json'],row['recorded_at']-1-index,row['valid_until'],0))
  conn.commit()
  assert cache.read(conn,31,{'stockCode':'600519'})['total']==1


def test_production_universe_context_is_bounded_and_manifests_do_not_default_global():
 from open_products.stock_signals_worker import universe_members
 rows=[{'code':str(n).zfill(6)} for n in range(1,140)]
 groups=universe_members(rows,batched=True)
 assert len(groups)==3 and max(len(row['stock_codes']) for row in groups)<=349
 assert len(set(row['scope_id'] for row in groups))==3
 with pytest.raises(ValueError):universe_members([rows[0],rows[0]])
 manifest=json.loads((Path(__file__).parents[1]/'config/stock-signals-runtime.json').read_text())
 flow=next(j for j in manifest['jobs'] if 31 in j['products'])
 assert flow['universe']=='global' and flow['command'][-1]=='flow-market' and 'universe_command' not in flow
 esg=next(j for j in manifest['jobs'] if 93 in j['products'])
 assert esg['universe']!='global' and esg['universe_command']


def test_batch_isolates_stale_or_missing_amount_but_not_wrong_identity(tmp_path,monkeypatch):
 from open_products.stock_signals_worker import publish_flow_batch
 from open_products.tail_issue_store import migrate
 body=load('flow.json');stamp=body['data']['diff'][0]['f124'];base=body['data']['diff'][0]
 masters=[MASTER,{'symbol':'600000.SH','code':'600000','market':'SH','name':'乙'},{'symbol':'600001.SH','code':'600001','market':'SH','name':'丙'}]
 body['data']['total']=3;body['data']['diff']=[base,{**base,'f12':'600000','f124':stamp-120},{**base,'f12':'600001','f62':'-'}]
 monkeypatch.setattr(source.time,'time',lambda:stamp+1)
 with closing(get_connection(db_path=str(tmp_path/'partial.db'))) as conn:
  cache.initialize(conn);migrate(conn)
  proof=publish_flow_batch(conn,body,masters,now=stamp+1)
  assert proof['quality']['status']=='partial' and not proof['quality']['complete']
  assert proof['quality']['row_count']==1 and proof['quality']['issue_count']==2
  assert proof['quality']['valid_until']==stamp+120
  assert cache.read(conn,31,{'stockCode':'600519'})['total']==1
  assert conn.execute('SELECT COUNT(*) n FROM open_supplementary_fact').fetchone()['n']==1
  assert conn.execute('SELECT COUNT(*) n FROM open_tail_source_issue').fetchone()['n']==2
  with pytest.raises(LookupError):cache.read(conn,31,{'stockCode':'600000'})
  changed=deepcopy(body);changed['data']['diff'][2]['f12']='999999'
  with pytest.raises(ValueError,match='mismatch'):publish_flow_batch(conn,changed,masters,now=stamp+1)
  assert conn.execute('SELECT COUNT(*) n FROM open_supplementary_fact').fetchone()['n']==1
  changed=deepcopy(body);changed['data']['diff'][0]['f124']=stamp-120
  proof=publish_flow_batch(conn,changed,masters,now=stamp+1)
  assert proof['quality']['status']=='failed' and proof['quality']['row_count']==0
