"""A 股上市个股日频键差：默认只读，确认后才经 canonical sink 回补。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.db_connection import get_connection as open_connection  # noqa: E402
from core.symbol_utils import a_share_listed_equity_sql  # noqa: E402
from scripts import reconcile_a_share_daily_gap as gap  # noqa: E402
from sync.canonical_sink import SHADOW_WRITE_AUDIT_DDL  # noqa: E402


def _factory(path: Path):
    return lambda: open_connection(str(path))


def _install(path: Path) -> None:
    conn = open_connection(str(path))
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT NOT NULL UNIQUE,
          code TEXT NOT NULL,
          market TEXT NOT NULL,
          instrument_type TEXT,
          asset_type TEXT,
          governance_flag TEXT,
          is_index INTEGER
        );
        INSERT INTO core_instruments
          (id, symbol, code, market, instrument_type, asset_type, governance_flag, is_index)
        VALUES
          (1, '600000.SH', '600000', 'SH', 'equity', 'EQUITY', 'active', 0),
          (2, '000001.SZ', '000001', 'SZ', 'equity', 'EQUITY', 'active', 0),
          (3, '510300.SH', '510300', 'SH', 'etf', 'ETF', 'active', 0),
          (4, '00700.HK', '00700', 'HK', 'equity', 'EQUITY', 'active', 0),
          (5, '600010.SH', '600010', 'SH', '', 'A_STOCK', 'active', 0),
          (6, '830001.BJ', '830001', 'BJ', 'equity', 'EQUITY', 'active', 0);

        CREATE TABLE mirror_a_daily (
          ts_code TEXT NOT NULL, trade_date TEXT NOT NULL,
          open REAL, high REAL, low REAL, close REAL, pre_close REAL,
          change REAL, pct_chg REAL, vol REAL, amount REAL,
          PRIMARY KEY (ts_code, trade_date)
        );
        CREATE TABLE mirror_a_daily_basic (
          ts_code TEXT NOT NULL, trade_date TEXT NOT NULL,
          close REAL, turnover_rate REAL, turnover_rate_f REAL, volume_ratio REAL,
          pe REAL, pe_ttm REAL, pb REAL, ps REAL, ps_ttm REAL,
          dv_ratio REAL, dv_ttm REAL, total_share REAL, float_share REAL,
          free_share REAL, total_mv REAL, circ_mv REAL,
          PRIMARY KEY (ts_code, trade_date)
        );
        CREATE TABLE mirror_adj_factor (
          ts_code TEXT NOT NULL, trade_date TEXT NOT NULL, adj_factor REAL,
          PRIMARY KEY (ts_code, trade_date)
        );
        CREATE TABLE market_daily_kline (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          open REAL, high REAL, low REAL, close REAL, pre_close REAL,
          change REAL, pct_chg REAL, vol REAL, amount REAL, vwap REAL,
          cached_at TEXT, source TEXT, fetched_at TEXT, ingest_run_id TEXT,
          raw_hash BLOB, quality_status TEXT,
          UNIQUE (instrument_id, trade_date)
        );
        CREATE TABLE market_daily_basic (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          close REAL, pe REAL, pe_ttm REAL, pb REAL, ps REAL, ps_ttm REAL,
          dv_ratio REAL, dv_ttm REAL, total_share REAL, float_share REAL,
          free_share REAL, total_mv REAL, circ_mv REAL, turnover_rate REAL,
          turnover_rate_f REAL, volume_ratio REAL, source TEXT, fetched_at TEXT,
          ingest_run_id TEXT, raw_hash BLOB, quality_status TEXT,
          UNIQUE (instrument_id, trade_date)
        );
        CREATE TABLE market_adj_factor (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          adj_factor REAL, source TEXT, fetched_at TEXT, ingest_run_id TEXT,
          raw_hash BLOB, quality_status TEXT,
          UNIQUE (instrument_id, trade_date)
        );
        """
    )
    conn.executescript(SHADOW_WRITE_AUDIT_DDL)
    bars = [
        ("600000.SH", "20260929", 10, 11, 9, 10.5),
        ("000001.SZ", "20260929", 8, 9, 7, 8.5),
        ("510300.SH", "20260929", 4, 4, 4, 4),
        ("00700.HK", "20260929", 300, 300, 300, 300),
        ("600010.SH", "20260929", 3, 3, 3, 3),
        ("600000.SH", "20260924", 9, 9, 9, 9),
    ]
    conn.executemany(
        "INSERT INTO mirror_a_daily (ts_code, trade_date, open, high, low, close) "
        "VALUES (?,?,?,?,?,?)",
        bars,
    )
    conn.execute(
        "INSERT INTO market_daily_kline (instrument_id, trade_date, close) VALUES (2, '2026-09-29', 8.5)"
    )
    conn.execute(
        "INSERT INTO market_daily_kline (instrument_id, trade_date, close) VALUES (6, '2026-09-30', 12)"
    )
    conn.execute(
        "INSERT INTO mirror_a_daily_basic (ts_code, trade_date, close, pe_ttm) "
        "VALUES ('600000.SH', '20260929', 10.5, 8)"
    )
    conn.execute(
        "INSERT INTO mirror_adj_factor (ts_code, trade_date, adj_factor) "
        "VALUES ('600000.SH', '20260929', 1.2)"
    )
    conn.commit()
    conn.close()


