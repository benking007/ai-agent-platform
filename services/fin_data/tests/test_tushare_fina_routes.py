"""Tushare A 股·财务路由（B2）测试 — 重点验证：
1. 三大表 + audit + indicator + mainbz + express 的 ts_code 必填
2. forecast 的 ts_code/ann_date 二选一校验
3. dividend / share_float 的 N 选一校验
4. repurchase 允许空查询（Tushare 默认返 2000 条）
5. mainbz 的 type=P/D/I 透传
6. forecast 的 type=预增 中文枚举透传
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
        "income": [
            {"ts_code": "600519.SH", "end_date": "20251231",
             "revenue": 1.7e11, "n_income": 8.5e10, "ebit": 1.1e11},
        ],
        "balancesheet": [
            {"ts_code": "600519.SH", "end_date": "20251231",
             "total_assets": 3.5e11, "total_liab": 5.2e10,
             "total_hldr_eqy_inc_min_int": 2.98e11},
        ],
        "cashflow": [
            {"ts_code": "600519.SH", "end_date": "20251231",
             "n_cashflow_act": 8.2e10, "n_cashflow_inv_act": -1.5e10,
             "n_cash_flows_fnc_act": -3.0e10},
        ],
        "fina_audit": [
            {"ts_code": "600519.SH", "end_date": "20251231",
             "audit_result": "标准无保留意见", "audit_fees": 5.0e6,
             "auditor": "立信会计师事务所"},
        ],
        "fina_indicator": [
            {"ts_code": "600519.SH", "end_date": "20251231",
             "roe": 30.2, "roa": 25.1, "grossprofit_margin": 91.5,
             "netprofit_margin": 50.0, "debt_to_assets": 14.8},
        ],
        "fina_mainbz": [
            {"ts_code": "600519.SH", "end_date": "20251231",
             "bz_item": "茅台酒", "bz_sales": 1.5e11, "bz_profit": 1.0e11,
             "type": "P"},
        ],
        "express": [
            {"ts_code": "600519.SH", "end_date": "20251231",
             "revenue": 1.71e11, "n_income": 8.5e10,
             "yoy_net_profit": 12.5},
        ],
        "forecast": [
            {"ts_code": "600519.SH", "ann_date": "20260115",
             "type": "预增", "p_change_min": 10.0, "p_change_max": 15.0},
        ],
        "dividend": [
            {"ts_code": "600519.SH", "ann_date": "20260420",
             "ex_date": "20260620", "cash_div_tax": 26.91,
             "stk_div": 0.0},
        ],
        "share_float": [
            {"ts_code": "300750.SZ", "ann_date": "20260415",
             "float_date": "20260520", "float_share": 5.0e8,
             "float_ratio": 0.12},
        ],
        "repurchase": [
            {"ts_code": "601318.SH", "ann_date": "20260330",
             "end_date": "20261231", "amount": 1.0e10,
             "vol": 1.5e8},
        ],
        "pledge_detail": [
            {"ts_code": "002047.SZ", "ann_date": "20260415",
             "holder_name": "深圳市XXX有限公司",
             "pledge_amount": 5.0e7, "start_date": "20260415",
             "end_date": "20270415", "is_release": "N"},
        ],
        "pledge_stat": [
            {"ts_code": "002047.SZ", "end_date": "20260331",
             "pledge_count": 12, "unrest_pledge": 8000.0,
             "rest_pledge": 2000.0, "total_share": 30000.0,
             "pledge_ratio": 33.33},
        ],
        "stk_holdernumber": [
            {"ts_code": "600519.SH", "ann_date": "20260815",
             "end_date": "20260630", "holder_num": 296404},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_fina_routes
    app = FastAPI()
    app.include_router(tushare_fina_routes.router)
    return TestClient(app), captured


# ---- statement (4) ts_code required ---------------------------------------

@pytest.mark.parametrize(
    "path,api",
    [
        ("/api/v1/tushare/fina/income", "income"),
        ("/api/v1/tushare/fina/balancesheet", "balancesheet"),
        ("/api/v1/tushare/fina/cashflow", "cashflow"),
        ("/api/v1/tushare/fina/audit", "fina_audit"),
    ],
)
def test_statement_routes_to_correct_api(client, path, api):
    c, cap = client
    r = c.get(path, params={"ts_code": "600519.SH", "period": "20251231"})
    assert r.status_code == 200
    assert cap[-1][0] == api


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/tushare/fina/income",
        "/api/v1/tushare/fina/balancesheet",
        "/api/v1/tushare/fina/cashflow",
        "/api/v1/tushare/fina/audit",
    ],
)
def test_statement_requires_ts_code(client, path):
    c, _ = client
    r = c.get(path)
    assert r.status_code == 422  # FastAPI missing required Query


def test_income_passes_report_and_comp_type(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/income",
        params={"ts_code": "600036.SH", "period": "20251231",
                "report_type": "1", "comp_type": "2"},
    )
    assert r.status_code == 200
    api, kw = cap[-1]
    assert api == "income"
    assert kw == {"ts_code": "600036.SH", "period": "20251231",
                  "report_type": "1", "comp_type": "2"}


def test_cashflow_passes_is_calc(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/cashflow",
        params={"ts_code": "600519.SH", "is_calc": 1},
    )
    assert r.status_code == 200
    assert cap[-1][1]["is_calc"] == 1


# ---- indicator family (4) ------------------------------------------------

def test_indicator(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/indicator",
        params={"ts_code": "600519.SH", "period": "20251231"},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "fina_indicator"
    assert r.json()["items"][0]["roe"] == 30.2


def test_mainbz_passes_type_p(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/mainbz",
        params={"ts_code": "600519.SH", "period": "20251231",
                "type": "P"},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "fina_mainbz"
    assert cap[-1][1]["type"] == "P"


def test_express(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/express",
        params={"ts_code": "600519.SH", "period": "20251231"},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "express"


def test_forecast_requires_ts_or_ann(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fina/forecast")
    assert r.status_code == 400
    assert "至少提供一个" in r.json()["error"]


def test_forecast_with_ann_date_and_chinese_type(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/forecast",
        params={"ann_date": "20260115", "type": "预增"},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "forecast"
    assert cap[-1][1]["type"] == "预增"


# ---- event family (3) -----------------------------------------------------

def test_dividend_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fina/dividend")
    assert r.status_code == 400


def test_dividend_with_ts_code(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/dividend",
        params={"ts_code": "600519.SH"},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "dividend"


def test_share_float_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fina/share-float")
    assert r.status_code == 400


def test_share_float_with_float_date(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/share-float",
        params={"float_date": "20260520"},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "share_float"
    assert cap[-1][1] == {"float_date": "20260520"}


def test_repurchase_allows_empty(client):
    """股票回购允许空查询（Tushare 默认返回 2000 条）。"""
    c, cap = client
    r = c.get("/api/v1/tushare/fina/repurchase")
    assert r.status_code == 200
    assert cap[-1][0] == "repurchase"
    assert cap[-1][1] == {}


def test_repurchase_with_dates(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/repurchase",
        params={"start_date": "20260101", "end_date": "20260430"},
    )
    assert r.status_code == 200
    assert cap[-1][1] == {"start_date": "20260101", "end_date": "20260430"}


# ---- pledge -------------------------------------------------------------

def test_pledge_detail_requires_ts_code(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fina/pledge-detail")
    assert r.status_code == 422


def test_pledge_detail_routes(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/pledge-detail",
        params={"ts_code": "002047.SZ"},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "pledge_detail"
    assert cap[-1][1] == {"ts_code": "002047.SZ"}


def test_pledge_stat_allows_empty(client):
    """pledge_stat 任选过滤"""
    c, cap = client
    r = c.get("/api/v1/tushare/fina/pledge-stat")
    assert r.status_code == 200
    assert cap[-1][0] == "pledge_stat"


def test_pledge_stat_with_end_date(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/pledge-stat",
        params={"ts_code": "002047.SZ", "end_date": "20260331"},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "pledge_stat"
    assert r.json()["items"][0]["pledge_ratio"] == 33.33


def test_holdernumber_requires_ts_code(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fina/holdernumber")
    assert r.status_code == 422


def test_holdernumber_routes(client):
    c, cap = client
    r = c.get(
        "/api/v1/tushare/fina/holdernumber",
        params={"ts_code": "600519.SH", "limit": 16},
    )
    assert r.status_code == 200
    assert cap[-1][0] == "stk_holdernumber"
    assert cap[-1][1]["ts_code"] == "600519.SH"
    assert r.json()["items"][0]["holder_num"] == 296404


# ---- error normalisation -------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp

    def boom(*_a, **_k):
        raise tcp.TushareSkillUnavailable("rate limit")

    monkeypatch.setattr(tcp, "call", boom)
    from routes import tushare_fina_routes
    app = FastAPI()
    app.include_router(tushare_fina_routes.router)
    c = TestClient(app)
    r = c.get(
        "/api/v1/tushare/fina/income",
        params={"ts_code": "600519.SH"},
    )
    assert r.status_code == 503
    assert "rate limit" in r.json()["error"]


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": "600519.SH", "end_date": f"2025{m:02d}30",
                 "revenue": 1e10 + m} for m in range(1, 50)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_fina_routes
    app = FastAPI()
    app.include_router(tushare_fina_routes.router)
    c = TestClient(app)
    r = c.get(
        "/api/v1/tushare/fina/income",
        params={"ts_code": "600519.SH", "limit": 8},
    )
    assert r.json()["count"] == 8
