"""Empty-store foundation and old HTTP routes use genuinely verified new facts."""
from __future__ import annotations

from contextlib import closing
import importlib.util
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from core import open_platform_bootstrap as base, open_market_products as market
from routes import open_data_routes as routes


@pytest.fixture
def database(tmp_path,monkeypatch):
    path=str(tmp_path/'empty.db')
    monkeypatch.setattr(routes,'get_connection',lambda:get_connection(db_path=path))
    monkeypatch.setattr(market,'get_connection',lambda:get_connection(db_path=path))
    with closing(get_connection(db_path=path)) as conn:base.migrate(conn,mysql=False)
    return path


def test_explicit_base_migration_is_idempotent_and_never_reclassifies(database):
    with closing(get_connection(db_path=database)) as conn:
        conn.execute("INSERT INTO core_instruments(symbol,code,market,name,instrument_type,governance_flag,asset_type,is_index) VALUES('510300.SH','510300','SH','ETF','etf','quarantine','ETF',0)")
        conn.commit();base.migrate(conn,mysql=False)
        assert dict(conn.execute('SELECT instrument_type,governance_flag,asset_type FROM core_instruments').fetchone())=={'instrument_type':'etf','governance_flag':'quarantine','asset_type':'ETF'}
        for name in ['market_daily_kline','market_daily_basic','market_adj_factor','mirror_a_daily','core_industry_classification','core_instrument_industry_map','open_base_quarantine']:
            assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=%s",(name,)).fetchone()


def test_unified_migrate_base_switch_creates_fresh_usable_store(database):
    file=Path(base.ROOT)/'scripts/migrate_open_platform.py'
    spec=importlib.util.spec_from_file_location('base_unified_migrate',file);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    with closing(get_connection(db_path=database)) as conn:
        module.migrate(conn,False,base_schema=True)
        assert conn.execute('SELECT schema_version FROM open_platform_schema').fetchone()['schema_version']==6
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='open_market_snapshot'").fetchone()


def test_inactive_archive_uses_official_identity_not_prefix_or_active_guess(database):
    with closing(get_connection(db_path=database)) as conn:
        conn.execute("INSERT INTO core_instruments(symbol,code,market,name,instrument_type,governance_flag,asset_type,is_index) VALUES('510300.SH','510300','SH','ETF','etf','active','ETF',0)");conn.commit()
        rows=[{'ts_code':'600696.SH','name':'退市岩石','exchange':'SSE','list_status':'D','list_date':'19930828','delist_date':'20251121'},
              {'ts_code':'T600018.SH','name':'旧身份','exchange':'SSE','list_status':'D'},
              {'ts_code':'510300.SH','name':'不可覆盖ETF','exchange':'SSE','list_status':'D'},
              {'ts_code':'600519.SH','name':'不在历史归档激活','exchange':'SSE','list_status':'L'}]
        assert base.archive_inactive_equities(conn,rows)==1
        assert base.archive_inactive_equities(conn,rows)==0
        retired=dict(conn.execute("SELECT symbol,instrument_type,governance_flag,list_status FROM core_instruments WHERE code='600696'").fetchone())
        assert retired=={'symbol':'600696.SH','instrument_type':'equity','governance_flag':'unclassified','list_status':'D'}
        assert conn.execute("SELECT instrument_type FROM core_instruments WHERE code='510300'").fetchone()['instrument_type']=='etf'
        assert conn.execute('SELECT COUNT(*) n FROM core_instruments').fetchone()['n']==2


def test_calendar_never_fills_missing_days_or_accepts_bool(database):
    def call(api,**params):return [{'exchange':'SSE','cal_date':'20261106','is_open':1}]
    with closing(get_connection(db_path=database)) as conn:
        with pytest.raises(ValueError,match='every actual calendar day'):base.calendar(conn,call,'SH','2026-11-06','2026-11-07')
        assert conn.execute('SELECT COUNT(*) n FROM core_trade_calendar').fetchone()['n']==0
        with pytest.raises(ValueError,match='date/open flag'):base.calendar(conn,lambda *a,**k:[{'exchange':'SSE','cal_date':'20261106','is_open':True}],'SH','2026-11-06','2026-11-06')
        with pytest.raises(ValueError,match='2021-11-15'):base.calendar(conn,call,'BJ','2020-11-06','2020-11-06')
        proof=base.calendar(conn,call,'BJ','2026-11-06','2026-11-06')
        assert proof['observed_at']>0 and 'valid_until' not in proof
        assert conn.execute('SELECT dataset FROM open_base_snapshot').fetchone()['dataset']=='trade_cal:SSE-policy-BJ'


