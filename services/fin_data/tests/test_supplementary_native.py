"""Actual raw samples, distinct units, source roles and indexed-window serving."""
from datetime import date, timedelta
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection
from open_products import supplementary_cache as cache, supplementary_mappings as m
from routes import open_supplementary_routes as route


@pytest.fixture
def actual():
    return json.loads((Path(__file__).parent/'fixtures/supplementary_real_20261105.json').read_text())


@pytest.fixture
def local(tmp_path,monkeypatch):
    path=str(tmp_path/'native.db')
    conn=get_connection(db_path=path)
    cache.initialize(conn)
    monkeypatch.setattr(route,'get_connection',lambda:get_connection(db_path=path))
    yield conn
    conn.close()


def publish(conn,n,rows,**kwargs):
    values=dict(scope_kind='global',scope_key='*',start='2026-09-01',end='2026-11-05',source='official',
                method='tested-v1',evidence={'actual':'source'},units={'numeric':'explicit_actual_unit'})
    kwargs.pop('ttl', None)
    kwargs.pop('source_expiry', None)
    values.update(kwargs)
    return cache.publish(conn,n,rows,**values)


def test_actual_social_financing_is_monthly_flow_not_stock(actual):
    rows=m.social_flow(actual['sf_month'])
    sep=next(row['data'] for row in rows if row['data']['endDt']=='2026-09-30')
    assert sep['dataVal']==35476 and sep['indCode']==150000075
    assert all('stk_endval' not in row['data'] and 'pubDt' not in row['data'] for row in rows)


def test_actual_repo_rates_and_amount_units_do_not_invent_numeric_rate_type(actual):
    rows=m.repo(actual['repo_daily'])
    assert len(rows)==1 and 'rateType' not in rows[0]['data']
    source=next(row for row in actual['repo_daily'] if row['ts_code']=='R001.IB')
    assert rows[0]['data']['weightedAvgRate']==source['weight']
    assert float(rows[0]['data']['volume'])==pytest.approx(source['amount']/10000)
    dr=m.repo(actual['repo_daily'],dr=True)
    assert {row['data']['indicatorCode'] for row in dr}<={int(code) for code in m.DR}
    assert all('publishDate' not in row['data'] for row in dr)


def test_official_fx_handles_100_yen_and_inverse_quotes_without_changing_reference(actual):
    rows={row['data']['currencyCode']:row['data'] for row in m.cfets(actual['cfets'])}
    assert rows['USD']['exchangeRate']==6.7156
    assert rows['JPY']['exchangeRate']==pytest.approx(.042283)
    source=next(row for row in actual['cfets']['records'] if row['foreignCName']=='KRW')
    assert rows['KRW']['exchangeRate']==pytest.approx(1/float(source['price']))
    assert 'CNY/1JPY' in rows['JPY']['source']


def test_real_questions_keep_different_question_reply_dates_and_no_fake_ids(actual):
    rows=m.consultations(actual['irm_qa_sz'],'002594.SZ')
    row=next(row['data'] for row in rows if row['data']['date']=='2026-10-02')
    assert row['replyDate']=='2026-10-26'
    assert 'consultId' not in row and 'isRumorTrue' not in row


def test_classification_is_actual_swg2014_not_relabelled_swg2021(actual):
    rows=m.industries(actual['index_classify'])
    assert len(rows)==359
    assert {row['data']['industryLevel'] for row in rows}=={1,2,3}
    assert all(row['data']['industrySystem']=='SYWG2014' for row in rows)
    with pytest.raises(ValueError):
        m.industries([{**actual['index_classify'][0],'src':'SW2021'}])


def test_minute_start_is_actual_prior_minute_and_night_uses_business_calendar(actual):
    rows=m.minute_bars(actual['ft_mins'],'CU2612.SHF',1,actual['fut_trade_cal'])
    assert rows[-1]['data']['klineStartTime']=='2026-11-04 09:00:00'
    assert all(row['data']['tradeDate']=='2026-11-04' for row in rows)
    night=[{**actual['ft_mins'][0],'trade_time':'2026-11-06 21:01:00'},
           {**actual['ft_mins'][0],'trade_time':'2026-11-07 00:01:00'}]
    rows=m.minute_bars(night,'CU2612.SHF',1,actual['fut_trade_cal'])
    assert {row['data']['tradeDate'] for row in rows}=={'2026-11-09'}
    with pytest.raises(ValueError):
        m.minute_bars(actual['ft_mins'],'CU2612.SHF',60,actual['fut_trade_cal'])


