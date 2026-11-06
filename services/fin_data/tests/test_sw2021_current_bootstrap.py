"""Truly fresh base schema: current ancestry, complete denominators and no fake PIT."""
from contextlib import closing
from datetime import date,timedelta
import json
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from core import open_platform_bootstrap as base,open_market_products as market,current_industry as hierarchy
from financial_products import industry
from financial_products.archive import migrate,append
from routes import open_market_product_routes as mr,open_fundamental_routes as fr

@pytest.fixture
def source(tmp_path,monkeypatch):
 path=str(tmp_path/'fresh.db');today=hierarchy.today()
 with closing(get_connection(db_path=path)) as conn:
  base.migrate(conn,mysql=False);market.initialize(conn);migrate(conn)
  for code,name in [('600519','甲'),('600000','乙')]:
   conn.execute('INSERT INTO core_instruments(symbol,code,market,name,instrument_type,governance_flag,is_index,currency) VALUES(%s,%s,%s,%s,%s,%s,0,%s)',(code+'.SH',code,'SH',name,'equity','active','CNY'))
  conn.execute("INSERT INTO core_instruments(symbol,code,market,name,instrument_type,governance_flag,is_index,currency) VALUES('000016.SH','000016','SH','指数','index','active',1,'CNY')");conn.commit()
  def dictionary(api,**q):
   n=int(q['level'][1:]);codes=['100000'] if n==1 else ['100100'] if n==2 else ['100101','100102']
   return [dict(level='L'+str(n),src='SW2021',industry_code=code,industry_name='行业'+code,parent_code='100000' if n==2 else '100100' if n==3 else None,index_code=code+'.SI') for code in codes]
  base.industry(conn,dictionary,'SW2021')
  for leaf,symbol in [('100101.SI','600519.SH'),('100102.SI','600000.SH')]:
   def members(api,**q):return [] if q['is_new']=='N' else [dict(l3_code=leaf,ts_code=symbol,in_date='20240101',out_date=None,is_new='Y')]
   base.industry_members(conn,members,leaf)
  for symbol,value in [('600519.SH',3),('600000.SH',2)]:
   append(conn,'indicator',dict(ts_code=symbol,end_date='20251231',ann_date='20260331',q_roe=value))
  conn.commit()
 monkeypatch.setattr(market,'get_connection',lambda:get_connection(db_path=path));monkeypatch.setattr(fr,'get_connection',lambda:get_connection(db_path=path));monkeypatch.setattr(fr,'is_mysql',lambda:False)
 app=FastAPI();app.include_router(mr.router);app.include_router(fr.router)
 with TestClient(app) as client:yield path,client,today


def test_actual_empty_schema_current_parent_resolution_and_native_http(source):
 path,client,today=source
 result=client.get('/api/open-data/v1/market-products/stock_industry',params={'codes':'600519','end_date':today})
 assert result.status_code==200,result.text
 row=result.json()['items'][0]
 assert row['industryCodeSwL1']=='100000' and row['industryCodeSwL2']=='100100' and row['industryCodeSwL3']=='100101'
 result=client.get('/api/open-data/v1/market-products/industries',params={'end_date':today})
 assert result.status_code==200 and result.json()['total']==4
 with closing(get_connection(db_path=path)) as conn:
  assert {r['level'] for r in conn.execute('SELECT level FROM core_instrument_industry_map').fetchall()}=={3}
  assert hierarchy.CurrentIndustry(conn).levels('600519.SH','2025-12-31')==[]
 assert client.get('/api/open-data/v1/market-products/stock_industry',params={'codes':'600519','end_date':'2025-12-31'}).status_code==503


def test_current_financial_cohort_has_both_peers_without_fake_parent_entry_dates(source):
 path,client,today=source
 with closing(get_connection(db_path=path)) as conn:
  groups,mappings,data=industry.load(conn,None,'100000','2025-01-01','2025-12-31',1)
  assert len(mappings)==2 and all(r['effective_date'] is None and r['current_population'] for r in mappings)
  assert len(data)==2
 result=client.get('/api/open-data/v1/stock/financial-industry',params={'product':40,'industry_code':'100000','report_start':'2025-01-01','report_end':'2025-12-31'})
 assert result.status_code==200,result.text
 body=result.json();assert body['total']==2 and all(r['industryConstituentCount']==2 for r in body['items'])
 assert body['historical_point_in_time'] is False and body['population_as_of']==today
 with closing(get_connection(db_path=path)) as conn:
  conn.execute("DELETE FROM open_financial_versions WHERE symbol='600000.SH'");conn.commit()
 assert client.get('/api/open-data/v1/stock/financial-industry',params={'product':40,'industry_code':'100000','report_start':'2025-01-01','report_end':'2025-12-31'}).status_code==503


