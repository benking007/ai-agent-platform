"""Tushare A 股·行情辅助路由（B1.5）测试 — 重点验证：
1. 4 处 api_name 翻转（limit_step/limit_list_d、cyq_chips/cyq_perf 等）
2. cyq_chips/cyq_perf 的 ts_code 必填
3. 至少一个过滤参数的 400 校验
4. 标准 NaN→None 序列化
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
        "daily_basic": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "pe": 25.3, "pb": 9.1, "turnover_rate": 0.18,
             "total_mv": 1.7e8},
        ],
        "index_dailybasic": [
            {"ts_code": "000001.SH", "trade_date": "20260430",
             "total_mv": 5.2e8, "pe": 14.2},
        ],
        "stk_premarket": [
            {"ts_code": "600519.SH", "trade_date": "20260501",
             "total_share": 12.56e8, "float_share": 12.56e8},
        ],
        "suspend_d": [
            {"ts_code": "002047.SZ", "trade_date": "20260430",
             "suspend_type": "S"},
        ],
        "stk_limit": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "up_limit": 1541.29, "down_limit": 1261.05,
             "pre_close": 1401.17},
        ],
        "limit_list_d": [
            {"ts_code": "300750.SZ", "trade_date": "20260430",
             "limit": "U", "name": "宁德时代"},
        ],
        "limit_step": [
            {"ts_code": "300750.SZ", "trade_date": "20260430",
             "nums": 3, "name": "宁德时代"},
        ],
        "limit_cpt_list": [
            {"ts_code": "BK0476", "trade_date": "20260430",
             "name": "AI算力", "up_count": 12},
        ],
        "limit_list_ths": [
            {"ts_code": "300750.SZ", "trade_date": "20260430",
             "tag": "涨停池", "name": "宁德时代"},
        ],
        "stk_auction_o": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "open": 1400.0, "vol": 12345.0},
        ],
        "stk_auction_c": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "close": 1384.79, "vol": 6789.0},
        ],
        "cyq_chips": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "price": 1380.0, "percent": 0.012},
        ],
        "cyq_perf": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "his_low": 1200.0, "his_high": 1530.0,
             "winner_rate": 0.64, "weight_avg": 1340.5},
        ],
        "stk_factor": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "macd": 5.6, "kdj_k": 78.1, "rsi_6": 64.0,
             "boll_upper": float("nan")},  # NaN scrub coverage
        ],
        "stk_factor_pro": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "open_qfq": 700.0, "close_qfq": 692.4,
             "macd_qfq": 4.1},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_stock_aux_routes
    app = FastAPI()
    app.include_router(tushare_stock_aux_routes.router)
    return TestClient(app), captured


# ---- daily-basic / index / premarket / suspend ---------------------------

def test_daily_basic_requires_one_filter(client):
    c, _ = client
    r = c.get("/api/v1/tushare/stock/daily-basic")
    assert r.status_code == 400


def test_daily_basic_routes_correctly(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/daily-basic",
              params={"ts_code": "600519.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "daily_basic"
    assert r.json()["items"][0]["pe"] == 25.3


def test_index_daily_basic(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/index-daily-basic",
              params={"ts_code": "000001.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "index_dailybasic"


def test_premarket(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/premarket",
              params={"trade_date": "20260501"})
    assert r.status_code == 200
    assert cap[-1][0] == "stk_premarket"


def test_suspend_passes_type(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/suspend",
              params={"trade_date": "20260430", "suspend_type": "S"})
    assert r.status_code == 200
    assert cap[-1][0] == "suspend_d"
    assert cap[-1][1] == {"trade_date": "20260430", "suspend_type": "S"}


# ---- limit family (重点：4 个 api_name 不直觉) ---------------------------

def test_limit_price_routes_to_stk_limit(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/limit/price",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "stk_limit"


def test_limit_list_routes_to_limit_list_d(client):
    """涨跌停/炸板 → limit_list_d（不是 limit_step）"""
    c, cap = client
    r = c.get("/api/v1/tushare/stock/limit/list",
              params={"trade_date": "20260430", "limit_type": "U",
                      "exchange": "SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "limit_list_d"
    assert cap[-1][1] == {"trade_date": "20260430",
                          "limit_type": "U", "exchange": "SH"}


def test_limit_step_routes_to_limit_step(client):
    """连板天梯 → limit_step（不是 limit_list_d）"""
    c, cap = client
    r = c.get("/api/v1/tushare/stock/limit/step",
              params={"trade_date": "20260430", "nums": "3,4"})
    assert r.status_code == 200
    assert cap[-1][0] == "limit_step"
    assert cap[-1][1]["nums"] == "3,4"


def test_limit_cpt_routes_to_limit_cpt_list(client):
    """最强板块 → limit_cpt_list"""
    c, cap = client
    r = c.get("/api/v1/tushare/stock/limit/cpt",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "limit_cpt_list"


def test_limit_ths_routes_to_limit_list_ths(client):
    """同花顺榜单 → limit_list_ths"""
    c, cap = client
    r = c.get("/api/v1/tushare/stock/limit/ths",
              params={"trade_date": "20260430",
                      "limit_type": "连板池", "market": "GEM"})
    assert r.status_code == 200
    assert cap[-1][0] == "limit_list_ths"
    assert cap[-1][1] == {"trade_date": "20260430",
                          "limit_type": "连板池", "market": "GEM"}


# ---- auction / cyq -------------------------------------------------------

def test_auction_open(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/auction/open",
              params={"ts_code": "600519.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "stk_auction_o"


def test_auction_close(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/auction/close",
              params={"ts_code": "600519.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "stk_auction_c"


def test_cyq_chips_requires_ts_code(client):
    """ts_code 必填，没传应 422（FastAPI 缺必填参数）"""
    c, _ = client
    r = c.get("/api/v1/tushare/stock/cyq/chips")
    assert r.status_code == 422


def test_cyq_chips_with_ts_code(client):
    """筹码分布 → cyq_chips（不是 cyq_perf）"""
    c, cap = client
    r = c.get("/api/v1/tushare/stock/cyq/chips",
              params={"ts_code": "600519.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "cyq_chips"


def test_cyq_perf_requires_ts_code(client):
    c, _ = client
    r = c.get("/api/v1/tushare/stock/cyq/perf")
    assert r.status_code == 422


def test_cyq_perf_routes_to_cyq_perf(client):
    """筹码及胜率 → cyq_perf（不是 cyq_chips）"""
    c, cap = client
    r = c.get("/api/v1/tushare/stock/cyq/perf",
              params={"ts_code": "600519.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "cyq_perf"
    assert r.json()["items"][0]["winner_rate"] == 0.64


# ---- factor / factor-pro -------------------------------------------------

def test_factor_routes_to_stk_factor(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/quote/factor",
              params={"ts_code": "600519.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "stk_factor"


def test_factor_scrubs_nan(client):
    c, _ = client
    r = c.get("/api/v1/tushare/stock/quote/factor",
              params={"ts_code": "600519.SH"})
    assert r.status_code == 200
    item = r.json()["items"][0]
    assert item["boll_upper"] is None  # NaN → None


def test_factor_pro_routes_to_stk_factor_pro(client):
    c, cap = client
    r = c.get("/api/v1/tushare/stock/quote/factor-pro",
              params={"ts_code": "600519.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "stk_factor_pro"


# ---- error normalisation -------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp

    def boom(*_a, **_k):
        raise tcp.TushareSkillUnavailable("权限不足")

    monkeypatch.setattr(tcp, "call", boom)
    from routes import tushare_stock_aux_routes
    app = FastAPI()
    app.include_router(tushare_stock_aux_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/stock/daily-basic",
              params={"trade_date": "20260430"})
    assert r.status_code == 503
    assert "权限" in r.json()["error"]


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"60{i:04d}.SH", "trade_date": "20260430",
                 "pe": 10.0 + i} for i in range(60)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_stock_aux_routes
    app = FastAPI()
    app.include_router(tushare_stock_aux_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/stock/daily-basic",
              params={"trade_date": "20260430", "limit": 9})
    assert r.json()["count"] == 9
