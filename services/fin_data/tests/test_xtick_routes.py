"""已停采 XTick 兼容路由与本地日 K 查询测试。"""

from __future__ import annotations

import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConnection:
    def __init__(self, *, instrument_id=155, daily_rows=None):
        self.instrument_id = instrument_id
        self.daily_rows = list(daily_rows or [])
        self.calls = []
        self.closed = False

    def execute(self, sql, params=None):
        params = tuple(params or ())
        self.calls.append((sql, params))
        if "core_instruments" in sql:
            rows = (
                [{"id": self.instrument_id}] if self.instrument_id is not None else []
            )
            return _FakeCursor(rows)
        if "market_daily_kline" in sql:
            return _FakeCursor(self.daily_rows[: int(params[-1])])
        raise AssertionError(f"unexpected SQL: {sql}")

    def close(self):
        self.closed = True


ROWS_DESC = [
    {
        "trade_date": "2026-09-01",
        "open": 20.2,
        "high": 20.8,
        "low": 19.9,
        "close": 20.5,
        "pre_close": 20.0,
        "change": 0.5,
        "pct_chg": 2.5,
        "vol": 1200000,
        "amount": 24500000.0,
        "vwap": 20.4,
        "cached_at": "2026-09-01 16:00:00",
    },
    {
        "trade_date": "2026-08-31",
        "open": 19.8,
        "high": 20.1,
        "low": 19.5,
        "close": 20.0,
        "pre_close": 19.7,
        "change": 0.3,
        "pct_chg": 1.52,
        "vol": 1100000,
        "amount": 22000000.0,
        "vwap": 19.9,
        "cached_at": "2026-08-31 16:00:00",
    },
    {
        "trade_date": "2026-08-28",
        "open": 19.4,
        "high": 19.8,
        "low": 19.2,
        "close": 19.7,
        "pre_close": 19.5,
        "change": 0.2,
        "pct_chg": 1.03,
        "vol": 900000,
        "amount": 17800000.0,
        "vwap": 19.6,
        "cached_at": "2026-08-28 16:00:00",
    },
]


def _client_for(monkeypatch, connection):
    from routes import xtick_routes

    monkeypatch.setattr(xtick_routes, "get_connection", lambda: connection)
    app = FastAPI()
    app.include_router(xtick_routes.router)
    return TestClient(app)


def test_router_imports_without_token_and_keeps_local_history_available(monkeypatch):
    monkeypatch.delenv("XTICK_TOKEN", raising=False)
    from routes import xtick_routes

    module = importlib.reload(xtick_routes)
    conn = _FakeConnection(daily_rows=ROWS_DESC)
    monkeypatch.setattr(module, "get_connection", lambda: conn)
    app = FastAPI()
    app.include_router(module.router)
    client = TestClient(app)

    local = client.get("/api/v1/xtick/kline-local", params={"symbol": "002155"})
    live = client.get("/api/v1/xtick/deep", params={"symbol": "002155"})

    assert local.status_code == 200
    assert local.json()["source"] == "market_daily_kline"
    assert live.status_code == 503
    assert live.json()["reason"] == "xtick_upstream_unavailable_or_unauthorized"
    assert module._client._session is None


def test_kline_local_returns_complete_rows_in_ascending_order(monkeypatch):
    conn = _FakeConnection(daily_rows=ROWS_DESC)
    client = _client_for(monkeypatch, conn)

    response = client.get(
        "/api/v1/xtick/kline-local",
        params={
            "symbol": "002155",
            "period": "1d",
            "fq": 2,
            "start_date": "2026-08-28",
            "end_date": "2026-09-01",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["symbol"] == "002155"
    assert body["period"] == "1d"
    assert body["fq"] == 2
    assert body["start_date"] == "2026-08-28"
    assert body["end_date"] == "2026-09-01"
    assert body["count"] == 3
    assert body["complete"] is True
    assert body["available"] is True
    assert body["source"] == "market_daily_kline"
    assert body["data_as_of"] == "2026-09-01"
    assert [row["trade_date"] for row in body["rows"]] == [
        "2026-08-28",
        "2026-08-31",
        "2026-09-01",
    ]
    assert body["rows"][-1]["close"] == 20.5
    assert conn.closed is True


def test_kline_local_limit_returns_recent_rows_only(monkeypatch):
    conn = _FakeConnection(daily_rows=ROWS_DESC)
    client = _client_for(monkeypatch, conn)

    response = client.get(
        "/api/v1/xtick/kline-local",
        params={"symbol": "600570.SH", "limit": 2},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 2
    assert [row["trade_date"] for row in body["rows"]] == [
        "2026-08-31",
        "2026-09-01",
    ]
    daily_call = next(call for call in conn.calls if "market_daily_kline" in call[0])
    assert daily_call[1][-1] == 2


def test_kline_local_returns_empty_rows_with_fallback_hint(monkeypatch):
    conn = _FakeConnection(daily_rows=[])
    client = _client_for(monkeypatch, conn)

    response = client.get("/api/v1/xtick/kline-local", params={"symbol": "002155"})

    assert response.status_code == 200
    assert response.json() == {
        "symbol": "002155",
        "period": "1d",
        "fq": 1,
        "start_date": None,
        "end_date": None,
        "count": 0,
        "complete": True,
        "available": False,
        "source": "market_daily_kline",
        "data_as_of": None,
        "rows": [],
        "hint": "本地 market_daily_kline 无数据",
    }


def test_kline_local_returns_404_for_unknown_instrument(monkeypatch):
    conn = _FakeConnection(instrument_id=None)
    client = _client_for(monkeypatch, conn)

    response = client.get("/api/v1/xtick/kline-local", params={"symbol": "999999"})

    assert response.status_code == 404
    assert response.json()["detail"] == "标的未收录"
    assert not any("market_daily_kline" in sql for sql, _ in conn.calls)


def test_kline_local_rejects_intraday_period(monkeypatch):
    conn = _FakeConnection(daily_rows=ROWS_DESC)
    client = _client_for(monkeypatch, conn)

    response = client.get(
        "/api/v1/xtick/kline-local",
        params={"symbol": "002155", "period": "5m"},
    )

    assert response.status_code == 400
    assert "日/周/月线" in response.json()["detail"]
    assert conn.calls == []


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("deep", {"symbol": "000001"}),
        ("quote", {"symbol": "000001"}),
        ("minute-rt", {"symbol": "000001"}),
        (
            "kline-market",
            {
                "symbol": "000001",
                "start_date": "2026-09-01",
                "end_date": "2026-09-04",
            },
        ),
        ("history", {"symbol": "000001", "trade_date": "2026-09-04"}),
        ("indicator", {"symbol": "000001", "name": "macd"}),
    ],
)
def test_live_readthrough_failure_is_structured_and_fast(monkeypatch, path, params):
    from clients.xtick_client import XTickRequestError
    from routes import xtick_routes

    def fail(*_args, **_kwargs):
        raise XTickRequestError("没有该接口请求权限")

    monkeypatch.setattr(xtick_routes._client, "get_json", fail)
    app = FastAPI()
    app.include_router(xtick_routes.router)

    response = TestClient(app).get(f"/api/v1/xtick/{path}", params=params)

    assert response.status_code == 503
    body = response.json()
    assert body["available"] is False
    assert body["degraded"] is True
    assert body["reason"] == "xtick_upstream_unavailable_or_unauthorized"
    assert body["source"] == f"xtick/{path}"
    assert body["collection_stopped_on"] == "2026-09-04"
    assert body["rows"] == []
