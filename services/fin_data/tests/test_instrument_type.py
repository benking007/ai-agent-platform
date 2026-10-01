# -*- coding: utf-8 -*-
"""产品档案粗类型、交易所规范化和分类计划。不连生产库。"""

import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.dual_write import active_symbol_cache, lookup_iid
from core.symbol_utils import (
    classify_instrument,
    exchange_for_market,
    instrument_in_expected_types,
    normalize_exchange,
    plan_instrument_updates,
)
from scripts.classify_instrument_types import main as classify_main


def test_normalize_exchange_does_not_invent_us_venue():
    assert normalize_exchange(None, "US") is None
    assert normalize_exchange("nasdaq", "US") == "NASDAQ"
    assert normalize_exchange("NYSE", "US") == "NYSE"
    assert normalize_exchange("arca", "US") == "NYSEARCA"
    assert normalize_exchange("ARC", "US") == "NYSEARCA"
    assert normalize_exchange(None, "SH") == "SSE"
    assert normalize_exchange("SZ", "SZ") == "SZSE"
    assert normalize_exchange("HKEX", "HK") == "HKEX"
    assert normalize_exchange("自定义所", "HK") == "自定义所"
    # 旧默认仍在，但不是 normalize_exchange 的输出。
    assert exchange_for_market("US") == "NASDAQ"


def test_classify_a_etf_index_hk_and_us_without_deleting():
    etf = classify_instrument(
        market="SH", symbol="510300.SH", code="510300", in_etf_basic=True
    )
    assert etf["instrument_type"] == "etf"
    assert etf["governance_flag"] == "active"
    assert etf["asset_type"] == "ETF"

    index = classify_instrument(
        market="SI", symbol="801010.SI", code="801010", is_index=1, asset_type="SW_INDEX"
    )
    assert index["instrument_type"] == "index"
    assert index["governance_flag"] == "active"
    assert index["asset_type"] is None

    equity = classify_instrument(market="SH", symbol="600000.SH", code="600000")
    assert equity == {
        "instrument_type": "equity",
        "governance_flag": "active",
        "asset_type": "EQUITY",
    }

    hk = classify_instrument(market="HK", symbol="00700.HK", code="00700")
    assert hk["instrument_type"] == "equity"
    assert hk["governance_flag"] == "active"

    us = classify_instrument(market="US", symbol="AAPL.US", code="AAPL")
    assert us["instrument_type"] == "other"
    assert us["governance_flag"] == "unclassified"
    assert us["asset_type"] is None

    junk = classify_instrument(market="US", symbol="AAPL", code="AAPL")
    assert junk["instrument_type"] == "other"
    assert junk["governance_flag"] == "quarantine"

    reit = classify_instrument(
        market="SH", symbol="508000.SH", code="508000", asset_type="REIT"
    )
    assert reit["instrument_type"] == "other"
    assert reit["governance_flag"] == "active"


def test_plan_classifies_null_rows_and_keeps_existing_coarse_type():
    rows = [
        {
            "id": 1,
            "symbol": "510300.SH",
            "code": "510300",
            "market": "SH",
            "is_index": 0,
            "asset_type": None,
            "instrument_type": None,
            "list_board": None,
        },
        {
            "id": 2,
            "symbol": "801010.SI",
            "code": "801010",
            "market": "SI",
            "is_index": 1,
            "asset_type": "SW_INDEX",
            "instrument_type": None,
        },
        {
            "id": 3,
            "symbol": "AAPL.US",
            "code": "AAPL",
            "market": "US",
            "is_index": 0,
            "asset_type": "EQUITY",
            "instrument_type": None,
        },
        {
            "id": 4,
            "symbol": "BAD.US",
            "code": "BAD NAME",
            "market": "US",
            "is_index": 0,
            "instrument_type": None,
        },
        {
            "id": 5,
            "symbol": "00700.HK",
            "code": "00700",
            "market": "HK",
            "is_index": 0,
            "instrument_type": "equity",
            "list_board": None,
            "list_board_hint": "主板",
        },
        {
            "id": 6,
            "symbol": "600000.SH",
            "code": "600000",
            "market": "SH",
            "is_index": 0,
            "instrument_type": "QUARANTINE",
            "asset_type": None,
        },
    ]
    updates = {item["id"]: item for item in plan_instrument_updates(rows, {"510300.SH"})}
    assert updates[1]["instrument_type"] == "etf"
    assert updates[1]["asset_type"] == "ETF"
    assert updates[2]["instrument_type"] == "index"
    assert "asset_type" not in updates[2]
    assert updates[3]["instrument_type"] == "other"
    assert updates[3]["governance_flag"] == "unclassified"
    assert "asset_type" not in updates[3]
    assert updates[4]["governance_flag"] == "quarantine"
    assert updates[5]["list_board"] == "主板"
    assert "instrument_type" not in updates[5]
    assert updates[6]["instrument_type"] == "equity"
    assert updates[6]["governance_flag"] == "quarantine"
    assert all("exchange" not in item for item in updates.values())


