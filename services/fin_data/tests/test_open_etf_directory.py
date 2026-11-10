"""A real denominator needs full official source bytes AND every governed listed role."""
from contextlib import closing
import hashlib
import json
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core.db_connection import get_connection
from routes import open_etf_directory_routes as r


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = str(tmp_path/'etfs.db')
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript('''CREATE TABLE open_base_snapshot(batch_id TEXT,dataset TEXT,scope_key TEXT,
        observed_at REAL,valid_until REAL,row_count INTEGER,payload_json TEXT,payload_hash TEXT);
        CREATE TABLE core_instruments(symbol TEXT,code TEXT,name TEXT,market TEXT,asset_type TEXT,
        governance_flag TEXT,currency TEXT,is_index INTEGER);
        INSERT INTO core_instruments VALUES('510300.SH','510300','actualETF','SH','ETF','active','CNY',0);
        INSERT INTO core_instruments VALUES('158008.SZ','158008','explicitExchangeETF','SZ','ETF','active','CNY',0);''')
        conn.commit()
    monkeypatch.setattr(r,'get_connection',lambda:get_connection(db_path=path))
    app=FastAPI();app.include_router(r.router)
    return path,TestClient(app)


def publish(path,rows,stamp=None,ttl=3600):
    stamp=time.time() if stamp is None else stamp
    raw=json.dumps(rows,ensure_ascii=False)
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('INSERT INTO open_base_snapshot VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                     ('a'*32,'etf_basic','CN',stamp,stamp+ttl,len(rows),raw,hashlib.sha256(raw.encode()).hexdigest()))
        conn.commit()


def test_exact_complete_official_directory_resolves_only_explicit_exchange_alias(db):
    path,c=db
    publish(path,[{'ts_code':'510300.SH','list_status':'L','exchange':'SH'},
                  {'ts_code':'158008.OF','list_status':'L','exchange':'SZ'},
                  {'ts_code':'000001.OF','list_status':'D'}])
    body=c.get('/api/open-data/v1/etf-directory').json()
    assert body['listed_count']==2 and body['source_row_count']==3 and body['complete'] is True
    assert [row['symbol'] for row in body['items']]==['158008.SZ','510300.SH']
    assert c.get('/api/open-data/v1/etf-directory?invent=1').status_code==400


def test_existing_governed_sql_rows_are_not_a_complete_directory(db):
    _,c=db
    assert c.get('/api/open-data/v1/etf-directory').status_code==503


def test_missing_one_real_role_never_silently_shrinks_the_denominator(db):
    path,c=db
    publish(path,[{'ts_code':'510300.SH','list_status':'L'},{'ts_code':'159999.SZ','list_status':'L'}])
    assert c.get('/api/open-data/v1/etf-directory').status_code==503


def test_newest_directory_wins_past_ttl_and_never_revives_old_roster(db):
    path,c=db;now=time.time()
    publish(path,[{'ts_code':'510300.SH','list_status':'L'}],now-100,3600)
    publish(path,[{'ts_code':'158008.OF','exchange':'SZ','list_status':'L'}],now-20,1)
    response=c.get('/api/open-data/v1/etf-directory')
    assert response.status_code==200,response.text
    assert '158008' in response.text and '510300' not in response.text


def test_alias_without_exchange_and_changed_payload_are_not_blessed(db):
    path,c=db
    publish(path,[{'ts_code':'158008.OF','list_status':'L'}])
    assert c.get('/api/open-data/v1/etf-directory').status_code==503
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("UPDATE open_base_snapshot SET payload_json='[]'");conn.commit()
    assert c.get('/api/open-data/v1/etf-directory').status_code==503


def test_exact_equal_explicit_exchange_aliases_are_one_role_conflicts_are_not(db):
    path,c=db
    original={'ts_code':'158008.OF','list_status':'L','exchange':'SZ','setup_date':'20260819'}
    publish(path,[original,{**original,'ts_code':'158008.SZ'}])
    body=c.get('/api/open-data/v1/etf-directory').json()
    assert body['listed_count']==1 and body['source_row_count']==2
    assert body['items'][0]['found_date']=='2026-08-19'
    publish(path,[original,{**original,'ts_code':'158008.SZ','setup_date':'20260820'}])
    assert c.get('/api/open-data/v1/etf-directory').status_code==503
