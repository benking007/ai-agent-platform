"""Strict open-data queries bypass legacy compatibility; old routes still normalize."""
from __future__ import annotations

from contextlib import closing
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import httpx
import pytest

from app import param_compat
from core.db_connection import get_connection
from routes import open_calendar_routes, open_data_routes


@pytest.mark.parametrize('path,expected', [
    ('/api/open-data', True),
    ('/api/open-data/', True),
    ('/api/open-data/v1', True),
    ('/api/open-data/v1/', True),
    ('/api/open-data/v1/calendar/window', True),
    ('/api/open-data/v2/nested/resource/', True),
    ('/api/v1/open-data-like', False),
    ('/api/open-data-like', False),
    ('/api/open-database', False),
    ('/API/open-data/v1', False),
    ('/api/OPEN-DATA/v1', False),
])
def test_path_boundary_matches_existing_case_sensitive_path_rules(path, expected):
    assert param_compat.is_open_data_path(path) is expected


def echo_app():
    app = FastAPI()

    def echo(request: Request, start_date: str | None = None,
             end_date: str | None = None, market: str | None = None,
             codes: str | None = None):
        return {'query': list(request.query_params.multi_items()),
                'raw_query': request.scope['query_string'].decode('ascii')}

    for path in ('/api/open-data', '/api/open-data/', '/api/open-data/v1',
                 '/api/open-data/v1/', '/api/open-data/v1/deep/resource',
                 '/api/open-data/v2/deep/resource/', '/api/v1/legacy',
                 '/api/v1/open-data-like', '/api/open-data-like'):
        app.add_api_route(path, echo, methods=['GET'])
    state = param_compat.install_param_compat(app)
    return app, state


@pytest.mark.parametrize('path', [
    '/api/open-data', '/api/open-data/', '/api/open-data/v1', '/api/open-data/v1/',
    '/api/open-data/v1/deep/resource', '/api/open-data/v2/deep/resource/',
])
def test_middleware_skips_before_index_and_rewrite_preserving_query_bytes(path, monkeypatch):
    app, state = echo_app()

    def forbidden(*_args, **_kwargs):
        pytest.fail('Strict open-data request entered legacy compatibility')

    monkeypatch.setattr(state, 'ensure_loaded', forbidden)
    monkeypatch.setattr(param_compat, 'rewrite_scope_query', forbidden)
    query = ('startDate=2026-01-01&end_date=2026-01-05&tDate=2026-01-05&market=SH'
             '&code=600519.sh&code=000001.sz&empty=&title=%E6%B5%8B%E8%AF%95')
    with TestClient(app) as client:
        response = client.get(path + '?' + query)
    assert response.status_code == 200
    assert response.json()['raw_query'] == query
    assert response.json()['query'][:4] == [
        ['startDate', '2026-01-01'], ['end_date', '2026-01-05'],
        ['tDate', '2026-01-05'], ['market', 'SH'],
    ]
    assert response.json()['query'][4:7] == [
        ['code', '600519.sh'], ['code', '000001.sz'], ['empty', ''],
    ]
    assert param_compat.PARAM_COMPAT_HEADER not in response.headers


@pytest.mark.parametrize('path', [
    '/api/v1/legacy', '/api/v1/open-data-like', '/api/open-data-like',
])
def test_legacy_date_enum_and_alias_normalization_is_unchanged(path):
    app, _ = echo_app()
    with TestClient(app) as client:
        response = client.get(path, params={
            'startDate': '2026-01-05', 'market': 'SH', 'code': '600519.sh',
        })
    assert response.status_code == 200
    assert dict(response.json()['query']) == {
        'start_date': '20260105', 'market': 'sh', 'codes': '600519.SH',
    }
    assert 'startDate->start_date' in response.headers[param_compat.PARAM_COMPAT_HEADER]
    assert 'market=lower' in response.headers[param_compat.PARAM_COMPAT_HEADER]


@pytest.fixture
def source(tmp_path, monkeypatch):
    database = str(tmp_path / 'calendar.db')
    with closing(get_connection(db_path=database)) as conn:
        conn.execute('CREATE TABLE core_trade_calendar('
                     'market TEXT,trade_date TEXT,is_trade_day INTEGER,holiday_name TEXT)')
        for market in ('SH', 'SZ', 'BJ'):
            conn.execute('INSERT INTO core_trade_calendar VALUES(%s,%s,%s,%s)',
                         (market, '2026-01-05', 1, None))
        conn.commit()
    for module in (open_calendar_routes, open_data_routes):
        monkeypatch.setattr(module, 'get_connection', lambda: get_connection(db_path=database))
        monkeypatch.setattr(module, 'is_mysql', lambda: False)
    app = FastAPI()
    app.include_router(open_calendar_routes.router)
    app.include_router(open_data_routes.router)
    seen = []

    @app.middleware('http')
    async def observe_after_compat(request, call_next):
        seen.append((request.url.path, dict(request.query_params)))
        return await call_next(request)

    param_compat.install_param_compat(app)
    return app, seen, database


