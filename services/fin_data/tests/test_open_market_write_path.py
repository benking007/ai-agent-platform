"""Batched snapshot writes and the collector-side check, on a real SQLite store."""
from __future__ import annotations

from contextlib import closing
import importlib.util
from pathlib import Path

import pytest

from core.db_connection import get_connection
from core import open_market_products as store

_spec=importlib.util.spec_from_file_location('market_write_fixture',Path(__file__).with_name('test_open_market_products.py'))
_fixture=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_fixture)
source=_fixture.source


def _rows(n):
    return [{'ts_code':'00700.HK','trade_date':f'2026{1+i//28:02d}{1+i%28:02d}','total_mv':i} for i in range(n)]


class _CountingConnection:
    def __init__(self,conn,calls):
        self._conn=conn;self._calls=calls

    def cursor(self):
        cur=self._conn.cursor();calls=self._calls

        class Cursor:
            def execute(self,sql,params=None):
                if sql.startswith('INSERT INTO open_market_record'):calls['execute']+=1
                return cur.execute(sql,params)

            def executemany(self,sql,params):
                params=list(params)
                if sql.startswith('INSERT INTO open_market_record'):calls['executemany'].append(len(params))
                return cur.executemany(sql,params)

            def __getattr__(self,name):
                return getattr(cur,name)
        return Cursor()

    def __getattr__(self,name):
        return getattr(self._conn,name)


def test_records_are_written_in_batches_and_read_back_intact(source,monkeypatch):
    _,path=source
    calls={'execute':0,'executemany':[]}
    monkeypatch.setattr(store,'RECORD_INSERT_BATCH',3)
    monkeypatch.setattr(store,'get_connection',lambda:_CountingConnection(get_connection(db_path=path),calls))
    rows=_rows(7)
    identity=store.save_snapshot('hk_metrics','00700.HK','2026-01-01','2026-10-31',rows)
    assert calls=={'execute':0,'executemany':[3,3,1]}
    monkeypatch.setattr(store,'get_connection',lambda:get_connection(db_path=path))
    stored=store.snapshot('hk_metrics','00700.HK','2026-01-01','2026-10-31')
    assert sorted(stored,key=lambda r:r['total_mv'])==rows
    assert store.verify_written_snapshot(identity)==7


def test_failed_batch_rolls_back_the_whole_snapshot(source,monkeypatch):
    _,path=source
    monkeypatch.setattr(store,'RECORD_INSERT_BATCH',2)

    class FailingSecondBatch(_CountingConnection):
        def cursor(self):
            inner=super().cursor();calls=self._calls

            class Cursor:
                def executemany(self,sql,params):
                    if sql.startswith('INSERT INTO open_market_record') and len(calls['executemany'])==1:raise RuntimeError('connection lost')
                    return inner.executemany(sql,params)

                def __getattr__(self,name):
                    return getattr(inner,name)
            return Cursor()
    calls={'execute':0,'executemany':[]}
    monkeypatch.setattr(store,'get_connection',lambda:FailingSecondBatch(get_connection(db_path=path),calls))
    with pytest.raises(RuntimeError):
        store.save_snapshot('hk_metrics','00700.HK','2026-01-01','2026-10-31',_rows(5))
    assert calls['executemany']==[2]
    with closing(get_connection(db_path=path)) as conn:
        cur=conn.cursor();cur.execute('SELECT COUNT(*) AS n FROM open_market_record');assert cur.fetchone()['n']==0
        cur.execute('SELECT COUNT(*) AS n FROM open_market_snapshot');assert cur.fetchone()['n']==0


def test_written_snapshot_check_catches_count_and_sampled_hash_damage(source):
    _,path=source
    identity=store.save_snapshot('hk_metrics','00700.HK','2026-01-01','2026-10-31',_rows(4))
    with closing(get_connection(db_path=path)) as conn:
        cur=conn.cursor()
        cur.execute("SELECT record_key FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key LIMIT 1",(identity,))
        first=cur.fetchone()['record_key']
        conn.execute("UPDATE open_market_record SET payload=%s WHERE snapshot_id=%s AND record_key=%s",('{"x":1}',identity,first));conn.commit()
    with pytest.raises(store.ProductUnavailable,match='integrity'):
        store.verify_written_snapshot(identity)
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("DELETE FROM open_market_record WHERE snapshot_id=%s AND record_key=%s",(identity,first));conn.commit()
    with pytest.raises(store.ProductUnavailable,match='bounded'):
        store.verify_written_snapshot(identity)


