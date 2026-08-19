"""Tushare 公募基金路由单元测试 — 与 ETF 路由测试同模式：
拉一个最小 FastAPI app，把 tushare_client_pool 的 call/health/cache_stats
打桩成假数据，验证路由→tushare API 的映射、必填参数、limit 截断、错误归一。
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
        "fund_basic": [
            {"ts_code": "510330.SH", "name": "沪深300ETF华夏",
             "management": "华夏基金", "fund_type": "股票型"},
            {"ts_code": "159919.SZ", "name": "沪深300ETF",
             "management": "嘉实基金", "fund_type": "股票型"},
        ],
        "fund_company": [
            {"name": "华夏基金管理有限公司", "shortname": "华夏基金",
             "province": "北京", "city": "北京"},
        ],
        "fund_manager": [
            {"ts_code": "510330.SH", "name": "张坤", "gender": "M",
             "birth_year": "1982", "begin_date": "20120928"},
        ],
        "fund_share": [
            {"ts_code": "510330.SH", "trade_date": "20260430",
             "fd_share": 1855194.98, "market": "SH"},
        ],
        "fund_nav": [
            {"ts_code": "510330.SH", "ann_date": "20260430",
             "nav_date": "20260430", "unit_nav": 4.012, "accum_nav": 5.222},
        ],
        "fund_div": [
            {"ts_code": "510330.SH", "ann_date": "20251210",
             "ex_date": "20251215", "pay_date": "20251220"},
        ],
        "fund_portfolio": [
            {"ts_code": "510330.SH", "end_date": "20251231",
             "symbol": "600519", "mkv": 1.2e8, "amount": 80000.0,
             "stk_mkv_ratio": 0.05},
        ],
        "fund_factor_pro": [
            {"ts_code": "510330.SH", "trade_date": "20260430",
             "open": 4.0, "close": 4.012},
        ],
        "fund_sales_ratio": [
            {"year": 2024, "bank": 23.5, "sec_comp": 12.1,
             "fund_comp": 22.3, "indep_comp": 38.0, "rests": 4.1},
        ],
        "fund_sales_vol": [
            {"year": 2025, "quarter": "Q1", "inst_name": "蚂蚁基金",
             "fund_scale": 7000.0, "scale": 13000.0, "rank": 1},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_fund_routes
    app = FastAPI()
    app.include_router(tushare_fund_routes.router)
    return TestClient(app), captured


# ---- reference ------------------------------------------------------------

def test_basic_default_market_e(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/basic")
    assert r.status_code == 200
    assert r.json()["count"] == 2
    api, kw = cap[-1]
    assert api == "fund_basic"
    assert kw == {"market": "E"}  # None scrubbed


def test_basic_passes_status_and_fields(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/basic",
              params={"market": "O", "status": "L", "fields": "ts_code,name"})
    assert r.status_code == 200
    assert cap[-1][1] == {"market": "O", "status": "L", "fields": "ts_code,name"}


def test_company_no_args(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/company")
    assert r.status_code == 200
    assert r.json()["items"][0]["shortname"] == "华夏基金"
    assert cap[-1][0] == "fund_company"


def test_manager_pagination_alias(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/manager",
              params={"name": "张坤", "page_limit": 100, "offset": 0})
    assert r.status_code == 200
    api, kw = cap[-1]
    assert api == "fund_manager"
    # page_limit was aliased onto tushare's `limit` kwarg.
    assert kw == {"name": "张坤", "limit": 100, "offset": 0}


def test_share_passes_filters(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/share",
              params={"ts_code": "510330.SH", "start_date": "20260101"})
    assert r.status_code == 200
    assert cap[-1][0] == "fund_share"
    assert cap[-1][1] == {"ts_code": "510330.SH", "start_date": "20260101"}


# ---- nav / div ------------------------------------------------------------

def test_nav_requires_one_of_ts_or_date(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fund/nav")
    assert r.status_code == 400
    assert "至少提供一个" in r.json()["error"]


def test_nav_with_ts_code(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/nav",
              params={"ts_code": "510330.SH", "start_date": "20260101",
                      "end_date": "20260501"})
    assert r.status_code == 200
    assert cap[-1][0] == "fund_nav"
    assert r.json()["items"][0]["unit_nav"] == 4.012


def test_div_requires_at_least_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fund/div")
    assert r.status_code == 400


def test_div_with_ts_code(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/div", params={"ts_code": "510330.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "fund_div"
    assert cap[-1][1] == {"ts_code": "510330.SH"}


# ---- portfolio / factor ---------------------------------------------------

def test_portfolio_requires_one_of_three(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fund/portfolio")
    assert r.status_code == 400


def test_portfolio_with_period(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/portfolio",
              params={"ts_code": "510330.SH", "period": "20251231"})
    assert r.status_code == 200
    assert cap[-1][0] == "fund_portfolio"
    assert r.json()["items"][0]["mkv"] == 1.2e8


def test_factor_routes_to_fund_factor_pro(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/factor",
              params={"ts_code": "510330.SH"})
    assert r.status_code == 200
    # Critical: tushare api is fund_factor_pro, not fund_factor.
    assert cap[-1][0] == "fund_factor_pro"


# ---- sales ----------------------------------------------------------------

def test_sales_ratio_no_args(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/sales-ratio")
    assert r.status_code == 200
    assert cap[-1][0] == "fund_sales_ratio"
    assert r.json()["items"][0]["bank"] == 23.5


def test_sales_vol_with_filter(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fund/sales-vol",
              params={"year": "2025", "quarter": "Q1"})
    assert r.status_code == 200
    assert cap[-1][0] == "fund_sales_vol"
    assert cap[-1][1] == {"year": "2025", "quarter": "Q1"}


# ---- error normalisation --------------------------------------------------

def test_upstream_error_becomes_503(client, monkeypatch):
    import clients.tushare_client_pool as tcp

    def boom(*_a, **_k):
        raise tcp.TushareSkillUnavailable("rate limit exceeded")

    monkeypatch.setattr(tcp, "call", boom)
    c, _ = client
    r = c.get("/api/v1/tushare/fund/basic")
    assert r.status_code == 503
    assert "rate limit" in r.json()["error"]


def test_limit_truncates_response(client, monkeypatch):
    """Force a fake to return many rows so we can exercise the limit cap."""
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"f{i}.SH", "name": f"基金{i}",
                 "management": "x", "fund_type": "股票型"} for i in range(50)]

    monkeypatch.setattr(tcp, "call", many)
    c, _ = client
    r = c.get("/api/v1/tushare/fund/basic", params={"limit": 5})
    assert r.json()["count"] == 5
