"""Tushare 美股（B5）测试 — 重点验证：
1. 4 个财报端点的 ts_code 必填
2. us_daily_adj 的 exchange=NAS/NYS/OTC 透传
3. us_basic 的 page_limit alias→limit 透传（与 fund_manager 同模式）
4. us_adjfactor / us_daily_adj 路由名正确（不是 us_factor / us_qfq）
5. ind_name + Q1/Q2/Q3/Q4 透传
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
        "us_basic": [
            {"ts_code": "AAPL", "name": "Apple Inc.",
             "classify": "Technology", "list_date": "19801212",
             "delist_date": None, "exchange": "NAS"},
            {"ts_code": "MSFT", "name": "Microsoft Corporation",
             "classify": "Technology", "list_date": "19860313",
             "exchange": "NAS"},
        ],
        "us_tradecal": [
            {"cal_date": "20260518", "is_open": 0},  # Sunday
            {"cal_date": "20260519", "is_open": 1},  # Monday
        ],
        "us_daily": [
            {"ts_code": "AAPL", "trade_date": "20260430",
             "open": 215.5, "high": 220.0, "low": 213.8,
             "close": 218.5, "vol": 50000000.0},
        ],
        "us_daily_adj": [
            {"ts_code": "AAPL", "trade_date": "20260430",
             "open": 215.0, "close": 218.0, "adj_factor": 0.998},
        ],
        "us_adjfactor": [
            {"ts_code": "AAPL", "trade_date": "20260430",
             "adj_factor": 0.998},
        ],
        "us_fina_indicator": [
            {"ts_code": "AAPL", "end_date": "20251231",
             "report_type": "Q4", "roe": 145.0, "roa": 28.0,
             "grossprofit_margin": 46.5},
        ],
        "us_income": [
            {"ts_code": "AAPL", "end_date": "20251231",
             "ind_name": "Net sales", "value": 4.2e11,
             "report_type": "Q4"},
        ],
        "us_balancesheet": [
            {"ts_code": "AAPL", "end_date": "20251231",
             "ind_name": "Total assets", "value": 3.5e11,
             "report_type": "Q4"},
        ],
        "us_cashflow": [
            {"ts_code": "AAPL", "end_date": "20251231",
             "ind_name": "Operating cash flow", "value": 1.1e11,
             "report_type": "Q4"},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_us_routes
    app = FastAPI()
    app.include_router(tushare_us_routes.router)
    return TestClient(app), captured


# ---- us-quote ------------------------------------------------------------

def test_basic_no_args(client):
    c, cap = client
    r = c.get("/api/v1/tushare/us/basic")
    assert r.status_code == 200
    assert cap[-1][0] == "us_basic"
    assert r.json()["count"] == 2


def test_basic_classify_filter(client):
    c, cap = client
    r = c.get("/api/v1/tushare/us/basic",
              params={"classify": "Technology"})
    assert r.status_code == 200
    assert cap[-1][1] == {"classify": "Technology"}


def test_basic_page_limit_alias(client):
    """page_limit alias → tushare 端的 limit 参数"""
    c, cap = client
    r = c.get("/api/v1/tushare/us/basic",
              params={"page_limit": "500", "offset": "0"})
    assert r.status_code == 200
    api, kw = cap[-1]
    assert api == "us_basic"
    assert kw == {"limit": "500", "offset": "0"}


def test_tradecal(client):
    c, cap = client
    r = c.get("/api/v1/tushare/us/trade-cal",
              params={"start_date": "20260518", "end_date": "20260524"})
    assert r.status_code == 200
    assert cap[-1][0] == "us_tradecal"


def test_daily_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/us/quote/daily")
    assert r.status_code == 400


def test_daily_with_ts(client):
    c, cap = client
    r = c.get("/api/v1/tushare/us/quote/daily",
              params={"ts_code": "AAPL", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "us_daily"
    assert r.json()["items"][0]["close"] == 218.5


def test_daily_adj_with_exchange_only(client):
    """exchange 也算"至少一个过滤"，因为按交易所拉单日全市场是合法用法"""
    c, cap = client
    r = c.get("/api/v1/tushare/us/quote/daily-adj",
              params={"trade_date": "20260430", "exchange": "NAS"})
    assert r.status_code == 200
    api, kw = cap[-1]
    assert api == "us_daily_adj"
    assert kw["exchange"] == "NAS"


def test_daily_adj_with_only_exchange(client):
    """只给 exchange（不给 ts/date）也允许，因为这是拉某交易所全量的合法路径。"""
    c, cap = client
    r = c.get("/api/v1/tushare/us/quote/daily-adj",
              params={"exchange": "NAS"})
    assert r.status_code == 200
    assert cap[-1][1] == {"exchange": "NAS"}


def test_daily_adj_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/us/quote/daily-adj")
    assert r.status_code == 400


def test_adj_factor_routes_to_us_adjfactor(client):
    """美股复权因子 → us_adjfactor（不是 us_factor）"""
    c, cap = client
    r = c.get("/api/v1/tushare/us/quote/adj-factor",
              params={"ts_code": "AAPL"})
    assert r.status_code == 200
    assert cap[-1][0] == "us_adjfactor"


def test_adj_factor_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/us/quote/adj-factor")
    assert r.status_code == 400


# ---- us-fina (4 ts_code required) ----------------------------------------

@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/tushare/us/fina/indicator",
        "/api/v1/tushare/us/fina/income",
        "/api/v1/tushare/us/fina/balancesheet",
        "/api/v1/tushare/us/fina/cashflow",
    ],
)
def test_fina_requires_ts_code(client, path):
    c, _ = client
    r = c.get(path)
    assert r.status_code == 422


@pytest.mark.parametrize(
    "path,api",
    [
        ("/api/v1/tushare/us/fina/indicator", "us_fina_indicator"),
        ("/api/v1/tushare/us/fina/income", "us_income"),
        ("/api/v1/tushare/us/fina/balancesheet", "us_balancesheet"),
        ("/api/v1/tushare/us/fina/cashflow", "us_cashflow"),
    ],
)
def test_fina_routes_correctly(client, path, api):
    c, cap = client
    r = c.get(path, params={"ts_code": "AAPL", "period": "20251231"})
    assert r.status_code == 200
    assert cap[-1][0] == api


def test_indicator_passes_quarterly_report_type(client):
    c, cap = client
    r = c.get("/api/v1/tushare/us/fina/indicator",
              params={"ts_code": "AAPL", "report_type": "Q4"})
    assert r.status_code == 200
    assert cap[-1][1]["report_type"] == "Q4"


def test_empty_us_indicator_uses_sparse_fallback(client, monkeypatch):
    import data_mirror
    from routes import tushare_us_routes

    monkeypatch.setattr(data_mirror, "MIRROR_ENABLED", False)
    monkeypatch.setattr(
        tushare_us_routes,
        "_us_fina_call",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(
        "clients.us_sparse_fina.rows_for",
        lambda ts_code, table, limit=3: [{
            "ts_code": ts_code,
            "end_date": "20251231",
            "operate_income": 371444000000,
            "parent_holder_netprofit": 66968000000,
            "currency": "USD",
            "_source": "sec/companyfacts",
        }] if table == "indicator" else [],
    )
    c, _cap = client
    response = c.get("/api/v1/tushare/us/fina/indicator", params={"ts_code": "BRK.B", "limit": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["_fallback"] == "tushare_us_finance_empty"
    assert body["_source"] == "sec/companyfacts"
    assert body["items"][0]["operate_income"] == 371444000000
    assert body["items"][0]["parent_holder_netprofit"] == 66968000000


def test_income_passes_ind_name(client):
    c, cap = client
    r = c.get("/api/v1/tushare/us/fina/income",
              params={"ts_code": "AAPL", "ind_name": "Net sales"})
    assert r.status_code == 200
    assert cap[-1][1]["ind_name"] == "Net sales"


# ---- error / limit -------------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp

    def boom(*_a, **_k):
        raise tcp.TushareSkillUnavailable("us auth missing")

    monkeypatch.setattr(tcp, "call", boom)
    from routes import tushare_us_routes
    app = FastAPI()
    app.include_router(tushare_us_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/us/basic")
    assert r.status_code == 503


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"T{i:03d}", "trade_date": "20260430",
                 "close": 100.0 + i} for i in range(60)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_us_routes
    app = FastAPI()
    app.include_router(tushare_us_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/us/quote/daily",
              params={"trade_date": "20260430", "limit": 7})
    assert r.json()["count"] == 7
