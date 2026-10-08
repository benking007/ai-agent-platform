"""港股红 K 写入和排行只含 listed equity，清理脚本只删 ETF 统计行。"""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core import dual_write  # noqa: E402
from core.new_read import fetch_hk_kline_rank, list_hk_kline_stats_by_date  # noqa: E402
from scripts import cleanup_hk_etf_kline_stats as cleanup  # noqa: E402

_DATE = "2026-10-06"


def _schema() -> str:
    return """
    CREATE TABLE core_instruments (
      id INTEGER PRIMARY KEY,
      symbol TEXT,
      code TEXT,
      name TEXT,
      market TEXT,
      is_index INTEGER,
      asset_type TEXT,
      instrument_type TEXT,
      governance_flag TEXT
    );
    CREATE TABLE market_hk_kline_stats (
      instrument_id INTEGER NOT NULL,
      trade_date TEXT NOT NULL,
      latest_close REAL,
      latest_pct_chg REAL,
      consecutive_red_days INTEGER,
      red_days_in_period INTEGER,
      period_days INTEGER,
      period_change_pct REAL,
      created_at TEXT
    );
    """


def _seed_instruments(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "INSERT INTO core_instruments ("
        "id, symbol, code, name, market, is_index, asset_type, instrument_type, governance_flag"
        ") VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (1, "00700.HK", "00700", "腾讯", "HK", 0, "EQUITY", "equity", "active"),
            (2, "09988.HK", "09988", "阿里", "HK", 0, None, "equity", "active"),
            (3, "02800.HK", "02800", "盈富", "HK", 0, "EQUITY", "etf", "active"),
            (4, "HSI.HK", "HSI", "恒指", "HK", 1, "INDEX", "index", "active"),
            (5, "03033.HK", "03033", "隔离", "HK", 0, "EQUITY", "equity", "quarantine"),
            (6, "00005.HK", "00005", "汇丰", "HK", 0, "EQUITY", None, "active"),
            (7, "03010.HK", "03010", "未分类ETF", "HK", 0, "ETF", None, "active"),
            (8, "600000.SH", "600000", "浦发", "SH", 0, "EQUITY", "equity", "active"),
        ],
    )


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_schema())
    _seed_instruments(conn)
    conn.commit()
    return conn


def _stat(iid: int, consec: int, trade_date: str = _DATE) -> tuple:
    return (iid, trade_date, 10.0, 1.0, consec, consec, 2, 1.5, "2026-10-07 22:40:00")


def _seed_stats(conn: sqlite3.Connection) -> None:
    conn.executemany(
        "INSERT INTO market_hk_kline_stats ("
        "instrument_id, trade_date, latest_close, latest_pct_chg, consecutive_red_days, "
        "red_days_in_period, period_days, period_change_pct, created_at"
        ") VALUES (?,?,?,?,?,?,?,?,?)",
        [
            _stat(1, 5),
            _stat(2, 2),
            _stat(3, 9),
            _stat(4, 8),
            _stat(6, 4),
            _stat(7, 7),
            _stat(3, 9, "2026-10-02"),
            (999, _DATE, 1.0, 1.0, 6, 6, 2, 1.0, "2026-10-07 22:40:00"),
        ],
    )
    conn.commit()


def _warm_symbol_cache() -> None:
    dual_write._IID_CACHE = {
        "00700.HK": 1,
        "09988.HK": 2,
        "02800.HK": 3,
        "HSI.HK": 4,
        "03033.HK": 5,
        "00005.HK": 6,
        "03010.HK": 7,
        "600000.SH": 8,
    }
    dual_write._TYPE_CACHE = {
        "00700.HK": "equity",
        "09988.HK": "equity",
        "02800.HK": "etf",
        "HSI.HK": "index",
        "03033.HK": "equity",
        "00005.HK": None,
        "03010.HK": None,
        "600000.SH": "equity",
    }
    dual_write._IID_CACHE_TS = time.time()


def _stats_payload() -> list[dict]:
    return [
        {"ts_code": "02800.HK", "code": "02800", "latest_close": 20, "consecutive_red_days": 9},
        {"ts_code": "00700.HK", "code": "00700", "latest_close": 400, "consecutive_red_days": 5},
        {"ts_code": "09988.HK", "code": "09988", "latest_close": 80, "consecutive_red_days": 2},
        {"ts_code": "HSI.HK", "code": "HSI", "latest_close": 18000, "consecutive_red_days": 8},
        {"ts_code": "03033.HK", "code": "03033", "latest_close": 3, "consecutive_red_days": 1},
        {"ts_code": "00005.HK", "code": "00005", "latest_close": 60, "consecutive_red_days": 4},
        {"ts_code": "03010.HK", "code": "03010", "latest_close": 7, "consecutive_red_days": 7},
        {"ts_code": "600000.SH", "code": "600000", "latest_close": 9, "consecutive_red_days": 3},
    ]


