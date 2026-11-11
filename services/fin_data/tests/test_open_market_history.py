"""Pruning never drops the only copy of a date; reads span several snapshots."""
from __future__ import annotations

from contextlib import closing
import importlib.util
from pathlib import Path

import pytest

from core.db_connection import get_connection
from core import open_market_products as store

_spec=importlib.util.spec_from_file_location('market_history_fixture',Path(__file__).with_name('test_open_market_products.py'))
_fixture=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_fixture)
source=_fixture.source

OLD='2026-01-01T00:00:00+00:00'


def _save(dataset,subject,start,end,rows,captured):
    return store.save_snapshot(dataset,subject,start,end,rows,captured_at=captured)


def _headers(path,dataset):
    with closing(get_connection(db_path=path)) as conn:
        return [dict(r) for r in conn.execute(
            'SELECT snapshot_id,start_date,end_date,row_count FROM open_market_snapshot WHERE dataset=%s ORDER BY start_date',(dataset,)).fetchall()]


def test_daily_market_snapshots_keep_every_day(source):
    _,path=source
    for day,stamp in (('2026-11-02','2026-11-02T10:00:00+00:00'),('2026-11-03','2026-11-03T10:00:00+00:00'),('2026-11-04','2026-11-04T10:00:00+00:00')):
        _save('market_moneyflow','*',day,day,[{'ts_code':'000001.SZ','trade_date':day.replace('-',''),'net_mf_amount':1}],stamp)
    store.prune_snapshots(max_age_hours=0,keep_latest=1)
    assert [h['start_date'] for h in _headers(path,'market_moneyflow')]==['2026-11-02','2026-11-03','2026-11-04']
    assert store.snapshot('market_moneyflow','*','2026-11-02','2026-11-02')[0]['trade_date']=='20261102'


def test_same_day_recollection_replaces_the_older_version(source):
    _,path=source
    _save('market_moneyflow','*','2026-11-02','2026-11-02',[{'ts_code':'000001.SZ','trade_date':'20261102','net_mf_amount':1}],'2026-11-02T10:00:00+00:00')
    _save('market_moneyflow','*','2026-11-02','2026-11-02',[{'ts_code':'000001.SZ','trade_date':'20261102','net_mf_amount':2}],'2026-11-02T12:00:00+00:00')
    store.prune_snapshots(max_age_hours=0,keep_latest=1)
    assert len(_headers(path,'market_moneyflow'))==2
    assert store.snapshot('market_moneyflow','*','2026-11-02','2026-11-02')[0]['net_mf_amount']==2


def test_rolling_window_moves_old_dates_into_one_archive(source):
    _,path=source
    row=lambda day,value:{'ts_code':'000001.SZ','trade_date':day,'price':value}
    _save('stock_block','000001.SZ','2026-01-01','2026-06-30',[row('20260105',1),row('20260610',1)],'2026-07-01T00:00:00+00:00')
    _save('stock_block','000001.SZ','2026-02-01','2026-07-31',[row('20260610',2),row('20260715',2)],'2026-08-01T00:00:00+00:00')
    store.prune_snapshots(max_age_hours=0,keep_latest=1)
    headers=_headers(path,'stock_block')
    assert [(h['start_date'],h['end_date'],h['row_count']) for h in headers]==[('2026-01-01','2026-06-30',2),('2026-02-01','2026-07-31',2)]

    rows=store.snapshot('stock_block','000001.SZ','2026-01-01','2026-07-31')
    assert sorted((r['trade_date'],r['price']) for r in rows)==[('20260105',1),('20260610',2),('20260715',2)]

    _save('stock_block','000001.SZ','2026-03-01','2026-08-31',[row('20260715',3)],'2026-09-01T00:00:00+00:00')
    store.prune_snapshots(max_age_hours=0,keep_latest=1)
    headers=_headers(path,'stock_block')
    assert [(h['start_date'],h['end_date']) for h in headers]==[('2026-01-01','2026-06-30'),('2026-02-01','2026-07-31'),('2026-03-01','2026-08-31')]
    rows=store.snapshot('stock_block','000001.SZ','2026-01-01','2026-08-31')
    assert sorted((r['trade_date'],r['price']) for r in rows)==[('20260105',1),('20260715',3)]


def test_history_with_a_hole_is_not_answered(source):
    _,_=source
    _save('stock_block','000001.SZ','2026-01-01','2026-01-31',[{'ts_code':'000001.SZ','trade_date':'20260105'}],OLD)
    _save('stock_block','000001.SZ','2026-03-01','2026-03-31',[{'ts_code':'000001.SZ','trade_date':'20260305'}],'2026-04-01T00:00:00+00:00')
    with pytest.raises(store.ProductUnavailable):
        store.snapshot('stock_block','000001.SZ','2026-01-01','2026-03-31')
    assert len(store.snapshot('stock_block','000001.SZ','2026-03-01','2026-03-31'))==1


