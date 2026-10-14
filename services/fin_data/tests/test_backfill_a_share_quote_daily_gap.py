"""少数新上市代码的 quote/daily 缺口：默认只读，确认后才 upsert。"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.db_connection import get_connection as open_connection  # noqa: E402
from scripts import backfill_a_share_quote_daily_gap as gap  # noqa: E402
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
          (1, '920289.BJ', '920289', 'BJ', 'equity', 'EQUITY', 'active', 0),
          (2, '603448.SH', '603448', 'SH', 'equity', 'EQUITY', 'active', 0),
          (3, '510300.SH', '510300', 'SH', 'etf', 'ETF', 'active', 0),
          (4, '301699.SZ', '301699', 'SZ', 'equity', 'EQUITY', 'active', 0);

        CREATE TABLE mirror_a_daily (
          ts_code TEXT NOT NULL, trade_date TEXT NOT NULL,
          open REAL, high REAL, low REAL, close REAL, pre_close REAL,
          change REAL, pct_chg REAL, vol REAL, amount REAL,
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
        """
    )
    conn.executescript(SHADOW_WRITE_AUDIT_DDL)
    conn.executemany(
        "INSERT INTO mirror_a_daily (ts_code, trade_date, open, high, low, close) "
        "VALUES (?,?,?,?,?,?)",
        [
            ("920289.BJ", "20260904", 10, 11, 9, 10.5),
            ("920289.BJ", "20260905", 10, 11, 9, 10.6),
            ("603448.SH", "20260904", 8, 9, 7, 8.5),
            ("510300.SH", "20260904", 4, 4, 4, 4),
        ],
    )
    conn.execute(
        "INSERT INTO market_daily_kline (instrument_id, trade_date, close) "
        "VALUES (2, '2026-09-04', 8.5)"
    )
    conn.execute(
        "INSERT INTO market_daily_kline (instrument_id, trade_date, close) "
        "VALUES (4, '2026-09-08', 12)"
    )
    conn.commit()
    conn.close()


def test_defaults_are_the_seven_listings() -> None:
    scope = gap.resolve_scope("", "", "")
    assert scope["symbols"] == list(gap.DEFAULT_SYMBOLS)
    assert scope["start"] == "20260904"
    assert scope["end"] == "20260915"
    assert scope["span_days"] == 12


def test_dry_run_writes_nothing(tmp_path: Path, monkeypatch, capsys) -> None:
    path = tmp_path / "gap.db"
    _install(path)
    monkeypatch.setattr(gap, "get_connection", _factory(path))
    before = open_connection(str(path))
    try:
        n_before = before.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
    finally:
        before.close()
    assert gap.main([
        "--symbols", "920289.BJ,603448.SH,510300.SH,301699.SZ",
        "--start", "20260904",
        "--end", "20260915",
    ]) == 0
    after = open_connection(str(path))
    try:
        n_after = after.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
    finally:
        after.close()
    assert n_before == n_after == 2
    out = capsys.readouterr().out
    assert "missing 2026-09-04 920289.BJ rows=1" in out
    assert "missing 2026-09-05 920289.BJ rows=1" in out
    assert "canonical_only 2026-09-08 301699.SZ rows=1" in out
    assert "不删除" in out
    assert "dry-run" in out
    assert "STR_TO_DATE" in out


def test_apply_upserts_only_missing_listed_equity(tmp_path: Path) -> None:
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        summary = gap.backfill(
            conn,
            ["920289.BJ", "603448.SH", "510300.SH", "301699.SZ"],
            "20260904",
            "20260915",
            apply=True,
        )
        rows = list(conn.execute(
            "SELECT instrument_id, trade_date, close FROM market_daily_kline ORDER BY instrument_id, trade_date"
        ))
    finally:
        conn.close()
    assert summary["closed"] is True
    assert summary["missing"] == 0
    assert summary["canonical_only"] == 1
    assert summary["outside_universe"] == 1
    assert summary["watermark_advanced"] is False
    assert summary["written"] == 2
    assert {(row["instrument_id"], row["trade_date"]) for row in rows} == {
        (1, "2026-09-04"),
        (1, "2026-09-05"),
        (2, "2026-09-04"),
        (4, "2026-09-08"),
    }


def test_second_apply_is_a_no_op(tmp_path: Path) -> None:
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        first = gap.backfill(
            conn, ["920289.BJ", "603448.SH"], "20260904", "20260905", apply=True,
        )
        n_after_first = conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
        second = gap.backfill(
            conn, ["920289.BJ", "603448.SH"], "20260904", "20260905", apply=True,
        )
        n_after_second = conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
    finally:
        conn.close()
    assert first["written"] == 2
    assert second["written"] == 0
    assert second["missing"] == 0
    assert second["closed"] is True
    assert n_after_first == n_after_second


def test_apply_without_confirm_does_not_open_db(monkeypatch) -> None:
    monkeypatch.setattr(
        gap,
        "get_connection",
        lambda: pytest.fail("opened database before confirmation"),
    )
    assert gap.main(["--apply"]) == 2
    assert gap.main(["--apply", "--confirm", "yes"]) == 2


def test_span_and_symbol_caps_reject(monkeypatch) -> None:
    monkeypatch.setattr(
        gap,
        "get_connection",
        lambda: pytest.fail("opened database for a rejected scope"),
    )
    assert gap.main(["--start", "20260901", "--end", "20261015"]) == 2
    symbols = ",".join(f"{600000 + i:06d}.SH" for i in range(21))
    assert gap.main(["--symbols", symbols, "--start", "20260904", "--end", "20260904"]) == 2
    assert gap.main(["--symbols", "00700.HK", "--start", "20260904", "--end", "20260904"]) == 2


def test_script_does_not_delete_or_touch_schedules() -> None:
    source = Path(gap.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    assert "DELETE" not in source
    assert all("scheduler" not in name and not name.startswith("jobs") for name in imported)
    assert "a_eod_bundle" not in source or "不打开" in source
