# -*- coding: utf-8 -*-
"""产品档案展示优先主表名称和粗类。不连生产库。"""

from __future__ import annotations

import asyncio
import os
import tempfile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection
from core.dossier_identity import apply_master_display, enrich_subject

DDL = """
CREATE TABLE core_instruments (
  id INTEGER PRIMARY KEY,
  symbol TEXT NOT NULL,
  code TEXT NOT NULL,
  market TEXT NOT NULL,
  name TEXT,
  name_en TEXT,
  instrument_type TEXT,
  governance_flag TEXT
);
CREATE TABLE hk_basic (
  ts_code TEXT PRIMARY KEY,
  name TEXT,
  enname TEXT,
  list_date TEXT,
  delist_date TEXT,
  list_status TEXT,
  list_board TEXT,
  market TEXT
);
"""


def _conn(db_path: str):
    return get_connection(db_path=db_path)


def _seed(db_path: str) -> None:
    conn = _conn(db_path)
    try:
        conn.executescript(DDL)
        conn.executemany(
            "INSERT INTO core_instruments "
            "(symbol, code, market, name, name_en, instrument_type, governance_flag) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [
                ("600519.SH", "600519", "SH", "贵州茅台", None, "equity", "active"),
                ("510300.SH", "510300", "SH", "沪深300ETF", None, "etf", "active"),
                ("02800.HK", "02800", "HK", "盈富基金", "Tracker Fund", "etf", "active"),
                ("03001.HK", "03001", "HK", "恒生ETF", None, "equity", "active"),
                ("09999.HK", "09999", "HK", "隔离样本", None, "equity", "quarantine"),
                ("AAPL.US", "AAPL", "US", "苹果", "Apple", "equity", "unclassified"),
                ("HSI.HK", "HSI", "HK", "恒生指数", "HSI", "index", "active"),
                ("EMPTY.HK", "EMPTY", "HK", "没分类", None, None, "active"),
            ],
        )
        conn.execute(
            "INSERT INTO hk_basic (ts_code, name, enname, list_status, list_board, market) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            ("02800.HK", "过期盈富", "Old Tracker", "L", "主板", "主板"),
        )
        conn.commit()
    finally:
        conn.close()


def test_master_hit_overrides_name_and_coarse_type():
    stale = {
        "ts_code": "510300.SH",
        "name": "过期名称",
        "asset_type": "EQUITY",
        "quote": {"name": "行情旧名", "price": 1.2},
    }
    master = {
        "symbol": "510300.SH",
        "code": "510300",
        "market": "SH",
        "name": "沪深300ETF",
        "instrument_type": "etf",
        "governance_flag": "active",
    }
    item = apply_master_display(stale, master)
    assert item["name"] == "沪深300ETF"
    assert item["instrument_type"] == "etf"
    assert item["asset_type"] == "EQUITY"
    assert item["quote"]["name"] == "沪深300ETF"
    assert item["quote"]["price"] == 1.2
    assert item["name_source"] == "core_instruments"


def test_master_miss_keeps_fallback_name_and_does_not_invent_type():
    stale = {"name": "目录旧名", "type": "stock", "asset_type": "EQUITY"}
    item = apply_master_display(stale, None)
    assert item["name"] == "目录旧名"
    assert item["type"] == "stock"
    assert "instrument_type" not in item
    assert "name_source" not in item


def test_empty_coarse_type_keeps_prior_fine_type():
    item = apply_master_display(
        {"name": "旧", "asset_type": "EQUITY", "type": "stock"},
        {
            "name": "没分类",
            "instrument_type": None,
            "asset_type": "ETF",
            "governance_flag": "active",
        },
    )
    assert item["name"] == "没分类"
    assert item["asset_type"] == "EQUITY"
    assert item["type"] == "stock"
    assert "instrument_type" not in item


def test_hk_name_does_not_invent_etf():
    item = apply_master_display(
        {"name": "别的东西", "ts_code": "03001.HK"},
        {"name": "恒生ETF", "instrument_type": "equity", "governance_flag": "active"},
    )
    assert item["name"] == "恒生ETF"
    assert item["instrument_type"] == "equity"


