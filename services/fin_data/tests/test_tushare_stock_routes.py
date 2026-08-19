"""Tushare A 股路由单元测试 — 与 ETF/fund/spot-fx 同模式：
拉一个最小 FastAPI app，把 tushare_client_pool.call 打桩，
验证路由→tushare API 的映射、必填参数、limit 截断、错误归一。
"""
from __future__ import annotations

import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    import clients.tushare_client_pool as tcp

    captured: list[tuple[str, dict]] = []

    canned = {
        "stock_basic": [
            {"ts_code": "600519.SH", "name": "贵州茅台",
             "market": "主板", "list_status": "L", "industry": "白酒"},
            {"ts_code": "000001.SZ", "name": "平安银行",
             "market": "主板", "list_status": "L", "industry": "银行"},
        ],
        "namechange": [
            {"ts_code": "000001.SZ", "name": "深发展A",
             "start_date": "19910403", "end_date": "20120726"},
        ],
        "stock_st": [
            {"ts_code": "000007.SZ", "name": "*ST全新",
             "trade_date": "20260430"},
        ],
        "trade_cal": [
            {"exchange": "SSE", "cal_date": "20260501", "is_open": 0},
            {"exchange": "SSE", "cal_date": "20260504", "is_open": 1},
        ],
        "stock_company": [
            {"ts_code": "600519.SH", "exchange": "SSE",
             "chairman": "张德芹", "reg_capital": 12.56e8,
             "city": "遵义", "introduction": "白酒龙头"},
        ],
        "stk_managers": [
            {"ts_code": "600519.SH", "name": "张德芹",
             "title": "董事长", "ann_date": "20240419"},
        ],
        "anns_d": [
            {"ts_code": "600519.SH", "ann_date": "20260420",
             "title": "2025年年报", "url": "https://x.cn/abc.pdf"},
        ],
        "daily": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "open": 1500.0, "high": 1520.0, "low": 1495.0,
             "close": 1510.0, "vol": 23456.0, "pct_chg": 0.66},
        ],
        "stk_weekly_monthly": [
            {"ts_code": "600519.SH", "trade_date": "20260425",
             "freq": "week", "open": 1480.0, "close": 1510.0},
        ],
        "stk_week_month_adj": [
            {"ts_code": "600519.SH", "trade_date": "20260425",
             "freq": "week", "open": 1480.0, "close": 1510.0,
             "adj_factor": 105.123},
        ],
        "adj_factor": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "adj_factor": float("nan")},  # NaN to exercise scrub
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)
    import data_mirror
    monkeypatch.setattr(data_mirror, "MIRROR_ENABLED", False)

    from routes import tushare_stock_routes
    app = FastAPI()
    app.include_router(tushare_stock_routes.router)
    return TestClient(app), captured


# ---- stock-basic ----------------------------------------------------------