def test_prewrite_filter_drops_etf_symbols() -> None:
    from crawl.crawl_hk_kline_stats import filter_hk_listed_equity_stats

    stats = [
        {"ts_code": "02800.HK", "code": "02800"},
        {"ts_code": "00700.HK", "code": "00700"},
        {"ts_code": "09988", "code": "09988"},
    ]
    kept = filter_hk_listed_equity_stats(stats, {"00700.HK", "09988.HK"})
    assert [item["ts_code"] for item in kept] == ["00700.HK", "09988"]
    assert filter_hk_listed_equity_stats(stats, set()) == []


def test_write_keeps_equity_and_drops_etf(monkeypatch) -> None:
    conn = _connect()
    flushed: list[list[tuple]] = []

    def fake_flush(_conn, _sql, rows, chunk=200):
        flushed.append(list(rows))
        return len(rows)

    monkeypatch.setattr(dual_write, "_conn", lambda: conn)
    monkeypatch.setattr(dual_write, "_flush", fake_flush)
    _warm_symbol_cache()

    instruments_before = conn.execute("SELECT COUNT(*) AS n FROM core_instruments").fetchone()["n"]
    written = dual_write.write_hk_kline_stats(_stats_payload(), _DATE)
    iids = [row[0] for row in flushed[0]]

    assert written == 3
    assert iids == [1, 2, 6]
    assert 3 not in iids
    assert instruments_before == 8


def test_write_refuses_empty_equity_universe(monkeypatch) -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(_schema())
    conn.execute(
        "INSERT INTO core_instruments ("
        "id, symbol, code, name, market, is_index, asset_type, instrument_type, governance_flag"
        ") VALUES (3, '02800.HK', '02800', '盈富', 'HK', 0, 'ETF', 'etf', 'active')"
    )
    conn.commit()
    flushed: list = []
    monkeypatch.setattr(dual_write, "_conn", lambda: conn)
    monkeypatch.setattr(dual_write, "_flush", lambda *args, **kwargs: flushed.append(args) or 1)
    _warm_symbol_cache()

    written = dual_write.write_hk_kline_stats(
        [{"ts_code": "02800.HK", "code": "02800", "latest_close": 20}],
        _DATE,
    )

    assert written == 0
    assert flushed == []


def test_rank_query_hides_etf_and_keeps_equity() -> None:
    conn = _connect()
    _seed_stats(conn)
    try:
        ranked = fetch_hk_kline_rank(conn, _DATE)
    finally:
        conn.close()

    assert [item["ts_code"] for item in ranked] == ["00700.HK", "00005.HK", "09988.HK"]
    assert all(item["date"] == _DATE for item in ranked)


def test_list_hk_kline_stats_uses_rank_sql(monkeypatch) -> None:
    conn = _connect()
    _seed_stats(conn)
    monkeypatch.setattr("core.new_read._conn", lambda: conn)
    ranked = list_hk_kline_stats_by_date(_DATE, order_by="consecutive_red_days", limit=10)
    assert [item["ts_code"] for item in ranked] == ["00700.HK", "00005.HK", "09988.HK"]


def test_cleanup_apply_deletes_only_etf_stats() -> None:
    conn = _connect()
    _seed_stats(conn)
    before_instruments = conn.execute("SELECT COUNT(*) AS n FROM core_instruments").fetchone()["n"]
    try:
        preview = cleanup.run_cleanup(conn, apply=False)
        remaining_after_preview = {
            row["instrument_id"]
            for row in conn.execute("SELECT instrument_id FROM market_hk_kline_stats")
        }
        applied = cleanup.run_cleanup(conn, apply=True)
        left = {
            row["instrument_id"]
            for row in conn.execute("SELECT instrument_id FROM market_hk_kline_stats")
        }
        after_instruments = conn.execute("SELECT COUNT(*) AS n FROM core_instruments").fetchone()["n"]
    finally:
        conn.close()

    assert preview["rows"] == 2
    assert preview["instruments"] == 1
    assert preview["deleted"] == 0
    assert 3 in remaining_after_preview
    assert applied["deleted"] == 2
    assert left == {1, 2, 4, 6, 7, 999}
    assert after_instruments == before_instruments
    assert "core_instruments" not in cleanup.delete_hk_etf_kline_stats_sql().split("DELETE FROM", 1)[1].split("WHERE", 1)[0]


def test_cleanup_main_dry_run_and_apply(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "hk.db"

    def open_seeded():
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        return conn

    conn = open_seeded()
    conn.executescript(_schema())
    _seed_instruments(conn)
    _seed_stats(conn)
    conn.close()

    monkeypatch.setattr(cleanup, "get_connection", open_seeded)
    assert cleanup.main([]) == 0

    check = open_seeded()
    try:
        still = {
            row["instrument_id"]
            for row in check.execute("SELECT instrument_id FROM market_hk_kline_stats")
        }
    finally:
        check.close()
    assert 3 in still

    assert cleanup.main(["--apply"]) == 0
    check = open_seeded()
    try:
        left = {
            row["instrument_id"]
            for row in check.execute("SELECT instrument_id FROM market_hk_kline_stats")
        }
        instruments = check.execute("SELECT COUNT(*) AS n FROM core_instruments").fetchone()["n"]
    finally:
        check.close()
    assert left == {1, 2, 4, 6, 7, 999}
    assert instruments == 8
