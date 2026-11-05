"""Calendar snapshot source is a bounded read and never fills missing exchange dates."""
from __future__ import annotations

from contextlib import closing

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core.db_connection import get_connection
from routes import open_calendar_routes as routes


@pytest.fixture
def client(tmp_path, monkeypatch):
    path=str(tmp_path/'calendar.db')
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('CREATE TABLE core_trade_calendar(market TEXT,trade_date TEXT,is_trade_day INTEGER)')
        for row in [('SH','2026-10-01',0),('SH','2026-10-09',1),('SZ','2026-10-09',1)]:
            conn.execute('INSERT INTO core_trade_calendar VALUES(%s,%s,%s)',row)
        conn.commit()
    monkeypatch.setattr(routes,'get_connection',lambda:get_connection(db_path=path))
    monkeypatch.setattr(routes,'is_mysql',lambda:False)
    app=FastAPI(); app.include_router(routes.router)
    with TestClient(app) as value:
        yield value


def test_snapshot_preserves_missing_days_and_exchange(client):
    result=client.get('/api/open-data/v1/calendar/window',params={'start_date':'2026-10-01','end_date':'2026-10-09'})
    assert result.status_code==200
    body=result.json()
    assert body['total']==2
    assert [row['trade_date'] for row in body['items']]==['2026-10-01','2026-10-09']
    assert body['page_size']==1500
    assert body['source']=='core_trade_calendar'


def test_invalid_or_unbounded_range_never_connects(client,monkeypatch):
    monkeypatch.setattr(routes,'get_connection',lambda:pytest.fail('Invalid range queried SQL'))
    for start,end in [('2026-10-09','2026-10-01'),('2000-01-01','2026-01-01')]:
        assert client.get('/api/open-data/v1/calendar/window',params={'start_date':start,'end_date':end}).status_code==400


def test_source_failure_is_sanitized(client,monkeypatch):
    def fail():
        raise RuntimeError('private-database-password')
    monkeypatch.setattr(routes,'get_connection',fail)
    result=client.get('/api/open-data/v1/calendar/window',params={'start_date':'2026-10-01','end_date':'2026-10-09'})
    assert result.status_code==503
    assert 'private-database' not in result.text
