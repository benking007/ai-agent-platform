"""Tushare A 股·资金/通道（B3）测试 — 重点验证：
1. top_list / top_inst 的 trade_date 必填
2. stock_hsgt 的 type 必填
3. hsgt_top10 的 ts_code/trade_date 二选一
4. 各端点的"至少一个过滤"校验
5. block_trade 走 A 股大宗（不是 bond_blk）
6. ccass_hold（统计）和 ccass_hold_detail（明细）正确路由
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
        "block_trade": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "price": 1380.0, "vol": 50000.0, "amount": 6.9e7,
             "buyer": "机构专用", "seller": "中信证券深圳"},
        ],
        "top_list": [
            {"ts_code": "300750.SZ", "trade_date": "20260430",
             "name": "宁德时代", "close": 235.5, "pct_change": 9.95,
             "turnover_rate": 5.2, "amount": 1.5e9, "l_buy": 5.0e8,
             "l_sell": 1.0e8, "reason": "日涨幅偏离值达7%"},
        ],
        "top_inst": [
            {"ts_code": "300750.SZ", "trade_date": "20260430",
             "exalter": "机构专用", "side": 0, "buy": 1.0e8,
             "sell": 0.0, "net_buy": 1.0e8, "reason": "日涨幅偏离值达7%"},
        ],
        "hm_detail": [
            {"ts_code": "002047.SZ", "trade_date": "20260430",
             "hm_name": "章盟主", "hm_orgs": "中信证券浙江桐乡",
             "buy_amount": 5.0e7, "sell_amount": 1.0e7,
             "net_amount": 4.0e7},
        ],
        "margin": [
            {"trade_date": "20260430", "exchange_id": "SSE",
             "rzye": 9500e8, "rqye": 50e8, "rzrqye": 9550e8,
             "rzmre": 1200e8, "rqyl": 4.5e7},
        ],
        "margin_detail": [
            {"trade_date": "20260430", "ts_code": "600519.SH",
             "name": "贵州茅台", "rzye": 1.2e10, "rqye": 5.0e7,
             "rzmre": 5.0e8},
        ],
        "margin_secs": [
            {"trade_date": "20260430", "ts_code": "600519.SH",
             "name": "贵州茅台", "exchange": "SSE"},
        ],
        "slb_len": [
            {"trade_date": "20260430", "rate": 4.5, "amount": 800e8},
        ],
        "stock_hsgt": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "type": "1", "in_date": "20141117", "out_date": None},
        ],
        "hsgt_top10": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "name": "贵州茅台", "rank": 1, "amount": 1.5e9,
             "net_amount": 5.0e8, "market_type": "1"},
        ],
        "hk_hold": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "exchange": "SH", "vol": 5.0e7, "ratio": 0.4,
             "name": "贵州茅台"},
        ],
        "ccass_hold_detail": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "col_participant_id": "B01451", "col_participant_name": "花旗",
             "col_shareholding": 1.5e7},
        ],
        "ccass_hold": [
            {"ts_code": "600519.SH", "trade_date": "20260430",
             "shareholding": 5.0e7, "hold_nums": 23, "hold_ratio": 0.4},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_flow_routes
    app = FastAPI()
    app.include_router(tushare_flow_routes.router)
    return TestClient(app), captured


# ---- flow-trade -----------------------------------------------------------

def test_block_trade_routes_to_block_trade(client):
    """A 股大宗 → block_trade（不是 bond_blk）"""
    c, cap = client
    r = c.get("/api/v1/tushare/flow/block-trade",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "block_trade"  # 不是 bond_blk


def test_block_trade_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/flow/block-trade")
    assert r.status_code == 400


def test_top_list_requires_trade_date(client):
    c, _ = client
    r = c.get("/api/v1/tushare/flow/top-list")
    assert r.status_code == 422  # FastAPI missing required


def test_top_list_with_trade_date(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/top-list",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "top_list"
    assert r.json()["items"][0]["reason"] == "日涨幅偏离值达7%"


def test_top_inst_requires_trade_date(client):
    c, _ = client
    r = c.get("/api/v1/tushare/flow/top-inst")
    assert r.status_code == 422


def test_top_inst_with_trade_date(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/top-inst",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "top_inst"


def test_hm_detail_passes_hm_name(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/hm-detail",
              params={"trade_date": "20260430", "hm_name": "章盟主"})
    assert r.status_code == 200
    assert cap[-1][0] == "hm_detail"
    assert cap[-1][1]["hm_name"] == "章盟主"


# ---- flow-margin ----------------------------------------------------------

def test_margin_passes_exchange_id(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/margin",
              params={"trade_date": "20260430", "exchange_id": "SSE"})
    assert r.status_code == 200
    assert cap[-1][0] == "margin"
    assert cap[-1][1]["exchange_id"] == "SSE"


def test_margin_detail(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/margin-detail",
              params={"ts_code": "600519.SH", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "margin_detail"


def test_margin_secs(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/margin-secs",
              params={"trade_date": "20260430", "exchange": "SSE"})
    assert r.status_code == 200
    assert cap[-1][0] == "margin_secs"


def test_slb_routes_to_slb_len(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/slb",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "slb_len"


def test_margin_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/flow/margin")
    assert r.status_code == 400


# ---- flow-hsgt ------------------------------------------------------------

def test_hsgt_list_requires_type(client):
    c, _ = client
    r = c.get("/api/v1/tushare/flow/hsgt/list")
    assert r.status_code == 422  # FastAPI missing required `type`


def test_hsgt_list_with_type(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/hsgt/list",
              params={"type": "sh"})
    assert r.status_code == 200
    assert cap[-1][0] == "stock_hsgt"
    assert cap[-1][1]["hs_type"] == "SH"


def test_hsgt_list_rejects_legacy_numeric_type(client):
    c, _ = client
    r = c.get("/api/v1/tushare/flow/hsgt/list",
              params={"type": "1"})
    assert r.status_code == 400


def test_hsgt_top10_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/flow/hsgt/top10")
    assert r.status_code == 400


def test_hsgt_top10_with_trade_date(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/hsgt/top10",
              params={"trade_date": "20260430", "market_type": "1"})
    assert r.status_code == 200
    assert cap[-1][0] == "hsgt_top10"


def test_hsgt_hold_routes_to_hk_hold(client):
    """沪深股通持股 → hk_hold（不是 hsgt_hold）"""
    c, cap = client
    r = c.get("/api/v1/tushare/flow/hsgt/hold",
              params={"ts_code": "600519.SH", "exchange": "SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "hk_hold"
    assert cap[-1][1]["exchange"] == "SH"


def test_ccass_detail(client):
    c, cap = client
    r = c.get("/api/v1/tushare/flow/ccass/detail",
              params={"ts_code": "600519.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "ccass_hold_detail"


def test_ccass_stat_routes_to_ccass_hold(client):
    """中央结算统计 → ccass_hold（注意非 ccass_hold_stat）"""
    c, cap = client
    r = c.get("/api/v1/tushare/flow/ccass/stat",
              params={"ts_code": "600519.SH"})
    assert r.status_code == 200
    assert cap[-1][0] == "ccass_hold"


# ---- error / limit -------------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp

    def boom(*_a, **_k):
        raise tcp.TushareSkillUnavailable("token missing")

    monkeypatch.setattr(tcp, "call", boom)
    from routes import tushare_flow_routes
    app = FastAPI()
    app.include_router(tushare_flow_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/flow/top-list",
              params={"trade_date": "20260430"})
    assert r.status_code == 503


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"60{i:04d}.SH", "trade_date": "20260430",
                 "rzye": 1e8 + i} for i in range(60)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_flow_routes
    app = FastAPI()
    app.include_router(tushare_flow_routes.router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/flow/margin-detail",
              params={"trade_date": "20260430", "limit": 10})
    assert r.json()["count"] == 10