def test_real_calendar_window_receives_original_iso_dates_and_uppercase_market(source):
    app, seen, _ = source
    params = {'start_date': '2026-01-01', 'end_date': '2026-01-05', 'market': 'SH'}
    with TestClient(app) as client:
        response = client.get('/api/open-data/v1/calendar/window', params=params)
    assert response.status_code == 200, response.text
    assert response.json()['items'] == [
        {'market': 'SH', 'trade_date': '2026-01-05', 'is_trade_day': 1},
    ]
    assert seen[-1][1] == params
    assert param_compat.PARAM_COMPAT_HEADER not in response.headers


@pytest.mark.parametrize('market', ['SH', 'SZ', 'BJ'])
def test_real_calendar_literal_market_values_stay_uppercase(source, market):
    app, seen, _ = source
    with TestClient(app) as client:
        response = client.get('/api/open-data/v1/calendar', params={
            'start_date': '2026-01-05', 'end_date': '2026-01-05', 'market': market,
        })
    assert response.status_code == 200, response.text
    assert response.json()['items'][0]['market'] == market
    assert seen[-1][1]['market'] == market


@pytest.mark.parametrize('endpoint,kind', [
    ('daily', 'a_daily'), ('adj-factors', 'adj_factor'), ('daily-basic', 'a_daily_basic'),
])
@pytest.mark.parametrize('market', ['SH', 'SZ', 'BJ'])
def test_actual_stock_date_routes_preserve_iso_query_and_market(source, monkeypatch, endpoint, kind, market):
    app, seen, _ = source
    calls = []

    def series(dataset, symbol, start, end, page, page_size):
        calls.append((dataset, symbol, start, end))
        return {'source': dataset}

    monkeypatch.setattr(open_data_routes, '_market_series', series)
    params = {'stock_code': '600519.SH', 'start_date': '2026-01-01',
              'end_date': '2026-01-05', 'market': market}
    with TestClient(app) as client:
        response = client.get('/api/open-data/v1/stock/' + endpoint, params=params)
    assert response.status_code == 200, response.text
    assert seen[-1][1] == params
    assert calls == [(kind, '600519.SH', date(2026, 1, 1), date(2026, 1, 5))]
    assert param_compat.PARAM_COMPAT_HEADER not in response.headers


@pytest.mark.parametrize('has_day', [True, False])
def test_portal_tdate_contract_through_actual_source_middleware(source, tmp_path, monkeypatch, has_day):
    # Use the real portal mapper and gateway, not a canned upstream HTTP 200.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / 'fin_data_compat'))
    from compat.config import Settings
    from compat.main import create_app
    from compat.mapping import source_params
    from compat.registry import OPERATIONS

    app, seen, database = source
    if not has_day:
        with closing(get_connection(db_path=database)) as conn:
            conn.execute('DELETE FROM core_trade_calendar')
            conn.commit()
    operation = next(op for op in OPERATIONS if op.mapper == 'calendar')
    mapped = source_params(operation, operation.request(tDate='2026-01-05'))
    assert mapped['start_date'] == mapped['end_date'] == '2026-01-05'
    assert mapped['market'] == 'SH'
    with TestClient(app) as client:
        window = client.get('/api/open-data/v1/calendar/window', params=mapped)
    assert window.status_code == 200, window.text
    assert window.json()['total'] == int(has_day)
    gateway = create_app(Settings(database=str(tmp_path / 'gateway.db'), findata_token='isolated-source'),
                         http_client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app)))
    with TestClient(gateway) as client:
        session = gateway.state.store.create_session({'issuer': 'https://test.invalid', 'sub': 'compat'})
        owner = gateway.state.store.session(session)['user']['id']
        key = gateway.state.store.create_key(owner, 'regression')['api_key']
        response = client.get('/api/compat/v1' + operation.path,
                              params={'tDate': '2026-01-05'}, headers={'apiKey': key})
    assert response.status_code == (200 if has_day else 503), response.text
    assert response.json()['code'] == (0 if has_day else 50301)
    if has_day:
        assert response.json()['data'] is True
    for _, query in seen:
        assert query['start_date'] == query['end_date'] == '2026-01-05'
        assert query['market'] == 'SH'