def test_shfe_warehouse_excludes_ine_copper_even_provider_mislabels_exchange(actual):
    rows=m.warehouse_summary(actual['fut_wsr'],'CU')
    assert len(rows)==1 and rows[0]['data']['reportType']=='dailySummary'
    expected=sum(row['vol'] for row in actual['fut_wsr'] if row['fut_name']=='铜')
    assert rows[0]['data']['warehouseReceiptQuantity']==expected
    assert rows[0]['data']['measureUnit']=='吨'
    assert 'regionName' not in rows[0]['data']


def test_raw_product_revenue_and_cost_preserve_cny_not_vendor_product_codes(actual):
    rows=m.main_products(actual['fina_mainbz'],'600519.SH')
    assert len(rows)==3
    assert all('publishDate' not in row['data'] and 'productIncomeRatio' not in row['data'] for row in rows)
    for row in rows:
        source=next(raw for raw in actual['fina_mainbz'] if raw['bz_item']==row['data']['productName'])
        assert row['data']['productProfit']==pytest.approx(source['bz_sales']-source['bz_cost'])


def test_cached_subwindow_and_indicator_subset_have_real_count_not_exact_query_key(local,actual):
    records=m.social_flow(actual['sf_month'])
    publish(local,196,records,start='2025-09-01',end='2026-09-30')
    result=cache.read(local,196,{'beginDate':'2026-09-01','endDate':'2026-09-30','indCodes':['150000075']})
    assert result['total']==1 and result['items'][0]['dataVal']==35476
    assert cache.read(local,196,{'beginDate':'2026-09-01','endDate':'2026-09-30','pageNum':2})['total']==1
    with pytest.raises(LookupError):
        cache.read(local,196,{'beginDate':'2025-08-01','endDate':'2026-09-30'})
    with pytest.raises(ValueError):
        cache.read(local,196,{'indCodes':['150000076']})


def test_real_dr_selector_and_count_applied_in_sql_before_pagination(local,actual):
    records=m.repo(actual['repo_daily'],dr=True)
    publish(local,200,records)
    data=cache.read(local,200,{'indicatorCodes':['601180012'],'beginDate':'2026-11-04','endDate':'2026-11-04'})
    assert data['total']==1 and data['items'][0]['indicatorCode']==601180012


def test_failed_batch_rolls_back_and_empty_or_boolean_financial_facts_cannot_publish(local):
    with pytest.raises(ValueError):
        publish(local,200,[])
    with pytest.raises(ValueError):
        publish(local,200,[{'key':'bad','data':{'indicatorCode':601180012,'dataValue':True}}])
    assert local.execute('SELECT COUNT(*) n FROM open_supplementary_batch').fetchone()['n']==0


def test_removed_or_corrected_old_facts_do_not_reappear(local,monkeypatch):
    old=m.record('a',dict(indCode=150000075,endDt='2026-10-01',dataVal=10))
    keep=m.record('b',dict(indCode=150000075,endDt='2026-10-02',dataVal=20))
    monkeypatch.setattr(cache.time,'time',lambda:1800000000)
    publish(local,196,[old,keep])
    monkeypatch.setattr(cache.time,'time',lambda:1800000001)
    publish(local,196,[keep])
    assert cache.read(local,196,{'indCodes':[]})['total']==1


def test_http_unknown_query_no_migration_and_missing_source_is_not_empty_success(local):
    app=FastAPI();app.include_router(route.router)
    with TestClient(app) as client:
        assert client.get('/api/open-data/v1/supplementary/196?sql=anything').status_code==400
        response=client.get('/api/open-data/v1/supplementary/196',params={'query_json':'{}'})
        assert response.status_code==503 and 'items' not in response.json()