def test_basic_no_args(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/basic")
    assert r.status_code == 200
    assert r.json()["count"] == 2
    assert cap[-1][0] == "stock_basic"
    assert cap[-1][1] == {}  # all None scrubbed


def test_basic_passes_filters(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/stock/basic",
        params={"list_status": "L", "exchange": "SSE", "is_hs": "H",
                "fields": "ts_code,name"},
    )
    assert r.status_code == 200
    assert cap[-1][1] == {
        "list_status": "L", "exchange": "SSE", "is_hs": "H",
        "fields": "ts_code,name",
    }


def test_namechange_passes_dates(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/stock/namechange",
        params={"ts_code": "000001.SZ", "start_date": "19900101"},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "namechange"
    assert cap[-1][1] == {"ts_code": "000001.SZ", "start_date": "19900101"}


def test_st_list_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/stock/st-list")
    assert r.status_code == 400
    assert "至少提供一个" in r.json()["error"]


def test_st_list_with_date(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/st-list",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "stock_st"
    assert cap[-1][1] == {"trade_date": "20260430"}


def test_trade_cal_passes_is_open(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/trade-cal",
              params={"start_date": "20260501", "end_date": "20260510",
                      "is_open": 1})
    assert r.status_code == 200
    assert cap[-1][0] == "trade_cal"
    assert cap[-1][1] == {"start_date": "20260501",
                          "end_date": "20260510", "is_open": 1}


# ---- stock-company --------------------------------------------------------

def test_company_passes_exchange(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/company",
              params={"exchange": "SSE", "fields": "ts_code,chairman"})
    assert r.status_code == 200
    assert cap[-1][0] == "stock_company"
    assert cap[-1][1] == {"exchange": "SSE", "fields": "ts_code,chairman"}


def test_managers_passes_ts_code(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/managers",
              params={"ts_code": "600519.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "stk_managers"
    assert cap[-1][1] == {"ts_code": "600519.SH"}


def test_anns_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/stock/anns")
    assert r.status_code == 400


def test_anns_routes_to_anns_d(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/anns",
              params={"ts_code": "600519.SH", "start_date": "20260101"})
    assert r.status_code == 200
    # Critical: tushare API name is anns_d, not anns.
    assert cap[-1][0] == "anns_d"
    assert r.json()["items"][0]["url"].endswith(".pdf")


# ---- stock-quote ----------------------------------------------------------

def test_daily_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/stock/quote/daily")
    assert r.status_code == 400


def test_daily_with_ts_code(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/quote/daily",
              params={"ts_code": "600519.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "daily"
    assert cap[-1][1] == {"ts_code": "600519.SH", "trade_date": "20260430"}


def test_weekly_routes_with_freq_week(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/quote/weekly",
              params={"ts_code": "600519.SH", "start_date": "20260101"})
    assert r.status_code == 200
    api, kw = cap[-1]
    # Critical: weekly + monthly share `stk_weekly_monthly` with freq.
    assert api == "stk_weekly_monthly"
    assert kw == {"ts_code": "600519.SH", "start_date": "20260101",
                  "freq": "week"}


def test_monthly_routes_with_freq_month(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/quote/monthly",
              params={"ts_code": "600519.SH", "end_date": "20260430"})
    assert r.status_code == 200
    api, kw = cap[-1]
    assert api == "stk_weekly_monthly"
    assert kw["freq"] == "month"


def test_weekly_adj_routes_with_freq_week(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/quote/weekly-adj",
              params={"ts_code": "600519.SH", "start_date": "20260101"})
    assert r.status_code == 200
    api, kw = cap[-1]
    assert api == "stk_week_month_adj"
    assert kw["freq"] == "week"


def test_monthly_adj_routes_with_freq_month(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/quote/monthly-adj",
              params={"ts_code": "600519.SH"})
    assert r.status_code == 200
    api, kw = cap[-1]
    assert api == "stk_week_month_adj"
    assert kw["freq"] == "month"


def test_weekly_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/stock/quote/weekly")
    assert r.status_code == 400


def test_adj_factor_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/stock/quote/adj-factor")
    assert r.status_code == 400


def test_adj_factor_scrubs_nan(client):
    """adj_factor canned row carries NaN — verify it serializes as JSON null."""
    c, _ = client
    r = c.get("/api/v1/tushare/stock/quote/adj-factor",
              params={"ts_code": "600519.SH"})
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert item["adj_factor"] is None  # NaN → None for FastAPI JSON encoder


# ---- error normalisation --------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp

    def boom(*_a, **_k):
        raise tcp.TushareSkillUnavailable("rate limit exceeded")

    monkeypatch.setattr(tcp, "call", boom)
    from routes import tushare_stock_routes
    app = FastAPI()
    app.include_router(tushare_stock_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/stock/basic")
    assert r.status_code == 503
    assert "rate limit" in r.json()["error"]


def test_limit_truncates_response(monkeypatch):
    """Force a fake to return many rows so we can exercise the limit cap."""
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"60{i:04d}.SH", "name": f"S{i}",
                 "market": "主板", "list_status": "L"} for i in range(80)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_stock_routes
    app = FastAPI()
    app.include_router(tushare_stock_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/stock/basic", params={"limit": 7})
    assert r.json()["count"] == 7
