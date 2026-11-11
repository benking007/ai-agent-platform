"""Real SQLite snapshots and causal calculations, without provider calls."""
from __future__ import annotations

from contextlib import closing
from datetime import date,timedelta
import importlib.util
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection
from core import open_market_products as store
from core.open_market_technical import calculate
from routes.open_market_product_routes import router


@pytest.fixture
def source(tmp_path,monkeypatch):
    path=str(tmp_path/'market-products.db')
    monkeypatch.setattr(store,'get_connection',lambda:get_connection(db_path=path))
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript('''
        CREATE TABLE core_instruments(id INTEGER,symbol TEXT,code TEXT,name TEXT,market TEXT,
          instrument_type TEXT,governance_flag TEXT,is_index INTEGER,currency TEXT);
        INSERT INTO core_instruments VALUES(1,'000001.SZ','000001','平安银行','SZ','equity','active',0,'CNY');
        INSERT INTO core_instruments VALUES(2,'000001.SH','000001','上证指数','SH','index','active',1,'CNY');
        INSERT INTO core_instruments VALUES(3,'000300.SH','000300','沪深300','SH','index','active',1,'CNY');
        INSERT INTO core_instruments VALUES(4,'00700.HK','00700','腾讯控股','HK','equity','active',0,'HKD');
        INSERT INTO core_instruments VALUES(5,'900001.SH','900001','B股','SH','equity','active',0,'USD');
        INSERT INTO core_instruments VALUES(6,'999999.SZ','999999','隔离','SZ','equity','quarantine',0,'CNY');
        CREATE TABLE market_daily_basic(instrument_id INTEGER,trade_date TEXT,pe_ttm REAL,pb REAL,ps_ttm REAL,turnover_rate REAL,float_share REAL);
        ''');conn.commit();store.initialize(conn)
    app=FastAPI();app.include_router(router)
    with TestClient(app) as client:yield client,path


def save(dataset,rows,subject='000001.SZ',start='2020-01-01',end='2026-10-31'):
    return store.save_snapshot(dataset,subject,start,end,rows)


def test_real_store_exact_pagination_and_old_name_history(source):
    client,_=source
    rows=[{'ts_code':'000001.SZ','start_date':'19910403','name':'深圳发展','change_reason':'原名'},
          {'ts_code':'000001.SZ','start_date':'20120101','name':'平安银行','change_reason':'更名'}]
    save('stock_names',rows,start='1900-01-01')
    result=client.get('/api/open-data/v1/market-products/stock_names',params={
        'codes':'000001','start_date':'1900-01-01','end_date':'2026-10-31','page':2,'page_size':1})
    assert result.status_code==200,result.text
    assert result.json()['total']==2
    assert result.json()['items']==[{'changeDate':'2012-01-01','changeReason':'更名','stockName':'平安银行','stockCode':'000001'}]
    assert client.get('/api/open-data/v1/market-products/stock_names',params={'codes':'999999.SZ'}).status_code==400
    assert client.get('/api/open-data/v1/market-products/stock_names',params={'codes':'000001.SH'}).status_code==400


def test_source_contract_units_do_not_apply_universal_scaling(source):
    client,_=source
    save('stock_moneyflow',[{'ts_code':'000001.SZ','trade_date':'20261030','buy_sm_amount':12.5,'sell_sm_amount':3}])
    result=client.get('/api/open-data/v1/market-products/stock_moneyflow',params={'codes':'000001','end_date':'2026-10-31'}).json()
    assert result['items'][0]['inflowSmall']==12.5 # Reference API019 uses 10k CNY.
    assert 'mainNetInflow' not in result['items'][0]
    save('stock_block',[{'ts_code':'000001.SZ','trade_date':'20261030','price':86.95,'vol':9.49,'amount':825.16,'buyer':'营业部甲','seller':'营业部乙'}])
    row=client.get('/api/open-data/v1/market-products/stock_block',params={'codes':'000001','end_date':'2026-10-31'}).json()['items'][0]
    assert row['tradeVolume']==9.49 and row['marginShortBalance']==825.16
    save('stock_pledges',[{'ts_code':'000001.SZ','ann_date':'20261030','pledge_amount':500,'holding_amount':1936.3698}])
    row=client.get('/api/open-data/v1/market-products/stock_pledges',params={'codes':'000001','end_date':'2026-10-31'}).json()['items'][0]
    assert row['pledgeShares']==500 and row['holdingShares']==1936.3698


