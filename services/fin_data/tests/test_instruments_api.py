# -*- coding: utf-8 -*-
"""产品主档只读 API。本地 sqlite，不连生产库。"""

from __future__ import annotations

import os
import tempfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection

DDL = """
CREATE TABLE core_instruments (
  id INTEGER PRIMARY KEY,
  symbol TEXT NOT NULL,
  code TEXT NOT NULL,
  market TEXT NOT NULL,
  exchange TEXT,
  name TEXT,
  name_en TEXT,
  list_status TEXT,
  list_date TEXT,
  delist_date TEXT,
  currency TEXT,
  is_index INTEGER NOT NULL DEFAULT 0,
  asset_type TEXT,
  instrument_type TEXT,
  governance_flag TEXT NOT NULL DEFAULT 'active',
  list_board TEXT
);
CREATE TABLE etf_basic (
  ts_code TEXT PRIMARY KEY,
  name TEXT,
  track_index TEXT,
  fund_type TEXT,
  status TEXT
);
CREATE TABLE hk_basic (
  ts_code TEXT PRIMARY KEY,
  name TEXT,
  enname TEXT,
  list_status TEXT,
  list_board TEXT,
  market TEXT
);
CREATE TABLE us_basic (
  ts_code TEXT PRIMARY KEY,
  symbol TEXT,
  name TEXT,
  enname TEXT,
  classify TEXT,
  exchange TEXT,
  list_status TEXT,
  instrument_type TEXT
);
CREATE TABLE hk_etf_basic (
  ts_code TEXT PRIMARY KEY,
  symbol TEXT,
  name TEXT,
  enname TEXT,
  classify TEXT,
  exchange TEXT,
  instrument_type TEXT
);
CREATE TABLE hk_index_basic (
  symbol TEXT PRIMARY KEY,
  ts_code TEXT,
  name TEXT,
  publisher TEXT,
  category TEXT,
  exchange TEXT,
  instrument_type TEXT
);
"""

ROWS = [
    # id, symbol, code, market, exchange, name, name_en, list_status, is_index,
    # asset_type, instrument_type, governance_flag, list_board
    (1, "600000.SH", "600000", "SH", "SSE", "浦发银行", None, "L", 0, "EQUITY", "equity", "active", None),
    (2, "000001.SZ", "000001", "SZ", "SZSE", "平安银行", None, "L", 0, "EQUITY", "equity", "unclassified", None),
    (3, "430001.BJ", "430001", "BJ", "BSE", "退市样本", None, "D", 0, "EQUITY", "equity", "active", None),
    (4, "510300.SH", "510300", "SH", "SSE", "沪深300ETF", None, "L", 0, "ETF", "etf", "active", None),
    (5, "00700.HK", "00700", "HK", "HKEX", "腾讯控股", "Tencent", "L", 0, "EQUITY", "equity", "active", "主板"),
    (6, "02800.HK", "02800", "HK", "HKEX", "盈富基金", "Tracker", "L", 0, "ETF", "etf", "active", "主板"),
    (7, "HSI.HK", "HSI", "HK", "HKEX", "恒生指数", "HSI", "L", 1, "INDEX", "index", "active", None),
    (8, "03001.HK", "03001", "HK", "HKEX", "恒生ETF", None, "L", 0, "EQUITY", "equity", "active", "主板"),
    (9, "09999.HK", "09999", "HK", "HKEX", "隔离样本", None, "L", 0, "EQUITY", "equity", "quarantine", None),
    (10, "AAPL.US", "AAPL", "US", None, "苹果", "Apple", "L", 0, "EQUITY", "equity", "unclassified", None),
    (11, "BRK.B.US", "BRK.B", "US", "NYSE", "伯克希尔", "Berkshire", "L", 0, "EQUITY", "equity", "active", None),
    (12, "FAKE.US", "FAKE", "US", None, "坏代码", None, "L", 0, "OTHER", "other", "quarantine", None),
]


