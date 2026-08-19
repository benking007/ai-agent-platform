"""Tushare 可转债 + 债券回购 + 柜台（C3b）测试 — 重点验证：
1. cb_price_chg / cb_share / cb_rate 的 ts_code 必填
2. cb_share 还要 ann_date 必填
3. otc-quote → bc_otcqt（非 bond_otc_quote）
4. otc-best-quote → bc_bestotcqt（非 bond_otc_quote_best）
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
        "cb_basic": [
            {"ts_code": "113008.SH", "bond_full_name": "中国电建可转债",
             "list_date": "20260108", "exchange": "SSE",
             "issue_size": 30.0, "conv_price": 5.50},
        ],
        "cb_issue": [
            {"ts_code": "113008.SH", "ann_date": "20251215",
             "issue_size": 30.0, "rate_type": "累进利率"},
        ],
        "cb_call": [
            {"ts_code": "113008.SH", "ann_date": "20260415",
             "call_type": "提前赎回", "call_price": 105.0},
        ],
        "cb_price_chg": [
            {"ts_code": "113008.SH", "bond_short_name": "电建转债",
             "publish_date": "20260120", "change_date": "20260201",
             "convert_price_initial": 5.50, "convertprice_bef": 5.50,
             "convertprice_aft": 5.20},
        ],
        "cb_share": [
            {"ts_code": "113008.SH", "ann_date": "20260415",
             "convert_amt": 5.0e8, "convert_qty": 1.0e8,
             "remain_size": 25.0},
        ],
        "cb_rate": [
            {"ts_code": "113008.SH", "rate_type": "累进利率",
             "rate1": 0.2, "rate2": 0.4, "rate3": 0.8,
             "rate4": 1.5, "rate5": 1.8, "rate6": 2.0},
        ],
        "cb_daily": [
            {"ts_code": "113008.SH", "trade_date": "20260430",
             "close": 115.5, "open": 115.0, "high": 116.0,
             "low": 114.5, "vol": 50000.0},
        ],
        "cb_factor_pro": [
            {"ts_code": "113008.SH", "trade_date": "20260430",
             "macd": 0.5, "kdj_k": 65.0, "rsi_6": 58.0},
        ],
        "repo_daily": [
            {"ts_code": "204001.SH", "trade_date": "20260430",
             "open": 1.85, "close": 1.92, "weighted_rate": 1.88},
        ],
        "bc_otcqt": [
            {"trade_date": "20260430", "ts_code": "019700.IB",
             "bank": "工商银行", "bid_yield": 2.65, "ask_yield": 2.70},
        ],
        "bc_bestotcqt": [
            {"trade_date": "20260430", "ts_code": "019700.IB",
             "best_bid": 2.65, "best_ask": 2.70},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_cbbond_routes
    app = FastAPI()
    app.include_router(tushare_cbbond_routes.cb_router)
    app.include_router(tushare_cbbond_routes.bond_router)
    return TestClient(app), captured


# ---- cb -----------------------------------------------------------

def test_cb_basic_no_args(client):
    c, cap = client
    r = c.get("/api/v1/tushare/cb/basic")
    assert r.status_code == 200
    assert cap[-1][0] == "cb_basic"


def test_cb_issue_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/cb/issue")
    assert r.status_code == 400


def test_cb_issue_with_ann_date(client):
    c, cap = client
    r = c.get("/api/v1/tushare/cb/issue",
              params={"ann_date": "20251215"})
    assert r.status_code == 200
    assert cap[-1][0] == "cb_issue"


def test_cb_call_with_ts(client):
    c, cap = client
    r = c.get("/api/v1/tushare/cb/call",
              params={"ts_code": "113008.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "cb_call"


def test_cb_price_chg_requires_ts_code(client):
    c, _ = client
    r = c.get("/api/v1/tushare/cb/price-chg")
    assert r.status_code == 422


def test_cb_price_chg_with_ts(client):
    c, cap = client
    r = c.get("/api/v1/tushare/cb/price-chg",
              params={"ts_code": "113008.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "cb_price_chg"
    assert r.json()["items"][0]["convertprice_aft"] == 5.20


def test_cb_share_requires_both(client):
    c, _ = client
    # missing both
    r = c.get("/api/v1/tushare/cb/share")
    assert r.status_code == 422
    # missing ann_date
    r = c.get("/api/v1/tushare/cb/share",
              params={"ts_code": "113008.SH"})
    assert r.status_code == 422
    # missing ts_code
    r = c.get("/api/v1/tushare/cb/share",
              params={"ann_date": "20260415"})
    assert r.status_code == 422


def test_cb_share_with_both(client):
    c, cap = client
    r = c.get("/api/v1/tushare/cb/share",
              params={"ts_code": "113008.SH", "ann_date": "20260415"})
    assert r.status_code == 200
    assert cap[-1][0] == "cb_share"


def test_cb_rate_requires_ts_code(client):
    c, _ = client
    r = c.get("/api/v1/tushare/cb/rate")
    assert r.status_code == 422


def test_cb_rate_with_ts(client):
    c, cap = client
    r = c.get("/api/v1/tushare/cb/rate",
              params={"ts_code": "113008.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "cb_rate"
    assert r.json()["items"][0]["rate6"] == 2.0


def test_cb_daily(client):
    c, cap = client
    r = c.get("/api/v1/tushare/cb/daily",
              params={"ts_code": "113008.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "cb_daily"


def test_cb_daily_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/cb/daily")
    assert r.status_code == 400


def test_cb_factor(client):
    c, cap = client
    r = c.get("/api/v1/tushare/cb/factor",
              params={"ts_code": "113008.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "cb_factor_pro"


# ---- bond -----------------------------------------------------------

def test_bond_repo(client):
    c, cap = client
    r = c.get("/api/v1/tushare/bond/repo",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "repo_daily"


def test_bond_otc_quote_routes_to_bc_otcqt(client):
    """柜台报价 → bc_otcqt（注意非 bond_otc_quote）"""
    c, cap = client
    r = c.get("/api/v1/tushare/bond/otc-quote",
              params={"trade_date": "20260430", "bank": "工商银行"})
    assert r.status_code == 200
    assert cap[-1][0] == "bc_otcqt"


def test_bond_otc_quote_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/bond/otc-quote")
    assert r.status_code == 400


def test_bond_otc_best_quote_routes_to_bc_bestotcqt(client):
    """柜台最优报价 → bc_bestotcqt（注意非 bond_otc_quote_best）"""
    c, cap = client
    r = c.get("/api/v1/tushare/bond/otc-best-quote",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "bc_bestotcqt"


def test_bond_otc_best_quote_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/bond/otc-best-quote")
    assert r.status_code == 400


# ---- error / limit -------------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp
    monkeypatch.setattr(
        tcp, "call",
        lambda *_a, **_k: (_ for _ in ()).throw(
            tcp.TushareSkillUnavailable("rate limit")
        ),
    )
    from routes import tushare_cbbond_routes
    app = FastAPI()
    app.include_router(tushare_cbbond_routes.cb_router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/cb/basic")
    assert r.status_code == 503


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"11{i:04d}.SH", "trade_date": "20260430",
                 "close": 110.0 + i} for i in range(60)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_cbbond_routes
    app = FastAPI()
    app.include_router(tushare_cbbond_routes.cb_router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/cb/daily",
              params={"trade_date": "20260430", "limit": 8})
    assert r.json()["count"] == 8