def test_completed_empty_snapshot_is_distinct_from_no_source_or_incomplete_window(source):
    client,path=source
    endpoint='/api/open-data/v1/market-products/stock_block';params={'codes':'000001','end_date':'2026-10-31'}
    assert client.get(endpoint,params=params).status_code==503
    save('stock_block',[])
    response=client.get(endpoint,params=params)
    assert response.status_code==200 and response.json()['total']==0
    assert client.get(endpoint,params={**params,'start_date':'2019-12-31'}).status_code==503
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE open_market_snapshot SET row_count=1');conn.commit()
    assert client.get(endpoint,params=params).status_code==503


def test_internal_concept_coverage_attests_true_empty_and_rejects_stale_or_broken_scope(source):
    client,path=source;endpoint='/api/open-data/v1/market-products/concept_memberships'
    params={'codes':'000001.SZ','end_date':'2026-10-31'}
    assert client.get(endpoint,params=params).status_code==503
    save('concept_tree',[{'ts_code':'885001.TI','name':'当前概念'}],subject='*')
    key=save('stock_concepts',[])
    result=client.get(endpoint,params=params)
    assert result.status_code==200,result.text
    body=result.json();assert body['items']==[] and body['completeSubjectSnapshots'] is True
    assert body['requestedSymbols']==body['coveredSymbols']==['000001.SZ']
    assert body['subjectSnapshots'][0]['rowCount']==0 and body['conceptSource']=='THS'
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE open_market_snapshot SET row_count=1 WHERE snapshot_id=%s',(key,));conn.commit()
    assert client.get(endpoint,params=params).status_code==503
    newer=save('stock_concepts',[{'ts_code':'885001.TI','con_code':'000001.SZ'}])
    assert client.get(endpoint,params=params).json()['total']==1
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("UPDATE open_market_snapshot SET captured_at='2020-01-01T00:00:00+00:00' WHERE snapshot_id=%s",(newer,));conn.commit()
    assert client.get(endpoint,params=params).status_code==503


def test_identical_event_records_are_not_silently_deduplicated(source):
    client,_=source
    row={'ts_code':'000001.SZ','trade_date':'20261030','price':10,'vol':1,'amount':10}
    save('stock_block',[row,row])
    response=client.get('/api/open-data/v1/market-products/stock_block',params={'codes':'000001','end_date':'2026-10-31'})
    assert response.json()['total']==2


def test_snapshot_same_size_payload_corruption_and_missing_legacy_hash_are_rejected(source):
    client,path=source;row={'ts_code':'000001.SZ','trade_date':'20261030','price':10,'vol':1,'amount':10}
    identity=save('stock_block',[row,row]);params={'codes':'000001','end_date':'2026-10-31'}
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("UPDATE open_market_record SET payload=REPLACE(payload,'10','99') WHERE snapshot_id=%s",(identity,));conn.commit()
    assert client.get('/api/open-data/v1/market-products/stock_block',params=params).status_code==503
    newer=save('stock_block',[row])
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE open_market_record SET payload_hash=NULL WHERE snapshot_id=%s',(newer,));conn.commit()
    assert client.get('/api/open-data/v1/market-products/stock_block',params=params).status_code==503


def test_corrupt_source_does_not_become_a_user_parameter_error(source):
    client,_=source
    save('stock_block',[{'ts_code':'000001.SZ','trade_date':'20261030','price':'NaN'}])
    response=client.get('/api/open-data/v1/market-products/stock_block',params={'codes':'000001','end_date':'2026-10-31'})
    assert response.status_code==503
    assert response.json()=={'error':'data_source_unavailable'}


