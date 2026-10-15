"""Phase 1-4 mirror/canonical/shadow read routing regression tests."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

CANONICAL_DDL = """
CREATE TABLE core_instruments (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    code TEXT NOT NULL,
    market TEXT NOT NULL,
    name TEXT,
    currency TEXT,
    asset_type TEXT
);
CREATE TABLE market_daily_kline (
    instrument_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, pre_close REAL,
    change REAL, pct_chg REAL, vol REAL, amount REAL, vwap REAL
);
CREATE TABLE market_daily_basic (
    instrument_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    close REAL, turnover_rate REAL, turnover_rate_f REAL, volume_ratio REAL,
    pe REAL, pe_ttm REAL, pb REAL, ps REAL, ps_ttm REAL,
    dv_ratio REAL, dv_ttm REAL, total_share REAL, float_share REAL,
    free_share REAL, total_mv REAL, circ_mv REAL
);
CREATE TABLE market_adj_factor (
    instrument_id INTEGER NOT NULL,
    trade_date TEXT NOT NULL,
    adj_factor REAL
);
CREATE TABLE fundamental_fina_indicator (
    instrument_id INTEGER NOT NULL,
    end_date TEXT NOT NULL,
    ann_date TEXT,
    roe REAL, roa REAL, roe_dt REAL, roe_waa REAL,
    grossprofit_margin REAL, netprofit_margin REAL,
    debt_to_assets REAL, current_ratio REAL, quick_ratio REAL,
    ar_turnover REAL, assets_turn REAL, ocfps REAL, cfps REAL,
    netprofit_yoy REAL, or_yoy REAL, op_yoy REAL, equity_yoy REAL,
    basic_eps REAL, dt_eps REAL, bps REAL
);
CREATE TABLE shadow_read_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    route_path TEXT NOT NULL,
    source_key TEXT NOT NULL,
    read_mode TEXT NOT NULL,
    ts_code TEXT,
    window_start TEXT,
    window_end TEXT,
    mirror_count INTEGER NOT NULL DEFAULT 0,
    canonical_count INTEGER NOT NULL DEFAULT 0,
    matched INTEGER NOT NULL DEFAULT 0,
    missing_in_canonical INTEGER NOT NULL DEFAULT 0,
    canonical_only INTEGER NOT NULL DEFAULT 0,
    value_diff INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    samples_json TEXT,
    error_message TEXT,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