def _seed(db_path: str, *, satellites: bool) -> None:
    conn = get_connection(db_path=db_path)
    try:
        conn.executescript(DDL if satellites else DDL.split("CREATE TABLE etf_basic")[0])
        conn.executemany(
            "INSERT INTO core_instruments ("
            "id, symbol, code, market, exchange, name, name_en, list_status, is_index, "
            "asset_type, instrument_type, governance_flag, list_board"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            ROWS,
        )
        if satellites:
            conn.execute(
                "INSERT INTO etf_basic (ts_code, name, track_index, fund_type, status) "
                "VALUES (%s, %s, %s, %s, %s)",
                ("510300.SH", "沪深300ETF", "000300.SH", "ETF", "L"),
            )
            conn.execute(
                "INSERT INTO etf_basic (ts_code, name, track_index, fund_type, status) "
                "VALUES (%s, %s, %s, %s, %s)",
                ("999999.SH", "别的ETF", "000001.SH", "ETF", "L"),
            )
            conn.execute(
                "INSERT INTO hk_basic (ts_code, name, enname, list_status, list_board, market) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                ("00700.HK", "腾讯控股", "Tencent Holdings", "L", "主板", "主板"),
            )
            conn.execute(
                "INSERT INTO us_basic (ts_code, symbol, name, enname, classify, exchange, "
                "list_status, instrument_type) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                ("AAPL", "AAPL.US", "Apple", "Apple Inc.", "EQ", None, "L", "equity"),
            )
            conn.execute(
                "INSERT INTO hk_etf_basic (ts_code, symbol, name, enname, classify, exchange, "
                "instrument_type) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                ("02800", "02800.HK", "盈富基金", "Tracker Fund", "ETF", "HKEX", "etf"),
            )
            conn.execute(
                "INSERT INTO hk_index_basic (symbol, ts_code, name, publisher, category, "
                "exchange, instrument_type) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                ("HSI.HK", "HSI", "恒生指数", "HSI", "index", None, "index"),
            )
        conn.commit()
    finally:
        conn.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = os.path.join(tempfile.mkdtemp(dir=tmp_path), "instruments.db")
    _seed(db_path, satellites=True)
    import routes.instrument_routes as routes

    monkeypatch.setattr(
        routes,
        "get_connection",
        lambda: get_connection(db_path=db_path),
    )
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


def _codes(payload):
    return [item["code"] for item in payload["items"]]


def test_default_list_excludes_quarantine_but_keeps_unclassified_and_delisted(client):
    res = client.get("/api/v1/instruments")
    assert res.status_code == 200
    body = res.json()
    assert body["source"] == "core_instruments"
    codes = _codes(body)
    assert "09999" not in codes
    assert "FAKE" not in codes
    assert "000001" in codes
    assert "AAPL" in codes
    assert "430001" in codes
    assert body["total"] == 10
    assert body["count"] == 10
    assert body["has_more"] is False
    aapl = next(item for item in body["items"] if item["code"] == "AAPL")
    assert aapl["governance_flag"] == "unclassified"
    assert aapl["instrument_type"] == "equity"
    assert aapl["exchange"] is None
    assert aapl["venue"] is None
    assert aapl["market"] == "US"


def test_active_only_is_explicit_and_include_quarantine_is_explicit(client):
    active = client.get("/api/v1/instruments", params={"active_only": "true"}).json()
    assert "AAPL" not in _codes(active)
    assert "000001" not in _codes(active)
    assert "600000" in _codes(active)
    assert "09999" not in _codes(active)

    widened = client.get(
        "/api/v1/instruments", params={"include_quarantine": "true"}
    ).json()
    assert widened["total"] == 12
    assert "09999" in _codes(widened)
    assert "FAKE" in _codes(widened)

    only_quarantine = client.get(
        "/api/v1/instruments", params={"governance_flag": "quarantine"}
    ).json()
    assert _codes(only_quarantine) == ["09999", "FAKE"]

    conflict = client.get(
        "/api/v1/instruments",
        params={"active_only": "true", "include_quarantine": "true"},
    )
    assert conflict.status_code == 400


def test_pagination_is_stable(client):
    first = client.get("/api/v1/instruments", params={"limit": 2, "offset": 0}).json()
    second = client.get("/api/v1/instruments", params={"limit": 2, "offset": 2}).json()
    assert first["total"] == 10
    assert first["has_more"] is True
    assert _codes(first) == ["430001", "00700"]
    assert _codes(second) == ["02800", "03001"]
    assert second["offset"] == 2
    assert second["limit"] == 2


