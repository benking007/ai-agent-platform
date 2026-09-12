"""Tushare 港股 + 港股通（B4）测试 — 重点验证：
1. ts_code 必填的 6 个端点（mins / realtime / fina×4）
2. hk_mins 的 freq 必填
3. hk_fina_indicator 的 Q1/Q2/Q3/Q4 中文 report_type 透传
4. ggt_monthly 用 month/start_month/end_month（YYYYMM）而非 trade_date
5. hk_adjfactor（不是 fund_adj 也不是 hk_factor）
6. ggt_top10 ts_code/trade_date 二选一
7. ind_name 仅港股财报独有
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
        "hk_basic": [
            {"ts_code": "00700.HK", "name": "腾讯控股",
             "fullname": "腾讯控股有限公司", "list_date": "20040616",
             "list_status": "L", "trade_unit": 100.0,
             "isin": "KYG875721634", "curr_type": "HKD"},
        ],
        "hk_tradecal": [
            {"cal_date": "20260501", "is_open": 0},
            {"cal_date": "20260502", "is_open": 1},
        ],
        "hk_daily": [
            {"ts_code": "00700.HK", "trade_date": "20260430",
             "open": 380.0, "high": 384.5, "low": 378.2,
             "close": 382.6, "vol": 12345678.0},
        ],
        "hk_daily_adj": [
            {"ts_code": "00700.HK", "trade_date": "20260430",
             "open": 378.0, "close": 380.6, "adj_factor": 0.99476},
        ],
        "hk_adjfactor": [
            {"ts_code": "00700.HK", "trade_date": "20260430",
             "adj_factor": 0.99476},
        ],
        "hk_mins": [
            {"ts_code": "00700.HK", "trade_time": "2026-04-30 09:30:00",
             "freq": "5min", "open": 380.0, "close": 380.5},
        ],
        "rt_hk_k": [
            {"ts_code": "00700.HK", "trade_date": "20260501",
             "open": 382.0, "close": 384.5},
        ],
        "hk_fina_indicator": [
            {"ts_code": "00700.HK", "end_date": "20251231",
             "report_type": "Q4", "roe": 22.5, "roa": 11.0,
             "grossprofit_margin": 50.5},
        ],
        "hk_income": [
            {"ts_code": "00700.HK", "end_date": "20251231",
             "ind_name": "营业额", "value": 6.5e11},
        ],
        "hk_balancesheet": [
            {"ts_code": "00700.HK", "end_date": "20251231",
             "ind_name": "总资产", "value": 1.8e12},
        ],
        "hk_cashflow": [
            {"ts_code": "00700.HK", "end_date": "20251231",
             "ind_name": "经营活动现金流量净额", "value": 2.5e11},
        ],
        "ggt_top10": [
            {"ts_code": "00700.HK", "trade_date": "20260430",
             "name": "腾讯控股", "rank": 1, "amount": 5.0e9,
             "net_amount": 1.5e9, "market_type": "2"},
        ],
        "ggt_daily": [
            {"trade_date": "20260430", "buy_amount": 250e8,
             "sell_amount": 200e8, "net_amount": 50e8},
        ],
        "ggt_monthly": [
            {"month": "202604", "total_amount": 8000e8,
             "buy_amount": 4500e8, "sell_amount": 3500e8},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_hk_routes
    app = FastAPI()
    app.include_router(tushare_hk_routes.router)
    return TestClient(app), captured


# ---- hk-basic ------------------------------------------------------------

def test_basic_no_args(client):
    c, cap = client
    r = c.get("/api/v1/tushare/hk/basic")
    assert r.status_code == 200
    assert cap[-1][0] == "hk_basic"
    assert r.json()["items"][0]["curr_type"] == "HKD"


def test_tradecal(client):
    c, cap = client
    r = c.get("/api/v1/tushare/hk/trade-cal",
              params={"start_date": "20260501", "end_date": "20260507"})
    assert r.status_code == 200
    assert cap[-1][0] == "hk_tradecal"


# ---- hk-quote ------------------------------------------------------------

def test_daily_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/hk/quote/daily")
    assert r.status_code == 400


def test_daily_with_ts(client):
    c, cap = client
    r = c.get("/api/v1/tushare/hk/quote/daily",
              params={"ts_code": "00700.HK", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "hk_daily"


def test_daily_adj_routes_to_hk_daily_adj(client):
    c, cap = client
    r = c.get("/api/v1/tushare/hk/quote/daily-adj",
              params={"ts_code": "00700.HK"})
    assert r.status_code == 200
    assert cap[-1][0] == "hk_daily_adj"


def test_adj_factor_routes_to_hk_adjfactor(client):
    """港股复权因子 → hk_adjfactor（不是 fund_adj 或 hk_factor）"""
    c, cap = client
    r = c.get("/api/v1/tushare/hk/quote/adj-factor",
              params={"ts_code": "00700.HK"})
    assert r.status_code == 200
    assert cap[-1][0] == "hk_adjfactor"


def test_mins_requires_ts_and_freq(client):
    c, _ = client
    # Missing both
    r = c.get("/api/v1/tushare/hk/quote/mins")
    assert r.status_code == 422
    # Missing freq
    r = c.get("/api/v1/tushare/hk/quote/mins",
              params={"ts_code": "00700.HK"})
    assert r.status_code == 422


def test_mins_with_ts_and_freq(client):
    c, cap = client
    r = c.get("/api/v1/tushare/hk/quote/mins",
              params={"ts_code": "00700.HK", "freq": "5min",
                      "start_date": "2026-04-30 09:30:00",
                      "end_date": "2026-04-30 16:00:00"})
    assert r.status_code == 200
    assert cap[-1][0] == "hk_mins"
    assert cap[-1][1]["freq"] == "5min"


def test_realtime_requires_ts(client):
    c, _ = client
    r = c.get("/api/v1/tushare/hk/quote/realtime")
    assert r.status_code == 422


def test_realtime_routes_to_rt_hk_k(client):
    c, cap = client
    r = c.get("/api/v1/tushare/hk/quote/realtime",
              params={"ts_code": "00700.HK"})
    assert r.status_code == 200
    assert cap[-1][0] == "rt_hk_k"


# ---- hk-fina (4 ts_code required) ----------------------------------------

@pytest.mark.parametrize(
    "path,api",
    [
        ("/api/v1/tushare/hk/fina/indicator", "hk_fina_indicator"),
        ("/api/v1/tushare/hk/fina/income", "hk_income"),
        ("/api/v1/tushare/hk/fina/balancesheet", "hk_balancesheet"),
        ("/api/v1/tushare/hk/fina/cashflow", "hk_cashflow"),
    ],
)
def test_fina_requires_ts_code(client, path, api):
    c, _ = client
    r = c.get(path)
    assert r.status_code == 422


@pytest.mark.parametrize(
    "path,api",
    [
        ("/api/v1/tushare/hk/fina/indicator", "hk_fina_indicator"),
        ("/api/v1/tushare/hk/fina/income", "hk_income"),
        ("/api/v1/tushare/hk/fina/balancesheet", "hk_balancesheet"),
        ("/api/v1/tushare/hk/fina/cashflow", "hk_cashflow"),
    ],
)
def test_fina_routes_correctly(client, path, api):
    c, cap = client
    r = c.get(path, params={"ts_code": "00700.HK", "period": "20251231"})
    assert r.status_code == 200
    assert cap[-1][0] == api


def test_indicator_passes_quarterly_report_type(client):
    """Q1/Q2/Q3/Q4 中文 report_type（与 A 股 income 不同）"""
    c, cap = client
    r = c.get("/api/v1/tushare/hk/fina/indicator",
              params={"ts_code": "00700.HK", "period": "20251231",
                      "report_type": "Q4"})
    assert r.status_code == 200
    assert cap[-1][1]["report_type"] == "Q4"


def test_income_passes_ind_name(client):
    """港股财报独有的 ind_name 透传"""
    c, cap = client
    r = c.get("/api/v1/tushare/hk/fina/income",
              params={"ts_code": "00700.HK", "ind_name": "营业额"})
    assert r.status_code == 200
    assert cap[-1][1]["ind_name"] == "营业额"


# ---- hk-ggt --------------------------------------------------------------

def test_ggt_top10_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/hk/ggt/top10")
    assert r.status_code == 400
    err = r.json()["error"]
    assert "ts_code" in err
    assert "trade_date" in err
    assert "至少提供一个" in err


def test_ggt_top10_openapi_documents_one_of():
    from routes import tushare_hk_routes

    app = FastAPI()
    app.include_router(tushare_hk_routes.router)
    params = {
        item["name"]: item
        for item in app.openapi()["paths"]["/api/v1/tushare/hk/ggt/top10"]["get"][
            "parameters"
        ]
    }
    assert params["ts_code"].get("required") is not True
    assert params["trade_date"].get("required") is not True
    assert "ts_code / trade_date 至少传一个" in params["ts_code"]["description"]
    assert "ts_code / trade_date 至少传一个" in params["trade_date"]["description"]


def test_ggt_top10_with_market_type(client):
    c, cap = client
    r = c.get("/api/v1/tushare/hk/ggt/top10",
              params={"trade_date": "20260430", "market_type": "2"})
    assert r.status_code == 200
    assert cap[-1][0] == "ggt_top10"
    assert cap[-1][1]["market_type"] == "2"


def test_ggt_daily(client):
    c, cap = client
    r = c.get("/api/v1/tushare/hk/ggt/daily",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "ggt_daily"


def test_ggt_monthly_uses_month_param(client):
    """ggt_monthly 用 month 不用 trade_date"""
    c, cap = client
    r = c.get("/api/v1/tushare/hk/ggt/monthly",
              params={"month": "202604"})
    assert r.status_code == 200
    assert cap[-1][0] == "ggt_monthly"
    assert cap[-1][1] == {"month": "202604"}
    # Make sure trade_date NOT injected
    assert "trade_date" not in cap[-1][1]


def test_ggt_monthly_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/hk/ggt/monthly")
    assert r.status_code == 400


def test_ggt_monthly_range(client):
    c, cap = client
    r = c.get("/api/v1/tushare/hk/ggt/monthly",
              params={"start_month": "202601", "end_month": "202604"})
    assert r.status_code == 200
    assert cap[-1][1] == {"start_month": "202601", "end_month": "202604"}


# ---- error / limit -------------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp

    def boom(*_a, **_k):
        raise tcp.TushareSkillUnavailable("hk auth missing")

    monkeypatch.setattr(tcp, "call", boom)
    from routes import tushare_hk_routes
    app = FastAPI()
    app.include_router(tushare_hk_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/hk/basic")
    assert r.status_code == 503


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"0{i:04d}.HK", "trade_date": "20260430",
                 "close": 100.0 + i} for i in range(60)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_hk_routes
    app = FastAPI()
    app.include_router(tushare_hk_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/hk/quote/daily",
              params={"trade_date": "20260430", "limit": 8})
    assert r.json()["count"] == 8
