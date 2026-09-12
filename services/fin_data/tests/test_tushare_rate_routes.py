"""Tushare 利率+国债（C3a）测试 — 重点验证：
1. /rate/lpr 路由到 shibor_lpr（不是 lpr）
2. libor 的 curr_type 透传
3. shibor_quote 的 bank 中文透传
4. yc_cb 的 curve_type 和 curve_term 透传
5. 美国国债 5 兄弟（us_tycr / us_trycr / us_tltr / us_trltr / us_tbr）路由正确
6. 至少一个日期参数校验
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    import clients.tushare_client_pool as tcp
    captured: list[tuple[str, dict]] = []

    canned = {
        "shibor": [
            {"date": "20260430", "on": 1.85, "1w": 1.92, "2w": 1.98,
             "1m": 2.05, "3m": 2.15, "6m": 2.25, "9m": 2.35, "1y": 2.45},
        ],
        "shibor_quote": [
            {"date": "20260430", "bank": "农业银行", "on_b": 1.84, "on_a": 1.86},
        ],
        "libor": [
            {"date": "20260430", "curr_type": "USD", "on": 4.5, "1w": 4.6,
             "1m": 4.8},
        ],
        "hibor": [
            {"date": "20260430", "on": 4.2, "1w": 4.3, "1m": 4.5},
        ],
        "shibor_lpr": [
            {"date": "20260420", "1y": 3.10, "5y": 3.60},
        ],
        "wz_index": [
            {"date": "20260430", "wz_comp_rate": 14.5},
        ],
        "gz_index": [
            {"date": "20260430", "gz_d10_rate": 12.0},
        ],
        "yc_cb": [
            {"ts_code": "1001.CB", "trade_date": "20260430",
             "curve_type": "0", "curve_term": 10.0, "yield": 2.65},
        ],
        "us_tycr": [
            {"date": "20260430", "m1": 4.30, "y1": 4.10, "y10": 4.50},
        ],
        "us_trycr": [
            {"date": "20260430", "y5": 1.80, "y10": 2.00},
        ],
        "us_tltr": [
            {"date": "20260430", "ltc": 4.65},
        ],
        "us_trltr": [
            {"date": "20260430", "ltr_avg": 4.55},
        ],
        "us_tbr": [
            {"date": "20260430", "w4_bd": 4.30, "w52_ce": 4.10},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_rate_routes
    app = FastAPI()
    app.include_router(tushare_rate_routes.router)
    return TestClient(app), captured


# ---- money market -----------------------------------------------------

def test_shibor_requires_one_date(client):
    c, _ = client
    r = c.get("/api/v1/tushare/rate/shibor")
    assert r.status_code == 400


def test_shibor_with_date(client):
    c, cap = client
    r = c.get("/api/v1/tushare/rate/shibor", params={"date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "shibor"
    assert r.json()["items"][0]["1y"] == 2.45


def test_shibor_quote_with_bank(client):
    c, cap = client
    r = c.get("/api/v1/tushare/rate/shibor-quote",
              params={"date": "20260430", "bank": "农业银行"})
    assert r.status_code == 200
    assert cap[-1][0] == "shibor_quote"
    assert cap[-1][1]["bank"] == "农业银行"


def test_libor_with_curr_type(client):
    c, cap = client
    r = c.get("/api/v1/tushare/rate/libor",
              params={"date": "20260430", "curr_type": "USD"})
    assert r.status_code == 200
    assert cap[-1][0] == "libor"
    assert cap[-1][1]["curr_type"] == "USD"


def test_hibor(client):
    c, cap = client
    r = c.get("/api/v1/tushare/rate/hibor", params={"date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "hibor"


def test_lpr_routes_to_shibor_lpr(client):
    """LPR 路由到 shibor_lpr（不是 lpr）"""
    c, cap = client
    r = c.get("/api/v1/tushare/rate/lpr", params={"date": "20260420"})
    assert r.status_code == 200
    assert cap[-1][0] == "shibor_lpr"  # 注意：非 lpr
    assert r.json()["items"][0]["1y"] == 3.10


def test_wenzhou_routes_to_wz_index(client):
    c, cap = client
    r = c.get("/api/v1/tushare/rate/wenzhou", params={"date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "wz_index"


def test_guangzhou_routes_to_gz_index(client):
    c, cap = client
    r = c.get("/api/v1/tushare/rate/guangzhou", params={"date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "gz_index"


# ---- bond yield -------------------------------------------------------

def test_yc_cb_with_curve_term(client):
    c, cap = client
    r = c.get("/api/v1/tushare/rate/yc-cb",
              params={"ts_code": "1001.CB", "trade_date": "20260430",
                      "curve_type": "0", "curve_term": 10.0})
    assert r.status_code == 200
    assert cap[-1][0] == "yc_cb"
    assert cap[-1][1]["curve_type"] == "0"
    assert cap[-1][1]["curve_term"] == 10.0


def test_yc_cb_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/rate/yc-cb")
    assert r.status_code == 400


@pytest.mark.parametrize(
    "path,api",
    [
        ("/api/v1/tushare/rate/us-tycr", "us_tycr"),
        ("/api/v1/tushare/rate/us-trycr", "us_trycr"),
        ("/api/v1/tushare/rate/us-tltr", "us_tltr"),
        ("/api/v1/tushare/rate/us-trltr", "us_trltr"),
        ("/api/v1/tushare/rate/us-tbr", "us_tbr"),
    ],
)
def test_us_treasury_routes_correctly(client, path, api):
    c, cap = client
    r = c.get(path, params={"date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == api


def test_us_tycr_passes_fields(client):
    c, cap = client
    r = c.get("/api/v1/tushare/rate/us-tycr",
              params={"date": "20260430", "fields": "m1,y1,y10"})
    assert r.status_code == 200
    assert cap[-1][1]["fields"] == "m1,y1,y10"


def test_us_tbr_passes_fields(client):
    c, cap = client
    r = c.get("/api/v1/tushare/rate/us-tbr",
              params={"date": "20260430", "fields": "w4_bd,w52_ce"})
    assert r.status_code == 200
    assert cap[-1][1]["fields"] == "w4_bd,w52_ce"


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/tushare/rate/us-tycr",
        "/api/v1/tushare/rate/us-trycr",
        "/api/v1/tushare/rate/us-tltr",
        "/api/v1/tushare/rate/us-trltr",
        "/api/v1/tushare/rate/us-tbr",
    ],
)
def test_us_treasury_requires_one(client, path):
    c, _ = client
    r = c.get(path)
    assert r.status_code == 400
    assert "date / start_date / end_date 至少提供一个" in r.json()["error"]


def test_us_tycr_openapi_documents_one_of_dates():
    from routes import tushare_rate_routes

    app = FastAPI()
    app.include_router(tushare_rate_routes.router)
    params = {
        item["name"]: item
        for item in app.openapi()["paths"]["/api/v1/tushare/rate/us-tycr"]["get"][
            "parameters"
        ]
    }
    for name in ("date", "start_date", "end_date"):
        assert params[name].get("required") is not True
        assert "date / start_date / end_date 至少传一个" in params[name]["description"]


# ---- error / limit -------------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp
    monkeypatch.setattr(
        tcp, "call",
        lambda *_a, **_k: (_ for _ in ()).throw(
            tcp.TushareSkillUnavailable("rate limit")
        ),
    )
    from routes import tushare_rate_routes
    app = FastAPI()
    app.include_router(tushare_rate_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/rate/shibor", params={"date": "20260430"})
    assert r.status_code == 503


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"date": f"202604{i:02d}", "on": 1.85 + i * 0.01}
                for i in range(1, 50)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_rate_routes
    app = FastAPI()
    app.include_router(tushare_rate_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/rate/shibor",
              params={"start_date": "20260401", "end_date": "20260430",
                      "limit": 10})
    assert r.json()["count"] == 10
