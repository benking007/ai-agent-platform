"""Actual stored financial facts and append-only/versioned calculations."""
from contextlib import closing
from datetime import date
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from financial_products.archive import append,migrate
from financial_products import engine
from routes import open_fundamental_routes as routes
from scripts.collect_open_financial import collect

@pytest.fixture
def product(tmp_path,monkeypatch):
    path=str(tmp_path/'products.db')
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('CREATE TABLE core_instruments(id INTEGER,symbol TEXT,code TEXT,name TEXT,instrument_type TEXT,governance_flag TEXT,is_index INT,market TEXT,currency TEXT)')
        conn.execute("INSERT INTO core_instruments VALUES(42,'600519.SH','600519','测试股','equity','active',0,'SH','CNY')")
        conn.execute('CREATE TABLE market_daily_basic(instrument_id INT,trade_date TEXT,pe_ttm REAL,ps_ttm REAL,pb REAL)')
        for day in ['2025-01-01','2025-01-03','2025-01-10','2025-02-07']:
            conn.execute('INSERT INTO market_daily_basic VALUES(42,%s,20,10,3)',(day,))
        conn.execute('CREATE TABLE core_industry_classification(id INT,standard TEXT,level INT,code TEXT,name TEXT)')
        conn.execute('CREATE TABLE core_instrument_industry_map(industry_id INT,instrument_id INT,standard TEXT,level INT,effective_date TEXT,expire_date TEXT)')
        conn.execute("INSERT INTO core_industry_classification VALUES(1,'SW',3,'710401','测试行业')")
        conn.execute("INSERT INTO core_instrument_industry_map VALUES(1,42,'SW',3,'2020-01-01',NULL)")
        conn.execute('CREATE TABLE fundamental_fina_indicator(instrument_id INT,end_date TEXT,ann_date TEXT,q_roe REAL,grossprofit_margin REAL,netprofit_margin REAL,roe REAL,npta REAL,debt_to_assets REAL)')
        for period,publish in [('2024-12-31','2025-03-01'),('2025-12-31','2026-03-01')]:
            conn.execute('INSERT INTO fundamental_fina_indicator VALUES(42,%s,%s,5,40,10,15,8,30)',(period,publish))
        from data_mirror._read_source import _A_FINA_COLUMNS
        existing={'instrument_id','end_date','ann_date','q_roe','grossprofit_margin','netprofit_margin','roe','npta','debt_to_assets'}
        import re
        for name in sorted({part for _,expr in _A_FINA_COLUMNS for part in re.findall(r'c\.([a-z_0-9]+)',expr)}|{'fcff'}):
            if name not in existing: conn.execute('ALTER TABLE fundamental_fina_indicator ADD COLUMN '+name+' REAL')
        migrate(conn)
        for year in range(2022,2026):
            for q,ending in enumerate(('03-31','06-30','09-30','12-31'),1):
                period=f'{year}-{ending}';pub=(date(year+1,3,1) if q==4 else date(year,q*3+1,20)).isoformat()
                rev=(year-2020)*100*q;p=rev/10
                records={
                    'income':{'revenue':rev,'total_revenue':rev+10,'oper_cost':rev*.6,'operate_profit':p*1.2,'total_profit':p*1.1,'n_income':p,'n_income_attr_p':p*.9,'int_exp':3},
                    'bs':{'total_assets':2000+rev,'total_liab':1000,'total_cur_assets':1500,'total_cur_liab':500,'total_ncl':500,'total_hldr_eqy_inc_min_int':1000+rev,'total_hldr_eqy_exc_min_int':900+rev,'total_share':1000,'inventories':100,'accounts_receiv':200,'money_cap':500,'adv_receipts':50},
                    'cf':{'n_cashflow_act':p*1.1,'n_cashflow_inv_act':-10,'n_cash_flows_fnc_act':-5,'n_incr_cash_cash_equ':p,'c_fr_sale_sg':rev*1.1,'c_cash_equ_beg_period':100,'c_cash_equ_end_period':200},
                    'indicator':{'grossprofit_margin':40,'netprofit_margin':10,'total_revenue_ps':1,'ocfps':.1,'diluted2_eps':.2,'ar_turn':4,'assets_turn':.8,'ca_turn':1.2,'total_fa_trun':1.1,'invturn_days':20,'ebit':p*1.3,'ebitda':p*1.5,'fcff':p*.5,'fcfe':p*.4}}
                for kind,values in records.items():
                    append(conn,kind,{'ts_code':'600519.SH','end_date':period.replace('-',''),'ann_date':pub.replace('-',''),'report_type':'1',**values})
        from financial_products.business import append as append_business
        append_business(conn,'600519.SH',{'ts_code':'600519.SH','end_date':'20251231','curr_type':'CNY','bz_item':'产品A','bz_sales':200000000,'bz_cost':100000000,'bz_profit':100000000})
        append(conn,'express',{'ts_code':'600519.SH','end_date':'20251231','ann_date':'20260220','revenue':2500,'total_assets':6000,'operate_profit':300})
        append(conn,'audit',{'ts_code':'600519.SH','end_date':'20251231','ann_date':'20260301','audit_result':'标准无保留意见','audit_agency':'测试所','audit_fees':500000});conn.commit()
    monkeypatch.setattr(routes,'get_connection',lambda:get_connection(db_path=path));monkeypatch.setattr(routes,'is_mysql',lambda:False)
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as http:yield http,path


