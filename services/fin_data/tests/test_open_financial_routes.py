"""Exact raw facts, consolidated report selection, dates and pagination."""
from __future__ import annotations

from contextlib import closing
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core.db_connection import get_connection
from routes import open_financial_routes as routes


@pytest.fixture
def data(tmp_path, monkeypatch):
    path=str(tmp_path/'financial.db')
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript('''
        CREATE TABLE core_instruments(id INTEGER,symbol TEXT,code TEXT,name TEXT,instrument_type TEXT,is_index INT,
          governance_flag TEXT,market TEXT,currency TEXT);
        INSERT INTO core_instruments VALUES(42,'600519.SH','600519','茅台','equity',0,'active','SH','CNY');
        INSERT INTO core_instruments VALUES(600519,'000042.SZ','000042','另一股票','equity',0,'active','SZ','CNY');
        INSERT INTO core_instruments VALUES(999,'000001.SH','000001','指数','index',1,'active','SH','CNY');
        CREATE TABLE fundamental_financial_statement(instrument_id INT,statement_type TEXT,end_date TEXT,
          ann_date TEXT,report_type TEXT,items_json TEXT,n_income REAL,net_income_attr REAL);
        ''')
        for kind in ['income','bs','cf']:
            for period,published,report,values in [
                ('2024-12-31','2025-03-28','1',{'n_income':100,'n_income_attr_p':80,'total_assets':1000,'n_cashflow_act':40}),
                ('2024-12-31','2025-04-28','4',{'n_income':90,'n_income_attr_p':60,'total_assets':1200,'n_cashflow_act':0}),
                ('2025-03-31','2025-04-30','1',{'n_income':25,'total_assets':1300,'n_cashflow_act':-12}),
                # Parent-only and single-quarter records must not be mixed in.
                ('2025-03-31','2025-04-30','2',{'n_income':999,'total_assets':9999,'n_cashflow_act':999}),
            ]:
                raw=dict(ts_code='600519.SH',end_date=period.replace('-',''),f_ann_date=published.replace('-',''),
                         report_type=report,**values)
                conn.execute('INSERT INTO fundamental_financial_statement VALUES(%s,%s,%s,%s,%s,%s,999,999)',
                             (600519,kind,period,published,report,json.dumps(raw)))
        conn.commit()
    monkeypatch.setattr(routes,'get_connection',lambda:get_connection(db_path=path))
    monkeypatch.setattr(routes,'is_mysql',lambda:False)
    app=FastAPI(); app.include_router(routes.router)
    with TestClient(app) as client:
        yield client,path


def query(client,**changes):
    params=dict(stock_code='600519.SH',statement_type='income',report_start='2024-01-01',report_end='2025-03-31')
    return client.get('/api/open-data/v1/stock/financial-statements',params={**params,**changes})


def test_adjusted_consolidated_and_period_filter_before_pagination(data):
    client,_=data
    body=query(client,page_size=1).json()
    assert body['total']==2
    assert body['items'][0]['report_type']=='4'
    assert body['items'][0]['publish_date']=='2025-04-28'
    assert body['items'][0]['n_income']==90
    assert body['items'][0]['n_income_attr_p']==60
    second=query(client,page=2,page_size=1).json()
    assert second['items'][0]['end_date']=='2025-03-31'
    assert second['items'][0]['n_income']==25
    assert 'n_income_attr_p' not in second['items'][0]
    assert second['total']==2
    assert query(client,page=3,page_size=1).json()['items']==[]
    assert query(client,report_start='2025-01-01').json()['total']==1


def test_raw_zero_and_negative_facts_are_kept(data):
    client,_=data
    rows=query(client,statement_type='cf').json()['items']
    assert [row['n_cashflow_act'] for row in rows]==[0,-12]
    assert query(client,report_start='2020-01-01',report_end='2020-12-31').json()['items']==[]