@pytest.mark.parametrize('damage',['one','all','payload','selector','hash'])
def test_all_chosen_batches_are_verified_even_when_other_page_or_scope_is_damaged(local,damage):
    first=publish(local,276,[m.record('a',{'stockCode':'000001','stockName':'平安银行'})],
                  scope_kind='stock',scope_key='000001')
    other=publish(local,276,[m.record('b',{'stockCode':'600519','stockName':'贵州茅台'}),
                           m.record('c',{'stockCode':'600519','stockName':'贵州茅台历史原文'})],
                  scope_kind='stock',scope_key='600519')
    if damage in {'one','all'}:
        clause=' AND record_key=(SELECT MIN(record_key) FROM open_supplementary_fact WHERE batch_id=%s)' if damage=='one' else ''
        local.execute('DELETE FROM open_supplementary_fact WHERE batch_id=%s'+clause,
                      (other['batch'],other['batch']) if damage=='one' else (other['batch'],))
    elif damage=='payload':
        local.execute('UPDATE open_supplementary_fact SET payload_json=%s WHERE batch_id=%s',
                      ('{"stockCode":"600519","stockName":"changed"}',other['batch']))
    elif damage=='selector':
        local.execute('UPDATE open_supplementary_fact SET security_code=%s WHERE batch_id=%s',('000001',other['batch']))
    else:
        local.execute('UPDATE open_supplementary_fact SET payload_hash=%s WHERE batch_id=%s',('0'*64,other['batch']))
    local.commit()
    with pytest.raises(LookupError):
        cache.read(local,276,{'stockCodes':['000001','600519'],'pageNum':1,'pageSize':1})
    # Corruption outside this request's selected scope does not poison unrelated products.
    assert cache.read(local,276,{'stockCodes':['000001']})['items'][0]['stockName']=='平安银行'


@pytest.mark.parametrize('damage',['delete','payload'])
def test_every_batch_in_stitched_date_window_is_verified_before_pagination(local,damage):
    publish(local,196,[m.record('sept',{'indCode':150000075,'endDt':'2026-09-30','dataVal':10})],
            start='2026-09-01',end='2026-09-30')
    latter=publish(local,196,[m.record('oct',{'indCode':150000075,'endDt':'2026-10-31','dataVal':20})],
                  start='2026-10-01',end='2026-10-31')
    if damage=='delete':
        local.execute('DELETE FROM open_supplementary_fact WHERE batch_id=%s',(latter['batch'],))
    else:
        local.execute('UPDATE open_supplementary_fact SET payload_json=%s WHERE batch_id=%s',
                      ('{"indCode":150000075,"endDt":"2026-10-31","dataVal":999}',latter['batch']))
    local.commit()
    with pytest.raises(LookupError):
        cache.read(local,196,{'beginDate':'2026-09-01','endDate':'2026-10-31','pageNum':1,'pageSize':1})


def test_explicit_legacy_migration_does_not_bless_unverified_existing_rows(local):
    job=publish(local,196,[m.record('a',{'indCode':150000075,'endDt':'2026-10-31','dataVal':20})])
    local.execute('ALTER TABLE open_supplementary_fact DROP COLUMN payload_hash')
    local.commit()
    cache.initialize(local)
    row=local.execute('SELECT payload_hash FROM open_supplementary_fact WHERE batch_id=%s',(job['batch'],)).fetchone()
    assert row['payload_hash'] is None
    with pytest.raises(LookupError):
        cache.read(local,196,{})


@pytest.mark.parametrize('number,data',[(190,{'date':'2026-10-01'}),(196,{'indCode':150000075}),
    (200,{'indicatorCode':601180012,'indicatorName':'DR001'}),(276,{'stockCode':'600519'}),
    (281,{'stockOde':'600519','productName':'茅台酒'}),(299,{'spotCode':'XAUUSD','tradeDate':'2026-10-01'})])
def test_identifiers_and_labels_are_not_real_business_observations(local,number,data):
    with pytest.raises(ValueError,match='Identity-only'):
        publish(local,number,[m.record('empty',data)])


def test_official_eia_tables_use_observation_dates_and_original_units():
    from open_products import supplementary_eia as eia
    raw=json.loads((Path(__file__).parent/'fixtures/supplementary_eia_20261105.json').read_text())
    names={'WPULEUS3':'refinery-utilization','WCESTUS1':'commercial-crude-stock',
           'WGTSTUS1':'gasoline-stock','RWTC':'wti-spot'}
    counts=[]
    for product,definitions in eia.SERIES.items():
        for code,definition in definitions.items():
            html=raw[names[definition[0]]]
            rows=eia.parse(html,code,definition,'2026-10-01','2026-10-31')
            counts.append(len(rows))
            assert all('publishDate' not in row['data'] for row in rows)
            last=rows[-1]['data']['dataValue']
            assert last=={218:94.5,219:409760 if definition[0]=='WCESTUS1' else 208958,220:107.56}[product]
            with pytest.raises(ValueError,match='Wrong EIA'):
                eia.parse(html.replace(definition[2],'unverified-unit'),code,definition,'2026-10-01','2026-10-31')
            with pytest.raises(ValueError,match='No actual'):
                eia.parse(html,code,definition,'2025-01-01','2025-01-02')
    assert counts==[5,5,5,22]


