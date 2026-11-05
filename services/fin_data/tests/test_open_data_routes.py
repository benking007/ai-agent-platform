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
        INSERT INTO core_instruments VALUES('000300.SH','000300','SH','SSE','沪深300',NULL,'L',NULL,NULL,
          'CNY','INDEX',NULL,'index','active',1);
        INSERT INTO core_instruments VALUES('00700.HK','00700','HK','HKEX','腾讯控股','TENCENT','L','2004-06-16',NULL,
          'HKD','EQUITY','主板','equity','active',0);
        INSERT INTO core_instruments VALUES('02800.HK','02800','HK','HKEX','盈富基金',NULL,'L',NULL,NULL,
          'HKD','ETF',NULL,'etf','active',0);
        INSERT INTO core_instruments VALUES('99999.HK','99999','HK','HKEX','未治理',NULL,'L',NULL,NULL,
          'HKD','EQUITY',NULL,'equity','quarantine',0);
        INSERT INTO core_instruments VALUES('900001.SH','900001','SH','SSE','B股',NULL,'L',NULL,NULL,
          'USD','EQUITY',NULL,'equity','active',0);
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
        http.product_database = path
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


def test_master_domains_keep_indexes_hk_etfs_and_bshares_separate(client):
    hk = client.get('/api/open-data/v1/hk-stock/basic-info', params={'stock_codes': '00700,00700.HK'}).json()
    assert hk['total'] == 1
    assert hk['items'][0]['symbol'] == '00700.HK'
    assert hk['items'][0]['name_en'] == 'TENCENT'
    assert hk['source'] == 'core_instruments'
    for code in ['02800', '99999', '00001', "00700' OR 1=1"]:
        assert client.get('/api/open-data/v1/hk-stock/basic-info', params={'stock_codes': code}).status_code == 400
    index = client.get('/api/open-data/v1/index/basic-info', params={'index_codes': '000001,000300',
                                                                    'page': 2, 'page_size': 1}).json()
    assert index['total'] == 2 and index['items'][0]['symbol'] == '000300.SH'
    assert client.get('/api/open-data/v1/index/basic-info', params={'index_codes': '000001.SZ'}).status_code == 400
    assert client.get('/api/open-data/v1/stock/basic-info', params={'stock_code': '900001.SH'}).status_code == 400
    all_stocks = client.get('/api/open-data/v1/stock/basic-info').json()
    assert all_stocks['total'] == 1 and all_stocks['items'][0]['code'] == '000001'


@pytest.fixture
def adjusted_source(monkeypatch):
    from data_mirror import _read_source as reads
    prices = [{'ts_code': '000001.SZ', 'trade_date': '20261001', 'open': 10, 'high': 12,
               'low': 9, 'close': 11, 'pre_close': 9.5, 'vol': 123, 'amount': 456},
              {'ts_code': '000001.SZ', 'trade_date': '20261002', 'open': 6, 'high': 7,
               'low': 5, 'close': 6.5, 'pre_close': 5.5, 'vol': 12, 'amount': 45}]
    factors = [{'ts_code': '000001.SZ', 'trade_date': '20261001', 'adj_factor': 1},
               {'ts_code': '000001.SZ', 'trade_date': '20261002', 'adj_factor': 2}]
    rows = {'a_daily': prices, 'adj_factor': factors}
    calls = []
    def query(source, **kwargs):
        calls.append((source, kwargs))
        assert kwargs['limit'] is None and kwargs['descending'] is False
        return [dict(row) for row in rows[source]]
    monkeypatch.setattr(reads, 'query_canonical_rows', query)
    monkeypatch.setattr(reads, 'query_mirror_rows', query)
    return rows, calls


def test_adjustment_anchor_is_global_not_page_local_and_volume_is_unadjusted(client, adjusted_source):
    params = {'stock_code': '000001', 'start_date': '2026-10-01', 'end_date': '2026-10-02', 'page_size': 1}
    first = client.get('/api/open-data/v1/stock/adjusted-daily', params=params).json()
    second = client.get('/api/open-data/v1/stock/adjusted-daily', params={**params, 'page': 2}).json()
    assert first['total'] == second['total'] == 2
    assert first['anchor_date'] == second['anchor_date'] == '20261002'
    assert first['items'][0]['close'] == 5.5
    assert second['items'][0]['close'] == 6.5
    assert first['items'][0]['vol'] == 123 and first['items'][0]['amount'] == 456
    assert 'pre_close' not in first['items'][0]
    assert first['units']['prices'] == 'CNY_qfq_end_date'
    assert all(call[1]['ts_code'] == '000001.SZ' for call in adjusted_source[1])


@pytest.mark.parametrize('invalid_factor', [None, 0, -1, True, float('nan'), float('inf'), 1e308])
def test_adjustment_refuses_missing_or_invalid_factor(client, adjusted_source, invalid_factor):
    adjusted_source[0]['adj_factor'][0]['adj_factor'] = invalid_factor
    result = client.get('/api/open-data/v1/stock/adjusted-daily', params={'stock_code': '000001',
                        'start_date': '2026-10-01', 'end_date': '2026-10-02'})
    assert result.status_code == 503
    assert result.json()['error'] == 'product_window_incomplete'


