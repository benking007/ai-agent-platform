"""Tushare 宏观（C4）测试 — 重点验证：
1. cn_gdp 用 q（季度）参数
2. sf_month（注意非 cn_sf）路由
3. cn_m / cn_pmi 用 m（月度）参数
4. fields 透传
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
        "cn_gdp": [
            {"quarter": "2025Q4", "gdp": 1340000.0, "gdp_yoy": 5.2},
        ],
        "sf_month": [
            {"month": "202604", "inc_month": 22000.0,
             "inc_cumval": 110000.0},
        ],
        "cn_m": [
            {"month": "202604", "m0": 130000.0, "m1": 750000.0,
             "m2": 3050000.0, "m2_yoy": 8.5},
        ],
        "cn_pmi": [
            {
                "MONTH": "202604",
                "PMI010000": 49.3,
                "PMI010400": 49.8,
                "PMI010500": 49.4,
                "PMI020101": 48.0,
                "PMI020301": 52.4,
                "PMI020202": 45.2,
            },
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_macro_routes
    app = FastAPI()
    app.include_router(tushare_macro_routes.router)
    return TestClient(app), captured


# ---- gdp ----------------------------------------------------------

def test_gdp_requires_one_q(client):
    c, _ = client
    r = c.get("/api/v1/tushare/macro/gdp")
    assert r.status_code == 400


def test_gdp_with_quarter(client):
    """GDP 用 q 季度参数（不是 m）"""
    c, cap = client
    r = c.get("/api/v1/tushare/macro/gdp",
              params={"q": "2025Q4"})
    assert r.status_code == 200
    assert cap[-1][0] == "cn_gdp"
    assert cap[-1][1] == {"q": "2025Q4"}
    assert r.json()["items"][0]["gdp_yoy"] == 5.2


def test_gdp_range(client):
    c, cap = client
    r = c.get("/api/v1/tushare/macro/gdp",
              params={"start_q": "2025Q1", "end_q": "2025Q4"})
    assert r.status_code == 200
    assert cap[-1][1] == {"start_q": "2025Q1", "end_q": "2025Q4"}


def test_gdp_passes_fields(client):
    c, cap = client
    r = c.get("/api/v1/tushare/macro/gdp",
              params={"q": "2025Q4", "fields": "quarter,gdp,gdp_yoy"})
    assert r.status_code == 200
    assert cap[-1][1]["fields"] == "quarter,gdp,gdp_yoy"


# ---- sf -----------------------------------------------------------

def test_sf_requires_one_m(client):
    c, _ = client
    r = c.get("/api/v1/tushare/macro/sf")
    assert r.status_code == 400


def test_sf_routes_to_sf_month(client):
    """社融 → sf_month（注意非 cn_sf）"""
    c, cap = client
    r = c.get("/api/v1/tushare/macro/sf",
              params={"m": "202604"})
    assert r.status_code == 200
    assert cap[-1][0] == "sf_month"


def test_sf_multiple_months(client):
    c, cap = client
    r = c.get("/api/v1/tushare/macro/sf",
              params={"m": "202602,202603,202604"})
    assert r.status_code == 200
    assert cap[-1][1]["m"] == "202602,202603,202604"


# ---- m （货币供应量）---------------------------------------------

def test_m_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/macro/m")
    assert r.status_code == 400


def test_m_routes_to_cn_m(client):
    c, cap = client
    r = c.get("/api/v1/tushare/macro/m",
              params={"m": "202604"})
    assert r.status_code == 200
    assert cap[-1][0] == "cn_m"
    assert r.json()["items"][0]["m2_yoy"] == 8.5


def test_m_passes_fields(client):
    c, cap = client
    r = c.get("/api/v1/tushare/macro/m",
              params={"m": "202604", "fields": "month,m0,m1,m2"})
    assert r.status_code == 200
    assert cap[-1][1]["fields"] == "month,m0,m1,m2"


# ---- pmi ----------------------------------------------------------

def test_pmi_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/macro/pmi")
    assert r.status_code == 400


def test_pmi_routes_to_cn_pmi(client):
    c, cap = client
    r = c.get("/api/v1/tushare/macro/pmi",
              params={"m": "202604"})
    assert r.status_code == 200
    assert cap[-1][0] == "cn_pmi"


def test_pmi_default_matches_official_manufacturing_columns(client):
    from core.cn_pmi_fields import DEFAULT_CN_PMI_FIELDS
    c, cap = client
    response=c.get("/api/v1/tushare/macro/pmi",params={"m":"202604"})
    assert response.status_code==200
    assert cap[-1][1]["fields"]=="month,pmi010000,pmi010400,pmi010500"==DEFAULT_CN_PMI_FIELDS
    item=response.json()["items"][0]
    assert item["pmi010000"]==49.3
    assert item["pmi010400"]==49.8
    assert item["pmi010500"]==49.4
    assert item["pmi020101"]==48.0
    assert item["pmi020301"]==52.4
    assert item["pmi020202"]==45.2


def test_pmi_case_normalization_never_merges_distinct_indicators(client):
    c,cap=client
    fields="MONTH,PMI010000,PMI010400,PMI010500,PMI020101,PMI020301,PMI020202"
    response=c.get("/api/v1/tushare/macro/pmi",params={"m":"202610","fields":fields})
    assert response.status_code==200
    assert cap[-1][1]["fields"]==fields.lower()


def test_pmi_no_manufacturing_value_is_synthesized_from_construction():
    from core.cn_pmi_fields import with_legacy_pmi_keys
    item=with_legacy_pmi_keys([{"PMI020101":48.0,"PMI020301":52.4,"PMI020202":45.2}])[0]
    assert item["pmi020101"]==48.0
    assert "pmi010000" not in item
    assert "pmi010400" not in item
    assert "pmi010500" not in item


# ---- error / limit -------------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp
    monkeypatch.setattr(
        tcp, "call",
        lambda *_a, **_k: (_ for _ in ()).throw(
            tcp.TushareSkillUnavailable("auth")
        ),
    )
    from routes import tushare_macro_routes
    app = FastAPI()
    app.include_router(tushare_macro_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/macro/gdp", params={"q": "2025Q4"})
    assert r.status_code == 503


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"month": f"2026{m:02d}", "m2": 3000000.0 + m * 100.0}
                for m in range(1, 12)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_macro_routes
    app = FastAPI()
    app.include_router(tushare_macro_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/macro/m",
              params={"start_m": "202601", "end_m": "202611",
                      "limit": 4})
    assert r.json()["count"] == 4