def query(http,n,**kw):return http.get('/api/open-data/v1/stock/fundamental-products',params={'product':n,'stock_code':'600519.SH','report_start':'2024-01-01','report_end':'2025-12-31',**kw})

@pytest.mark.parametrize('number',[36,37,38,39,41,42,43,44,45,46,47,48,49,50,51,52,53,54,55,56,57,58,59,60,62,64,65,66,68,69,71,73])
def test_all_32_products_have_actual_stored_facts(product,number):
    http,path=product;r=query(http,number);assert r.status_code==200,r.text
    body=r.json();assert body['source']=='fundamental_products' and body['product']==number and body['items']
    assert body['method_version']=='financial-facts-v1'
    for row in body['items']:
        assert row['stockCode']=='600519'
        assert len(set(row)-{'stockCode','stockName','publishDate','reportDate','reportPeriodEnd','reportType','fiscalPeriod'})>0
    with closing(get_connection(db_path=path)) as conn:assert conn.execute('SELECT COUNT(*) AS n FROM open_financial_versions').fetchone()['n']==66


def test_quarter_ttm_and_per_share_use_correct_additive_amounts(product):
    http,_=product;params={'report_start':'2024-06-30','report_end':'2024-06-30'}
    q=query(http,36,**params).json()['items'][0];assert q['revenue']==400 and q['reportType']=='Q2' and 'epsBasic' not in q
    assert query(http,59,**params).json()['items'][0]['revenue']==800+1200-600
    assert query(http,38,**params).json()['items'][0]['totalAssets']==2800
    cash=query(http,37,**params).json()['items'][0];assert 'cashBeginPeriod' not in cash and 'cashEndPeriod' not in cash
    assert 'epsBasic' not in query(http,51,**params).json()['items'][0]  # no weighted/basic EPS surrogate


def test_publication_and_zero_handling():
    rows={'2024-06-30':{'publish_date':'2024-08-01','report_type':'1','revenue':20},'2024-03-31':{'publish_date':'2024-09-01','report_type':'1','revenue':20}}
    assert engine.flow(rows,'2024-06-30','quarter',asof='2024-08-15') is None
    assert engine.flow(rows,'2024-06-30','quarter',asof='2024-09-01')['revenue']==0


def test_pit_versions_dedup_and_true_pagination(product):
    http,path=product
    with closing(get_connection(db_path=path)) as conn:
        p={'ts_code':'600519.SH','end_date':'20241231','ann_date':'20250320','report_type':'4','total_assets':9999,'total_liab':1000}
        append(conn,'bs',p);append(conn,'bs',p);conn.commit()
    params={'report_start':'2024-12-31','report_end':'2024-12-31'};body=query(http,56,**params).json()
    assert body['total']==2 and [x['isAdjusted'] for x in body['items']]==[2,1]
    body=query(http,56,page=2,page_size=1,**params).json();assert body['total']==2 and body['items'][0]['totalAssets']==9999


def test_absence_and_invalid_request(product,monkeypatch):
    http,_=product;assert query(http,44,report_start='2020-01-01',report_end='2020-12-31').status_code==503
    assert query(http,44,stock_code='000001.SH').status_code==400
    monkeypatch.setattr(routes,'get_connection',lambda:pytest.fail('Invalid window queried DB'))
    assert query(http,44,report_start='2025-12-31',report_end='2024-01-01').status_code==400