def test_current_state_datasets_keep_only_the_newest_version(source):
    _,path=source
    _save('stock_industry','000001.SZ','2020-01-01','2026-10-31',[{'ts_code':'000001.SZ','l1_name':'银行'}],OLD)
    _save('stock_industry','000001.SZ','2020-01-01','2026-11-01',[{'ts_code':'000001.SZ','l1_name':'金融'}],'2026-11-01T00:00:00+00:00')
    store.prune_snapshots(max_age_hours=0,keep_latest=1)
    assert len(_headers(path,'stock_industry'))==2


def _bar(day, close):
    return {'ts_code':'000001.SZ','trade_date':day,'open':close,'high':close,'low':close,'close':close,'pre_close':close,'vol':1,'amount':close}


def test_empty_watermark_does_not_hide_older_json(source,monkeypatch):
    _,_=source
    monkeypatch.setattr(store,'canonical_dataset_rows',lambda *args,**kwargs:[])
    store.save_snapshot('a_daily','000001.SZ','2026-11-10','2026-11-10',[_bar('20261110',1)],captured_at='2026-11-10T10:00:00+00:00')
    store.save_snapshot('a_daily','000001.SZ','2026-11-01','2026-11-11',[_bar('20261111',2)],captured_at='2026-11-11T10:00:00+00:00',metadata_only=True)
    assert store.snapshot('a_daily','000001.SZ','2026-11-10','2026-11-10')[0]['close']==1
    with pytest.raises(store.ProductUnavailable):
        store.snapshot('a_daily','000001.SZ','2026-11-11','2026-11-11')


def test_empty_or_gapped_window_does_not_hide_older_market_daily(source):
    _,_=source
    day={'ts_code':'000001.SZ','trade_date':'20261111','open':10,'high':11,'low':9,'close':10,'pre_close':9,'vol':1,'amount':1}
    store.save_snapshot('market_daily','*','2026-11-11','2026-11-11',[day],captured_at='2026-11-11T10:00:00+00:00')
    store.save_snapshot('market_daily','*','2026-11-01','2026-11-11',[],captured_at='2026-11-11T16:00:00+00:00')
    assert store.snapshot('market_daily','*','2026-11-11','2026-11-11')[0]['close']==10
    with pytest.raises(store.ProductUnavailable):
        store.snapshot('market_daily','*','2026-11-12','2026-11-12')


def test_gapped_watermark_does_not_hide_older_json(source,monkeypatch):
    _,_=source
    store.save_snapshot('a_daily','000001.SZ','2026-11-11','2026-11-11',[_bar('20261111',10)],captured_at='2026-11-11T10:00:00+00:00')
    store.save_snapshot('a_daily','000001.SZ','2026-11-10','2026-11-11',[_bar('20261110',8),_bar('20261111',1)],captured_at='2026-11-11T18:00:00+00:00',metadata_only=True)
    monkeypatch.setattr(store,'canonical_dataset_rows',lambda *args,**kwargs:[_bar('20261110',8)])
    found=[row for row in store.snapshot('a_daily','000001.SZ','2026-11-11','2026-11-11') if store.iso(row['trade_date'])=='2026-11-11']
    assert found and found[0]['close']==10


def test_watermark_canonical_rows_still_replace_older_json(source,monkeypatch):
    _,_=source
    store.save_snapshot('a_daily','000001.SZ','2026-11-10','2026-11-10',[_bar('20261110',1)],captured_at='2026-11-10T10:00:00+00:00')
    store.save_snapshot('a_daily','000001.SZ','2026-11-10','2026-11-10',[_bar('20261110',9)],captured_at='2026-11-11T10:00:00+00:00',metadata_only=True)
    monkeypatch.setattr(store,'canonical_dataset_rows',lambda *args,**kwargs:[_bar('20261110',9)])
    assert store.snapshot('a_daily','000001.SZ','2026-11-10','2026-11-10')[0]['close']==9


def test_main_table_watermarks_archive_without_rows(source,monkeypatch):
    _,path=source
    main={'20260105':1,'20260610':2,'20260715':3}

    def rows(_dataset,_subject,start,end):
        return [{'ts_code':'000001.SZ','trade_date':d,'close':v} for d,v in main.items() if store.iso(start)<=store.iso(d)<=store.iso(end)]
    monkeypatch.setattr(store,'canonical_dataset_rows',rows)
    store.save_snapshot('a_daily','000001.SZ','2026-01-01','2026-06-30',rows('','','2026-01-01','2026-06-30'),captured_at=OLD,metadata_only=True)
    store.save_snapshot('a_daily','000001.SZ','2026-02-01','2026-07-31',rows('','','2026-02-01','2026-07-31'),captured_at='2026-08-01T00:00:00+00:00',metadata_only=True)
    store.prune_snapshots(max_age_hours=0,keep_latest=1)
    assert [(h['start_date'],h['end_date']) for h in _headers(path,'a_daily')]==[('2026-01-01','2026-06-30'),('2026-02-01','2026-07-31')]
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_record').fetchone()['n']==0
    assert sorted(r['trade_date'] for r in store.snapshot('a_daily','000001.SZ','2026-01-01','2026-07-31'))==['20260105','20260610','20260715']