def test_filter_market_and_instrument_type_does_not_guess_etf_by_name(client):
    a_share = client.get("/api/v1/instruments", params={"market": "A"}).json()
    assert _codes(a_share) == ["430001", "510300", "600000", "000001"]

    hk_etf = client.get(
        "/api/v1/instruments",
        params={"market": "HK", "instrument_type": "etf"},
    ).json()
    assert _codes(hk_etf) == ["02800"]
    assert hk_etf["items"][0]["instrument_type"] == "etf"

    named_like_etf = client.get(
        "/api/v1/instruments",
        params={"market": "HK", "code": "03001"},
    ).json()
    assert named_like_etf["count"] == 1
    assert named_like_etf["items"][0]["name"] == "恒生ETF"
    assert named_like_etf["items"][0]["instrument_type"] == "equity"
    assert named_like_etf["items"][0]["satellite"]["hk_etf_basic"] is None

    us = client.get("/api/v1/instruments", params={"market": "US"}).json()
    assert _codes(us) == ["AAPL", "BRK.B"]
    assert us["items"][0]["governance_flag"] == "unclassified"


def test_satellite_join_is_by_code_and_missing_rows_are_empty(client):
    body = client.get("/api/v1/instruments", params={"symbol": "510300.SH"}).json()
    item = body["items"][0]
    assert item["satellite"]["etf_basic"]["track_index"] == "000300.SH"
    assert item["satellite"]["hk_basic"] is None
    assert item["instrument_type"] == "etf"

    equity = client.get("/api/v1/instruments", params={"code": "600000", "market": "SH"}).json()
    assert equity["items"][0]["satellite"]["etf_basic"] is None

    hk = client.get("/api/v1/instruments", params={"symbol": "00700.HK"}).json()
    assert hk["items"][0]["satellite"]["hk_basic"]["list_board"] == "主板"
    assert hk["items"][0]["list_board"] == "主板"
    assert hk["items"][0]["exchange"] == "HKEX"

    apple = client.get("/api/v1/instruments", params={"symbol": "AAPL.US"}).json()
    assert apple["items"][0]["satellite"]["us_basic"]["classify"] == "EQ"
    assert apple["items"][0]["satellite"]["us_basic"]["exchange"] is None
    assert apple["items"][0]["exchange"] is None

    tracker = client.get("/api/v1/instruments", params={"symbol": "02800.HK"}).json()
    assert tracker["items"][0]["satellite"]["hk_etf_basic"]["classify"] == "ETF"

    hsi = client.get("/api/v1/instruments", params={"symbol": "HSI.HK"}).json()
    assert hsi["items"][0]["instrument_type"] == "index"
    assert hsi["items"][0]["satellite"]["hk_index_basic"]["publisher"] == "HSI"


def test_detail_includes_quarantine_and_normalizes_hk_code(client):
    listed = client.get("/api/v1/instruments/HK/700")
    assert listed.status_code == 200
    assert listed.json()["item"]["code"] == "00700"
    assert listed.json()["source"] == "core_instruments"

    isolated = client.get("/api/v1/instruments/HK/09999")
    assert isolated.status_code == 200
    assert isolated.json()["item"]["governance_flag"] == "quarantine"

    apple = client.get("/api/v1/instruments/US/aapl")
    assert apple.status_code == 200
    assert apple.json()["item"]["code"] == "AAPL"

    missing = client.get("/api/v1/instruments/US/NOPE")
    assert missing.status_code == 404

    bad_type = client.get("/api/v1/instruments", params={"instrument_type": "stock"})
    assert bad_type.status_code == 400


def test_list_works_when_satellite_tables_are_absent(tmp_path, monkeypatch):
    db_path = os.path.join(tempfile.mkdtemp(dir=tmp_path), "bare.db")
    _seed(db_path, satellites=False)
    import routes.instrument_routes as routes

    monkeypatch.setattr(routes, "get_connection", lambda: get_connection(db_path=db_path))
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    res = client.get("/api/v1/instruments", params={"market": "HK", "instrument_type": "etf"})
    assert res.status_code == 200
    body = res.json()
    assert _codes(body) == ["02800"]
    assert body["items"][0]["satellite"]["hk_etf_basic"] is None
    assert body["items"][0]["satellite"]["etf_basic"] is None
