"""Equity cash-flow, expanded official fields and multi-role financial pages."""
from contextlib import closing
import json
import importlib.util
from pathlib import Path
import pytest
from core.db_connection import get_connection
from financial_products import engine
from financial_products.archive import append
_spec=importlib.util.spec_from_file_location('financial_batch_fixture',Path(__file__).with_name('test_open_fundamental_products.py'))
_module=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_module)
product=_module.product


def test_fcfe_per_share_uses_equity_not_firm_flow_and_quarter_difference():
    statements={'income':{},'cf':{},'bs':{'2025-06-30':{'publish_date':'2025-08-01','total_share':10}}}
    indicators={'2025-03-31':{'publish_date':'2025-04-30','fcfe':20,'fcff':500},
                '2025-06-30':{'publish_date':'2025-08-01','fcfe':50,'fcff':900}}
    assert engine.metrics('2025-06-30',statements,indicators,'cumulative')[0]['fcfToEquityPs']==5
    assert engine.metrics('2025-06-30',statements,indicators,'quarter')[0]['fcfToEquityPs']==3
    assert 'fcfToEquityPs' not in engine.metrics('2025-06-30',statements,indicators,'quarter',asof='2025-07-01')[0]


def test_expanded_pit_fields_do_not_conflict_with_complementary_old_capture(product):
    http,path=product
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("DELETE FROM open_financial_versions WHERE kind='cf' AND period_end='2025-12-31'")
        append(conn,'cf',{'ts_code':'600519.SH','end_date':'20251231','ann_date':'20260301','report_type':'1','n_cashflow_act':500})
        append(conn,'cf',{'ts_code':'600519.SH','end_date':'20251231','ann_date':'20260301',
              'report_type':'1','n_cashflow_act':500,'c_fr_oth_operate_a':123,'stot_inflows_inv_act':77})
        conn.commit()
    response=http.get('/api/open-data/v1/stock/fundamental-products',params={'product':58,'stock_code':'600519.SH','report_start':'2025-12-31','report_end':'2025-12-31'})
    assert response.status_code==200,response.text
    row=response.json()['items'][0]
    assert row['otherCashInRelatedOperate']==123 and row['subtotalInvestCashInflow']==77


def add_peer(path):
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO core_instruments VALUES(43,'000001.SZ','000001','第二只','equity','active',0,'SZ','CNY')")
        originals=conn.execute('SELECT kind,payload_json FROM open_financial_versions').fetchall()
        for record in originals:
            raw=json.loads(record['payload_json']);raw['ts_code']='000001.SZ';append(conn,record['kind'],raw)
        conn.commit()


def test_batch_is_one_snapshot_with_global_count_order_and_no_partial_missing_role(product):
    http,path=product;add_peer(path)
    params={'product':42,'stock_codes':'600519.SH,000001.SZ','report_start':'2025-12-31','report_end':'2025-12-31','page_size':1}
    first=http.get('/api/open-data/v1/stock/fundamental-products',params=params)
    assert first.status_code==200,first.text
    assert first.json()['total']==2 and first.json()['items'][0]['stockCode']=='000001'
    second=http.get('/api/open-data/v1/stock/fundamental-products',params={**params,'page':2})
    assert second.json()['items'][0]['stockCode']=='600519'
    assert set(first.json()['symbols'])=={'600519.SH','000001.SZ'}
    assert http.get('/api/open-data/v1/stock/fundamental-products',params={**params,'stock_code':'600519'}).status_code==400
    assert http.get('/api/open-data/v1/stock/fundamental-products',params={**params,'stock_codes':'600519,600519.SH'}).status_code==400
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("DELETE FROM open_financial_versions WHERE symbol='000001.SZ'");conn.commit()
    assert http.get('/api/open-data/v1/stock/fundamental-products',params=params).status_code==503


def test_ttm_balance_contract_preserves_period_stock_not_four_quarter_sum(product):
    http,_=product
    params={'stock_code':'600519.SH','report_start':'2024-06-30','report_end':'2024-06-30'}
    a=http.get('/api/open-data/v1/stock/fundamental-products',params={**params,'product':38})
    b=http.get('/api/open-data/v1/stock/fundamental-products',params={**params,'product':61})
    assert a.status_code==b.status_code==200
    assert a.json()['items'][0]['totalAssets']==b.json()['items'][0]['totalAssets']==2800


def test_reviewed_field_artifact_is_identical_for_gateway_and_native_and_subset_of_original():
    root=Path(__file__).resolve().parents[2]
    source=json.loads((root/'fin_data/financial_products/statement_fields.json').read_text())
    gateway=json.loads((root/'fin_data_compat/contracts/financial_statement_fields.json').read_text())
    assert source==gateway
    reference=json.loads((root/'fin_data_compat/contracts/reference_catalog.json').read_text())['operations']
    for group,numbers in [('raw',{'income':34,'bs':35,'cf':33}),('pit',{'income':57,'bs':56,'cf':58})]:
        for kind,number in numbers.items():
            fields=reference[number-1]['responseSchema']['properties']['data']['items']['properties']
            assert set(source[group][kind])<=set(fields)
    assert 'shareCapital' not in source['raw']['bs']


def test_complete_quarter_income_ranks_keep_denominator_and_rd_expense_semantics(product):
    http,path=product;add_peer(path)
    with closing(get_connection(db_path=path)) as conn:
        for symbol,rd,rev,parent in [('600519.SH',40,1000,100),('000001.SZ',20,2000,200)]:
            for period,publish,scale in [('20240331','20240420',1),('20250331','20250420',2)]:
                # Existing fixtures must be replaced, rather than creating two
                # disagreeing filings with the same actual publication date.
                conn.execute("DELETE FROM open_financial_versions WHERE symbol=%s AND kind='income' AND period_end=%s",(symbol,engine.iso(period)))
                append(conn,'income',{'ts_code':symbol,'end_date':period,'ann_date':publish,'report_type':'1',
                       'revenue':rev,'n_income_attr_p':parent,'rd_exp':rd*scale})
        conn.execute("INSERT INTO core_instrument_industry_map VALUES(1,43,'SW',3,'2020-01-01',NULL)")
        conn.execute("INSERT INTO fundamental_fina_indicator(instrument_id,end_date,ann_date,q_roe) VALUES(43,'2025-03-31','2025-04-20',2)")
        conn.execute("INSERT INTO fundamental_fina_indicator(instrument_id,end_date,ann_date,q_roe) VALUES(42,'2025-03-31','2025-04-20',3)")
        conn.commit()
    response=http.get('/api/open-data/v1/stock/financial-industry',params={'product':40,'industry_code':'710401','report_start':'2025-03-31','report_end':'2025-03-31'})
    assert response.status_code==200,response.text
    rows={r['stockCode']:r for r in response.json()['items']}
    assert rows['600519']['industryConstituentCount']==2
    assert rows['600519']['revenueRank']==2 and rows['600519']['rdExpenseRank']==1
    assert rows['600519']['rdExpenseYoyRank']==rows['000001']['rdExpenseYoyRank']==1
    assert rows['600519']['rdExpenseRatioRank']==1
    # A missing peer R&D filing removes that rank, not the peer from its denominator.
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("DELETE FROM open_financial_versions WHERE symbol='000001.SZ' AND kind='income'");conn.commit()
    rows=http.get('/api/open-data/v1/stock/financial-industry',params={'product':40,'industry_code':'710401','report_start':'2025-03-31','report_end':'2025-03-31'}).json()['items']
    assert all('rdExpenseRank' not in row for row in rows)
