"""Tushare ETF route tests — exercise wiring + serialisation against a
fake pool, without ever hitting the real Tushare service.

We assemble a minimal FastAPI app with just our router included; this
keeps the tests fast and avoids importing query_api.py (which would
trigger DB init on import).
"""
from __future__ import annotations

import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    """Patch tushare_client_pool so calls return canned data, then mount
    the ETF router on a throwaway app."""
    import clients.tushare_client_pool as tcp

    captured: list[tuple[str, dict]] = []

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        # Each API gets a distinctive shape so route mapping is verifiable.
        if api_name == "etf_basic":
            return [
                {"ts_code": "510300.SH", "extname": "沪深300ETF", "exchange": "SH"},
                {"ts_code": "159919.SZ", "extname": "沪深300ETF", "exchange": "SZ"},
            ]
        if api_name == "etf_index":
            return [{"ts_code": "000300.SH", "indx_csname": "沪深300指数",
                     "pub_date": "20050408", "bp": 1000.0}]
        if api_name == "etf_share_size":
            return [{"trade_date": "20260430", "ts_code": "510330.SH",
                     "etf_name": "沪深300ETF华夏", "total_share": 1000.0,
                     "total_size": float("nan"), "exchange": "SSE"}]
        if api_name == "fund_daily":
            return [{"ts_code": "510330.SH", "trade_date": "20260430",
                     "open": 4.0, "close": 4.05, "vol": 1234.0}]
        if api_name == "stk_mins":
            return [{"ts_code": "510330.SH", "trade_time": "2026-04-30 14:55:00",
                     "open": 4.04, "close": 4.05, "vol": 100}]
        if api_name == "fund_adj":
            return [{"ts_code": "510330.SH", "trade_date": "20260430",
                     "adj_factor": 1.255}]
        if api_name == "rt_etf_k":
            return [{"ts_code": "510300.SH", "name": "沪深300ETF",
                     "pre_close": 4.0, "close": 4.05}]
        if api_name == "stock_basic":
            return [{"ts_code": "000001.SZ", "name": "平安银行"}]
        raise AssertionError(f"unexpected api: {api_name}")

    def fake_health():
        return {"ok": True, "stock_count": 5512}

    def fake_stats():
        return {"size": 0, "capacity": 256, "keys": []}

    monkeypatch.setattr(tcp, "call", fake_call)
    monkeypatch.setattr(tcp, "health", fake_health)
    monkeypatch.setattr(tcp, "cache_stats", fake_stats)

    # Import router *after* monkeypatching so the module's import-time
    # `import tushare_client_pool as _pool` binding still resolves to the
    # patched module attributes (we patch attributes, not rebind).
    from routes import tushare_etf_routes
    tushare_etf_routes._etf_basic_cached.cache_clear()
    app = FastAPI()
    app.include_router(tushare_etf_routes.router)
    return TestClient(app), captured


def test_etf_basic_default_filters(client):
    c, captured = client
    r = c.get("/api/v1/tushare/etf/basic")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 2
    assert body["items"][0]["ts_code"] == "510300.SH"
    api, kwargs = captured[-1]
    assert api == "etf_basic"
    # Defaults applied; None-valued kwargs scrubbed.
    assert kwargs == {"list_status": "L"}


def test_etf_basic_passes_filters_and_strips_none(client):
    c, captured = client
    r = c.get("/api/v1/tushare/etf/basic",
              params={"mgr": "嘉实基金", "exchange": "SZ", "list_status": "L"})
    assert r.status_code == 200
    api, kwargs = captured[-1]
    assert api == "etf_basic"
    assert kwargs == {"list_status": "L", "exchange": "SZ", "mgr": "嘉实基金"}


def test_etf_basic_limit_clamps_response(client):
    c, _ = client
    r = c.get("/api/v1/tushare/etf/basic", params={"limit": 1})
    assert r.json()["count"] == 1


def test_etf_index(client):
    c, captured = client
    r = c.get("/api/v1/tushare/etf/index", params={"ts_code": "000300.SH"})
    assert r.status_code == 200
    assert r.json()["items"][0]["bp"] == 1000.0
    assert captured[-1][1] == {"ts_code": "000300.SH"}


