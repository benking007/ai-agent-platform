"""红 K 宇宙只含沪深京个股，清理脚本只在显式确认后删除非个股统计。"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "crawl"))

from core.symbol_utils import a_share_listed_equity_sql  # noqa: E402
from crawl_kline_stats import (  # noqa: E402
    _keep_listed_equity_rows,
    _load_listed_equity_symbols,
    market_daily_listed_equity_sql,
    tencent_a_share_universe_sql,
)
from scripts import cleanup_non_equity_kline_stats as cleanup  # noqa: E402

# id, symbol, code, market, is_index, asset_type, instrument_type, governance_flag, name
_INSTRUMENTS = [
    (1, "600000.SH", "600000", "SH", 0, None, "equity", "active", "浦发银行"),
    (2, "510300.SH", "510300", "SH", 0, "EQUITY", "etf", "active", "沪深300ETF"),
    (3, "000004.SZ", "000004", "SZ", 0, "EQUITY", "other", "unclassified", "其他"),
    (4, "399001.SZ", "399001", "SZ", 1, "EQUITY", None, "active", "深证成指"),
    (5, "159001.SZ", "159001", "SZ", 0, "LOF", None, "active", "LOF"),
    (6, "508000.SH", "508000", "SH", 0, "REIT", None, "active", "REIT"),
    (7, "000002.SZ", "000002", "SZ", 0, "EQUITY", "equity", "quarantine", "隔离"),
    (8, "00700.HK", "00700", "HK", 0, None, "equity", "active", "腾讯"),
    (9, "600010.SH", "600010", "SH", 0, "A_STOCK", "", "active", "细类个股"),
    (10, "830001.BJ", "830001", "BJ", 0, None, "equity", "active", "北交所"),
    (12, "000300.SH", "000300", "SH", 0, "EQUITY", "index", "active", "沪深300"),
]

_EQUITY_IDS = {1, 9, 10}
_EQUITY_SYMBOLS = {"600000.SH", "600010.SH", "830001.BJ"}
_STATS_DATE = "2026-10-01"


def _seed(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT,
          code TEXT,
          market TEXT,
          is_index INTEGER,
          asset_type TEXT,
          instrument_type TEXT,
          governance_flag TEXT,
          name TEXT
        );
        CREATE TABLE market_kline_stats (
          id INTEGER PRIMARY KEY,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          consecutive_red_days INTEGER
        );
        CREATE TABLE market_daily_kline (
          id INTEGER PRIMARY KEY,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          open REAL,
          high REAL,
          close REAL,
          pct_chg REAL,
          vol REAL
        );
        """
    )
    conn.executemany(
        "INSERT INTO core_instruments ("
        "id, symbol, code, market, is_index, asset_type, instrument_type, "
        "governance_flag, name) VALUES (?,?,?,?,?,?,?,?,?)",
        _INSTRUMENTS,
    )
    stats_rows = [
        (row[0], row[0], _STATS_DATE, 3) for row in _INSTRUMENTS
    ]
    stats_rows.append((999, 999, _STATS_DATE, 1))
    conn.executemany(
        "INSERT INTO market_kline_stats "
        "(id, instrument_id, trade_date, consecutive_red_days) VALUES (?,?,?,?)",
        stats_rows,
    )
    conn.executemany(
        "INSERT INTO market_daily_kline "
        "(id, instrument_id, trade_date, open, high, close, pct_chg, vol) "
        "VALUES (?,?,?,?,?,?,?,?)",
        [
            (row[0], row[0], _STATS_DATE, 10, 11, 10.5, 1.2, 1000)
            for row in _INSTRUMENTS
        ],
    )
    conn.commit()
    return conn


def _conn() -> sqlite3.Connection:
    return _seed(sqlite3.connect(":memory:"))


def _file_conn(path: Path) -> sqlite3.Connection:
    return _seed(sqlite3.connect(path))


def _symbols(conn: sqlite3.Connection, sql: str, params=()) -> set[str]:
    return {row["symbol"] for row in conn.execute(sql, params)}


def test_a_share_listed_equity_sql_keeps_sh_sz_bj_equity_only() -> None:
    conn = _conn()
    try:
        got = _symbols(
            conn,
            f"SELECT symbol FROM core_instruments WHERE {a_share_listed_equity_sql()}",
        )
    finally:
        conn.close()
    assert got == _EQUITY_SYMBOLS
    assert "510300.SH" not in got
    assert "000004.SZ" not in got
    assert "00700.HK" not in got


