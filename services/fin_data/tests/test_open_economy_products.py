"""Real provider-column fixtures and independent local-cache quality checks."""
from __future__ import annotations
import json
from pathlib import Path
import sqlite3
import pytest
from open_products import tushare_macro_cache as cache
from routes.open_economy_routes import read_rows
from routes.open_text_product_routes import query_rows


class Cursor:
    def __init__(self,raw):self.raw=raw
    def execute(self,sql,args=()):self.raw.execute(sql.replace('%s','?'),args);return self
    def fetchone(self):
        row=self.raw.fetchone();return dict(row) if row is not None else None
    def fetchall(self):return [dict(row) for row in self.raw.fetchall()]


class Connection:
    def __init__(self):self.raw=sqlite3.connect(':memory:');self.raw.row_factory=sqlite3.Row
    def cursor(self):return Cursor(self.raw.cursor())
    def commit(self):self.raw.commit()
    def rollback(self):self.raw.rollback()


@pytest.fixture
def database():
    conn=Connection();cache.initialize(conn)
    yield conn
    conn.raw.close()


def observed():return json.loads((Path(__file__).parent/'fixtures/open-macro-observations-20261105.json').read_text())


def test_real_pmi_cache_keeps_manufacturing_distinct_from_construction(database):
    # Live response returns both series at once: 49.3 != 48.0.
    cache.publish(database,'pmi','202609','202610',observed()['pmi'])
    rows=read_rows(database,'pmi','2026-10-01','2026-10-31',['110166523','110166522','110166521'])
    by_code={row['indicatorCode']:row['dataValue'] for row in rows}
    assert by_code=={110166523:49.3,110166522:49.8,110166521:49.4}
    assert all(row['endDate']=='2026-10-31' for row in rows)


def test_real_macro_units_and_period_end_are_preserved(database):
    fixture=observed()
    for kind in ('money','cpi','ppi'):cache.publish(database,kind,'202609','202610',fixture[kind])
    money=read_rows(database,'money','2026-09-01','2026-10-31',[])[0]
    assert money['m2']==3596289.7 # 亿元, never silently multiplied into yuan
    assert money['m1YoyPct']==3.2
    assert money['m0QoqPct']==1.25
    assert money['date']=='2026-09-30'
    cpi=read_rows(database,'cpi','2026-09-01','2026-10-31',[])[0]
    assert cpi['currentMonthData']==100.9 and cpi['yoy']==.9
    assert 'cumulativeData' not in cpi
    ppi=read_rows(database,'ppi','2026-09-01','2026-10-31',[])[0]
    assert ppi['accuYoy']==2.3 and ppi['mom']==1.2


def test_cache_checksum_and_absent_pmi_window_fail_closed(database):
    with pytest.raises(LookupError):read_rows(database,'pmi','2026-09-01','2026-10-31',[])
    cache.publish(database,'pmi','202609','202610',observed()['pmi'])
    database.raw.execute("UPDATE open_tushare_monthly SET payload_json='{}'")
    with pytest.raises(ValueError,match='checksum'):cache.read(database,'pmi','2026-09-01','2026-10-31',[])


def test_query_reads_cache_without_writing(database):
    cache.publish(database,'pmi','202609','202610',observed()['pmi'])
    database.raw.commit();statements=[];database.raw.set_trace_callback(statements.append)
    cache.read(database,'pmi','2026-09-01','2026-10-31',[])
    assert statements and all(sql.lstrip().startswith('SELECT') for sql in statements)


def test_new_complete_snapshot_never_resurrects_old_rows(database):
    cache.publish(database,'pmi','202609','202610',observed()['pmi'])
    cache.publish(database,'pmi','202609','202610',[])
    assert cache.read(database,'pmi','2026-09-01','2026-10-31',[])==[]


def test_incomplete_batch_and_wrong_observation_window_are_rejected(database):
    with pytest.raises(ValueError,match='outside'):
        cache.publish(database,'pmi','202609','202609',observed()['pmi'])
    cache.publish(database,'pmi','202609','202610',observed()['pmi'])
    database.raw.execute('DELETE FROM open_tushare_monthly')
    with pytest.raises(ValueError,match='incomplete'):
        cache.read(database,'pmi','2026-09-01','2026-10-31',[])


def test_native_news_literal_filter_and_unproven_empty_window(database):
    database.raw.execute('CREATE TABLE text_news_flash(id INTEGER,title TEXT,summary TEXT,create_time TEXT)')
    database.raw.execute("INSERT INTO text_news_flash VALUES(1,'收益100%_测试','公开摘要','2026-11-05 10:00:00')")
    result=query_rows(database,'news',start='2026-11-05',end='2026-11-05 23:59:59',title='%_')
    assert result['total']==1 and result['items'][0]['title']=='收益100%_测试'
    with pytest.raises(LookupError):query_rows(database,'news',start='2026-11-05',end='2026-11-05 23:59:59',title="' OR 1=1 --")


def test_text_security_exchange_is_exact_and_bare_alias_must_be_unique(database):
    database.raw.execute('CREATE TABLE core_instruments(id INTEGER,code TEXT,symbol TEXT,instrument_type TEXT,market TEXT,currency TEXT,is_index INTEGER,governance_flag TEXT)')
    database.raw.execute("INSERT INTO core_instruments VALUES(1,'600570','600570.SH','equity','SH','CNY',0,'active')")
    database.raw.execute('CREATE TABLE text_announcement(id INTEGER,instrument_id INTEGER,ann_id TEXT,title TEXT,publish_date TEXT,url TEXT)')
    database.raw.execute("INSERT INTO text_announcement VALUES(1,1,'fixture','公告','2026-11-05','finalpage/example.pdf')")
    query=dict(start='2026-11-05',end='2026-11-05 23:59:59')
    result=query_rows(database,'announcements',stock_code='600570.SH',**query)
    assert result['security']==dict(code='600570',symbol='600570.SH')
    assert result['items'][0]['stockCode']=='600570'
    with pytest.raises(LookupError):query_rows(database,'announcements',stock_code='600570.SZ',**query)
    database.raw.execute("INSERT INTO core_instruments VALUES(2,'600570','600570.SZ','equity','SZ','CNY',0,'active')")
    with pytest.raises(LookupError):query_rows(database,'announcements',stock_code='600570',**query)