def test_fixed_collector_and_immutable_archive(tmp_path):
    with closing(get_connection(db_path=str(tmp_path/'collector.db'))) as conn:
        migrate(conn);calls=[];p={'ts_code':'600519.SH','end_date':'20241231','ann_date':'20250301','revenue':1}
        def client(api,**kw):calls.append((api,kw));return [p]
        assert collect(conn,'income','600519.SH','2024-01-01','2025-12-31',client=client)==1
        assert collect(conn,'income','600519.SH','2024-01-01','2025-12-31',client=client)==1
        assert conn.execute('SELECT COUNT(*) AS n FROM open_financial_versions').fetchone()['n']==1
        assert calls[0][0]=='income' and calls[0][1]['ts_code']=='600519.SH'
        with pytest.raises(ValueError):collect(conn,'income','600519.SH','2024-01-01','2025-12-31',client=lambda *a,**k:[{**p,'ts_code':'600000.SH'}])


def test_conflicting_same_publication_pit_is_not_two_valid_reports(product):
    http,path=product
    with closing(get_connection(db_path=path)) as conn:
        append(conn,'bs',{'ts_code':'600519.SH','end_date':'20241231','ann_date':'20250301','report_type':'1','total_assets':9999});conn.commit()
    assert query(http,56,report_start='2024-12-31',report_end='2024-12-31').status_code==503


def test_conflicting_indicator_revision_at_same_publication_is_rejected(product):
    http,path=product
    with closing(get_connection(db_path=path)) as conn:
        append(conn,'indicator',{'ts_code':'600519.SH','end_date':'20241231','ann_date':'20250301','grossprofit_margin':999});conn.commit()
    assert query(http,44).status_code==503


def test_fiscal_per_share_and_cash_profit_denominators_are_distinct(product):
    http,_=product
    row=query(http,41,report_start='2024-06-30',report_end='2024-06-30').json()['items'][0]
    assert row['epsDiluted']==pytest.approx(72/1000)
    assert row['revenuePs']==pytest.approx(800/1000)
    assert row['ocfToNetProfitRatio']==pytest.approx(88/80)
    assert row['ocfToNetProfitRatio']!=pytest.approx(88/96)


def test_archive_keeps_first_observed_timestamp_and_normalizes_missing_nan(tmp_path):
    with closing(get_connection(db_path=str(tmp_path/'observed.db'))) as conn:
        migrate(conn);p={'ts_code':'600519.SH','end_date':'20241231','ann_date':'20250301','revenue':float('nan')}
        first=append(conn,'income',p,observed_at='2025-03-02 00:00:00');second=append(conn,'income',p,observed_at='2026-11-05 00:00:00');conn.commit()
        assert first==second
        row=conn.execute('SELECT observed_at,payload_json FROM open_financial_versions').fetchone()
        assert str(row['observed_at'])=='2025-03-02 00:00:00'
        assert '"revenue":null' in row['payload_json']


def test_indicator_flow_has_no_fabricated_statement_report_type():
    rows={'2025-06-30':{'publish_date':'2025-08-01','ebit':20},
          '2024-12-31':{'publish_date':'2025-04-01','ebit':30},
          '2024-06-30':{'publish_date':'2024-08-01','ebit':10}}
    result=engine.flow(rows,'2025-06-30','ttm',asof='2025-08-01')
    assert result['ebit']==40 and 'report_type' not in result


def test_history_types_preserve_observed_annual_quarter_and_cumulative_meanings(product):
    http,_=product
    annual=query(http,70,filter_type='1').json()['items']
    quarter=query(http,70,filter_type='2').json()['items']
    assert all(row['type']=='0112' for row in annual)
    assert len(quarter)==10 and quarter[0]['type']=='0112' and quarter[1]['type']=='0109'
    growth=query(http,72,filter_type='2').json()['items']
    assert growth[0]['f2140Ext']==2010 and growth[1]['f2140Ext']==1510
    debt=query(http,74,filter_type='1').json()['items'][0]
    assert float(debt['f2190'])==pytest.approx(200/1000*100)
    assert float(debt['f2200'])==pytest.approx(2900/4000*100)


def test_valuation_history_selects_last_observation_in_calendar_bucket(product):
    http,_=product
    monthly=query(http,77,filter_type='1').json()['items']
    weekly=query(http,77,filter_type='2').json()['items']
    assert [row['pubDt'] for row in monthly]==['2025-01-10','2025-02-07']
    assert [row['pubDt'] for row in weekly]==['2025-01-03','2025-01-10','2025-02-07']
    assert monthly[0]['f2250']=='20.0' and monthly[0]['f2280']=='10.0'


