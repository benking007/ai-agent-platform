"""Real Tushare observations round-trip through the independent local mirror."""
from __future__ import annotations
import json
from pathlib import Path
import sqlite3
import pytest
from open_products import cb_cache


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
    conn=Connection();cb_cache.initialize(conn)
    fixture=json.loads((Path(__file__).parent/'fixtures/open-cb-observations-20261105.json').read_text())
    for kind,api in (('basic','cb_basic'),('daily','cb_daily'),('coupons','cb_rate'),('ratings','cb_rating')):
        cb_cache.publish(conn,kind,'110059.SH','2025-01-02' if kind=='daily' else None,'2025-01-03' if kind=='daily' else None,fixture[api])
    yield conn
    conn.raw.close()


def test_basic_currency_and_security_identity(database):
    data=cb_cache.read(database,'basic',['110059'])['items'][0]
    assert data['cbCode']=='110059' and data['stockCode']=='600000'
    assert data['issueSize']==50000 # 500亿元 => 50,000百万元
    assert data['parValue']==100 and data['exchange']=='S'
    assert 'cbType' not in data # CB/EB alone doesn't prove ordinary vs detached CB


def test_daily_window_pagination_and_amount_units(database):
    result=cb_cache.read(database,'daily',['110059'],'2025-01-02','2025-01-03',page=2,page_size=1)
    assert result['total']==2 and len(result['items'])==1
    row=result['items'][0]
    assert row['tradeDate']=='2025-01-03'
    assert row['amount']==294929530 # provider 29,492.953万元
    assert row['closePrice']==109.096
    assert 'volume' not in row # reference unit is unresolved
    with pytest.raises(LookupError):cb_cache.read(database,'daily',['110059'],'2024-01-01','2025-01-03')
    with pytest.raises(LookupError):cb_cache.read(database,'daily',['110059.SZ'],'2025-01-02','2025-01-03')


def test_explicit_coupon_fields_and_rating_agency(database):
    coupons=cb_cache.read(database,'coupons',['110059'])
    assert coupons['total']==6
    assert {row['couponRate'] for row in coupons['items']}=={.2,.8,1.5,2.1,3.2,4.0}
    assert all(row['paymentFrequency']==1 for row in coupons['items'])
    ratings=cb_cache.read(database,'ratings',['110059'])
    assert ratings['total']==8
    assert ratings['items'][0]['agencyName']=='上海新世纪资信评估投资服务有限公司'
    assert ratings['items'][0]['rating']=='AAA'


def test_checksum_and_failed_batch_do_not_publish_partial_data(database):
    count=database.raw.execute('SELECT COUNT(*) FROM open_cb_batch').fetchone()[0]
    with pytest.raises(ValueError):cb_cache.publish(database,'daily','110059.SH','2025-01-02','2025-01-03',[{'ts_code':'000001.SZ','trade_date':'20250102'}])
    assert database.raw.execute('SELECT COUNT(*) FROM open_cb_batch').fetchone()[0]==count
    database.raw.execute("UPDATE open_cb_row SET payload_json='{}'")
    with pytest.raises(ValueError,match='checksum'):cb_cache.read(database,'basic',['110059'])


def test_missing_cached_rows_do_not_become_successful_empty_results(database):
    database.raw.execute("DELETE FROM open_cb_row WHERE batch_id IN (SELECT batch_id FROM open_cb_batch WHERE source_api='cb_rate')")
    with pytest.raises(ValueError,match='incomplete'):
        cb_cache.read(database,'coupons',['110059'])
