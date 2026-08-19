"""Tushare 指数（C1）测试 — 重点验证：
1. rt_idx_k 的 ts_code 必填
2. 4 家行业指数体系（SW/CI/DC/THS）路由到正确 api_name
3. dc_daily 的 idx_type 中文枚举透传
4. index_classify 的 src=SW2014/SW2021 透传
5. index_member_all（申万）和 ci_index_member（中信）正确区分
6. 至少一个过滤校验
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
        "index_basic": [
            {"ts_code": "000001.SH", "name": "上证指数",
             "market": "SSE", "publisher": "中证公司",
             "category": "综合指数", "base_date": "19901219",
             "base_point": 100.0},
            {"ts_code": "399300.SZ", "name": "沪深300",
             "market": "SZSE", "publisher": "中证公司"},
        ],
        "index_classify": [
            {"index_code": "801010.SI", "industry_name": "农林牧渔",
             "level": "L1", "src": "SW2021"},
        ],
        "index_daily": [
            {"ts_code": "000001.SH", "trade_date": "20260430",
             "close": 3300.5, "open": 3290.0, "high": 3305.0,
             "low": 3285.0, "vol": 3.2e8, "amount": 4.5e11},
        ],
        "index_weekly": [
            {"ts_code": "000300.SH", "trade_date": "20260425",
             "close": 4001.2, "vol": 1.5e9},
        ],
        "index_monthly": [
            {"ts_code": "000300.SH", "trade_date": "20260430",
             "close": 4050.6, "vol": 6.5e9},
        ],
        "rt_idx_k": [
            {"ts_code": "000001.SH", "trade_date": "20260501",
             "close": 3320.0},
        ],
        "idx_factor_pro": [
            {"ts_code": "000300.SH", "trade_date": "20260430",
             "macd": 1.2, "kdj_k": 65.0, "rsi_6": 58.0},
        ],
        "index_global": [
            {"ts_code": "SPX", "trade_date": "20260430",
             "close": 5800.5, "open": 5780.0},
        ],
        "index_weight": [
            {"index_code": "000300.SH", "con_code": "600519.SH",
             "trade_date": "20260430", "weight": 4.5},
        ],
        "index_member_all": [
            {"l1_code": "801080.SI", "l1_name": "电子",
             "l2_code": "801081.SI", "l2_name": "半导体",
             "ts_code": "688981.SH", "name": "中芯国际", "is_new": "Y"},
        ],
        "ci_index_member": [
            {"l1_code": "CI005001.WI", "ts_code": "000001.SZ",
             "name": "平安银行", "is_new": "Y"},
        ],
        "sw_daily": [
            {"ts_code": "801080.SI", "trade_date": "20260430",
             "close": 4500.0, "pct_change": 1.2},
        ],
        "ci_daily": [
            {"ts_code": "CI005001.WI", "trade_date": "20260430",
             "close": 1850.0, "pct_change": 0.5},
        ],
        "dc_daily": [
            {"ts_code": "BK0476.DC", "trade_date": "20260430",
             "close": 1234.5, "pct_change": 3.5,
             "idx_type": "概念板块"},
        ],
        "ths_daily": [
            {"ts_code": "885000.TI", "trade_date": "20260430",
             "close": 1500.0, "pct_change": 0.8},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_index_routes
    app = FastAPI()
    app.include_router(tushare_index_routes.router)
    return TestClient(app), captured


# ---- index-basic ---------------------------------------------------------

def test_basic_no_args(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/basic")
    assert r.status_code == 200
    assert cap[-1][0] == "index_basic"
    assert r.json()["count"] == 2


def test_basic_with_market(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/basic",
              params={"market": "SSE", "category": "综合指数"})
    assert r.status_code == 200
    assert cap[-1][1] == {"market": "SSE", "category": "综合指数"}


def test_classify_passes_src(client):
    """申万 src 区分 SW2014 / SW2021"""
    c, cap = client
    r = c.get("/api/v1/tushare/index/classify",
              params={"level": "L1", "src": "SW2021"})
    assert r.status_code == 200
    assert cap[-1][0] == "index_classify"
    assert cap[-1][1] == {"level": "L1", "src": "SW2021"}


# ---- index-quote ---------------------------------------------------------

def test_daily_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/index/quote/daily")
    assert r.status_code == 400


def test_daily_with_ts(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/quote/daily",
              params={"ts_code": "000001.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "index_daily"
    assert r.json()["items"][0]["close"] == 3300.5


def test_weekly(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/quote/weekly",
              params={"ts_code": "000300.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "index_weekly"


def test_monthly(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/quote/monthly",
              params={"ts_code": "000300.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "index_monthly"


def test_realtime_requires_ts(client):
    c, _ = client
    r = c.get("/api/v1/tushare/index/quote/realtime")
    assert r.status_code == 422


def test_realtime_routes_to_rt_idx_k(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/quote/realtime",
              params={"ts_code": "000001.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "rt_idx_k"


def test_factor_routes_to_idx_factor_pro(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/quote/factor",
              params={"ts_code": "000300.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "idx_factor_pro"


def test_global_routes_to_index_global(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/quote/global",
              params={"ts_code": "SPX", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "index_global"
    assert r.json()["items"][0]["close"] == 5800.5


# ---- index-component -----------------------------------------------------

def test_weight_with_index(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/weight",
              params={"index_code": "000300.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "index_weight"


def test_weight_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/index/weight")
    assert r.status_code == 400


def test_member_sw_routes_to_index_member_all(client):
    """申万 → index_member_all（不是 sw_member）"""
    c, cap = client
    r = c.get("/api/v1/tushare/index/member/sw",
              params={"l1_code": "801080.SI", "is_new": "Y"})
    assert r.status_code == 200
    assert cap[-1][0] == "index_member_all"
    assert cap[-1][1] == {"l1_code": "801080.SI", "is_new": "Y"}


def test_member_ci_routes_to_ci_index_member(client):
    """中信 → ci_index_member（不是 ci_member）"""
    c, cap = client
    r = c.get("/api/v1/tushare/index/member/ci",
              params={"ts_code": "000001.SZ"})
    assert r.status_code == 200
    assert cap[-1][0] == "ci_index_member"


# ---- index-sector (4 体系) -----------------------------------------------

def test_sector_sw_routes_to_sw_daily(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/sector/sw",
              params={"ts_code": "801080.SI", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "sw_daily"


def test_sector_ci_routes_to_ci_daily(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/sector/ci",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "ci_daily"


def test_sector_dc_with_chinese_idx_type(client):
    """东财 idx_type 中文枚举：概念板块/行业板块/地域板块"""
    c, cap = client
    r = c.get("/api/v1/tushare/index/sector/dc",
              params={"trade_date": "20260430", "idx_type": "概念板块"})
    assert r.status_code == 200
    assert cap[-1][0] == "dc_daily"
    assert cap[-1][1]["idx_type"] == "概念板块"


def test_sector_dc_without_idx_type(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/sector/dc",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "dc_daily"
    # idx_type omitted → not in kwargs
    assert "idx_type" not in cap[-1][1]


def test_sector_ths_routes_to_ths_daily(client):
    c, cap = client
    r = c.get("/api/v1/tushare/index/sector/ths",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "ths_daily"


def test_sector_requires_one(client):
    c, _ = client
    for path in ["/api/v1/tushare/index/sector/sw",
                 "/api/v1/tushare/index/sector/ci",
                 "/api/v1/tushare/index/sector/dc",
                 "/api/v1/tushare/index/sector/ths"]:
        r = c.get(path)
        assert r.status_code == 400, path


# ---- error / limit -------------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp
    monkeypatch.setattr(
        tcp, "call",
        lambda *_a, **_k: (_ for _ in ()).throw(
            tcp.TushareSkillUnavailable("权限不足")
        ),
    )
    from routes import tushare_index_routes
    app = FastAPI()
    app.include_router(tushare_index_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/index/basic")
    assert r.status_code == 503


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"00{i:04d}.SH", "trade_date": "20260430",
                 "close": 3000.0 + i} for i in range(80)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_index_routes
    app = FastAPI()
    app.include_router(tushare_index_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/index/quote/daily",
              params={"trade_date": "20260430", "limit": 10})
    assert r.json()["count"] == 10