@pytest.fixture
def localized_db(tmp_path, monkeypatch) -> tuple[str, Callable[[], Any]]:
    from data_mirror._schema import ALL_DDL

    path = str(tmp_path / "read_source.db")
    raw = sqlite3.connect(path)
    raw.row_factory = sqlite3.Row
    raw.executescript("\n".join(ALL_DDL))
    raw.executescript(CANONICAL_DDL)
    raw.executescript(
        """
        INSERT INTO core_instruments
          (id,symbol,code,market,name,currency,asset_type) VALUES
          (1,'600519.SH','600519','SH','贵州茅台','CNY','EQUITY'),
          (2,'00700.HK','00700','HK','腾讯控股','HKD','EQUITY'),
          (3,'AAPL.US','AAPL','US','Apple Inc.','USD','EQUITY'),
          (4,'510300.SH','510300','SH','沪深300ETF','CNY','ETF'),
          (5,'801080.SI','801080','SI','电子','CNY','SW_INDEX');

        INSERT INTO mirror_a_daily
          (ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount)
        VALUES ('600519.SH','20260902',1400,1420,1390,1410,1395,15,1.0753,100,141000);
        INSERT INTO mirror_hk_daily
          (ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount)
        VALUES ('00700.HK','20260902',600,610,598,606,599,7,1.1686,200,121200);
        INSERT INTO mirror_us_daily
          (ts_code,trade_date,close,open,high,low,pre_close,pct_change,vol,amount,vwap)
        VALUES ('AAPL','20260902',230,228,232,227,227,1.3216,300,69000,229.5);
        INSERT INTO market_daily_kline
          (instrument_id,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount,vwap)
        VALUES
          (1,'2026-09-02',1400,1420,1390,1410,1395,15,1.0753,100,141000,NULL),
          (2,'2026-09-02',600,610,598,606,599,7,1.1686,200,121200,NULL),
          (3,'2026-09-02',228,232,227,230,227,NULL,1.3216,300,69000,229.5);

        INSERT INTO mirror_a_daily_basic
          (ts_code,trade_date,close,turnover_rate,turnover_rate_f,volume_ratio,
           pe,pe_ttm,pb,ps,ps_ttm,dv_ratio,dv_ttm,total_share,float_share,
           free_share,total_mv,circ_mv)
        VALUES ('600519.SH','20260902',1410,0.2,0.3,0.8,20,19,6,10,9,2,2.1,
                1000,900,800,1410000,1269000);
        INSERT INTO market_daily_basic VALUES
          (1,'2026-09-02',1410,0.2,0.3,0.8,20,19,6,10,9,2,2.1,
           1000,900,800,1410000,1269000);

        INSERT INTO mirror_adj_factor VALUES
          ('600519.SH','20260902',2.5,CURRENT_TIMESTAMP);
        INSERT INTO market_adj_factor VALUES (1,'2026-09-02',2.5);

        INSERT INTO mirror_a_fina_indicator
          (ts_code,end_date,ann_date,eps,dt_eps,bps,ocfps,cfps,
           grossprofit_margin,netprofit_margin,roe,roe_dt,roe_waa,roa,
           ar_turn,assets_turn,debt_to_assets,current_ratio,quick_ratio,
           op_yoy,or_yoy,netprofit_yoy,eqt_yoy)
        VALUES ('600519.SH','20260630','20260801',10,9.8,100,11,12,
                90,50,30,29,28,25,2,1,10,3,2,8,9,10,11);
        INSERT INTO fundamental_fina_indicator
          (instrument_id,end_date,ann_date,roe,roa,roe_dt,roe_waa,
           grossprofit_margin,netprofit_margin,debt_to_assets,current_ratio,
           quick_ratio,ar_turnover,assets_turn,ocfps,cfps,netprofit_yoy,
           or_yoy,op_yoy,equity_yoy,basic_eps,dt_eps,bps)
        VALUES (1,'2026-06-30','2026-08-01',30,25,29,28,90,50,10,3,2,
                2,1,11,12,10,9,8,11,10,9.8,100);

        INSERT INTO mirror_hk_fina_indicator
          (ts_code,end_date,name,operate_income_yoy,gross_profit_ratio,
           holder_profit_yoy,basic_eps,diluted_eps,bps,per_netcash_operate)
        VALUES ('00700.HK','20260630','腾讯控股',8,45,9,5,4.8,50,6);
        INSERT INTO fundamental_fina_indicator
          (instrument_id,end_date,roe,roa,grossprofit_margin,netprofit_yoy,
           or_yoy,basic_eps,dt_eps,bps,ocfps)
        VALUES (2,'2026-06-30',NULL,NULL,45,9,8,5,4.8,50,6);

        INSERT INTO mirror_us_fina_indicator
          (ts_code,end_date,security_name_abbr,currency,notice_date,
           operate_income_yoy,parent_holder_netprofit_yoy,basic_eps,
           diluted_eps,gross_profit_ratio,net_profit_ratio,roe_avg,roa)
        VALUES ('AAPL','20260630','Apple Inc.','USD','20260730',7,8,2,1.9,46,25,120,30);
        INSERT INTO fundamental_fina_indicator
          (instrument_id,end_date,ann_date,roe,roa,grossprofit_margin,
           netprofit_margin,netprofit_yoy,or_yoy,basic_eps,dt_eps)
        VALUES (3,'2026-06-30','2026-07-30',120,30,46,25,8,7,2,1.9);

        INSERT INTO mirror_fund_nav
          (ts_code,nav_date,ann_date,unit_nav,accum_nav)
        VALUES ('001302.OF','20260902','20260902',1.5,2.0);
        CREATE TABLE IF NOT EXISTS etf_daily (
            ts_code TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            open REAL, high REAL, low REAL, close REAL,
            pre_close REAL, change REAL, pct_chg REAL, vol REAL, amount REAL,
            PRIMARY KEY (ts_code, trade_date)
        );
        INSERT INTO mirror_sw_sector_daily
          (ts_code,trade_date,name,open,low,high,close,change,pct_change,
           vol,amount,pe,pb,float_mv,total_mv)
        VALUES ('801080.SI','20260902','电子',100,99,102,101,1,1,10,1000,20,2,30,40);
        INSERT INTO market_daily_kline
          (instrument_id,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount)
        VALUES (5,'2026-09-02',100,102,99,101,NULL,1,1,10,1000);
        INSERT INTO market_daily_basic
          (instrument_id,trade_date,close,pe,pb,total_mv,circ_mv)
        VALUES (5,'2026-09-02',101,20,2,40,30);
        INSERT INTO etf_daily
          (ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount)
        VALUES ('510300.SH','20260902',4,4.2,3.9,4.1,4,0.1,2.5,100,410);
        INSERT INTO market_daily_kline
          (instrument_id,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount)
        VALUES (4,'2026-09-02',4,4.2,3.9,4.1,4,0.1,2.5,100,410);
        """
    )
    raw.commit()
    raw.close()

    import data_mirror._cache as cache
    import data_mirror._read_source as read_source
    from core.db_connection import get_connection

    def factory():
        return get_connection(path, check_same_thread=False)

    monkeypatch.setattr(cache, "get_connection", factory)
    monkeypatch.setattr(cache, "_TABLES_READY", True)
    monkeypatch.setattr(read_source, "get_connection", factory)
    monkeypatch.setenv("FIN_DATA_SHADOW_AUDIT_ENABLED", "1")
    return path, factory