def test_type_family_accepts_coarse_index_and_rejects_equity_for_etf():
    assert instrument_in_expected_types("index", "SW_INDEX", {"SW_INDEX"})
    assert instrument_in_expected_types("index", None, {"SW_INDEX"})
    assert instrument_in_expected_types("etf", "ETF", {"ETF", "LOF", "REIT"})
    assert instrument_in_expected_types("other", "REIT", {"ETF", "LOF", "REIT"})
    assert not instrument_in_expected_types("equity", "EQUITY", {"ETF", "LOF", "REIT"})
    assert instrument_in_expected_types(None, None, {"ETF"})
    assert not instrument_in_expected_types(None, "EQUITY", {"ETF"})


def test_lookup_skips_quarantine_and_type_mismatch():
    cache, types = active_symbol_cache(
        [
            {"id": 1, "symbol": "600000.SH", "instrument_type": "equity", "governance_flag": "active"},
            {"id": 2, "symbol": "AAPL.US", "instrument_type": "other", "governance_flag": "quarantine"},
            {"id": 3, "symbol": "510300.SH", "instrument_type": "etf", "governance_flag": "active"},
        ]
    )
    assert 2 not in cache.values()
    assert cache["600000.SH"] == 1
    import core.dual_write as dual_write

    previous = dict(dual_write._TYPE_CACHE)
    dual_write._TYPE_CACHE = types
    try:
        assert lookup_iid(cache, "600000.SH", instrument_type="equity") == 1
        assert lookup_iid(cache, "510300.SH", instrument_type="equity") is None
        assert lookup_iid(cache, "AAPL.US") is None
        assert lookup_iid(cache, "600000", "SH") == 1
    finally:
        dual_write._TYPE_CACHE = previous


def test_sqlite_classifier_keeps_row_count(tmp_path):
    path = tmp_path / "instruments.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT, code TEXT, market TEXT, is_index INTEGER,
          asset_type TEXT, instrument_type TEXT, governance_flag TEXT,
          list_board TEXT, exchange TEXT
        );
        CREATE TABLE etf_basic (ts_code TEXT, name TEXT);
        CREATE TABLE hk_basic (ts_code TEXT, list_board TEXT);
        INSERT INTO etf_basic VALUES ('510300.SH', '沪深300ETF');
        INSERT INTO hk_basic VALUES ('00700.HK', '主板');
        INSERT INTO core_instruments
          (id, symbol, code, market, is_index, asset_type, exchange) VALUES
          (1, '600000.SH', '600000', 'SH', 0, NULL, 'SH'),
          (2, '510300.SH', '510300', 'SH', 0, NULL, 'SH'),
          (3, '801010.SI', '801010', 'SI', 1, 'SW_INDEX', 'SW'),
          (4, '00700.HK', '00700', 'HK', 0, NULL, 'HKEX'),
          (5, 'AAPL.US', 'AAPL', 'US', 0, 'EQUITY', 'NASDAQ'),
          (6, 'NOT A.US', 'NOT A', 'US', 0, NULL, 'NASDAQ');
        """
    )
    conn.commit()
    conn.close()

    assert classify_main(["--sqlite", str(path)]) == 0
    assert classify_main(["--sqlite", str(path), "--apply"]) == 0
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT COUNT(*) FROM core_instruments").fetchone()[0] == 6
    rows = {
        row["symbol"]: dict(row)
        for row in conn.execute("SELECT * FROM core_instruments")
    }
    assert rows["600000.SH"]["instrument_type"] == "equity"
    assert rows["600000.SH"]["governance_flag"] == "active"
    assert rows["600000.SH"]["exchange"] == "SH"
    assert rows["510300.SH"]["instrument_type"] == "etf"
    assert rows["801010.SI"]["instrument_type"] == "index"
    assert rows["00700.HK"]["instrument_type"] == "equity"
    assert rows["00700.HK"]["list_board"] == "主板"
    assert rows["AAPL.US"]["instrument_type"] == "other"
    assert rows["AAPL.US"]["governance_flag"] == "unclassified"
    assert rows["AAPL.US"]["asset_type"] == "EQUITY"
    assert rows["NOT A.US"]["governance_flag"] == "quarantine"
    conn.close()

    assert classify_main(["--sqlite", str(path), "--apply"]) == 0


def test_migration_sql_is_additive_and_does_not_delete():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "migrations", "20261001_instrument_type_governance.sql")
    text = open(path, encoding="utf-8").read().upper()
    assert "DELETE " not in text
    assert "DROP TABLE" not in text
    assert "TRUNCATE" not in text
    assert "INSTRUMENT_TYPE" in text
    assert "ETF_BASIC" in text
    assert "QUARANTINE" in text
    assert "ADD COLUMN `INSTRUMENT_TYPE`" in text or "ADD COLUMN `instrument_type`".upper() in text