def test_dcf_is_explicit_scenario_math_and_excludes_nonpositive_fcff(product):
    http,path=product
    body=query(http,80,report_start='2025-12-31').json()
    assert body['dcf_method_version']=='financial-dcf-scenarios-v1'
    rows=body['items'];assert len(rows)==3
    assert [row['scenarioType'] for row in rows]==[1,2,3]
    assert rows[0]['enterpriseValueEv']>rows[1]['enterpriseValueEv']>rows[2]['enterpriseValueEv']
    assert rows[1]['enterpriseValueEv']==pytest.approx(rows[1]['sumFcfPv']+rows[1]['terminalValuePv'])
    assert rows[1]['terminalValuePv']==pytest.approx(rows[1]['terminalValue']/(1.1**5))
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("UPDATE open_financial_versions SET payload_json=REPLACE(payload_json,'\"fcff\":100.0','\"fcff\":-100.0') WHERE kind='indicator' AND period_end='2025-12-31'");conn.commit()
    assert query(http,80,report_start='2025-12-31').status_code==503


def test_industry_complete_denominator_and_population(product):
    http,path=product
    params={'product':40,'stock_code':'600519.SH','report_start':'2024-01-01','report_end':'2025-12-31'}
    body=http.get('/api/open-data/v1/stock/financial-industry',params=params).json()
    annual=next(row for row in body['items'] if row['reportPeriodEnd']=='2024-12-31')
    assert annual['roeRank']==1 and annual['industryConstituentCount']==1
    assert all(row['revenueRank']==1 for row in body['items'] if 'revenueRank' in row)
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO core_instruments VALUES(43,'600570.SH','600570','同行','equity','active',0,'SH','CNY')")
        conn.execute("INSERT INTO core_instrument_industry_map VALUES(1,43,'SW',3,'2020-01-01',NULL)");conn.commit()
    assert http.get('/api/open-data/v1/stock/financial-industry',params=params).status_code==503
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO fundamental_fina_indicator(instrument_id,end_date,ann_date,q_roe,grossprofit_margin,netprofit_margin,roe,npta,debt_to_assets) VALUES(43,'2025-12-31','2026-03-01',8,35,9,12,7,40)");conn.commit()
    body=http.get('/api/open-data/v1/stock/financial-industry',params=params).json()
    assert body['total']==1 and body['items'][0]['roeRank']==2
    assert body['coverage'][0]['constituents']==body['coverage'][0]['valid_metric_count']==2
    comparison=http.get('/api/open-data/v1/stock/financial-industry',params={**params,'product':78,'metric':'f2030'}).json()
    assert [row['value'] for row in comparison['items']]==['40.0','35.0']


def test_failed_refresh_downgrades_coverage_and_preserves_old_observations(tmp_path):
    with closing(get_connection(db_path=str(tmp_path/'failed.db'))) as conn:
        migrate(conn);payload={'ts_code':'600519.SH','end_date':'20241231','ann_date':'20250301','revenue':100}
        collect(conn,'income','600519.SH','2024-01-01','2025-12-31',client=lambda *a,**k:[payload])
        assert conn.execute('SELECT status FROM open_financial_coverage').fetchone()['status']=='complete'
        def failed(*a,**k):raise TimeoutError('upstream')
        with pytest.raises(TimeoutError):collect(conn,'income','600519.SH','2024-01-01','2025-12-31',client=failed)
        assert conn.execute('SELECT status FROM open_financial_coverage').fetchone()['status']=='partial'
        assert conn.execute('SELECT COUNT(*) AS n FROM open_financial_versions').fetchone()['n']==1


def test_fixed_local_mirror_fallback_does_not_fetch_provider(product):
    http,path=product
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('CREATE TABLE mirror_a_fina_indicator(ts_code TEXT,end_date TEXT,ann_date TEXT,roic REAL)')
        conn.execute("INSERT INTO mirror_a_fina_indicator VALUES('600519.SH','20211231','20220301',7.5)");conn.commit()
    body=query(http,44,report_start='2021-01-01',report_end='2021-12-31').json()
    assert body['items'][0]['roic']==7.5
    assert body['cache']['query_provider_calls'] is False and body['cache']['query_writes'] is False


