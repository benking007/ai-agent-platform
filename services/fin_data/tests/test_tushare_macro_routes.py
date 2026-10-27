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
                "PMI020101": 50.5,
                "PMI020301": 51.2,
                "PMI020202": 49.8,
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


def test_pmi_default_fields_hit_ingested_columns(client):
    """缺省 fields 必须是 macro_store 正在读的列，而不是文档旧名 pmi010000。"""
    from core.cn_pmi_fields import DEFAULT_CN_PMI_FIELDS
    from core.macro_store import CN_PMI_FIELDS

    c, cap = client
    r = c.get("/api/v1/tushare/macro/pmi", params={"m": "202604"})
    assert r.status_code == 200
    assert cap[-1][1]["fields"] == DEFAULT_CN_PMI_FIELDS
    ingested = {names[0] for _indicator, names in CN_PMI_FIELDS}
    assert ingested <= set(DEFAULT_CN_PMI_FIELDS.split(","))
    assert "pmi010000" not in DEFAULT_CN_PMI_FIELDS
    item = r.json()["items"][0]
    assert item["pmi020101"] == 50.5
    assert item["PMI020101"] == 50.5
    assert item["PMI020301"] == 51.2
    assert item["PMI020202"] == 49.8
    # 旧读者仍能取到制造业 / 生产，且不覆盖已有规范列。
    assert item["pmi010000"] == 50.5
    assert item["pmi010400"] == 51.2
    assert item["month"] == "202604"


def test_pmi_legacy_field_names_resolve_to_canonical(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/macro/pmi",
        params={
            "start_m": "202601",
            "end_m": "202604",
            "fields": "month,pmi010000,pmi010400",
        },
    )
    assert r.status_code == 200
    assert cap[-1][1]["fields"] == "month,pmi020101,pmi020301"


def test_pmi_fields_forwarded_upstream_are_lowercase(client):
    """fields 原样进 tushare。缺省和大写/旧名改写后都必须全是小写。"""
    from core.cn_pmi_fields import DEFAULT_CN_PMI_FIELDS

    c, cap = client
    cases = [
        ({"m": "202604"}, "month,pmi020101,pmi020301,pmi020202"),
        (
            {"m": "202604", "fields": "MONTH,PMI020101,PMI020301,PMI020202"},
            "month,pmi020101,pmi020301,pmi020202",
        ),
        (
            {
                "start_m": "202601",
                "end_m": "202604",
                "fields": "MONTH,pmi010000,pmi010400,PMI020202",
            },
            "month,pmi020101,pmi020301,pmi020202",
        ),
        ({"m": "202604", "fields": "PMI030000"}, "pmi030000"),
    ]
    for params, expected in cases:
        r = c.get("/api/v1/tushare/macro/pmi", params=params)
        assert r.status_code == 200, params
        forwarded = cap[-1][1]["fields"]
        assert forwarded == expected
        assert forwarded == forwarded.lower()
        assert "PMI020101" not in forwarded.split(",")
        assert "MONTH" not in forwarded.split(",")
    assert DEFAULT_CN_PMI_FIELDS == "month,pmi020101,pmi020301,pmi020202"
    assert "PMI020101" not in DEFAULT_CN_PMI_FIELDS
    assert "MONTH" not in DEFAULT_CN_PMI_FIELDS


def test_lowercase_upstream_rows_still_expose_friendly_names():
    from core.cn_pmi_fields import with_legacy_pmi_keys

    rows = with_legacy_pmi_keys(
        [
            {
                "month": "202604",
                "pmi020101": 50.5,
                "pmi020301": 51.2,
                "pmi020202": 49.8,
            }
        ]
    )
    item = rows[0]
    assert item["month"] == "202604"
    assert item["MONTH"] == "202604"
    assert item["pmi020101"] == 50.5
    assert item["PMI020101"] == 50.5
    assert item["pmi010000"] == 50.5
    assert item["PMI020301"] == 51.2
    assert item["pmi010400"] == 51.2
    assert item["PMI020202"] == 49.8

    kept = with_legacy_pmi_keys(
        [{"MONTH": "202604", "month": "keep", "PMI020101": 50.5, "pmi010000": 1.0}]
    )[0]
    assert kept["month"] == "keep"
    assert kept["pmi010000"] == 1.0
    assert kept["pmi020101"] == 50.5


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