def test_collect_market_does_not_read_back_record_payloads(source,monkeypatch):
    _,path=source
    import scripts.open_market_runtime as runtime
    import crawl.crawl_open_market_products as crawler
    monkeypatch.setattr(runtime,'get_connection',lambda:get_connection(db_path=path))
    monkeypatch.setattr(crawler,'collect',lambda dataset,subject,start,end,**_:store.save_snapshot(dataset,subject,start,end,_rows(6)))

    def full_read(*_args,**_kwargs):
        raise AssertionError('collector must not read back the whole window')
    monkeypatch.setattr(store,'snapshot',full_read)
    result=runtime.collect_market('hk_metrics','00700.HK','2016-11-01','2026-10-31')
    assert result['quality']['status']=='ready'
    assert result['quality']['row_count']==6


def test_collector_never_writes_main_table_datasets(source,monkeypatch):
    _,path=source
    import scripts.open_market_runtime as runtime
    import crawl.crawl_open_market_products as crawler
    monkeypatch.setattr(runtime,'get_connection',lambda:get_connection(db_path=path))

    def upstream(*_args,**_kwargs):
        raise AssertionError('main-table datasets have their own writer')
    monkeypatch.setattr(crawler,'collect',upstream)
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS core_trade_calendar(market TEXT,trade_date TEXT,is_trade_day INTEGER)")
        conn.execute("INSERT INTO core_trade_calendar VALUES('SH','2026-11-05',1),('SH','2026-11-06',1),('SH','2026-11-07',0)")
        conn.commit()
    local=[{'ts_code':'000001.SZ','trade_date':'2026-11-05','close':10}]
    monkeypatch.setattr(store,'canonical_dataset_rows',lambda *_a:local)
    result=runtime.collect_market('a_daily','000001.SZ','2026-11-05','2026-11-05')
    assert result['quality']['row_count']==1

    written=set()
    monkeypatch.setattr(store,'canonical_session_written',lambda _d,day:day in written)
    with pytest.raises(ValueError,match='not reached 2026-11-06'):
        runtime.collect_market('a_daily','000001.SZ','2026-11-05','2026-11-07')
    written.add('2026-11-06')
    result=runtime.collect_market('a_daily','000001.SZ','2026-11-05','2026-11-07')
    assert result['quality']['row_count']==1

    monkeypatch.setattr(store,'canonical_dataset_rows',lambda *_a:[])
    with closing(get_connection(db_path=path)) as conn:
        before=conn.execute('SELECT COUNT(*) AS n FROM open_market_snapshot').fetchone()['n']
    with pytest.raises(ValueError,match='not attested'):
        runtime.collect_market('hk_daily','00700.HK','2026-11-02','2026-11-06')
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_snapshot').fetchone()['n']==before


def test_etf_factor_keeps_the_upstream_path(source,monkeypatch):
    _,path=source
    import scripts.open_market_runtime as runtime
    import crawl.crawl_open_market_products as crawler
    monkeypatch.setattr(runtime,'get_connection',lambda:get_connection(db_path=path))
    calls=[]

    def upstream(dataset,subject,start,end,**kwargs):
        calls.append(kwargs)
        return store.save_snapshot(dataset,subject,start,end,[{'ts_code':'510300.SH','trade_date':'2026-11-05','adj_factor':1.0}])
    monkeypatch.setattr(crawler,'collect',upstream)
    monkeypatch.setattr(store,'canonical_dataset_rows',lambda *_a:[])
    monkeypatch.setattr(store,'snapshot',lambda *_a,**_k:[{'ts_code':'510300.SH','trade_date':'2026-11-05','adj_factor':1.0}])
    result=runtime.collect_market('etf_factor','510300.SH','2026-11-05','2026-11-05')
    assert calls==[{'metadata_only':False}]
    assert result['quality']['row_count']==1