def _by_date(summary: dict, dataset: str) -> dict[str, dict]:
    rows = summary["after"]
    return {
        item["trade_date"]: item
        for item in rows
        if item["dataset"] == dataset
    }


def test_counts_listed_equity_only(tmp_path: Path) -> None:
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        summary = gap.reconcile(
            conn,
            ["a_daily"],
            ["20260929", "20260924", "20260930"],
            apply=False,
        )
    finally:
        conn.close()
    days = _by_date(summary, "a_daily")
    sep29 = days["2026-09-29"]
    assert sep29["matched"] == 1
    assert sep29["mirror_only"] == 2
    assert sep29["market_only"] == 0
    assert sep29["outside_universe"] == 2
    assert sep29["closed"] is False
    assert set(sep29["samples"]) == {"600000.SH", "600010.SH"}
    sep24 = days["2026-09-24"]
    assert sep24["mirror_only"] == 1
    assert sep24["matched"] == 0
    sep30 = days["2026-09-30"]
    assert sep30["market_only"] == 1
    assert sep30["mirror_only"] == 0
    assert sep30["closed"] is True
    assert summary["watermark_advanced"] is False
    assert summary["closed"] is False


def test_apply_sinks_only_missing_listed_equity(tmp_path: Path) -> None:
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        summary = gap.reconcile(
            conn,
            ["a_daily", "a_daily_basic", "adj_factor"],
            ["20260929", "20260924"],
            apply=True,
        )
        kline = {
            row["instrument_id"]
            for row in conn.execute("SELECT instrument_id FROM market_daily_kline")
        }
        basic = {
            row["instrument_id"]
            for row in conn.execute("SELECT instrument_id FROM market_daily_basic")
        }
        adj = {
            row["instrument_id"]
            for row in conn.execute("SELECT instrument_id FROM market_adj_factor")
        }
    finally:
        conn.close()
    assert summary["closed"] is True
    assert summary["mirror_only"] == 0
    assert kline == {1, 2, 5, 6}
    assert basic == {1}
    assert adj == {1}
    assert all(item["status"] == "ok" for item in summary["sinks"])
    assert summary["watermark_advanced"] is False


def test_dry_run_does_not_write(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "gap.db"
    _install(path)
    monkeypatch.setattr(gap, "get_connection", _factory(path))
    before = open_connection(str(path))
    try:
        n_before = before.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
    finally:
        before.close()
    assert gap.main(["--dates", "2026-09-29,20260924"]) == 0
    after = open_connection(str(path))
    try:
        n_after = after.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
    finally:
        after.close()
    assert n_before == n_after == 2


def test_apply_without_confirm_does_not_open_db(monkeypatch) -> None:
    monkeypatch.setattr(
        gap,
        "get_connection",
        lambda: pytest.fail("opened database before confirmation"),
    )
    assert gap.main(["--dates", "20260929", "--apply"]) == 2
    assert gap.main(["--dates", "20260929", "--apply", "--confirm", "yes"]) == 2


def test_confirmed_apply_from_cli(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "gap.db"
    _install(path)
    monkeypatch.setattr(gap, "get_connection", _factory(path))
    code = gap.main(
        [
            "--start",
            "20260924",
            "--end",
            "2026-09-30",
            "--datasets",
            "a_daily",
            "--apply",
            "--confirm",
            gap.CONFIRM_TOKEN,
        ]
    )
    assert code == 0
    conn = open_connection(str(path))
    try:
        ids = {
            row["instrument_id"]
            for row in conn.execute(
                "SELECT instrument_id FROM market_daily_kline WHERE trade_date='2026-09-29'"
            )
        }
    finally:
        conn.close()
    assert ids == {1, 2, 5}


def test_range_discovers_either_side(tmp_path: Path) -> None:
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        dates = gap.discover_dates(conn, ["a_daily"], "20260901", "20260930")
    finally:
        conn.close()
    assert dates == ["20260924", "20260929", "20260930"]


def test_bad_dates_do_not_connect(monkeypatch) -> None:
    monkeypatch.setattr(
        gap,
        "get_connection",
        lambda: pytest.fail("opened database for a bad date"),
    )
    assert gap.main(["--dates", "2026-02-31"]) == 2
    assert gap.main(["--start", "20260930", "--end", "20260901"]) == 2
    assert gap.main([]) == 2
    assert gap.main(["--dates", "20260929", "--start", "20260901", "--end", "20260930"]) == 2
    assert gap.main(["--dates", "20260929", "--datasets", "us_daily"]) == 2


def test_documented_sql_is_read_only_and_matches_builder() -> None:
    text = Path(gap.SQL_PATH).read_text(encoding="utf-8")
    assert text == gap.documented_reconcile_sql()
    assert a_share_listed_equity_sql("i") in text
    assert "不会随部署自动执行" in text
    assert "write_canonical_rows" in text
    code = "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("--")
    ).upper()
    assert "INSERT " not in code
    assert "DELETE " not in code
    assert "UPDATE " not in code
    source = Path(gap.__file__).read_text(encoding="utf-8")
    assert "advance_watermark" not in source
    assert "DELETE FROM `core_instruments`" not in source
    assert "write_canonical_rows" in source