def test_actual_annual_reference_cash_debt_ratio_uses_net_cash_change():
    import json
    from pathlib import Path
    sample=json.loads((Path(__file__).parent/'fixtures/open-financial-observations-20261105.json').read_text())
    actual=sample['raw'];computed=engine.ratio(actual['n_incr_cash_cash_equ'],actual['total_liab'],100)
    assert round(computed,2)==float(sample['reference_074_type1']['f2190'])
    assert computed<0<engine.ratio(actual['n_cashflow_act'],actual['total_liab'],100)


def test_issuer_top5_extractor_requires_explicit_unit_and_identity():
    from financial_products.disclosures import extract
    text='证券代码：600519\n前五名客户合计销售金额（万元）：1,234.50\n前五名供应商采购金额占年度采购总额比例：18.25%'
    kw=dict(symbol='600519.SH',period='2025-12-31',published='2026-03-31',url='https://static.cninfo.com.cn/finalpage/2026-03-31/a.PDF',document_bytes=text.encode())
    result=extract(text,**kw)
    assert result['metrics']=={'totalCustomerSales':1234.5,'supplierPurchaseRatio':18.25}
    assert result['evidence']['totalCustomerSales']['line']==2
    assert result['autoPublish'] is False and result['status']=='candidate_requires_review'
    with pytest.raises(ValueError):extract(text,**{**kw,'symbol':'600570.SH'})
    with pytest.raises(ValueError):extract(text,**{**kw,'url':'https://static.cninfo.com.cn.evil.example/a.pdf'})
    with pytest.raises(ValueError):extract('600519\n前五名客户合计销售金额：100',**kw)


def test_independent_quality_and_fact_explanations_do_not_invent_research_ids(product):
    http,_=product
    quality=query(http,75,page_size=500).json()
    assert quality['quality_method_version']=='financial-quality9-v1-not-piotroski'
    assert all(0<=int(row['f2220'])<=9 and 'f2230' not in row and 'f2240' not in row for row in quality['items'])
    for n in [81,82,83,84]:
        body=query(http,n).json();assert body['items']
        row=body['items'][0]
        assert 'reportIds' not in row and 'newsIds' not in row and 'announcementIds' not in row
        assert '亿元' in str(row) and '来源' in str(row)
        assert body['evidence']


def test_independent_scores_use_full_population_direction_and_ties(product):
    http,path=product
    params={'product':79,'stock_code':'600519.SH','report_start':'2024-01-01','report_end':'2025-12-31'}
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO core_instruments VALUES(43,'600570.SH','600570','同行','equity','active',0,'SH','CNY')")
        conn.execute("INSERT INTO core_instrument_industry_map VALUES(1,43,'SW',3,'2020-01-01',NULL)")
        conn.execute("INSERT INTO fundamental_fina_indicator(instrument_id,end_date,ann_date,grossprofit_margin,netprofit_margin,roe,npta) VALUES(43,'2025-12-31','2026-03-01',35,9,12,7)");conn.commit()
    body=http.get('/api/open-data/v1/stock/financial-industry',params=params).json()
    assert body['items'][0]['profitabilityScore']==75
    assert body['items'][0]['industryProfitabilityScore']==50
    assert body['coverage'][0]['constituents']==2
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE fundamental_fina_indicator SET npta=NULL WHERE instrument_id=43');conn.commit()
    assert http.get('/api/open-data/v1/stock/financial-industry',params=params).status_code==503


def test_business_source_caches_only_exact_currency_and_preserves_observed_version(tmp_path):
    from financial_products import business
    with closing(get_connection(db_path=str(tmp_path/'business.db'))) as conn:
        migrate(conn)
        row={'ts_code':'600519.SH','end_date':'20251231','curr_type':'CNY','bz_item':'产品','bz_sales':100000000}
        calls=[]
        def client(api,**kw):calls.append((api,kw));return [row]
        assert business.collect(conn,'600519.SH','2025-01-01','2025-12-31',client)==1
        assert calls[0][0]=='fina_mainbz' and calls[0][1]['type']=='P'
        marker=conn.execute("SELECT window_basis,status FROM open_financial_coverage WHERE kind='business'").fetchone()
        assert marker['window_basis']=='report_period_window' and marker['status']=='complete'
        with pytest.raises(ValueError):business.collect(conn,'600519.SH','2025-01-01','2025-12-31',lambda *a,**k:[{**row,'curr_type':'USD'}])
        assert conn.execute("SELECT status FROM open_financial_coverage WHERE kind='business'").fetchone()['status']=='partial'