def bars(count=300):
    first=date(2025,1,1)
    return [{'trade_date':(first+timedelta(days=n)).isoformat(),'open':10+n*.1,'close':10.05+n*.1,
             'high':10.2+n*.1,'low':9.8+n*.1,'vol':100+n} for n in range(count)]


def test_technical_values_are_causal_and_warmup_is_not_forward_filled():
    data=bars();calculated=calculate(data)
    assert calculated[:150]==calculate(data[:150])
    assert 'ma250d' not in calculated[248]
    assert calculated[249]['ma250d']==pytest.approx(sum(x['close'] for x in data[:250])/250)
    assert calculated[20]['bollUpper']>calculated[20]['bollMid']>calculated[20]['bollLower']
    assert 'macd' not in calculated[32] and 'macd' in calculated[33]
    assert all('mikeWr' not in row for row in calculated) # Unreviewed formulas stay absent.
    data[1]['vol']=None
    assert 'obv' not in calculate(data)[200]


def test_qfq_uses_complete_factors_and_previous_actual_adjusted_close(source,monkeypatch):
    _,_=source
    master=store.resolve('000001')
    monkeypatch.setattr(store,'local_series',lambda *a:[
        {'ts_code':'000001.SZ','trade_date':'2026-10-29','open':10,'high':11,'low':9,'close':10,'pre_close':9,'vol':100},
        {'ts_code':'000001.SZ','trade_date':'2026-10-30','open':5,'high':6,'low':4,'close':5.5,'pre_close':10,'vol':200}])
    from data_mirror import _read_source
    factors=[{'ts_code':'000001.SZ','trade_date':'20261029','adj_factor':1},
             {'ts_code':'000001.SZ','trade_date':'20261030','adj_factor':2}]
    monkeypatch.setattr(_read_source,'query_canonical_rows',lambda *a,**k:factors)
    result=store.adjusted_bars(master,'stock','2026-10-29','2026-10-30')
    assert result[0]['close']==5 and result[1]['pre_close']==5
    assert result[0]['vol']==100 and 'pre_close' not in result[0]
    factors.pop()
    with pytest.raises(store.ProductUnavailable):store.adjusted_bars(master,'stock','2026-10-29','2026-10-30')


def test_industry_average_and_float_share_weighted_turnover_use_effective_members(source):
    client,path=source
    save('industry_tree',[{'industry_code':'490000','industry_name':'银行','index_code':'801780.SI','level':'L1'}],subject='*')
    save('industry_members',[{'ts_code':'000001.SZ','l1_code':'801780.SI','in_date':'19910403'}],subject='801780.SI')
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('INSERT INTO market_daily_basic VALUES(1,%s,10,1,2,3,100)',('2026-10-30',));conn.commit()
    response=client.get('/api/open-data/v1/market-products/industry_valuation',params={
        'codes':'490000','start_date':'2026-10-30','end_date':'2026-10-31'})
    assert response.status_code==200,response.text
    row=response.json()['items'][0]
    assert row['peAvg']==10 and row['pbAvg']==1 and row['psAvg']==2 and row['turnover']==3