def test_industry_versions_parent_identity_and_l3_source_dates(database):
    def call(api,**params):
        level=params['level'];number=int(level[1:]);return [{'level':level,'src':params['src'],'industry_code':str(number),'industry_name':'行业'+level,'parent_code':str(number-1) if number>1 else None,'index_code':'851251.SI' if number==3 else '801120.SI'}]
    with closing(get_connection(db_path=database)) as conn:
        base.industry(conn,call,'SW2021');base.industry(conn,call,'SW2014')
        assert conn.execute('SELECT COUNT(*) n FROM core_industry_classification').fetchone()['n']==6
        base.archive_inactive_equities(conn,[{'ts_code':'600696.SH','name':'退市岩石','exchange':'SSE','list_status':'D'}])
        def members(api,**params):return [] if params['is_new']=='N' else [{'l3_code':'851251.SI','ts_code':'600696.SH','in_date':'20220729','out_date':None}]
        base.industry_members(conn,members,'851251.SI')
        row=dict(conn.execute('SELECT standard,level,effective_date,expire_date FROM core_instrument_industry_map').fetchone())
        assert row=={'standard':'SW2021','level':3,'effective_date':'2022-07-29','expire_date':None}


def test_old_daily_prefers_new_verified_snapshot_and_fails_closed(database,monkeypatch):
    with closing(get_connection(db_path=database)) as conn:
        conn.execute("INSERT INTO core_instruments(symbol,code,market,name,instrument_type,governance_flag,asset_type,currency,is_index) VALUES('600519.SH','600519','SH','贵州茅台','equity','active','EQUITY','CNY',0)");conn.commit();market.initialize(conn)
    from data_mirror import _read_source
    monkeypatch.setattr(_read_source,'query_canonical_rows',lambda *a,**k:pytest.fail('Stale canonical authority must not be used'))
    rows=[{'ts_code':'600519.SH','trade_date':day,'open':10,'high':12,'low':9,'close':11,'vol':100,'amount':1000} for day in ['20261104','20261105']]
    identity=market.save_snapshot('a_daily','600519.SH','2026-11-04','2026-11-05',rows)
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:
        params={'stock_code':'600519','start_date':'2026-11-05','end_date':'2026-11-05'}
        result=client.get('/api/open-data/v1/stock/daily',params=params)
        assert result.status_code==200,result.text
        assert result.json()['total']==1 and result.json()['items'][0]['trade_date']=='2026-11-05'
        assert client.get('/api/open-data/v1/stock/daily',params={**params,'start_date':'2026-11-03'}).status_code==503
        with closing(get_connection(db_path=database)) as conn:
            conn.execute('UPDATE open_market_record SET payload=%s WHERE snapshot_id=%s',('{"close":999}',identity));conn.commit()
        assert client.get('/api/open-data/v1/stock/daily',params=params).status_code==503


def test_of_etf_alias_needs_original_explicit_exchange_and_actual_past_listing(tmp_path):
    import json
    from core import open_platform_bootstrap as b
    raw={'ts_code':'158008.OF','exchange':'SZ','list_date':'20260828','list_status':'L','csname':'华夏国证储能电池ETF'}
    assert b.canonical_etf_source(raw)['ts_code']=='158008.SZ'
    assert raw['ts_code']=='158008.OF'
    for field,value in [('exchange',None),('exchange','UNKNOWN'),('list_date',None),('list_date','20991231'),('list_status','P')]:
        assert b.canonical_etf_source({**raw,field:value}) is None
    assert b.canonical_etf_source({**raw,'ts_code':'158008.SH'}) is None
    assert b.canonical_etf_source({**raw,'ts_code':'T158008.SZ'}) is None
    conn=get_connection(db_path=str(tmp_path/'of.db'));b.migrate(conn,mysql=False)
    b.etf(conn,lambda *a,**q:[raw,{**raw,'ts_code':'158008.SZ'}] if q['list_status']=='L' else [])
    row=conn.execute("SELECT symbol,instrument_type,asset_type,governance_flag FROM core_instruments").fetchone()
    assert row['symbol']=='158008.SZ' and row['asset_type']=='ETF' and row['governance_flag']=='active'
    audit=conn.execute("SELECT payload_json FROM open_base_snapshot WHERE dataset='etf_basic'").fetchone()
    assert json.loads(audit['payload_json'])[0]['ts_code']=='158008.OF'
    assert len(json.loads(audit['payload_json']))==2
    with pytest.raises(ValueError,match='Ambiguous'):
        b.etf(conn,lambda *a,**q:[raw,{**raw,'ts_code':'158008.SZ','csname':'冲突名称'}] if q['list_status']=='L' else [])
    conn.close()
