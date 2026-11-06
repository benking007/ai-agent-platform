"""Causal recovery semantics, collection attestations and exact runtime inputs."""
from contextlib import closing
from datetime import date,timedelta
import importlib.util
import json
from pathlib import Path
import pytest
from core.db_connection import get_connection
from core.open_market_unwind import simulate
from financial_products.archive import migrate
from financial_products.engine import STATEMENT_CONTRACT
from scripts.collect_open_financial import collect
from scripts.open_market_runtime import quality

_spec=importlib.util.spec_from_file_location('market_runtime_fixture',Path(__file__).with_name('test_open_market_products.py'))
_fixture=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_fixture)
source=_fixture.source


def test_recovery_decides_at_close_executes_next_open_and_respects_tplus1():
    first=date(2025,1,1)
    bars=[dict(trade_date=(first+timedelta(days=n)).isoformat(),open=10,high=10.1,low=9.9,close=10) for n in range(26)]
    bars[20].update(open=10,high=11,close=11)
    # Both boundaries occur on purchase day; T+1 must prevent a same-day exit.
    bars[21].update(open=11,high=14,low=8,close=11)
    bars[22].update(open=11,high=14,low=8,close=11)
    pending=simulate(bars[:21]);assert pending[0]['generationDate']==bars[20]['trade_date'] and 'buyPrice' not in pending[0]
    active=simulate(bars[:22]);assert active[0]['buyDate']==bars[21]['trade_date'] and 'sellDate' not in active[0]
    closed=simulate(bars[:23])[0]
    assert closed['sellDate']==bars[22]['trade_date'] and closed['stopReason']==2
    assert closed['sellPrice']==pytest.approx(11*.92) and closed['returnSignal']==pytest.approx(-.08)


def test_special_notices_do_not_infer_listing_events_from_current_master(source):
    client,_=source
    _fixture.save('stock_names',[{'ts_code':'000001.SZ','name':'*ST测试','start_date':'20200501','ann_date':'20200430','change_reason':'ST'},
                               {'ts_code':'000001.SZ','name':'测试','start_date':'20210501','ann_date':'20210430','change_reason':'撤销ST'},
                               {'ts_code':'000001.SZ','name':'平安银行','start_date':'20220501','change_reason':'改名'}],start='1900-01-01')
    result=client.get('/api/open-data/v1/market-products/stock_special_notices',params={'codes':'000001','end_date':'2026-10-31'})
    assert result.status_code==200,result.text
    rows=result.json()['items'];assert len(rows)==2
    assert rows[0]['stStatus']==3 and rows[0]['listStatus']=='6'
    assert rows[1]['stStatus']==1 and rows[1]['listStatus']=='7'
    assert rows[0]['publishDate']=='2020-04-30' and rows[0]['changeDate']=='2020-05-01'
    assert all('cancelDate' not in row for row in rows)


def test_collector_fetches_pit_only_fields_and_income_expense_not_indicator_rd(tmp_path):
    seen=[]
    with closing(get_connection(db_path=str(tmp_path/'finance.db'))) as conn:
        migrate(conn)
        def provider(api,**kwargs):seen.append((api,set(kwargs['fields'].split(','))));return []
        for kind in ('bs','income','cf'):collect(conn,kind,'600519.SH','2020-01-01','2026-11-05',client=provider)
    for (api,fields),kind in zip(seen,('bs','income','cf')):
        assert set(STATEMENT_CONTRACT['pit'][kind].values())<=fields
    assert 'rd_exp' in seen[1][1]