@pytest.mark.parametrize('new_start,new_end', [('2026-09-01','2026-10-31'),('2026-10-01','2026-10-31')])
def test_aged_new_version_still_shadows_old_facts(local,monkeypatch,new_start,new_end):
    clock=[1800000000]
    monkeypatch.setattr(cache.time,'time',lambda:clock[0])
    rows=[m.record('sept',{'indCode':150000075,'endDt':'2026-09-30','dataVal':10}),
          m.record('oct',{'indCode':150000075,'endDt':'2026-10-31','dataVal':20})]
    publish(local,196,rows,start='2026-09-01',end='2026-10-31',ttl=1000)
    clock[0]+=1
    publish(local,196,[m.record('oct-new',{'indCode':150000075,'endDt':'2026-10-31','dataVal':30})],
            start=new_start,end=new_end,ttl=2)
    clock[0]+=3
    query={'beginDate':'2026-09-01','endDate':'2026-10-31','pageSize':100}
    values=sorted(item['dataVal'] for item in cache.read(local,196,query)['items'])
    assert values==([30] if new_start=='2026-09-01' else [10,30])
    app=FastAPI();app.include_router(route.router)
    with TestClient(app) as client:
        response=client.get('/api/open-data/v1/supplementary/196',params={'query_json':json.dumps(query)})
    assert response.status_code==200
    # A correction only shadows its own actual covered window.
    if new_start=='2026-10-01':
        assert cache.read(local,196,{'beginDate':'2026-09-01','endDate':'2026-09-30'})['items'][0]['dataVal']==10


def test_aged_latest_snapshot_is_not_replaced_by_old_identity_across_scopes(local,monkeypatch):
    clock=[1800000000]
    monkeypatch.setattr(cache.time,'time',lambda:clock[0])
    for code,name in [('000001','平安银行'),('600519','旧名')]:
        publish(local,276,[m.record(code,{'stockCode':code,'stockName':name})],scope_kind='stock',scope_key=code,ttl=1000)
    clock[0]+=1
    publish(local,276,[m.record('600519',{'stockCode':'600519','stockName':'新名'})],
            scope_kind='stock',scope_key='600519',ttl=2)
    clock[0]+=3
    names={item['stockCode']:item['stockName'] for item in cache.read(local,276,{'stockCodes':['000001','600519']})['items']}
    assert names=={'000001':'平安银行','600519':'新名'}
    assert cache.read(local,276,{'stockCodes':['000001']})['items'][0]['stockName']=='平安银行'


def test_aged_new_method_does_not_fall_back_to_old_authority(local,monkeypatch):
    clock=[1800000000]
    monkeypatch.setattr(cache.time,'time',lambda:clock[0])
    row=m.record('a',{'indCode':150000075,'endDt':'2026-10-31','dataVal':10})
    publish(local,196,[row],ttl=1000,method='old-v1')
    clock[0]+=1
    publish(local,196,[row],ttl=2,method='new-v2')
    clock[0]+=3
    assert cache.read(local,196,{'beginDate':'2026-10-01','endDate':'2026-10-31'})['methods']==['new-v2']


def test_fully_superseded_old_expired_batch_does_not_poison_fresh_union(local,monkeypatch):
    clock=[1800000000]
    monkeypatch.setattr(cache.time,'time',lambda:clock[0])
    rows=[m.record('sept',{'indCode':150000075,'endDt':'2026-09-30','dataVal':10}),
          m.record('oct',{'indCode':150000075,'endDt':'2026-10-31','dataVal':20})]
    publish(local,196,rows,start='2026-09-01',end='2026-10-31',ttl=2)
    clock[0]+=1
    publish(local,196,[rows[0]],start='2026-09-01',end='2026-09-30',ttl=1000)
    clock[0]+=1
    publish(local,196,[rows[1]],start='2026-10-01',end='2026-10-31',ttl=1000)
    clock[0]+=1
    result=cache.read(local,196,{'beginDate':'2026-09-01','endDate':'2026-10-31'})
    assert result['total']==2 and len(result['verified_windows'])==2