def test_quarantine_is_labeled_and_not_a_normal_equity():
    item = apply_master_display(
        {"name": "旧名", "type": "stock", "ts_code": "09999.HK"},
        {
            "name": "隔离样本",
            "instrument_type": "equity",
            "governance_flag": "quarantine",
        },
    )
    assert item["name"] == "隔离样本"
    assert item["instrument_type"] == "equity"
    assert item["governance_flag"] == "quarantine"
    assert item["governance_label"] == "quarantine"
    assert item["display_role"] == "quarantine"

    sentinel = apply_master_display(
        {"name": "旧", "type": "stock"},
        {"name": "哨兵", "instrument_type": "QUARANTINE"},
    )
    assert sentinel["governance_flag"] == "quarantine"
    assert sentinel["display_role"] == "quarantine"
    assert "instrument_type" not in sentinel


def test_us_unclassified_stays_unclassified_without_nasdaq():
    item = apply_master_display(
        {"symbol": "AAPL", "name": "旧苹果", "exchange": ""},
        {
            "name": "苹果",
            "name_en": "Apple",
            "instrument_type": "equity",
            "governance_flag": "unclassified",
            "exchange": None,
        },
    )
    assert item["name"] == "苹果"
    assert item["name_en"] == "Apple"
    assert item["instrument_type"] == "equity"
    assert item["governance_flag"] == "unclassified"
    assert item["exchange"] == ""
    assert "governance_label" not in item
    assert item.get("display_role") != "quarantine"


def test_enrich_subject_reads_sqlite_master(tmp_path, monkeypatch):
    db_path = os.path.join(tempfile.mkdtemp(dir=tmp_path), "dossier.db")
    _seed(db_path)
    import core.dossier_identity as identity

    monkeypatch.setattr(identity, "get_connection", lambda: _conn(db_path))
    payload = enrich_subject(
        {
            "code": "600519",
            "ts_code": "600519.SH",
            "quote": {"name": "行情旧名", "price": 10},
        },
        code="600519",
        symbol="600519.SH",
        market="A",
    )
    assert payload["name"] == "贵州茅台"
    assert payload["instrument_type"] == "equity"
    assert payload["quote"]["name"] == "贵州茅台"
    assert payload["quote"]["price"] == 10

    missing = enrich_subject(
        {"name": "没有主表", "ts_code": "999999.SH"},
        symbol="999999.SH",
        market="A",
    )
    assert missing["name"] == "没有主表"
    assert "instrument_type" not in missing


def test_stock_dossier_prefers_master_name_and_type(tmp_path, monkeypatch):
    db_path = os.path.join(tempfile.mkdtemp(dir=tmp_path), "dossier.db")
    _seed(db_path)
    from composite_routes import _stock as dossier
    import core.dossier_identity as identity

    monkeypatch.setattr(identity, "get_connection", lambda: _conn(db_path))

    async def fake_gather(_plan):
        return (
            {"quote": {"name": "过期茅台", "price": 1688}},
            {"failed_fields": [], "sources": []},
        )

    monkeypatch.setattr(dossier, "gather_fields", fake_gather)
    result = asyncio.run(dossier.stock_dossier(code="600519", preset="basic", include="quote"))
    assert result["name"] == "贵州茅台"
    assert result["instrument_type"] == "equity"
    assert result["quote"]["name"] == "贵州茅台"
    assert result["quote"]["price"] == 1688


def test_hk_basic_local_name_follows_master(tmp_path, monkeypatch):
    db_path = os.path.join(tempfile.mkdtemp(dir=tmp_path), "hk.db")
    _seed(db_path)
    import core.dossier_identity as identity
    from routes import tushare_hk_routes

    monkeypatch.setattr(identity, "get_connection", lambda: _conn(db_path))
    monkeypatch.setattr(tushare_hk_routes, "get_connection", lambda: _conn(db_path))
    app = FastAPI()
    app.include_router(tushare_hk_routes.router)
    client = TestClient(app)
    response = client.get("/api/v1/tushare/hk/basic", params={"ts_code": "02800.HK"})
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "local"
    assert body["count"] == 1
    item = body["items"][0]
    assert item["name"] == "盈富基金"
    assert item["enname"] == "Tracker Fund"
    assert item["name_en"] == "Tracker Fund"
    assert item["instrument_type"] == "etf"
    assert item["list_status"] == "L"