def test_runtime_manifests_use_true_collectors_and_product_dependencies():
    base=Path(__file__).resolve().parents[1]/'config'
    financial=json.loads((base/'open-financial-runtime.json').read_text())['jobs']
    market=json.loads((base/'open-market-runtime.json').read_text())['jobs']
    basis=json.loads((base/'open-base-runtime.json').read_text())['jobs']
    alljobs={j['id']:j for j in financial+market+basis}
    assert len(alljobs)==len(financial+market+basis)
    for job in alljobs.values():
        assert job['interval_seconds']<job['ttl_seconds'] and job['timeout_seconds']<=3600
        assert all(dependency in alljobs for dependency in job['depends_on'])
        if job in financial+market:assert job['command'][:2]==['python','scripts/open_market_runtime.py']
    assert 33 in alljobs['financial-cf']['products'] and 33 not in alljobs['financial-bs']['products']
    assert 42 in alljobs['financial-indicator']['products'] and 42 in alljobs['financial-bs']['products']
    assert 300 in alljobs['market-a_daily_basic']['products']
    assert 150 in alljobs['market-index_valuation']['products']
    assert all(104 not in j['products'] for j in market) # Unverified permission is not a ready job.


def test_quality_expiry_comes_from_original_observation_not_time_of_replay():
    result=quality(1,'2026-01-01','2026-11-05','real-source','v1',observed_at='2026-11-05T00:00:00+00:00',ttl_seconds=180)['quality']
    assert result['observed_at']==1793836800 and result['valid_until']==1793836980
    with pytest.raises(ValueError):quality(1,'2026-01-01','2026-11-05','real-source','v1',observed_at=float('nan'))


def test_internal_fund_role_filter_uses_governed_asset_type_not_title(source):
    client,path=source
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('ALTER TABLE core_instruments ADD COLUMN asset_type TEXT')
        conn.execute("INSERT INTO core_instruments VALUES(11,'510300.SH','510300','名字无ETF','SH','fund','active',0,'CNY','ETF')")
        conn.execute("INSERT INTO core_instruments VALUES(12,'160100.SZ','160100','名字含ETF','SZ','fund','active',0,'CNY','LOF')")
        conn.commit()
    response=client.get('/api/open-data/v1/market-products/etf_roles',params={'codes':'510300,160100'})
    assert response.status_code==200,response.text
    assert response.json()['roles']==[{'symbol':'510300.SH','assetType':'ETF','isETF':True},
                                      {'symbol':'160100.SZ','assetType':'LOF','isETF':False}]
    assert client.get('/api/open-data/v1/market-products/etf_roles',params={'codes':'000001'}).status_code==503
    assert client.get('/api/open-data/v1/market-products/etf_roles',params={'codes':'510300,510300.SH'}).status_code==400


def test_index_exposure_requires_actual_day_complete_weights_and_every_classification(source):
    client,path=source
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript("""CREATE TABLE core_industry_classification(id INT,code TEXT,name TEXT,standard TEXT,level INT);
          CREATE TABLE core_instrument_industry_map(industry_id INT,instrument_id INT,standard TEXT,level INT,effective_date TEXT,expire_date TEXT);
          INSERT INTO core_industry_classification VALUES(1,'480000','银行','SW',1);
          INSERT INTO core_instrument_industry_map VALUES(1,1,'SW',1,'2020-01-01',NULL);
        """);conn.commit()
    _fixture.save('index_weights',[{'index_code':'000300.SH','con_code':'000001.SZ','trade_date':'20261030','weight':100}],subject='000300.SH')
    params={'codes':'000300.SH','start_date':'2026-10-30','end_date':'2026-10-30','filters':json.dumps({'queryDate':'2026-10-30','minIndustryWeight':0.0,'industryLevel':1})}
    r=client.get('/api/open-data/v1/market-products/index_industry_exposure',params=params)
    assert r.status_code==200,r.text
    row=r.json()['items'][0];assert row['industryWeight']==100 and row['startDate']==row['endDate']=='2026-10-30'
    assert client.get('/api/open-data/v1/market-products/index_industry_exposure',params={**params,'filters':json.dumps({'queryDate':'2026-10-29'})}).status_code==503
    _fixture.save('index_weights',[{'index_code':'000300.SH','con_code':'000001.SZ','trade_date':'20261030','weight':99}],subject='000300.SH')
    assert client.get('/api/open-data/v1/market-products/index_industry_exposure',params=params).status_code==503