@pytest.mark.parametrize(
    "source,ts_code,day",
    [
        ("a_daily", "600519.SH", "20260902"),
        ("a_daily_basic", "600519.SH", "20260902"),
        ("adj_factor", "600519.SH", "20260902"),
        ("a_fina_indicator", "600519.SH", "20260630"),
        ("fund_nav", "001302.OF", "20260902"),
        ("sw_sector_daily", "801080.SI", "20260902"),
        ("hk_daily", "00700.HK", "20260902"),
        ("hk_fina_indicator", "00700.HK", "20260630"),
        ("us_daily", "AAPL", "20260902"),
        ("us_fina_indicator", "AAPL", "20260630"),
    ],
)
def test_mirror_and_canonical_golden_rows(
    localized_db, monkeypatch, source: str, ts_code: str, day: str,
):
    from data_mirror import get_or_fetch

    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "mirror")
    mirror = get_or_fetch(
        source, ts_code, start_date=day, end_date=day, limit=10,
        path=f"tests.golden.{source}",
    )
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "canonical")
    canonical = get_or_fetch(
        source, ts_code, start_date=day, end_date=day, limit=10,
        path=f"tests.golden.{source}",
    )
    assert canonical == mirror


def test_ten_routes_have_mirror_canonical_golden_response(localized_db, monkeypatch):
    import clients.tushare_client_pool as tcp
    import data_mirror
    from routes import (
        tushare_fina_routes,
        tushare_fund_routes,
        tushare_hk_routes,
        tushare_index_routes,
        tushare_stock_aux_routes,
        tushare_stock_routes,
        tushare_us_routes,
    )

    monkeypatch.setattr(data_mirror, "MIRROR_ENABLED", True)
    monkeypatch.setattr(
        tcp, "call",
        lambda *_args, **_kwargs: pytest.fail("golden local route called Tushare"),
    )
    app = FastAPI()
    for router in (
        tushare_stock_routes.router,
        tushare_stock_aux_routes.router,
        tushare_fina_routes.router,
        tushare_fund_routes.router,
        tushare_hk_routes.router,
        tushare_us_routes.router,
        tushare_index_routes.router,
    ):
        app.include_router(router)
    client = TestClient(app)
    cases = (
        ("/api/v1/tushare/stock/quote/daily", "600519.SH", "20260902"),
        ("/api/v1/tushare/stock/daily-basic", "600519.SH", "20260902"),
        ("/api/v1/tushare/stock/quote/adj-factor", "600519.SH", "20260902"),
        ("/api/v1/tushare/fina/indicator", "600519.SH", "20260630"),
        ("/api/v1/tushare/fund/nav", "001302.OF", "20260902"),
        ("/api/v1/tushare/index/sector/sw", "801080.SI", "20260902"),
        ("/api/v1/tushare/hk/quote/daily", "00700.HK", "20260902"),
        ("/api/v1/tushare/hk/fina/indicator", "00700.HK", "20260630"),
        ("/api/v1/tushare/us/quote/daily", "AAPL", "20260902"),
        ("/api/v1/tushare/us/fina/indicator", "AAPL", "20260630"),
    )
    for path, code, day in cases:
        params = {"ts_code": code, "start_date": day, "end_date": day, "limit": 10}
        monkeypatch.setenv("FIN_DATA_READ_SOURCE", "mirror")
        mirror = client.get(path, params=params)
        monkeypatch.setenv("FIN_DATA_READ_SOURCE", "canonical")
        canonical = client.get(path, params=params)
        assert mirror.status_code == canonical.status_code == 200
        assert canonical.json() == mirror.json(), path


