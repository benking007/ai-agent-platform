"""按审计代码补 A 股日频：默认只读，部分成功不标 REPLAYED，也不推进水位。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.db_connection import get_connection as open_connection  # noqa: E402
from scripts import repair_a_share_audit_gaps as repair  # noqa: E402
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
          (4, '00700.HK', '00700', 'HK', 'equity', 'EQUITY', 'active', 0);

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
            ("600000.SH", "20260924", 9, 9, 9, 9),
            ("001246.SZ", "20260924", 8, 8, 8, 8),
            ("000001.SZ", "20260924", 7, 7, 7, 7),
            ("510300.SH", "20260924", 4, 4, 4, 4),
            ("00700.HK", "20260924", 300, 300, 300, 300),
        ],
    )
    conn.execute(
        "INSERT INTO shadow_write_audit ("
        "ingest_run_id, source_key, lineage_source, mirror_table, canonical_table, "
        "status, row_count, mapped_count, skipped_count, error_message, payload_json, created_at"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "run-partial",
            "a_daily",
            "tushare",
            None,
            "market_daily_kline",
            "PARTIAL",
            2,
            0,
            2,
            "2 rows could not be mapped/normalized",
            json.dumps(
                {
                    "trade_date": "2026-09-24",
                    "rows": [
                        {
                            "ts_code": "600000.SH",
                            "error": "instrument is not mapped in core_instruments",
                        },
                        {
                            "ts_code": "001246.SZ",
                            "error": "instrument is not mapped in core_instruments",
                        },
                    ],
                }
            ),
            "2026-09-30 10:00:00",
        ),
    )
    conn.execute(
        "INSERT INTO shadow_write_audit ("
        "ingest_run_id, source_key, lineage_source, mirror_table, canonical_table, "
        "status, row_count, mapped_count, skipped_count, error_message, payload_json, created_at"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "run-ready",
            "a_daily",
            "tushare",
            "mirror_a_daily",
            "market_daily_kline",
            "PARTIAL",
            1,
            0,
            1,
            "1 rows could not be mapped/normalized",
            json.dumps(
                {
                    "rows": [
                        {
                            "row": {
                                "ts_code": "000001.SZ",
                                "trade_date": "20260924",
                                "open": 7,
                                "high": 7,
                                "low": 7,
                                "close": 7,
                            },
                            "error": "ValueError: instrument is not mapped in core_instruments",
                        }
                    ]
                }
            ),
            "2026-09-30 11:00:00",
        ),
    )
    conn.execute(
        "INSERT INTO shadow_write_audit ("
        "ingest_run_id, source_key, lineage_source, canonical_table, "
        "status, row_count, mapped_count, skipped_count, error_message, payload_json, created_at"
        ") VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (
            "run-outside",
            "a_daily",
            "tushare",
            "market_daily_kline",
            "PARTIAL",
            2,
            0,
            2,
            "2 rows could not be mapped/normalized",
            json.dumps(
                {
                    "trade_date": "20260924",
                    "rows": [
                        {"ts_code": "510300.SH", "error": "instrument is not mapped"},
                        {"ts_code": "00700.HK", "error": "instrument is not mapped"},
                    ],
                }
            ),
            "2026-09-30 12:00:00",
        ),
    )
    conn.commit()
    conn.close()


def _status(path: Path, audit_id: int) -> str:
    conn = open_connection(str(path))
    try:
        return conn.execute(
            "SELECT status FROM shadow_write_audit WHERE id=?",
            (audit_id,),
        ).fetchone()["status"]
    finally:
        conn.close()


def test_dry_run_reports_actionable_without_writing(tmp_path: Path) -> None:
    path = tmp_path / "audit.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        summary = repair.repair(
            conn,
            ["a_daily"],
            days=15,
            audit_ids=[],
            limit=50,
            apply=False,
        )
        n_kline = conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
    finally:
        conn.close()
    by_id = {item["id"]: item for item in summary["before"]}
    assert by_id[1]["counts"]["actionable"] == 1
    assert by_id[1]["counts"]["still_unmapped"] == 1
    assert by_id[1]["replayable"] is False
    assert by_id[2]["counts"]["actionable"] == 1
    assert by_id[2]["replayable"] is True
    assert by_id[3]["counts"]["outside_universe"] == 2
    assert by_id[3]["counts"]["actionable"] == 0
    assert summary["closed"] is False
    assert summary["watermark_advanced"] is False
    assert n_kline == 0
    assert _status(path, 1) == "PARTIAL"


def test_partial_apply_writes_mapped_code_and_leaves_audit(tmp_path: Path) -> None:
    path = tmp_path / "audit.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        summary = repair.repair(
            conn,
            ["a_daily"],
            days=15,
            audit_ids=[1],
            limit=50,
            apply=True,
        )
        rows = conn.execute(
            "SELECT instrument_id, trade_date, close FROM market_daily_kline"
        ).fetchall()
        status = conn.execute(
            "SELECT status FROM shadow_write_audit WHERE id=1"
        ).fetchone()["status"]
    finally:
        conn.close()
    assert [(row["instrument_id"], row["trade_date"], row["close"]) for row in rows] == [
        (1, "2026-09-24", 9)
    ]
    assert status == "PARTIAL"
    assert summary["replayed"] == []
    assert summary["actionable"] == 0
    assert summary["closed"] is True
    assert summary["watermark_advanced"] is False
    assert summary["sinks"][0]["status"] == "ok"
    assert summary["sinks"][0]["written"] == 1


def test_full_apply_marks_replayed_without_watermark(tmp_path: Path) -> None:
    path = tmp_path / "audit.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        summary = repair.repair(
            conn,
            ["a_daily"],
            days=15,
            audit_ids=[2],
            limit=50,
            apply=True,
        )
        row = conn.execute(
            "SELECT instrument_id, close FROM market_daily_kline"
        ).fetchone()
        status = conn.execute(
            "SELECT status, resolved_at FROM shadow_write_audit WHERE id=2"
        ).fetchone()
    finally:
        conn.close()
    assert summary["replayed"] == [2]
    assert summary["closed"] is True
    assert summary["watermark_advanced"] is False
    assert row["instrument_id"] == 2
    assert row["close"] == 7
    assert status["status"] == "REPLAYED"
    assert status["resolved_at"]


def test_outside_universe_is_not_sunk(tmp_path: Path) -> None:
    path = tmp_path / "audit.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        summary = repair.repair(
            conn,
            ["a_daily"],
            days=15,
            audit_ids=[3],
            limit=50,
            apply=True,
        )
        n_kline = conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
    finally:
        conn.close()
    assert n_kline == 0
    assert summary["sinks"][0]["written"] == 0
    assert summary["replayed"] == []
    assert _status(path, 3) == "PARTIAL"


def test_payload_bar_repairs_when_mirror_row_is_absent(tmp_path: Path) -> None:
    path = tmp_path / "audit.db"
    _install(path)
    conn = open_connection(str(path))
    conn.execute("DELETE FROM mirror_a_daily WHERE ts_code='000001.SZ'")
    conn.commit()
    try:
        summary = repair.repair(
            conn,
            ["a_daily"],
            days=15,
            audit_ids=[2],
            limit=50,
            apply=True,
        )
        close = conn.execute(
            "SELECT close FROM market_daily_kline WHERE instrument_id=2"
        ).fetchone()["close"]
    finally:
        conn.close()
    assert summary["replayed"] == [2]
    assert close == 7


def test_apply_without_confirm_does_not_open_db(monkeypatch) -> None:
    monkeypatch.setattr(
        repair,
        "get_connection",
        lambda: pytest.fail("opened database before confirmation"),
    )
    assert repair.main(["--apply"]) == 2
    assert repair.main(["--apply", "--confirm", "yes"]) == 2
    assert repair.main(["--days", "400"]) == 2


def test_documented_sql_is_read_only() -> None:
    text = Path(repair.SQL_PATH).read_text(encoding="utf-8")
    assert text == repair.documented_repair_sql()
    assert "reconcile_a_share_daily_gap.sql" in text
    assert "actionable=0" in text
    code = "\n".join(
        line for line in text.splitlines() if not line.strip().startswith("--")
    ).upper()
    assert "INSERT " not in code
    assert "DELETE " not in code
    assert "UPDATE " not in code
    source = Path(repair.__file__).read_text(encoding="utf-8")
    assert "advance_watermark" not in source
    assert "DELETE FROM `core_instruments`" not in source
    assert "DELETE FROM core_instruments" not in source
    assert "write_canonical_rows" in source