def test_index158_current_parent_chain_requires_every_member_and_rejects_historical(source):
 path,client,today=source
 market.save_snapshot('index_weights','000016.SH',today,today,[{'index_code':'000016.SH','con_code':'600519.SH','trade_date':today,'weight':60},{'index_code':'000016.SH','con_code':'600000.SH','trade_date':today,'weight':40}])
 result=market.index_exposure([{'symbol':'000016.SH','code':'000016','name':'指数'}],today,{})
 assert len(result)==1 and result[0]['industryCode']=='100000' and result[0]['industryWeight']==100
 response=client.get('/api/open-data/v1/market-products/index_industry_exposure',params={'codes':'000016','start_date':today,'end_date':today,'filters':json.dumps({'queryDate':today})})
 assert response.status_code==200,response.text
 assert response.json()['items'][0]['industryWeight']==100
 with closing(get_connection(db_path=path)) as conn:
  conn.execute("DELETE FROM open_base_snapshot WHERE scope_key='100102.SI'");conn.commit()
 with pytest.raises((market.ProductUnavailable,hierarchy.IndustryUnavailable)):market.index_exposure([{'symbol':'000016.SH','code':'000016','name':'指数'}],today,{})
 with closing(get_connection(db_path=path)) as conn:
  with pytest.raises(hierarchy.IndustryUnavailable):hierarchy.CurrentIndustry(conn).population(None,'100000',1)


def test_current_group_completeness_checks_empty_leaf_and_legacy_history_priority(source):
 path,_,today=source
 with closing(get_connection(db_path=path)) as conn:
  base.industry_members(conn,lambda *a,**q:[],'100102.SI')
  # A new proven empty leaf tombstones old canonical rows; stale rows must not
  # survive as members just because the old map was never physically deleted.
  groups,cohort=hierarchy.CurrentIndustry(conn).population(None,'100000',1)
  assert len(cohort)==1 and cohort[0]['symbol']=='600519.SH'
  conn.execute("INSERT INTO core_industry_classification(standard,level,code,name) VALUES('SW',1,'900000','历史行业')")
  identifier=conn.execute("SELECT id FROM core_industry_classification WHERE standard='SW'").fetchone()['id'];stock=conn.execute("SELECT id FROM core_instruments WHERE symbol='600519.SH'").fetchone()['id']
  conn.execute("INSERT INTO core_instrument_industry_map(industry_id,instrument_id,standard,level,effective_date) VALUES(%s,%s,'SW',1,'2020-01-01')",(identifier,stock));conn.commit()
  assert hierarchy.CurrentIndustry(conn).levels('600519.SH','2025-12-31',1)[0]['code']=='900000'


def test_mixed_native_and_cached_members_are_independent_and_index_codes_translate(source):
 path,client,today=source
 with closing(get_connection(db_path=path)) as conn:
  conn.execute("INSERT INTO core_instruments(symbol,code,market,name,instrument_type,governance_flag,is_index,currency) VALUES('600001.SH','600001','SH','丙','equity','active',0,'CNY')");conn.commit()
 market.save_snapshot('industry_tree','*','2020-01-01',today,[{'industry_code':'480000','industry_name':'银行','index_code':'801780.SI','level':'L1'}])
 market.save_snapshot('stock_industry','600001.SH','2020-01-01',today,[{'ts_code':'600001.SH','l1_code':'801780.SI','l1_name':'银行','is_new':'Y'}])
 response=client.get('/api/open-data/v1/market-products/stock_industry',params={'codes':'600519,600001','end_date':today})
 assert response.status_code==200,response.text
 rows={r['stockCode']:r for r in response.json()['items']}
 assert rows['600519']['industryCodeSwL1']=='100000'
 assert rows['600001']['industryCodeSwL1']=='480000'
 assert rows['600001']['industryCodeSwL1']!='801780.SI'


def test_new_current_snapshot_can_correct_entry_date_without_reviving_old_physical_history(source):
 path,_,today=source
 with closing(get_connection(db_path=path)) as conn:
  def corrected(api,**query):return [] if query['is_new']=='N' else [{'l3_code':'100101.SI','ts_code':'600519.SH','in_date':'20250101','out_date':None,'is_new':'Y'}]
  base.industry_members(conn,corrected,'100101.SI')
  resolver=hierarchy.CurrentIndustry(conn)
  groups,members=resolver.population(None,'100000',1)
  assert len(members)==2
  assert len([r for r in members if r['symbol']=='600519.SH'])==1
  conn.execute("DELETE FROM core_instrument_industry_map WHERE effective_date='2025-01-01'");conn.commit()
  with pytest.raises(hierarchy.IndustryUnavailable):hierarchy.CurrentIndustry(conn).population(None,'100000',1)
