"""Tushare 期货+期权（C2）测试 — 重点验证：
1. fut_basic 的 exchange 必填
2. ft_limit api_name（注意非 fut_limit）
3. fut_weekly_monthly 的 freq 必填
4. fut_weekly_detail 的 week 参数（非 trade_date）
5. fut_holding 的 trade_date/symbol 二选一
6. fut_settle 的 trade_date/ts_code 二选一
7. opt_mins 的 ts_code + freq 必填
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
        "fut_basic": [
            {"ts_code": "CU2606.SHF", "symbol": "CU2606", "exchange": "SHFE",
             "name": "沪铜2606", "fut_code": "CU", "list_date": "20240618",
             "delist_date": "20260620"},
        ],
        "fut_daily": [
            {"ts_code": "CU2606.SHF", "trade_date": "20260430",
             "open": 78500, "high": 79000, "low": 78200, "close": 78800,
             "vol": 50000, "amount": 39400000000.0},
        ],
        "fut_weekly_monthly": [
            {"ts_code": "CU2606.SHF", "trade_date": "20260425",
             "freq": "week", "close": 79000},
        ],
        "ft_limit": [
            {"ts_code": "CU2606.SHF", "trade_date": "20260430",
             "up_limit": 81600, "down_limit": 75600},
        ],
        "fut_mapping": [
            {"ts_code": "CUL.SHF", "trade_date": "20260430",
             "mapping_ts_code": "CU2606.SHF"},
        ],
        "fut_wsr": [
            {"trade_date": "20260430", "symbol": "CU",
             "exchange": "SHFE", "vol": 100000.0, "vol_chg": 5000.0},
        ],
        "fut_holding": [
            {"trade_date": "20260430", "symbol": "CU2606",
             "broker": "中信期货", "vol": 25000, "vol_chg": 1500},
        ],
        "fut_settle": [
            {"ts_code": "CU2606.SHF", "trade_date": "20260430",
             "settle": 78850, "pre_settle": 78700,
             "trading_fee_rate": 0.5, "delivery_fee": 1.0},
        ],
        "fut_weekly_detail": [
            {"week": "202618", "prd": "CU", "name": "铜",
             "vol": 1500000.0, "amount": 1.2e12,
             "long_hld": 250000, "short_hld": 250000},
        ],
        "opt_basic": [
            {"ts_code": "10007976.SH", "name": "50ETF购4月3000",
             "exchange": "SSE", "call_put": "C",
             "exercise_price": 3.0, "list_date": "20260420"},
        ],
        "opt_daily": [
            {"ts_code": "10007976.SH", "trade_date": "20260430",
             "open": 0.05, "close": 0.082, "vol": 100000},
        ],
        "opt_mins": [
            {"ts_code": "10007976.SH", "trade_time": "2026-04-30 09:30:00",
             "freq": "5min", "open": 0.07, "close": 0.075},
        ],
    }

    def fake_call(api_name, **kwargs):
        captured.append((api_name, dict(kwargs)))
        if api_name in canned:
            return canned[api_name]
        raise AssertionError(f"unexpected api: {api_name}")

    monkeypatch.setattr(tcp, "call", fake_call)

    from routes import tushare_futopt_routes
    app = FastAPI()
    app.include_router(tushare_futopt_routes.fut_router)
    app.include_router(tushare_futopt_routes.opt_router)
    return TestClient(app), captured


# ---- fut --------------------------------------------------------------

def test_fut_basic_requires_exchange(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fut/basic")
    assert r.status_code == 422


def test_fut_basic_with_exchange(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fut/basic",
              params={"exchange": "SHFE", "fut_code": "CU"})
    assert r.status_code == 200
    assert cap[-1][0] == "fut_basic"
    assert cap[-1][1] == {"exchange": "SHFE", "fut_code": "CU"}


def test_fut_daily(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fut/daily",
              params={"ts_code": "CU2606.SHF", "trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "fut_daily"


def test_fut_daily_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fut/daily")
    assert r.status_code == 400


def test_fut_weekly_monthly_requires_freq(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fut/weekly-monthly",
              params={"ts_code": "CU2606.SHF"})
    assert r.status_code == 422


def test_fut_weekly_monthly_with_freq(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fut/weekly-monthly",
              params={"ts_code": "CU2606.SHF", "freq": "week"})
    assert r.status_code == 200
    assert cap[-1][0] == "fut_weekly_monthly"
    assert cap[-1][1]["freq"] == "week"


def test_fut_weekly_monthly_rejects_bad_freq(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fut/weekly-monthly",
              params={"ts_code": "CU2606.SHF", "freq": "day"})
    assert r.status_code == 400
    assert "invalid freq" in r.json()["error"]


def test_fut_limit_routes_to_ft_limit(client):
    """期货涨跌停 → ft_limit（注意非 fut_limit）"""
    c, cap = client
    r = c.get("/api/v1/tushare/fut/limit",
              params={"trade_date": "20260430", "exchange": "SHFE"})
    assert r.status_code == 200
    assert cap[-1][0] == "ft_limit"  # 非 fut_limit


def test_fut_limit_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fut/limit")
    assert r.status_code == 400


def test_fut_mapping(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fut/mapping",
              params={"ts_code": "CUL.SHF"})
    assert r.status_code == 200
    assert cap[-1][0] == "fut_mapping"


def test_fut_wsr(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fut/wsr",
              params={"trade_date": "20260430", "exchange": "SHFE"})
    assert r.status_code == 200
    assert cap[-1][0] == "fut_wsr"


def test_fut_holding_requires_trade_date_or_symbol(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fut/holding")
    assert r.status_code == 400


def test_fut_holding_with_trade_date(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fut/holding",
              params={"trade_date": "20260430"})
    assert r.status_code == 200
    assert cap[-1][0] == "fut_holding"


def test_fut_settle_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fut/settle")
    assert r.status_code == 400


def test_fut_settle_with_ts_code(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fut/settle",
              params={"ts_code": "CU2606.SHF"})
    assert r.status_code == 200
    assert cap[-1][0] == "fut_settle"


def test_fut_weekly_detail_uses_week(client):
    """fut_weekly_detail 用 week 参数（非 trade_date）"""
    c, cap = client
    r = c.get("/api/v1/tushare/fut/weekly-detail",
              params={"week": "202618", "prd": "CU"})
    assert r.status_code == 200
    assert cap[-1][0] == "fut_weekly_detail"
    assert cap[-1][1] == {"week": "202618", "prd": "CU"}
    # Make sure trade_date NOT injected
    assert "trade_date" not in cap[-1][1]


def test_fut_weekly_detail_range(client):
    c, cap = client
    r = c.get("/api/v1/tushare/fut/weekly-detail",
              params={"start_week": "202601", "end_week": "202618"})
    assert r.status_code == 200
    assert cap[-1][1] == {"start_week": "202601", "end_week": "202618"}


def test_fut_weekly_detail_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/fut/weekly-detail")
    assert r.status_code == 400


# ---- opt --------------------------------------------------------------

def test_opt_basic_no_args(client):
    c, cap = client
    r = c.get("/api/v1/tushare/opt/basic")
    assert r.status_code == 200
    assert cap[-1][0] == "opt_basic"


def test_opt_basic_passes_call_put(client):
    c, cap = client
    r = c.get("/api/v1/tushare/opt/basic",
              params={"exchange": "SSE", "call_put": "C"})
    assert r.status_code == 200
    assert cap[-1][1] == {"exchange": "SSE", "call_put": "C"}


def test_opt_daily_requires_one(client):
    c, _ = client
    r = c.get("/api/v1/tushare/opt/daily")
    assert r.status_code == 400


def test_opt_daily_with_trade_date(client):
    c, cap = client
    r = c.get("/api/v1/tushare/opt/daily",
              params={"trade_date": "20260430", "exchange": "SSE"})
    assert r.status_code == 200
    assert cap[-1][0] == "opt_daily"


def test_opt_mins_requires_ts_and_freq(client):
    c, _ = client
    # missing both
    r = c.get("/api/v1/tushare/opt/mins")
    assert r.status_code == 422
    # missing freq
    r = c.get("/api/v1/tushare/opt/mins",
              params={"ts_code": "10007976.SH"})
    assert r.status_code == 422


def test_opt_mins_with_ts_freq_and_datetime(client):
    """opt_mins 日期格式带空格冒号（同 hk_mins）"""
    c, cap = client
    r = c.get("/api/v1/tushare/opt/mins",
              params={"ts_code": "10007976.SH", "freq": "5min",
                      "start_date": "2026-04-30 09:30:00",
                      "end_date": "2026-04-30 16:00:00"})
    assert r.status_code == 200
    assert cap[-1][0] == "opt_mins"
    assert cap[-1][1]["freq"] == "5min"


def test_opt_mins_rejects_bad_freq(client):
    c, _ = client
    r = c.get("/api/v1/tushare/opt/mins",
              params={"ts_code": "10007976.SH", "freq": "2min"})
    assert r.status_code == 400
    assert "invalid freq" in r.json()["error"]


# ---- error / limit -------------------------------------------------------

def test_upstream_error_becomes_503(monkeypatch):
    import clients.tushare_client_pool as tcp
    monkeypatch.setattr(
        tcp, "call",
        lambda *_a, **_k: (_ for _ in ()).throw(
            tcp.TushareSkillUnavailable("权限不足")
        ),
    )
    from routes import tushare_futopt_routes
    app = FastAPI()
    app.include_router(tushare_futopt_routes.fut_router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/fut/basic", params={"exchange": "SHFE"})
    assert r.status_code == 503


def test_limit_truncates(monkeypatch):
    import clients.tushare_client_pool as tcp

    def many(*_a, **_k):
        return [{"ts_code": f"CU{i:04d}.SHF", "trade_date": "20260430",
                 "close": 78000 + i} for i in range(60)]

    monkeypatch.setattr(tcp, "call", many)
    from routes import tushare_futopt_routes
    app = FastAPI()
    app.include_router(tushare_futopt_routes.fut_router)
    c = TestClient(app)
    r = c.get("/api/v1/tushare/fut/daily",
              params={"trade_date": "20260430", "limit": 12})
    assert r.json()["count"] == 12