def test_collector_does_not_publish_when_provider_repeats_a_full_page(source):
    spec=importlib.util.spec_from_file_location('open_market_collector',Path(__file__).parents[1]/'crawl/crawl_open_market_products.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    row={'ts_code':'000001.SZ','start_date':'20260101','name':'测试'}
    with pytest.raises(ValueError,match='ignored pagination'):
        module.collect('stock_names','000001.SZ','2020-01-01','2026-10-31',call=lambda *a,**k:[row]*1000)
    with pytest.raises(store.ProductUnavailable):store.snapshot('stock_names','000001.SZ','2020-01-01','2026-10-31')


def test_missing_pre_window_factors_shorten_warmup_without_forward_fill(source,monkeypatch):
    master=store.resolve('000001');series=bars(50)
    for row in series:row['ts_code']='000001.SZ'
    monkeypatch.setattr(store,'local_series',lambda *args:series)
    from data_mirror import _read_source
    factors=[{'ts_code':'000001.SZ','trade_date':r['trade_date'],'adj_factor':1} for r in series[20:]]
    monkeypatch.setattr(_read_source,'query_canonical_rows',lambda *a,**k:factors)
    adjusted=store.adjusted_bars(master,'stock',series[0]['trade_date'],series[-1]['trade_date'],required_start=series[40]['trade_date'])
    assert adjusted[0]['trade_date']==series[20]['trade_date']
    assert 'ma250d' not in calculate(adjusted)[-1]
    factors.pop()
    with pytest.raises(store.ProductUnavailable):
        store.adjusted_bars(master,'stock',series[0]['trade_date'],series[-1]['trade_date'],required_start=series[40]['trade_date'])


def collector_module():
    spec=importlib.util.spec_from_file_location('open_market_collector',Path(__file__).parents[1]/'crawl/crawl_open_market_products.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def test_batch_cache_resume_and_partial_failure_do_not_publish_coverage(source):
    client,path=source;module=collector_module();calls=[]
    job={'dataset':'a_factor','subject':'000001.SZ','start':'2026-10-29','end':'2026-10-30'}
    def provider(api,**kwargs):
        calls.append(api)
        return [{'ts_code':'000001.SZ','trade_date':'20261030','adj_factor':2}]
    first=module.run_jobs([job],call=provider)
    second=module.run_jobs([job],call=provider)
    assert first[0]['status']=='collected' and second[0]['status']=='cached' and len(calls)==1
    with closing(get_connection(db_path=path)) as conn:
        meta=conn.execute('SELECT * FROM open_market_snapshot_meta').fetchone()
        assert meta['provider_api']=='adj_factor' and '累计复权因子' in meta['unit_spec']
    def fails(api,**kwargs):raise module.CollectionError('Provider rejected collection')
    changed={**job,'start':'2026-10-28'}
    assert module.run_jobs([changed],call=fails)[0]['status']=='failed'
    with pytest.raises(store.ProductUnavailable):store.snapshot('a_factor','000001.SZ','2026-10-28','2026-10-30')


def test_hk_factors_use_cumulative_provider_field_and_shorten_uncovered_warmup(source,monkeypatch):
    master=store.resolve('00700','hk')
    data=[{'ts_code':'00700.HK','trade_date':day,'open':price,'high':price+1,'low':price-1,'close':price,'vol':100} for day,price in [('2026-10-28',11),('2026-10-29',10),('2026-10-30',5)]]
    monkeypatch.setattr(store,'local_series',lambda *args:data)
    from data_mirror import _read_source
    monkeypatch.setattr(_read_source,'query_canonical_rows',lambda *args,**kw:[])
    save('hk_factor',[{'ts_code':'00700.HK','trade_date':'20261029','cum_adjfactor':1},{'ts_code':'00700.HK','trade_date':'20261030','cum_adjfactor':2}],subject='00700.HK',start='2026-10-29')
    result=store.adjusted_bars(master,'hk','2026-01-01','2026-10-30',required_start='2026-10-29')
    assert len(result)==2 and result[0]['close']==5 and result[1]['pre_close']==5


def test_reference_numeric_status_enums_and_exact_manager_roles(source,monkeypatch):
    save('stock_managers',[{'ts_code':'000001.SZ','name':'甲','title':'董事长','begin_date':'20200101'},
                           {'ts_code':'000001.SZ','name':'乙','title':'副董事长','begin_date':'20200101'}],start='1900-01-01')
    rows=store.query('stock_core_managers',['000001'],'2020-01-01','2026-10-31')['items']
    assert len(rows)==1 and rows[0]['positionCode']==1 and rows[0]['positionStatus']==1
    monkeypatch.setattr(store,'local_series',lambda *args:[{'trade_date':'2026-10-29','close':10,'pre_close':11},{'trade_date':'2026-10-30','close':11,'pre_close':10}])
    rows=store.performance([store.resolve('000001')],'2026-10-29','2026-10-31')
    assert rows[0]['changeStatus']==0 and rows[1]['changeStatus']==1 and rows[1]['consecutiveChangeDays']==1
    assert 'consecutiveChangeDays' not in rows[0]


def test_larger_complete_snapshot_can_serve_a_narrower_window(source,monkeypatch):
    rows=[{'ts_code':'000300.SH','trade_date':day,'open':10,'high':11,'low':9,'close':10,'vol':100,'amount':1000} for day in ['20261029','20261030']]
    save('index_daily',rows,subject='000300.SH')
    result=store.query('index_daily',['000300.SH'],'2026-10-30','2026-10-30')
    assert result['total']==1 and result['items'][0]['volume']==10000


def test_cross_section_count_does_not_require_limit_snapshot(source):
    _,_=source
    day={'ts_code':'000001.SZ','trade_date':'20261111','close':10,'pre_close':9,'pct_chg':11.111111}
    save('market_daily',[day],subject='*',start='2026-11-11',end='2026-11-11')
    with pytest.raises(store.ProductUnavailable):store.market_day('2026-11-11')
    counted=store.market_day('2026-11-11',require_limits=False)
    assert set(counted)=={'000001.SZ'} and counted['000001.SZ']['flag']==0 and counted['000001.SZ']['price']==10
    with pytest.raises(store.ProductUnavailable):store.market_day('2026-11-12',require_limits=False)


def test_market_buckets_and_limit_filter_require_complete_governed_facts(source,monkeypatch):
    from datetime import datetime,timezone
    client,path=source
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript("CREATE TABLE core_trade_calendar(market TEXT,trade_date TEXT,is_trade_day INTEGER);INSERT INTO core_trade_calendar VALUES('SH','2026-10-30',1);");conn.commit()
    monkeypatch.setattr(store,'current_exchange_clock',lambda:(datetime(2026,10,30,17,tzinfo=timezone.utc),'2026-10-30',False))
    save('market_daily',[{'ts_code':'000001.SZ','trade_date':'20261030','close':10,'pre_close':9,'pct_chg':8}],subject='*')
    save('market_limits',[{'ts_code':'000001.SZ','trade_date':'20261030','up_limit':10,'down_limit':8}],subject='*')
    result=store.query('market_distribution',[],'2026-10-30','2026-10-30')['items'][0]
    assert result['upAmount']==1 and result['upBx68Amount']==1 and result['upOver8Amount']==0 and result['upTopAmount']==1
    filtered=store.query('market_limit_list',[],'2026-10-30','2026-10-30',filters={'limitFlag':1})
    assert filtered['total']==1 and filtered['items'][0]['limitFlag']==1
    # Foreign/unmapped rows do not silently turn a partial market into totals.
    save('market_daily',[{'ts_code':'600000.SH','trade_date':'20261030','close':10,'pre_close':9}],subject='*')
    with pytest.raises(store.ProductUnavailable):store.market_day('2026-10-30')


def test_screen_uses_canonical_session_when_open_snapshot_does_not_cover_it(source,monkeypatch):
    from core import open_market_screening as screening
    _,path=source
    data=bars();day=data[-1]['trade_date']
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('CREATE TABLE market_daily_kline(instrument_id INTEGER,trade_date TEXT,open REAL,high REAL,low REAL,close REAL,pre_close REAL,vol REAL,amount REAL)')
        conn.execute('INSERT INTO market_daily_kline VALUES(1,%s,10,11,9,10,10,100,1000)',(day,))
        conn.commit()
    with pytest.raises(store.ProductUnavailable):store.market_day(day)
    monkeypatch.setattr(store,'adjusted_bars',lambda *args,**kwargs:data)
    snapshots=screening.build(day)
    assert set(snapshots)=={'screen_trend','screen_pattern','screen_volume'}
    assert len(store.snapshot('screen_trend','*',day,day))==1


def test_screen_still_fails_when_the_session_was_never_collected(source,monkeypatch):
    from core import open_market_screening as screening
    _,_=source
    def unused(*args,**kwargs):
        raise AssertionError('bars must not be read when the session is missing')
    monkeypatch.setattr(store,'adjusted_bars',unused)
    with pytest.raises(store.ProductUnavailable):screening.build('2026-11-11')


def test_screen_does_not_ignore_a_governance_failure(source,monkeypatch):
    from core import open_market_screening as screening
    _,path=source
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('CREATE TABLE market_daily_kline(instrument_id INTEGER,trade_date TEXT)')
        conn.execute("INSERT INTO market_daily_kline VALUES(1,'2026-11-11')")
        conn.commit()
    def broken(day):
        raise store.ProductUnavailable('Market instrument governance incomplete')
    monkeypatch.setattr(store,'market_day',broken)
    with pytest.raises(store.ProductUnavailable,match='governance'):screening.build('2026-11-11')


def test_offline_transparent_screens_are_causal_and_honor_supported_filters(source,monkeypatch):
    from core import open_market_screening as screening
    data=bars();last=data[-1];last['open']+=5;last['close']+=5;last['high']=last['close']+.2;last['low']=last['open']-.2;last['vol']*=3
    master=store.resolve('000001');day=last['trade_date']
    monkeypatch.setattr(store,'market_day',lambda day:{'000001.SZ':{'master':master}})
    monkeypatch.setattr(store,'adjusted_bars',lambda *args,**kwargs:data)
    snapshots=screening.build(day)
    assert set(snapshots)=={'screen_trend','screen_pattern','screen_volume'}
    trend=store.query('screen_trend',[],filters={'date':day,'cycleType':1,'signalCodes':['3'],'matchMode':'1'})
    assert trend['total']==1 and '3' in trend['items'][0]['matchedSignalCodes'].split(',')
    pattern=store.query('screen_pattern',[],filters={'date':day,'cycleType':1,'patternCodes':['5'],'statusCodes':['2']})
    assert pattern['total']==1 and pattern['items'][0]['patternCode']==5
    # Boundary is computed from previous bars only, so the breakout is causal.
    assert pattern['items'][0]['upperBoundary']==max(r['high'] for r in data[-21:-1])
    with pytest.raises(ValueError):store.query('screen_pattern',[],filters={'date':day,'patternCodes':['1']})
    with pytest.raises(ValueError):store.query('screen_volume',[],filters={'date':day,'signalCodes':['5']})


def test_cashflow_long_table_keeps_cny_units_and_does_not_guess_publication_or_fx(source):
    save('hk_cashflow',[{'ts_code':'00700.HK','end_date':'20241231','ind_name':'经营业务现金净额','ind_value':258521000000},
                        {'ts_code':'00700.HK','end_date':'20241231','ind_name':'期末现金','ind_value':132519000000}],subject='00700.HK',start='2024-12-31',end='2024-12-31')
    result=store.query('hk_cashflow',['00700'],'2024-12-31','2024-12-31')['items'][0]
    assert result['cashFlowFromOperations']==258521000000 and result['currencyCode']=='CNY'
    assert result['cashEquivalentsEnd']==132519000000 and 'publishDate' not in result and 'fxEffect' not in result


def test_moneyflow_screen_uses_source_total_and_declared_group_differences(source):
    row={'ts_code':'000001.SZ','trade_date':'20261030','buy_sm_amount':1,'sell_sm_amount':2,'buy_md_amount':3,'sell_md_amount':5,'buy_lg_amount':10,'sell_lg_amount':5,'buy_elg_amount':20,'sell_elg_amount':2,'net_mf_amount':7}
    save('market_moneyflow',[row],subject='*')
    result=store.query('flow_screen',[],filters={'date':'2026-10-30','signalCodes':['205'],'matchMode':1})['items'][0]
    assert result['mainNetAmt']==23 and result['midSmallNetAmt']==-3 and result['totalNetAmt']==7
    assert store.query('flow_screen',[],filters={'date':'2026-10-30','minAmount':24})['total']==0
    with pytest.raises(ValueError):store.query('flow_screen',[],filters={'date':'2026-10-30','signalCodes':['401']})


def test_adjustment_events_filter_ex_date_without_fabricating_single_event_factors(source):
    save('stock_dividend',[{'ts_code':'000001.SZ','ann_date':'20240501','ex_date':'20261030','cash_div_tax':.2,'stk_bo_rate':0,'stk_co_rate':.1}],start='1900-01-01')
    row=store.query('stock_adjustment_events',['000001'],'2026-10-30','2026-10-30')['items'][0]
    assert row['exDate']=='2026-10-30' and row['cashDividendPerShare']==.2
    assert 'adjFactorBackward' not in row


def test_industry_financial_means_never_shrink_a_missing_denominator(source):
    _,path=source
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript('''
        CREATE TABLE core_industry_classification(id INTEGER,code TEXT,name TEXT,level INTEGER,standard TEXT);
        CREATE TABLE core_instrument_industry_map(industry_id INTEGER,instrument_id INTEGER,standard TEXT,level INTEGER,effective_date TEXT,expire_date TEXT);
        CREATE TABLE fundamental_fina_indicator(instrument_id INTEGER,end_date TEXT,ann_date TEXT,q_roe REAL,grossprofit_margin REAL,netprofit_margin REAL,roe REAL,npta REAL,debt_to_assets REAL);
        INSERT INTO core_instruments VALUES(7,'600570.SH','600570','恒生电子','SH','equity','active',0,'CNY');
        INSERT INTO core_industry_classification VALUES(1,'490000','银行',1,'SW');
        INSERT INTO core_instrument_industry_map VALUES(1,1,'SW',1,'2020-01-01',NULL);
        INSERT INTO core_instrument_industry_map VALUES(1,7,'SW',1,'2020-01-01',NULL);
        INSERT INTO fundamental_fina_indicator VALUES(1,'2025-12-31','2026-03-30',1,10,5,8,3,30);
        ''');conn.commit()
    with pytest.raises(store.ProductUnavailable):store.industry_finance('industry_solvency',['490000'],'2025-12-31','2025-12-31')
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO fundamental_fina_indicator VALUES(7,'2025-12-31','2026-04-01',1,30,9,12,5,50)");conn.commit()
    row=store.industry_finance('industry_solvency',['490000'],'2025-12-31','2025-12-31')[0]
    assert row['debtRatio']==40 and row['publishDate']=='2026-04-01'
    row=store.industry_finance('industry_financial_ttm',['490000'],'2025-12-31','2025-12-31')[0]
    assert row['grossMarginPct']==20 and row['returnOnEquityPct']==10


def test_preopen_realtime_uses_previous_verified_session_not_future_today(source,monkeypatch):
    from datetime import datetime,timezone
    _,path=source
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript("CREATE TABLE core_trade_calendar(market TEXT,trade_date TEXT,is_trade_day INTEGER);INSERT INTO core_trade_calendar VALUES('SH','2026-10-29',1);INSERT INTO core_trade_calendar VALUES('SH','2026-10-30',1);");conn.commit()
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):return datetime(2026,10,30,8,50,tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(store,'datetime',Clock)
    current,session,intraday=store.current_exchange_clock()
    assert session=='2026-10-29' and not intraday
    master=store.resolve('000001')
    row=store.realtime_value('stock_realtime',master,{'ts_code':'000001.SZ','trade_time':'2026-10-29 15:01:00','close':10,'pre_close':9,'vol':100},current,session,intraday)
    assert row['currentPrice']==10


def test_rotation_uses_complete_market_breadth_and_only_past_industry_prices(source,monkeypatch):
    series=[{'trade_date':(date(2025,1,1)+timedelta(days=n)).isoformat(),'high':20+n,'low':18+n,'close':19+n} for n in range(25)]
    monkeypatch.setattr(store,'industry_master',lambda code,end:{'symbol':'801780.SI','code':code,'name':'示例'})
    monkeypatch.setattr(store,'industry_bars',lambda *args:series)
    monkeypatch.setattr(store,'market_day',lambda day:{'a':{'pct':1},'b':{'pct':-1},'c':{'pct':0},'d':{'pct':2}})
    day=series[-1]['trade_date'];result=store.industry_rotation(['480000'],day,day)[0]
    assert result['marketSentiment']==50
    # H and L are perfectly correlated; the factor is exactly the 20-day return.
    assert result['hlStyleCorrXMomentum']==pytest.approx(series[-1]['close']/series[-21]['close']-1)


def test_constituent_rt_collection_requests_nondefault_observation_time(source):
    module=collector_module();calls=[]
    save('industry_tree',[{'industry_code':'480000','industry_name':'银行','index_code':'801780.SI','level':'L1'}],subject='*')
    save('industry_members',[{'ts_code':'000001.SZ','l1_code':'801780.SI','in_date':'19910403'}],subject='801780.SI')
    def provider(api,**kwargs):
        calls.append((api,kwargs))
        return [{'ts_code':'000001.SZ','trade_time':'2026-10-30 15:01:00','close':10,'pre_close':9,'vol':100}]
    module.collect('rt_industry_stocks','801780.SI','2026-10-30','2026-10-31',call=provider)
    assert calls[0][0]=='rt_k' and 'trade_time' in calls[0][1]['fields'].split(',')
    stored=store.latest_snapshot('rt_industry_stocks','801780.SI')
    assert len(stored)==1 and stored[0]['trade_time']=='2026-10-30 15:01:00'


def test_executive_changes_use_real_single_day_not_announcement_or_plan(source):
    client,_=source
    row={'ts_code':'000001.SZ','holder_type':'G','holder_name':'本人甲','cur_stage':'实施',
         'ann_date':'20261031','begin_date':'20261030','close_date':'20261030',
         'in_de':'IN','change_vol':287000,'avg_price':34.8327}
    save('stock_executive_changes',[row,{**row,'in_de':'DE','holder_name':'本人乙','change_vol':10},
          {**row,'holder_name':'计划','cur_stage':'预案'},
          {**row,'holder_name':'区间','begin_date':'20261029'}],start='1900-01-01')
    endpoint='/api/open-data/v1/market-products/stock_executive_changes'
    params={'codes':'000001','start_date':'2026-10-30','end_date':'2026-10-30'}
    result=client.get(endpoint,params=params)
    assert result.status_code==200,result.text
    body=result.json();assert body['total']==2
    assert {r['sharesChange'] for r in body['items']}=={287000,-10}
    assert {r['changeDate'] for r in body['items']}=={'2026-10-30'}
    assert all('sharesBefore' not in r and 'announceDate' not in r and 'relationToManager' not in r for r in body['items'])
    # Query on disclosure day is empty: disclosure cannot re-date a trade.
    later=client.get(endpoint,params={**params,'start_date':'2026-10-31','end_date':'2026-10-31'})
    assert later.status_code==200 and later.json()['items']==[]
    save('stock_executive_changes',[{**row,'holder_type':'P'}],start='1900-01-01')
    malformed=client.get(endpoint,params=params)
    assert malformed.status_code==503 and malformed.json()['error']=='data_source_unavailable'


def test_executive_collector_queries_all_history_and_only_g_identity(source):
    module=collector_module();calls=[]
    row={'ts_code':'000001.SZ','holder_type':'G','ann_date':'20261031','holder_name':'本人',
         'begin_date':'20261030','close_date':'20261030','cur_stage':'实施','in_de':'IN','change_vol':1}
    def provider(api,**kwargs):calls.append((api,kwargs));return [row]
    module.collect('stock_executive_changes','000001.SZ','2020-01-01','2026-10-31',call=provider)
    assert calls[0][0]=='stk_holdertrade' and calls[0][1]['holder_type']=='G'
    assert 'start_date' not in calls[0][1] and 'end_date' not in calls[0][1]
    assert store.snapshot('stock_executive_changes','000001.SZ','1900-01-01','2026-10-31')==[row]


def test_index_dailybasic_capitalization_is_yuan_not_equity_dailybasic_10k_yuan(source):
    client,_=source
    raw={'ts_code':'000300.SH','trade_date':'20261030','pe_ttm':13.5949,'pb':1.3393,'total_mv':64759976169328.24,'turnover_rate':.7203}
    save('index_valuation',[raw],subject='000300.SH')
    result=client.get('/api/open-data/v1/market-products/index_valuation',params={'codes':'000300.SH','end_date':'2026-10-31'})
    assert result.status_code==200,result.text
    assert result.json()['items'][0]['indexMarketValue']==raw['total_mv']
