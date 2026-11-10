"""Exchange-fund facts and deterministic indicators, with no provider access."""
from contextlib import closing
from datetime import date, datetime, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core.db_connection import get_connection
from routes import open_fund_market_routes as r
from routes._fund_ta import calculate


def bars(count=320):
    return [{'ts_code': '510300.SH', 'trade_date': (date(2025, 1, 1)+timedelta(days=i)).strftime('%Y%m%d'),
             'open': 10+i*.01, 'close': 10+i*.01, 'high': 11+i*.01, 'low': 9+i*.01,
             'pre_close': 9.99+i*.01, 'vol': '100.0001', 'amount': '500.0001'} for i in range(count)]


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = str(tmp_path/'fund-market.db')
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript('''CREATE TABLE core_instruments(id INTEGER,symbol TEXT,code TEXT,name TEXT,
        asset_type TEXT,is_index INTEGER,governance_flag TEXT,currency TEXT,market TEXT);
        INSERT INTO core_instruments VALUES(1,'510300.SH','510300','ETF沪深300','ETF',0,'active','CNY','SH');
        INSERT INTO core_instruments VALUES(2,'159919.SZ','159919','ETF深市','ETF',0,'active','CNY','SZ');
        INSERT INTO core_instruments VALUES(3,'600519.SH','600519','股票','EQUITY',0,'active','CNY','SH');
        CREATE TABLE rt_etf_iopv_snapshot(ts_code TEXT,trade_time TEXT,price REAL,fetched_at TEXT,session_date TEXT);
        INSERT INTO rt_etf_iopv_snapshot VALUES('159919.SZ','2026-11-05 10:01:00',4.123,
        '2026-11-05 10:01:01','2026-11-05');''')
        conn.commit()
    monkeypatch.setattr(r, 'get_connection', lambda: get_connection(db_path=path))
    app = FastAPI()
    app.include_router(r.router)
    with TestClient(app) as http:
        yield http


def test_raw_units_decimal_and_true_page_total(client, monkeypatch):
    monkeypatch.setattr(r, '_read', lambda *args: bars(3))
    result = client.get('/api/open-data/v1/fund-market/224', params={'fund_code': '510300', 'page_size': 2}).json()
    assert result['total'] == 3 and len(result['items']) == 2
    assert result['items'][0]['volume'] == 10000.01
    assert result['items'][0]['amount'] == 500000.1
    assert result['items'][0]['closePrice'] == 10
    assert client.get('/api/open-data/v1/fund-market/224?fund_code=600519').status_code == 400


def test_adjustment_requires_all_factors_and_uses_query_end_anchor(client, monkeypatch):
    def source(kind, *_args):
        return bars(2) if kind == 'etf_daily' else [
            {'trade_date': '20250101', 'adj_factor': 1}, {'trade_date': '20250102', 'adj_factor': 2}]
    monkeypatch.setattr(r, '_read', source)
    values = client.get('/api/open-data/v1/fund-market/225?fund_code=510300').json()['items']
    assert values[0]['closePrice'] == 5 and values[1]['closePrice'] == 10.01
    assert values[1]['prevClosePrice'] == 5
    monkeypatch.setattr(r, '_read', lambda kind, *_args: bars(2) if kind == 'etf_daily' else [])
    assert client.get('/api/open-data/v1/fund-market/225?fund_code=510300').status_code == 503


def test_indicators_do_not_look_ahead_and_use_fixed_full_history_anchor(client, monkeypatch):
    raw = bars()
    observations = [{key: row[field] for key, field in [('open', 'open'), ('high', 'high'), ('low', 'low'),
                                                     ('close', 'close'), ('volume', 'vol')]} for row in raw]
    complete = calculate(observations)
    assert calculate(observations[:280]) == complete[:280]
    assert complete[4]['ma5d'] == pytest.approx(10.02)
    assert complete[-1]['rsi14d'] == pytest.approx(100)
    starts = []
    def source(_kind, _symbol, start, _end):
        starts.append(start)
        return raw
    monkeypatch.setattr(r, '_read', source)
    day = (date(2025, 1, 1)+timedelta(days=300)).isoformat()
    first = client.get('/api/open-data/v1/fund-market/230', params={'fund_code': '510300', 'start_date': day}).json()
    second = client.get('/api/open-data/v1/fund-market/230', params={'fund_code': '510300',
                        'start_date': (date.fromisoformat(day)-timedelta(days=1)).isoformat()}).json()
    assert first['items'][0]['obv'] == second['items'][1]['obv']
    assert starts == [None, None]


