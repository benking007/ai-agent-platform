"""Tushare 现货黄金 + 外汇路由单元测试。"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    import clients.tushare_client_pool as tcp

    captured: list[tuple[str, dict]] = []
    canned = {
        "sge_basic": [
            {"ts_code": "Au99.99", "ts_name": "黄金9999",
             "trade_type": "现货实盘交易", "t_unit": 1000.0,
             "p_unit": 1.0, "min_change": 0.01},
        ],
        "sge_daily": [
            {"ts_code": "Au99.99", "trade_date": "20260430",
             "close": 1006.94, "open": 1000.0, "high": 1011.48,
             "low": 993.41, "price_avg": 1003.5},
        ],
        "fx_obasic": [
            {"ts_code": "USDCNH.FXCM", "name": "美元离岸人民币",
             "classify": "FX", "exchange": "FXCM",
             # NaN exercises the scrub path through the route.
             "min_unit": 1.0, "max_unit": float("nan")},
        ],
        "fx_daily": [
            {"ts_code": "USDCNH.FXCM", "trade_date": "20260430",
             "bid_open": 6.82959, "bid_close": 6.83166,
             "ask_open": 6.83012, "ask_close": 6.83218},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)
    from routes import tushare_spot_fx_routes
    app = FastAPI()
    app.include_router(tushare_spot_fx_routes.router)
    return TestClient(app), captured


# ---- spot gold ------------------------------------------------------------

def test_spot_gold_basic_no_args(client):
    c, cap = client
    r = c.get("/api/v1/tushare/spot/gold/basic")
    assert r.status_code == 200
    assert r.json()["items"][0]["ts_code"] == "Au99.99"
    api, kw = cap[-1]
    assert api == "sge_basic"
    assert kw == {}  # ts_code None scrubbed away


def test_spot_gold_basic_with_codes(client):
    c, cap = client
    r = c.get("/api/v1/tushare/spot/gold/basic",
              params={"ts_code": "Au99.99,Au99.95"})
    assert r.status_code == 200
    assert cap[-1][1] == {"ts_code": "Au99.99,Au99.95"}


def test_spot_gold_daily_query_descriptions():
    from fastapi import FastAPI

    from routes.tushare_spot_fx_routes import router

    app = FastAPI()
    app.include_router(router)
    params = app.openapi()["paths"]["/api/v1/tushare/spot/gold/daily"]["get"]["parameters"]
    desc = {p["name"]: p.get("description") or "" for p in params}
    assert "开始日期" in desc["start_date"]
    assert "结束日期" in desc["end_date"]


def test_spot_gold_daily(client):
    c, cap = client
    r = c.get("/api/v1/tushare/spot/gold/daily",
              params={"ts_code": "Au99.99",
                      "start_date": "20260401", "end_date": "20260430"})
    assert r.status_code == 200
    api, kw = cap[-1]
    assert api == "sge_daily"
    assert kw == {"ts_code": "Au99.99",
                  "start_date": "20260401", "end_date": "20260430"}
    assert r.json()["items"][0]["close"] == 1006.94


# ---- fx -------------------------------------------------------------------

def test_fx_basic_with_classify(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fx/basic", params={"classify": "FX"})
    assert r.status_code == 200
    assert cap[-1][0] == "fx_obasic"
    assert cap[-1][1] == {"classify": "FX"}


def test_fx_basic_nan_serialises_to_null(client):
    """fx_obasic 的 max_unit 字段在某些品种是 NaN——必须扫到 None，
    否则 JSON 编码器会拒绝 NaN。"""
    c, _ = client
    r = c.get("/api/v1/tushare/fx/basic")
    assert r.status_code == 200
    assert r.json()["items"][0]["max_unit"] is None


def test_fx_daily(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fx/daily",
              params={"ts_code": "USDCNH.FXCM",
                      "start_date": "20260401", "end_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "fx_daily"
    assert r.json()["items"][0]["bid_close"] == 6.83166


# ---- error normalisation --------------------------------------------------

def test_upstream_error_becomes_503(client, monkeypatch):
    import clients.tushare_client_pool as tcp

    def boom(*_a, **_k):
        raise tcp.TushareSkillUnavailable("rate limit exceeded")

    monkeypatch.setattr(tcp, "call", boom)
    c, _ = client
    r = c.get("/api/v1/tushare/fx/daily")
    assert r.status_code == 503
    assert "rate limit" in r.json()["error"]


def test_limit_truncates(client, monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"Au{i}", "ts_name": f"金{i}",
                 "trade_type": "x", "t_unit": 1.0, "p_unit": 1.0,
                 "min_change": 0.01} for i in range(20)]

    monkeypatch.setattr(tcp, "call", many)
    c, _ = client
    r = c.get("/api/v1/tushare/spot/gold/basic", params={"limit": 3})
    assert r.json()["count"] == 3