def test_adjustment_verifies_historical_rows_even_when_page_only_contains_last_day(client, adjusted_source, monkeypatch):
    from data_mirror import _read_source as reads
    def mirror(source, **kwargs):
        rows = [dict(row) for row in adjusted_source[0][source]]
        if source == 'a_daily':
            rows[0]['close'] = 999
        return rows
    monkeypatch.setattr(reads, 'query_mirror_rows', mirror)
    result = client.get('/api/open-data/v1/stock/adjusted-daily', params={'stock_code': '000001',
                        'start_date': '2026-10-01', 'end_date': '2026-10-02', 'page': 2, 'page_size': 1})
    assert result.status_code == 503
    assert result.json()['error'] == 'product_window_incomplete'


def test_latest_valuation_is_stored_snapshot_and_requires_a_verified_metric(client, monkeypatch):
    from data_mirror import _read_source as reads
    rows = [{'ts_code': '000001.SZ', 'trade_date': '20261030', 'pe_ttm': -2.5, 'ps_ttm': 1.3, 'pb': 0.5}]
    def query(source, **kwargs):
        assert source == 'a_daily_basic' and kwargs['limit'] == 1 and kwargs['descending'] is True
        return rows
    monkeypatch.setattr(reads, 'query_canonical_rows', query)
    monkeypatch.setattr(reads, 'query_mirror_rows', query)
    response = client.get('/api/open-data/v1/stock/valuation', params={'stock_code': '000001'})
    assert response.status_code == 200
    assert response.json()['as_of'] == '20261030'
    assert response.json()['items'][0]['pe_ttm'] == -2.5
    rows[0].update(pe_ttm=None, ps_ttm=None, pb=None)
    assert client.get('/api/open-data/v1/stock/valuation', params={'stock_code': '000001'}).status_code == 503


def test_adjusted_daily_reads_actual_canonical_and_mirror_sql_without_a_writer(client, monkeypatch):
    from data_mirror import _read_source as reads
    from data_mirror._schema import MIRROR_A_DAILY_DDL, MIRROR_ADJ_FACTOR_DDL
    with closing(get_connection(db_path=client.product_database)) as conn:
        conn.executescript('''
        ALTER TABLE core_instruments ADD COLUMN id INTEGER;
        UPDATE core_instruments SET id=rowid;
        CREATE TABLE market_daily_kline(instrument_id INTEGER,trade_date TEXT,
          open REAL,high REAL,low REAL,close REAL,pre_close REAL,change REAL,pct_chg REAL,vol REAL,amount REAL);
        CREATE TABLE market_adj_factor(instrument_id INTEGER,trade_date TEXT,adj_factor REAL);
        INSERT INTO market_daily_kline VALUES(1,'2026-10-01',10,12,9,11,9.5,1.5,15.8,123,456);
        INSERT INTO market_daily_kline VALUES(1,'2026-10-02',6,7,5,6.5,5.5,1,18.2,12,45);
        INSERT INTO market_adj_factor VALUES(1,'2026-10-01',1);
        INSERT INTO market_adj_factor VALUES(1,'2026-10-02',2);
        ''')
        conn.executescript(MIRROR_A_DAILY_DDL + MIRROR_ADJ_FACTOR_DDL)
        conn.execute('INSERT INTO mirror_a_daily(ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount) '
                     'VALUES(%s,%s,10,12,9,11,9.5,1.5,15.8,123,456)', ('000001.SZ', '20261001'))
        conn.execute('INSERT INTO mirror_a_daily(ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount) '
                     'VALUES(%s,%s,6,7,5,6.5,5.5,1,18.2,12,45)', ('000001.SZ', '20261002'))
        conn.execute('INSERT INTO mirror_adj_factor(ts_code,trade_date,adj_factor) VALUES(%s,%s,1)', ('000001.SZ', '20261001'))
        conn.execute('INSERT INTO mirror_adj_factor(ts_code,trade_date,adj_factor) VALUES(%s,%s,2)', ('000001.SZ', '20261002'))
        conn.commit()
    monkeypatch.setattr(reads, 'get_connection', lambda: get_connection(db_path=client.product_database))
    response = client.get('/api/open-data/v1/stock/adjusted-daily', params={'stock_code': '000001',
                          'start_date': '2026-10-01', 'end_date': '2026-10-02', 'page_size': 1})
    assert response.status_code == 200, response.text
    assert response.json()['items'][0]['close'] == 5.5
    assert response.json()['total'] == 2
    with closing(get_connection(db_path=client.product_database)) as conn:
        tables = {row['name'] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert 'shadow_read_audit' not in tables  # No audit/collector side effect on a public data request.
        conn.execute("UPDATE mirror_a_daily SET close=999 WHERE trade_date='20261001'")
        conn.commit()
    response = client.get('/api/open-data/v1/stock/adjusted-daily', params={'stock_code': '000001',
                          'start_date': '2026-10-01', 'end_date': '2026-10-02', 'page': 2, 'page_size': 1})
    assert response.status_code == 503  # Historical inconsistency cannot hide behind last-page pagination.