def test_shadow_audit_classifies_key_value_and_improvement(localized_db, monkeypatch):
    import data_mirror._read_source as read_source

    _path, factory = localized_db
    conn = factory()
    try:
        conn.execute(
            "INSERT INTO mirror_a_daily "
            "(ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            ("600519.SH", "20260901", 1, 1, 1, 1, 1, 0, 0, 1, 1),
        )
        conn.execute(
            "UPDATE market_daily_kline SET close=%s "
            "WHERE instrument_id=%s AND trade_date=%s",
            (999, 1, "2026-09-02"),
        )
        conn.execute(
            "INSERT INTO market_daily_kline "
            "(instrument_id,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (1, "2026-09-03", 2, 2, 2, 2, 2, 0, 0, 2, 2),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "shadow")
    rows = read_source.read_local_rows(
        "a_daily",
        path="tests.shadow.classification",
        ts_code="600519.SH",
        start_date="20260901",
        end_date="20260903",
    )
    assert len(rows) == 2

    conn = factory()
    try:
        audit = conn.execute(
            "SELECT * FROM shadow_read_audit "
            "WHERE route_path=%s ORDER BY id DESC LIMIT 1",
            ("tests.shadow.classification",),
        ).fetchone()
    finally:
        conn.close()
    # 最新日是 canonical-only（20260903）。列差在 20260902，缺行在 20260901，
    # 都早于 session，不写入阻断列，状态仍是 PASS。
    assert audit["status"] == "PASS"
    assert audit["mirror_count"] == 2
    assert audit["canonical_count"] == 2
    assert audit["matched"] == 0
    assert audit["missing_in_canonical"] == 0
    assert audit["value_diff"] == 0
    assert audit["canonical_only"] == 1
    import json
    samples = json.loads(audit["samples_json"])
    judgment = samples[0]
    assert judgment["kind"] == "judgment"
    assert judgment["session_date"] == "20260903"
    assert judgment["day_ok"] is True
    assert judgment["historical_missing"] == 1
    assert judgment["historical_value_diff"] == 1
    assert judgment["canonical_only"] == 1


def test_shadow_same_day_value_diff_still_fails(localized_db, monkeypatch):
    import data_mirror._read_source as read_source

    _path, factory = localized_db
    conn = factory()
    try:
        conn.execute(
            "UPDATE market_daily_kline SET close=%s "
            "WHERE instrument_id=%s AND trade_date=%s",
            (999, 1, "2026-09-02"),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "shadow")
    read_source.read_local_rows(
        "a_daily",
        path="tests.shadow.same_day_value",
        ts_code="600519.SH",
        start_date="20260902",
        end_date="20260902",
    )
    conn = factory()
    try:
        audit = conn.execute(
            "SELECT status, value_diff, missing_in_canonical, samples_json "
            "FROM shadow_read_audit WHERE route_path=%s ORDER BY id DESC LIMIT 1",
            ("tests.shadow.same_day_value",),
        ).fetchone()
    finally:
        conn.close()
    assert audit["status"] == "DIFF"
    assert audit["value_diff"] == 1
    assert audit["missing_in_canonical"] == 0


def test_shadow_same_day_missing_still_fails(localized_db, monkeypatch):
    import data_mirror._read_source as read_source

    _path, factory = localized_db
    conn = factory()
    try:
        conn.execute(
            "INSERT INTO mirror_a_daily "
            "(ts_code,trade_date,open,high,low,close,pre_close,change,pct_chg,vol,amount) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            ("600519.SH", "20260904", 1, 1, 1, 1, 1, 0, 0, 1, 1),
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "shadow")
    read_source.read_local_rows(
        "a_daily",
        path="tests.shadow.same_day_missing",
        ts_code="600519.SH",
        start_date="20260902",
        end_date="20260904",
    )
    conn = factory()
    try:
        audit = conn.execute(
            "SELECT status, missing_in_canonical, value_diff "
            "FROM shadow_read_audit WHERE route_path=%s ORDER BY id DESC LIMIT 1",
            ("tests.shadow.same_day_missing",),
        ).fetchone()
    finally:
        conn.close()
    assert audit["status"] == "DIFF"
    assert audit["missing_in_canonical"] == 1
    assert audit["value_diff"] == 0


def test_shadow_unsupported_is_audited_without_error(localized_db, monkeypatch):
    import data_mirror._read_source as read_source

    _path, factory = localized_db
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "shadow")
    rows = read_source.read_local_rows(
        "fund_nav",
        path="tests.shadow.fund_nav",
        ts_code="001302.OF",
        start_date="20260902",
        end_date="20260902",
    )
    assert len(rows) == 1
    conn = factory()
    try:
        audit = conn.execute(
            "SELECT status, error_message FROM shadow_read_audit "
            "WHERE route_path=%s ORDER BY id DESC LIMIT 1",
            ("tests.shadow.fund_nav",),
        ).fetchone()
    finally:
        conn.close()
    assert audit["status"] == "SKIPPED_UNSUPPORTED"
    assert "fund_nav_daily" in (audit["error_message"] or "")


def test_shadow_sw_sector_passes_when_canonical_wired(localized_db, monkeypatch):
    import data_mirror._read_source as read_source

    _path, factory = localized_db
    monkeypatch.setenv("FIN_DATA_READ_SOURCE", "shadow")
    rows = read_source.read_local_rows(
        "sw_sector_daily",
        path="tests.shadow.sw_sector",
        ts_code="801080.SI",
        start_date="20260902",
        end_date="20260902",
    )
    assert len(rows) == 1
    conn = factory()
    try:
        audit = conn.execute(
            "SELECT status FROM shadow_read_audit "
            "WHERE route_path=%s ORDER BY id DESC LIMIT 1",
            ("tests.shadow.sw_sector",),
        ).fetchone()
    finally:
        conn.close()
    assert audit["status"] == "PASS"