@pytest.mark.parametrize('changes',[
    {'ts_code':None}, {'ts_code':'invalid'}, {'report_type':'2'}, {'end_date':'20250930'},
    {'f_ann_date':'20240101'}, {'f_ann_date':None},
])
def test_bad_raw_identity_or_dates_fail_whole_window(data,changes):
    client,path=data
    with closing(get_connection(db_path=path)) as conn:
        raw=json.loads(conn.execute("SELECT items_json FROM fundamental_financial_statement WHERE report_type='4' AND statement_type='income'").fetchone()['items_json'])
        raw.update(changes)
        conn.execute("UPDATE fundamental_financial_statement SET items_json=%s WHERE report_type='4' AND statement_type='income'",(json.dumps(raw),))
        conn.commit()
    result=query(client,page=2,page_size=1)
    assert result.status_code==503
    assert result.json()['error']=='product_window_incomplete'


def test_legacy_numeric_fallback_is_not_evidence(data):
    client,path=data
    with closing(get_connection(db_path=path)) as conn:
        raw=dict(ts_code='600519.SH',report_type='4',end_date='20241231',ann_date='20250428')
        conn.execute("UPDATE fundamental_financial_statement SET items_json=%s WHERE report_type='4' AND statement_type='income'",(json.dumps(raw),))
        conn.commit()
    assert query(client).status_code==503


def test_invalid_identity_window_and_private_failure(data,monkeypatch):
    client,_=data
    assert query(client,stock_code='000001.SH').status_code==400
    assert query(client,stock_code="600519' OR 1=1").status_code==422
    assert query(client,report_start='2025-04-01').status_code==400
    def fail():
        raise RuntimeError('private-financial-database-secret')
    monkeypatch.setattr(routes,'get_connection',fail)
    result=query(client)
    assert result.status_code==503
    assert 'private-financial' not in result.text


def test_canonical_master_id_is_supported_when_it_differs_from_numeric_stock_code(data):
    client, path = data
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE fundamental_financial_statement SET instrument_id=42')
        conn.commit()
    response = query(client)
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 2
    assert response.json()['items'][0]['n_income'] == 90


def _copy_current_row(path, *, report='4', changes=None):
    with closing(get_connection(db_path=path)) as conn:
        row = conn.execute('SELECT * FROM fundamental_financial_statement WHERE instrument_id=600519 '
                           'AND statement_type=%s AND report_type=%s', ('income', report)).fetchone()
        payload = json.loads(row['items_json'])
        payload.update(changes or {})
        conn.execute('INSERT INTO fundamental_financial_statement VALUES(42,%s,%s,%s,%s,%s,999,999)',
                     ('income', row['end_date'], row['ann_date'], report, json.dumps(payload)))
        conn.commit()


def test_identical_legacy_and_canonical_rows_deduplicate_before_count_and_page(data):
    client, path = data
    _copy_current_row(path, changes={'n_income': 90.0})
    response = query(client, page_size=1)
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 2
    assert response.json()['items'][0]['n_income'] == 90
    second = query(client, page=2, page_size=1).json()
    assert second['total'] == 2 and second['items'][0]['end_date'] == '2025-03-31'


@pytest.mark.parametrize('report,changes', [
    ('4', {'n_income': 91}),
    ('1', {'n_income': 101}),  # Even if a valid adjusted (4) row would take precedence later.
    ('4', {'f_ann_date': '20250429'}),
])
def test_conflicting_dual_encodings_fail_whole_window_before_page_selection(data, report, changes):
    client, path = data
    _copy_current_row(path, report=report, changes=changes)
    response = query(client, page=2, page_size=1)
    assert response.status_code == 503
    assert response.json()['error'] == 'product_window_incomplete'