def test_a_share_listed_equity_sql_rejects_unsafe_alias() -> None:
    with pytest.raises(ValueError):
        a_share_listed_equity_sql("i;drop")


def test_tencent_universe_sql_excludes_etf_and_other() -> None:
    sql = tencent_a_share_universe_sql()
    assert "instrument_type" in sql
    assert "governance_flag" in sql
    assert "is_index = 0 OR is_index IS NULL" not in sql
    conn = _conn()
    try:
        got = _symbols(conn, sql)
    finally:
        conn.close()
    assert got == _EQUITY_SYMBOLS


def test_market_daily_sql_drops_non_equity_bars() -> None:
    sql = market_daily_listed_equity_sql("?")
    assert "instrument_type" in sql
    assert "i.market IN ('SH','SZ','BJ')" in sql
    conn = _conn()
    try:
        rows = conn.execute(sql, (_STATS_DATE,)).fetchall()
    finally:
        conn.close()
    assert {row["ts_code"] for row in rows} == _EQUITY_SYMBOLS


def test_keep_listed_equity_rows_filters_mirror_and_snapshot() -> None:
    rows = [
        {"ts_code": "600000.SH", "close": 10},
        {"ts_code": "510300.sh", "close": 4},
        {"ts_code": "000004.SZ", "close": 3},
        {"ts_code": "", "close": 1},
    ]
    kept = _keep_listed_equity_rows(rows, {"600000.SH"})
    assert [row["ts_code"] for row in kept] == ["600000.SH"]
    assert _keep_listed_equity_rows(rows, set()) == []


def test_load_listed_equity_symbols_matches_universe() -> None:
    conn = _conn()
    try:
        assert _load_listed_equity_symbols(conn) == _EQUITY_SYMBOLS
    finally:
        conn.close()


def test_cleanup_sql_deletes_non_equity_and_keeps_orphan() -> None:
    conn = _conn()
    try:
        groups = cleanup.summarize_non_equity_kline_stats(conn)
        by_type = {}
        for item in groups:
            by_type.setdefault(item["instrument_type"], 0)
            by_type[item["instrument_type"]] += item["n"]
        assert by_type["etf"] == 1
        assert by_type["other"] == 1
        assert by_type["index"] == 1
        assert "equity" in by_type
        deleted = cleanup.delete_non_equity_kline_stats(conn)
        left = {
            row["instrument_id"]
            for row in conn.execute("SELECT instrument_id FROM market_kline_stats")
        }
    finally:
        conn.close()
    assert deleted == len(_INSTRUMENTS) - len(_EQUITY_IDS)
    assert left == _EQUITY_IDS | {999}


def test_documented_cleanup_sql_matches_builder_and_is_opt_in() -> None:
    path = Path(cleanup.SQL_PATH)
    text = path.read_text(encoding="utf-8")
    assert text == cleanup.documented_cleanup_sql()
    assert "DELETE FROM `market_kline_stats`" in text
    assert a_share_listed_equity_sql("i") in text
    assert "不会随部署自动执行" in text
    assert "180402" in text
    assert "instrument_type" in text


def _stat_ids(path: Path) -> set[int]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return {
            int(row["instrument_id"])
            for row in conn.execute("SELECT instrument_id FROM market_kline_stats")
        }
    finally:
        conn.close()


def test_cleanup_dry_run_does_not_delete(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "kline.db"
    _file_conn(path).close()
    before = _stat_ids(path)
    monkeypatch.setattr(
        cleanup,
        "get_connection",
        lambda: _open_seeded(path),
    )

    assert cleanup.main([]) == 0
    assert _stat_ids(path) == before
    assert 2 in before
    assert 999 in before


def _open_seeded(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def test_apply_without_confirm_does_not_open_db(monkeypatch) -> None:
    monkeypatch.setattr(
        cleanup,
        "get_connection",
        lambda: pytest.fail("opened database before confirmation"),
    )
    assert cleanup.main(["--apply"]) == 2
    assert cleanup.main(["--apply", "--confirm", "yes"]) == 2


def test_confirmed_apply_deletes_non_equity_only(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "kline.db"
    _file_conn(path).close()
    monkeypatch.setattr(cleanup, "get_connection", lambda: _open_seeded(path))

    assert cleanup.main(["--apply", "--confirm", cleanup.CONFIRM_TOKEN]) == 0
    assert _stat_ids(path) == _EQUITY_IDS | {999}
