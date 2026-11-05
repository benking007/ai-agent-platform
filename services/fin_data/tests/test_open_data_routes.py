"""Strict source contracts with an isolated product store and no provider calls."""
from __future__ import annotations

from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection
from routes import open_data_routes as routes


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = str(tmp_path / 'source.db')
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript('''
        CREATE TABLE core_instruments(symbol TEXT,code TEXT,market TEXT,exchange TEXT,name TEXT,name_en TEXT,
          list_status TEXT,list_date TEXT,delist_date TEXT,currency TEXT,asset_type TEXT,list_board TEXT,
          instrument_type TEXT,governance_flag TEXT,is_index INTEGER);
        INSERT INTO core_instruments VALUES('000001.SZ','000001','SZ','SZSE','银行',NULL,'L','1991-04-03',NULL,
          'CNY','EQUITY','主板','equity','active',0);
        INSERT INTO core_instruments VALUES('000001.SH','000001','SH','SSE','指数',NULL,'L',NULL,NULL,
          'CNY','INDEX',NULL,'index','active',1);
        CREATE TABLE core_trade_calendar(market TEXT,trade_date TEXT,is_trade_day INTEGER,holiday_name TEXT);
        INSERT INTO core_trade_calendar VALUES('SH','2026-10-01',0,'国庆');
        INSERT INTO core_trade_calendar VALUES('SH','2026-10-02',0,'国庆');
        INSERT INTO core_trade_calendar VALUES('SH','2026-10-09',1,NULL);
        ''')
        conn.commit()
    monkeypatch.setattr(routes, 'get_connection', lambda: get_connection(db_path=path))
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as http:
        yield http


def test_master_uses_equity_identity_and_real_total(client):
    response = client.get('/api/open-data/v1/stock/basic-info', params={'stock_code': '000001'})
    assert response.status_code == 200
    assert response.json()['items'][0]['symbol'] == '000001.SZ'
    assert response.json()['total'] == 1
    second = client.get('/api/open-data/v1/stock/basic-info', params={'stock_code': '000001', 'page': 2})
    assert second.json()['items'] == []
    assert second.json()['total'] == 1


def test_master_rejects_index_and_unknown_identity(client):
    for code in ['000001.SH', '999999.SZ']:
        assert client.get('/api/open-data/v1/stock/basic-info', params={'stock_code': code}).status_code == 400
    assert client.get('/api/open-data/v1/stock/basic-info', params={'stock_code': "000001' OR 1=1"}).status_code == 422


def test_calendar_is_local_holiday_aware_and_paginated(client):
    result = client.get('/api/open-data/v1/calendar', params={'start_date': '2026-10-01',
                       'end_date': '2026-10-09', 'page': 2, 'page_size': 2}).json()
    assert result['total'] == 3
    assert [row['trade_date'] for row in result['items']] == ['2026-10-09']
    result = client.get('/api/open-data/v1/calendar', params={'start_date': '2026-10-01',
                       'end_date': '2026-10-01'}).json()
    assert result['items'][0]['is_trade_day'] == 0
    assert result['source'] == 'core_trade_calendar'


def test_invalid_windows_do_not_query(client, monkeypatch):
    def unavailable():
        pytest.fail('Invalid window queried database')
    monkeypatch.setattr(routes, 'get_connection', unavailable)
    assert client.get('/api/open-data/v1/calendar', params={'start_date': '2026-10-02',
                      'end_date': '2026-10-01'}).status_code == 400
    assert client.get('/api/open-data/v1/calendar', params={'start_date': '2000-01-01',
                      'end_date': '2026-10-01'}).status_code == 400


def test_market_series_checks_complete_window_before_paging(client, monkeypatch):
    from data_mirror import _read_source as reads
    rows = [{'ts_code': '000001.SZ', 'trade_date': '20261001', 'close': 10},
            {'ts_code': '000001.SZ', 'trade_date': '20261002', 'close': 11}]
    canonical_calls = []
    def canonical(source, **kwargs):
        canonical_calls.append((source, kwargs))
        return rows
    monkeypatch.setattr(reads, 'query_canonical_rows', canonical)
    monkeypatch.setattr(reads, 'query_mirror_rows', lambda *args, **kwargs: rows)
    for endpoint, source in [('daily', 'a_daily'), ('adj-factors', 'adj_factor'), ('daily-basic', 'a_daily_basic')]:
        monkeypatch.setattr(reads, 'compare_rows', lambda *args, **kwargs: {'missing_in_canonical': 0, 'value_diff': 0})
        result = client.get('/api/open-data/v1/stock/' + endpoint, params={'stock_code': '000001',
                            'start_date': '2026-10-01', 'end_date': '2026-10-02', 'page': 2, 'page_size': 1})
        assert result.status_code == 200
        assert result.json()['total'] == 2
        assert result.json()['items'] == [rows[1]]
        assert canonical_calls[-1][0] == source
        assert canonical_calls[-1][1]['limit'] is None
        assert canonical_calls[-1][1]['ts_code'] == '000001.SZ'


def test_market_missing_latest_session_is_503_not_mirror_fallback(client, monkeypatch):
    from data_mirror import _read_source as reads
    monkeypatch.setattr(reads, 'query_canonical_rows', lambda *args, **kwargs: [])
    monkeypatch.setattr(reads, 'query_mirror_rows', lambda *args, **kwargs: [{'close': 10}])
    monkeypatch.setattr(reads, 'compare_rows', lambda *args, **kwargs: {'missing_in_canonical': 1, 'value_diff': 0})
    result = client.get('/api/open-data/v1/stock/daily', params={'stock_code': '000001.SZ',
                        'start_date': '2026-10-01', 'end_date': '2026-10-02'})
    assert result.status_code == 503
    assert result.json()['error'] == 'product_window_incomplete'


def test_query_failure_is_sanitized(client, monkeypatch):
    def failure():
        raise RuntimeError('mysql://private-host/secret-password')
    monkeypatch.setattr(routes, 'get_connection', failure)
    result = client.get('/api/open-data/v1/stock/basic-info', params={'stock_code': '000001'})
    assert result.status_code == 503
    assert 'private-host' not in result.text


def test_stock_batch_and_listing_status_use_same_count_filter(client):
    data = client.get('/api/open-data/v1/stock/basic-info', params={'stock_codes': '000001.SZ,000001'}).json()
    assert data['total'] == 1
    assert data['items'][0]['symbol'] == '000001.SZ'
    assert client.get('/api/open-data/v1/stock/basic-info', params={'list_status': 'D'}).json()['total'] == 0
    assert client.get('/api/open-data/v1/stock/basic-info', params={'stock_code': '000001',
                      'stock_codes': '000001'}).status_code == 400
