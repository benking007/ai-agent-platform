"""个股内部宇宙：粗类 equity，排除隔离；广度另排除指数和 ETF。"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from core.db_connection import _SQLiteConnectionWrapper
from core.symbol_utils import listed_equity_sql
from jobs.sync_integrity import _expected_where, check_dataset_day

TRADE_DATE = "2026-09-03"

# id, symbol, code, market, is_index, asset_type, list_status, list_date,
# delist_date, instrument_type, governance_flag, has_kline
_ROWS = [
    (1, "600000.SH", "600000", "SH", 0, None, "L", "1999-01-01", None, "equity", "active", 0),
    (2, "000001.SZ", "000001", "SZ", 0, "EQUITY", "L", "1991-01-01", None, "equity", "unclassified", 0),
    (3, "000003.SZ", "000003", "SZ", 0, "STOCK", "L", "1991-01-01", None, None, None, 0),
    (4, "600003.SH", "600003", "SH", 0, "EQUITY", "L", "1999-01-01", None, "equity", "active", 1),
    (5, "600005.SH", "600005", "SH", 0, None, "L", None, None, "equity", "active", 0),
    (6, "830001.BJ", "830001", "BJ", 0, None, "L", "2020-01-01", None, "equity", "active", 0),
    (7, "12345.SH", "12345", "SH", 0, None, "L", "1999-01-01", None, "equity", "active", 0),
    (8, "600008.SH", "600008", "SH", 0, None, "L", "1999-01-01", None, "Equity", "Active", 0),
    (9, "510300.SH", "510300", "SH", 0, "EQUITY", "L", "2012-01-01", None, "etf", "active", 1),
    (10, "000002.SZ", "000002", "SZ", 0, "EQUITY", "L", "1991-01-01", None, "equity", "quarantine", 0),
    (11, "000008.SZ", "000008", "SZ", 0, "EQUITY", "L", "1991-01-01", None, "equity", "quarantine", 1),
    (12, "000009.SZ", "000009", "SZ", 0, "EQUITY", "L", "1991-01-01", None, "equity", " Quarantine ", 0),
    (13, "399001.SZ", "399001", "SZ", 1, "EQUITY", "L", "1991-01-01", None, None, "active", 0),
    (14, "000300.SH", "000300", "SH", 0, "EQUITY", "L", "2005-01-01", None, "index", "active", 1),
    (15, "000004.SZ", "000004", "SZ", 0, "EQUITY", "L", "1991-01-01", None, "other", "unclassified", 1),
    (16, "600004.SH", "600004", "SH", 0, "EQUITY", "D", "1999-01-01", "2020-01-01", "equity", "active", 1),
    (17, "600001.SH", "600001", "SH", 0, None, "L", "2026-12-01", None, "equity", "active", 0),
    (18, "600006.SH", "600006", "SH", 0, None, "L", "1999-01-01", "2020-01-01", "equity", "active", 0),
    (19, "600007.SH", "600007", "SH", 0, "EQUITY", "L", "1999-01-01", None, "QUARANTINE", "active", 0),
    (20, "600009.SH", "600009", "SH", 1, None, "L", "1999-01-01", None, "equity", "active", 0),
    (21, "159001.SZ", "159001", "SZ", 0, "LOF", "L", "2015-01-01", None, None, "active", 0),
    (22, "508000.SH", "508000", "SH", 0, "REIT", "L", "2021-01-01", None, None, "active", 0),
    (23, "600010.SH", "600010", "SH", 0, "A_STOCK", "L", "2000-01-01", None, "", "active", 0),
    (24, "600011.SH", "600011", "SH", 0, "ASHARE", "L", "2000-01-01", None, "   ", "active", 0),
    (25, "00700.HK", "00700", "HK", 0, None, "L", "2000-01-01", None, "equity", "active", 0),
]

# 粗类 equity / 空粗类+细类 equity，非隔离，非指数。不看市场和上市日。
_MEMBER_SYMBOLS = {
    "600000.SH",
    "000001.SZ",
    "000003.SZ",
    "600003.SH",
    "600005.SH",
    "830001.BJ",
    "12345.SH",
    "600008.SH",
    "600004.SH",
    "600001.SH",
    "600006.SH",
    "600010.SH",
    "600011.SH",
    "00700.HK",
}

# A 股日更期望集：上市、名单日有效，含京市，不含退市和未上市。
_INTEGRITY_EXPECTED = {
    "600000.SH",
    "000001.SZ",
    "000003.SZ",
    "600003.SH",
    "600005.SH",
    "830001.BJ",
    "12345.SH",
    "600008.SH",
    "600010.SH",
    "600011.SH",
}
_INTEGRITY_GAPS = _INTEGRITY_EXPECTED - {"600003.SH"}

# 质量覆盖：上市状态 L 的沪深京个股，不看名单日。
_QUALITY_LISTED = (_MEMBER_SYMBOLS - {"600004.SH", "00700.HK"})
_QUALITY_MISSING = _QUALITY_LISTED - {"600003.SH"}

# 涨跌家数：沪深、6 位代码。不含京市、短代码、ETF、指数、隔离。
_BREADTH_SYMBOLS = {
    "sh600000",
    "sz000001",
    "sz000003",
    "sh600003",
    "sh600005",
    "sh600008",
    "sh600010",
    "sh600011",
    "sh600001",
    "sh600006",
}


def _regexp(pattern: str, value: object) -> int:
    if value is None:
        return 0
    return 1 if re.search(pattern, str(value)) else 0


def _dict_factory(cursor: sqlite3.Cursor, row: tuple) -> dict:
    return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}


def _schema() -> str:
    return """
    CREATE TABLE core_trade_calendar (
      market TEXT NOT NULL, trade_date TEXT NOT NULL, is_trade_day INTEGER NOT NULL
    );
    CREATE TABLE core_instruments (
      id INTEGER PRIMARY KEY,
      symbol TEXT NOT NULL,
      code TEXT,
      market TEXT NOT NULL,
      is_index INTEGER NOT NULL,
      asset_type TEXT,
      list_status TEXT,
      list_date TEXT,
      delist_date TEXT,
      instrument_type TEXT,
      governance_flag TEXT
    );
    CREATE TABLE market_daily_kline (
      id INTEGER PRIMARY KEY,
      instrument_id INTEGER NOT NULL,
      trade_date TEXT NOT NULL
    );
    INSERT INTO core_trade_calendar VALUES ('SH', '2026-09-03', 1);
    """


def _populate(raw: sqlite3.Connection) -> None:
    raw.executescript(_schema())
    raw.executemany(
        "INSERT INTO core_instruments ("
        "id, symbol, code, market, is_index, asset_type, list_status, "
        "list_date, delist_date, instrument_type, governance_flag"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        [row[:-1] for row in _ROWS],
    )
    kline_id = 1
    for row in _ROWS:
        if row[-1]:
            raw.execute(
                "INSERT INTO market_daily_kline (id, instrument_id, trade_date) VALUES (?,?,?)",
                (kline_id, row[0], TRADE_DATE),
            )
            kline_id += 1
    raw.commit()


def _memory() -> _SQLiteConnectionWrapper:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = _dict_factory
    raw.create_function("REGEXP", 2, _regexp)
    _populate(raw)
    return _SQLiteConnectionWrapper(raw)


def _file(path: Path) -> None:
    raw = sqlite3.connect(path)
    try:
        _populate(raw)
    finally:
        raw.close()


def _opener(path: Path):
    def open_conn() -> _SQLiteConnectionWrapper:
        raw = sqlite3.connect(path)
        raw.row_factory = _dict_factory
        raw.create_function("REGEXP", 2, _regexp)
        return _SQLiteConnectionWrapper(raw)

    return open_conn


@pytest.fixture(autouse=True)
def _clear_breadth_cache():
    import services.realtime_market_breadth as breadth

    breadth._universe_cache.clear()
    breadth._universe_cache.update({"ts": 0.0, "symbols": []})
    yield
    breadth._universe_cache.clear()
    breadth._universe_cache.update({"ts": 0.0, "symbols": []})


def _symbols_where(conn: _SQLiteConnectionWrapper, where: str) -> set[str]:
    cur = conn.cursor()
    cur.execute(f"SELECT symbol FROM core_instruments WHERE {where}")
    return {row["symbol"] for row in cur.fetchall()}


def test_listed_equity_sql_prefers_coarse_type_and_drops_quarantine() -> None:
    conn = _memory()
    try:
        assert _symbols_where(conn, listed_equity_sql()) == _MEMBER_SYMBOLS
        widened = _symbols_where(conn, listed_equity_sql(exclude_index=False))
    finally:
        conn.close()
    assert widened == _MEMBER_SYMBOLS | {"399001.SZ", "600009.SH"}
    assert "000300.SH" not in widened
    assert "510300.SH" not in widened
    assert "000004.SZ" not in widened


def test_listed_equity_sql_rejects_unsafe_alias() -> None:
    with pytest.raises(ValueError):
        listed_equity_sql("i;drop")


def test_integrity_expected_and_actual_use_coarse_equity() -> None:
    where, _args = _expected_where(("SH", "SZ", "BJ"), TRADE_DATE)
    assert "instrument_type" in where
    assert "governance_flag" in where
    assert "asset_type='EQUITY'" not in where

    conn = _memory()
    try:
        result = check_dataset_day(
            "a_daily",
            "A",
            trade_date=TRADE_DATE,
            connection=conn,
        )
        closed = check_dataset_day(
            "a_daily",
            "A",
            trade_date=TRADE_DATE,
            connection=conn,
            expected_rows=5,
            max_gap=50,
        )
    finally:
        conn.close()

    assert result["status"] == "FAIL"
    assert result["expected_count"] == len(_INTEGRITY_EXPECTED)
    assert result["gap_count"] == len(_INTEGRITY_GAPS)
    assert {row["symbol"] for row in result["gap_sample"]} == _INTEGRITY_GAPS
    # 退市个股有 K 线会计入实有，隔离 / ETF / 指数 / other 即使有 K 线也不计。
    assert result["actual_count"] == 2
    assert closed["actual_count"] == 2
    assert closed["status"] == "PASS"
    assert closed["gap_count"] == 3


def test_quality_coverage_and_consistency_use_coarse_equity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import quality.quality_runner as quality_runner

    path = tmp_path / "universe.db"
    _file(path)
    monkeypatch.setattr(quality_runner, "get_connection", _opener(path))
    monkeypatch.setattr(quality_runner, "_list_trade_dates", lambda n, market="SH": [])

    coverage = quality_runner._check_coverage({"threshold": 95, "rule": {}})
    consistency = quality_runner._check_consistency({})
    details = coverage["details"]
    assert details["listed"] == len(_QUALITY_LISTED)
    assert details["covered"] == 1
    assert details["missing_count"] == len(_QUALITY_MISSING)
    assert set(details["missing_sample"]) == _QUALITY_MISSING
    assert consistency["details"]["listed_without_kline"] == len(_QUALITY_MISSING)


def test_breadth_universe_excludes_etf_index_and_quarantine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import services.realtime_market_breadth as breadth

    path = tmp_path / "universe.db"
    _file(path)
    monkeypatch.setattr(breadth, "get_connection", _opener(path))

    assert set(breadth._load_universe()) == _BREADTH_SYMBOLS

    raw = sqlite3.connect(path)
    raw.executescript(
        """
        CREATE TABLE core_industry_classification (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE core_instrument_industry_map (
          instrument_id INTEGER, standard TEXT, level INTEGER,
          expire_date TEXT, industry_id INTEGER
        );
        INSERT INTO core_industry_classification VALUES (1, '银行'), (2, '基金');
        INSERT INTO core_instrument_industry_map VALUES
          (1, 'SW', 1, NULL, 1),
          (8, 'SW', 1, NULL, 1),
          (9, 'SW', 1, NULL, 2),
          (10, 'SW', 1, NULL, 1),
          (6, 'SW', 1, NULL, 1),
          (14, 'SW', 1, NULL, 1),
          (20, 'SW', 1, NULL, 1);
        """
    )
    raw.commit()
    raw.close()

    assert breadth._load_sw_l1_map() == {"600000": "银行", "600008": "银行"}