def test_realtime_uses_latest_sz_price_without_fake_previous_close(client, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 5, 10, 1, 10, tzinfo=tz)
    monkeypatch.setattr(r, 'datetime', Clock)
    response = client.get('/api/open-data/v1/fund-market/226?fund_code=159919')
    assert response.status_code == 200
    data = response.json()['items'][0]
    assert data['currentPrice'] == 4.123 and 'closePriceYDay' not in data
    assert 'changeRatio' not in data and data['dataTime'] == '2026-11-05 10:01:00'
    assert client.get('/api/open-data/v1/fund-market/226?fund_code=510300').status_code == 503
    class LaterClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 5, 10, 2, 10, tzinfo=tz)
    monkeypatch.setattr(r, 'datetime', LaterClock)
    later = client.get('/api/open-data/v1/fund-market/226?fund_code=159919')
    assert later.status_code == 200 and later.json()['items'][0]['dataTime'] == '2026-11-05 10:01:00'


def test_unknown_or_repeated_params_fail_before_any_database(client):
    assert client.get('/api/open-data/v1/fund-market/224?fund_code=510300&sql=anything').status_code == 400
    assert client.get('/api/open-data/v1/fund-market/224?fund_code=510300&fund_code=159919').status_code == 400


def test_default_indicator_history_skips_undefined_warmup_instead_of_failing_forever(client, monkeypatch):
    monkeypatch.setattr(r, '_read', lambda *_args: bars())
    result = client.get('/api/open-data/v1/fund-market/227?fund_code=510300').json()
    assert result['total'] == 301
    assert result['items'][0]['date'] == '2025-01-20'
    monkeypatch.setattr(r, '_read', lambda *_args: bars(5))
    assert client.get('/api/open-data/v1/fund-market/227?fund_code=510300').status_code == 503


def test_aliases_cannot_duplicate_the_same_canonical_role(client):
    assert client.get('/api/open-data/v1/fund-market/224?fund_codes=510300,510300.SH').status_code == 400


def test_fund_source_bounds_concurrency_and_releases_slot_on_failure(client, monkeypatch):
    from threading import BoundedSemaphore
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(r, '_READ_SLOTS', slots)
    slots.acquire()
    assert client.get('/api/open-data/v1/fund-market/224?fund_code=510300').json()['error'] == 'source_busy'
    slots.release()
    monkeypatch.setattr(r, '_read', lambda *_args: (_ for _ in ()).throw(ValueError('Invalid source observation')))
    assert client.get('/api/open-data/v1/fund-market/224?fund_code=510300').status_code == 503
    assert slots.acquire(blocking=False)
    slots.release()


def test_fixed_full_history_etf_cache_has_priority_and_corruption_never_revives_legacy(tmp_path,monkeypatch):
    from core import open_market_products as store
    from core.db_connection import get_connection
    from routes import open_fund_market_routes as routes
    from contextlib import closing
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    path=str(tmp_path/'fixed-fund-cache.db');factory=lambda:get_connection(db_path=path)
    monkeypatch.setattr(routes,'get_connection',factory);monkeypatch.setattr(store,'get_connection',factory)
    with closing(factory()) as conn:
        conn.execute('CREATE TABLE core_instruments(id INTEGER,symbol TEXT,code TEXT,name TEXT,asset_type TEXT,is_index INTEGER,governance_flag TEXT,currency TEXT,market TEXT)')
        conn.execute("INSERT INTO core_instruments VALUES(1,'510300.SH','510300','沪深300ETF','ETF',0,'active','CNY','SH')");store.initialize(conn);conn.commit()
    bars=[dict(ts_code='510300.SH',trade_date=day,pre_close=9,open=10,high=11,low=9,close=10,vol=1,amount=2) for day in ['20261029','20261030']]
    store.save_snapshot('etf_daily','510300.SH','1990-01-01','2026-10-30',bars)
    store.save_snapshot('etf_factor','510300.SH','1990-01-01','2026-10-30',[dict(ts_code='510300.SH',trade_date=day,adj_factor=value) for day,value in [('20261029',1),('20261030',2)]])
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:
        params={'fund_code':'510300','start_date':'2026-10-29','end_date':'2026-10-30'}
        raw=client.get('/api/open-data/v1/fund-market/224',params=params)
        assert raw.status_code==200 and raw.json()['items'][0]['volume']==100 and raw.json()['items'][0]['amount']==2000
        adjusted=client.get('/api/open-data/v1/fund-market/225',params=params)
        assert adjusted.status_code==200 and [r['closePrice'] for r in adjusted.json()['items']]==[5,10]
        with closing(factory()) as conn:conn.execute('UPDATE open_market_record SET payload_hash=NULL');conn.commit()
        assert client.get('/api/open-data/v1/fund-market/224',params=params).status_code==503