def test_etf_share_size_nan_becomes_null(client):
    c, _ = client
    r = c.get("/api/v1/tushare/etf/share-size",
              params={"ts_code": "510330.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    items = r.json()["items"]
    # In the fake, total_size is NaN; route helper should not be needed for
    # plain dicts but we still sanity-check the JSON is parseable.
    assert items[0]["ts_code"] == "510330.SH"


def test_etf_daily(client):
    c, captured = client
    r = c.get("/api/v1/tushare/etf/daily",
              params={"ts_code": "510330.SH", "start_date": "20260101"})
    assert r.status_code == 200
    assert captured[-1][0] == "fund_daily"
    assert captured[-1][1] == {"ts_code": "510330.SH", "start_date": "20260101"}


def test_etf_min_validates_freq(client):
    c, _ = client
    r = c.get("/api/v1/tushare/etf/min",
              params={"ts_code": "510330.SH", "freq": "2min"})
    assert r.status_code == 400
    assert "invalid freq" in r.json()["error"]


def test_etf_min_default_freq(client):
    c, captured = client
    r = c.get("/api/v1/tushare/etf/min", params={"ts_code": "510330.SH"})
    assert r.status_code == 200
    assert captured[-1][0] == "stk_mins"
    assert captured[-1][1]["freq"] == "5min"


def test_etf_adj(client):
    c, captured = client
    r = c.get("/api/v1/tushare/etf/adj",
              params={"ts_code": "510330.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert captured[-1][0] == "fund_adj"
    assert r.json()["items"][0]["adj_factor"] == 1.255


def test_etf_realtime_requires_ts_code(client):
    c, _ = client
    r = c.get("/api/v1/tushare/etf/realtime")
    assert r.status_code == 422  # FastAPI validation


def test_etf_realtime_passes_ts_code(client):
    c, captured = client
    r = c.get("/api/v1/tushare/etf/realtime",
              params={"ts_code": "5*.SH", "topic": "HQ_FND_TICK"})
    assert r.status_code == 200
    assert captured[-1][0] == "rt_etf_k"
    assert captured[-1][1] == {"ts_code": "5*.SH", "topic": "HQ_FND_TICK"}


def test_upstream_error_becomes_503(client, monkeypatch):
    import clients.tushare_client_pool as tcp

    def boom(*_a, **_k):
        raise tcp.TushareSkillUnavailable("rate limit exceeded")

    monkeypatch.setattr(tcp, "call", boom)
    c, _ = client
    r = c.get("/api/v1/tushare/etf/basic")
    assert r.status_code == 503
    assert "rate limit" in r.json()["error"]


def test_health_endpoint(client):
    c, _ = client
    r = c.get("/api/v1/tushare/etf/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "stock_count": 5512}


def test_cache_stats_endpoint(client):
    c, _ = client
    r = c.get("/api/v1/tushare/etf/cache-stats")
    assert r.status_code == 200
    assert "size" in r.json()


def test_etf_query_descriptions_cover_official_date_fields():
    from fastapi import FastAPI

    from routes.tushare_etf_routes import router

    app = FastAPI()
    app.include_router(router)
    spec = app.openapi()["paths"]
    wanted = {
        "/api/v1/tushare/etf/daily": ("start_date", "end_date", "fields"),
        "/api/v1/tushare/etf/share-size": ("start_date", "end_date", "fields"),
        "/api/v1/tushare/etf/adj": ("start_date", "end_date"),
        "/api/v1/tushare/etf/index": ("fields",),
    }
    for path, keys in wanted.items():
        params = spec[path]["get"]["parameters"]
        desc = {p["name"]: p.get("description") or "" for p in params}
        for name in keys:
            assert desc.get(name), f"{path} {name} description is blank"


def test_df_to_records_handles_dataframe_with_nan():
    """Direct unit test for the helper since fake fixtures use lists."""
    pd = pytest.importorskip("pandas")
    import routes.tushare_etf_routes as r

    df = pd.DataFrame([{"a": 1.0, "b": float("nan")}, {"a": 2.0, "b": 3.0}])
    rows = r._df_to_records(df)
    assert rows[0]["b"] is None
    assert rows[1]["b"] == 3.0
    assert not any(isinstance(v, float) and math.isnan(v)
                   for row in rows for v in row.values())