def test_other_security_at_either_numeric_id_is_filtered_before_quality_and_pagination(data):
    client, path = data
    with closing(get_connection(db_path=path)) as conn:
        for instrument_id, period, symbol in [(42, '2024-09-30', '000042.SZ'),
                                               (600519, '2024-06-30', '000042.SZ'),
                                               (42, '2024-03-31', '00700.HK'),
                                               (600519, '2024-03-31', 'AAPL')]:
            # These are the other stock's legacy ID and canonical ID. Its raw
            # values are deliberately malformed: they cannot affect this stock.
            raw = {'ts_code': symbol, 'n_income': True, 'report_type': 'wrong', 'end_date': 'bad'}
            conn.execute('INSERT INTO fundamental_financial_statement VALUES(%s,%s,%s,%s,%s,%s,999,999)',
                         (instrument_id, 'income', period, '2025-01-01', '4', json.dumps(raw)))
        conn.commit()
    response = query(client, page_size=1)
    assert response.status_code == 200, response.text
    assert response.json()['total'] == 2
    assert response.json()['items'][0]['ts_code'] == '600519.SH'
    second = query(client, page=2, page_size=1).json()
    assert second['total'] == 2 and second['items'][0]['end_date'] == '2025-03-31'


def test_large_integer_conflict_is_not_hidden_by_float_rounding(data):
    client, path = data
    with closing(get_connection(db_path=path)) as conn:
        row = conn.execute("SELECT items_json FROM fundamental_financial_statement WHERE statement_type='income' AND report_type='4'").fetchone()
        raw = json.loads(row['items_json'])
        raw['n_income'] = 9007199254740992
        conn.execute("UPDATE fundamental_financial_statement SET items_json=%s WHERE statement_type='income' AND report_type='4'", (json.dumps(raw),))
        conn.commit()
    _copy_current_row(path, changes={'n_income': 9007199254740993})
    assert query(client).status_code == 503


@pytest.mark.parametrize('value', [True, 'NaN', 'Infinity', '1e5000'])
def test_invalid_financial_number_fails_before_emitting_a_success(data, value):
    client, path = data
    _copy_current_row(path, changes={'n_income': value})
    assert query(client).status_code == 503


def test_canonical_backfill_selected_envelope_is_independently_verified(data):
    client,path=data
    with closing(get_connection(db_path=path)) as conn:
        rows=conn.execute('SELECT rowid,statement_type,items_json FROM fundamental_financial_statement').fetchall()
        for row in rows:
            endpoint={'income':'a_income','bs':'a_balancesheet','cf':'a_cashflow'}[row['statement_type']]
            envelope={'schema_version':1,'source':'tushare','endpoint':endpoint,'raw_count':2,'selected':json.loads(row['items_json'])}
            conn.execute('UPDATE fundamental_financial_statement SET instrument_id=42,items_json=%s WHERE rowid=%s',(json.dumps(envelope),row['rowid']))
        conn.commit()
    for kind in ['income','bs','cf']:assert query(client,statement_type=kind).status_code==200


def test_unidentified_duplicate_needs_independently_verified_exact_report(data):
    client,path=data
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO fundamental_financial_statement VALUES(42,'income','2024-12-31','2025-04-28','4','{}',999,999)");conn.commit()
    assert query(client).status_code==200
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("INSERT INTO fundamental_financial_statement VALUES(42,'income','2024-09-30','2024-10-28','4','{}',999,999)");conn.commit()
    assert query(client).status_code==503


def test_verified_optional_nondefault_field_is_complementary_not_conflict(data):
    client,path=data
    _copy_current_row(path,changes={'ebit':110,'ebitda':120})
    body=query(client).json()
    assert body['total']==2 and body['items'][0]['n_income']==90
    assert body['items'][0]['ebit']==110 and body['items'][0]['ebitda']==120
    # An actual contradictory non-default field is still rejected.
    with closing(get_connection(db_path=path)) as conn:
        rows=conn.execute("SELECT rowid,items_json FROM fundamental_financial_statement WHERE instrument_id=600519 AND statement_type='income' AND report_type='4'").fetchall()
        raw=json.loads(rows[0]['items_json']);raw['ebit']=111
        conn.execute('UPDATE fundamental_financial_statement SET items_json=%s WHERE rowid=%s',(json.dumps(raw),rows[0]['rowid']));conn.commit()
    assert query(client).status_code==503
