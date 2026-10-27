"""2026-10-08 起 daily_basic 空列回补：默认只读，确认后才打 Tushare 写入主表。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.db_connection import get_connection as open_connection  # noqa: E402
from scripts import backfill_a_daily_basic_nulls as job  # noqa: E402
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
          (3511, '600519.SH', '600519', 'SH', 'equity', 'EQUITY', 'active', 0),
          (9, '510300.SH', '510300', 'SH', 'etf', 'ETF', 'active', 0);

        CREATE TABLE core_trade_calendar (
          id INTEGER PRIMARY KEY,
          market TEXT NOT NULL,
          trade_date TEXT NOT NULL,
          is_trade_day INTEGER NOT NULL
        );
        INSERT INTO core_trade_calendar (id, market, trade_date, is_trade_day) VALUES
          (1, 'SH', '2026-10-01', 0),
          (2, 'SH', '2026-10-08', 1),
          (3, 'SH', '2026-10-09', 1),
          (4, 'SH', '2026-10-10', 0);

        CREATE TABLE market_daily_basic (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          close REAL, pe REAL, pe_ttm REAL, pb REAL, ps REAL, ps_ttm REAL,
          dv_ratio REAL, dv_ttm REAL, total_share REAL, float_share REAL,
          free_share REAL, total_mv REAL, circ_mv REAL, turnover_rate REAL,
          turnover_rate_f REAL, volume_ratio REAL, source TEXT, fetched_at TEXT,
          ingest_run_id TEXT, raw_hash BLOB, quality_status TEXT,
          UNIQUE(instrument_id, trade_date)
        );
        INSERT INTO market_daily_basic
          (instrument_id, trade_date, pe_ttm, pb, turnover_rate, total_mv)
        VALUES
          (3511, '2026-10-08', 21, 7, 0.3, 18000),
          (3511, '2026-10-09', 22, 7.1, 0.4, 18100);

        CREATE TABLE mirror_a_daily_basic (
          ts_code TEXT NOT NULL,
          trade_date TEXT NOT NULL,
          close REAL,
          PRIMARY KEY (ts_code, trade_date)
        );
        INSERT INTO mirror_a_daily_basic (ts_code, trade_date, close)
        VALUES ('600519.SH', '20261008', 1);
        """
    )
    conn.executescript(SHADOW_WRITE_AUDIT_DDL)
    conn.commit()
    conn.close()


def _bar(trade_date: str, close: float) -> dict:
    return {
        "ts_code": "600519.SH",
        "trade_date": trade_date,
        "close": close,
        "turnover_rate": 0.3,
        "turnover_rate_f": 0.45,
        "volume_ratio": 0.8,
        "pe": 20,
        "pe_ttm": 21.5,
        "pb": 7.2,
        "ps": 8,
        "ps_ttm": 8.6,
        "dv_ratio": 1.1,
        "dv_ttm": 1.2,
        "total_share": 12,
        "float_share": 12,
        "free_share": 12,
        "total_mv": 18200,
        "circ_mv": 18200,
    }


def test_dry_run_counts_nulls_and_does_not_fetch_or_write(tmp_path, monkeypatch, capsys):
    path = tmp_path / "gap.db"
    _install(path)
    monkeypatch.setattr(job, "get_connection", _factory(path))
    calls = []
    monkeypatch.setattr(job, "fetch_tushare_daily_basic", lambda day: calls.append(day) or [])

    assert job.main(["--asof", "20261009"]) == 0

    assert calls == []
    out = capsys.readouterr().out
    assert "mode=dry-run" in out
    assert "open_days=2" in out
    assert "close_null=2" in out
    assert "ps_ttm_null=2" in out
    assert "turnover_rate_f_null=2" in out
    assert "source_null=2" in out
    assert "mirror_used=0" in out
    assert "date 2026-10-08" in out
    assert "date 2026-10-09" in out
    assert "2026-10-01" not in out
    conn = open_connection(str(path))
    try:
        row = conn.execute(
            "SELECT close, source FROM market_daily_basic WHERE trade_date='2026-10-08'"
        ).fetchone()
        assert row["close"] is None and row["source"] is None
        mirror = conn.execute("SELECT close FROM mirror_a_daily_basic").fetchone()
        assert mirror["close"] == 1
    finally:
        conn.close()


def test_apply_without_confirm_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "gap.db"
    _install(path)
    monkeypatch.setattr(job, "get_connection", _factory(path))
    assert job.main(["--asof", "20261009", "--apply"]) == 2


def test_apply_writes_tushare_rows_and_ignores_sparse_mirror(tmp_path, monkeypatch, capsys):
    path = tmp_path / "gap.db"
    _install(path)
    monkeypatch.setattr(job, "get_connection", _factory(path))
    fetched = []

    def fetch(day: str):
        fetched.append(day)
        return [_bar(day, 1430 if day == "20261008" else 1440)]

    monkeypatch.setattr(job, "fetch_tushare_daily_basic", fetch)
    assert job.main([
        "--asof", "20261009",
        "--sleep", "0",
        "--apply",
        "--confirm", job.CONFIRM_TOKEN,
    ]) == 0
    assert fetched == ["20261008", "20261009"]
    out = capsys.readouterr().out
    assert "mirror_used=0" in out
    assert "watermark_advanced=0" in out
    conn = open_connection(str(path))
    try:
        rows = conn.execute(
            "SELECT trade_date, close, ps_ttm, turnover_rate_f, source, pe_ttm "
            "FROM market_daily_basic WHERE instrument_id=3511 ORDER BY trade_date"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            ("2026-10-08", 1430.0, 8.6, 0.45, "tushare", 21.5),
            ("2026-10-09", 1440.0, 8.6, 0.45, "tushare", 21.5),
        ]
        mirror = conn.execute("SELECT COUNT(*) AS n FROM mirror_a_daily_basic").fetchone()
        assert mirror["n"] == 1
    finally:
        conn.close()


def test_apply_stops_before_writing_an_empty_upstream_day(tmp_path, monkeypatch):
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        window = job.resolve_open_dates(conn, asof="20261009")
        result = job.apply_trade_dates(conn, window["dates"], lambda _day: [])
        assert result["written"] == 0
        assert result["stopped"]["reason"] == "empty"
        assert result["stopped"]["trade_date"] == "2026-10-08"
        left = conn.execute(
            "SELECT close FROM market_daily_basic WHERE trade_date='2026-10-08'"
        ).fetchone()
        assert left["close"] is None
    finally:
        conn.close()


def test_null_payload_does_not_wipe_a_value_already_on_the_row(tmp_path):
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        first = job.apply_trade_dates(
            conn,
            ["20261008"],
            lambda _day: [_bar("20261008", 1430)],
        )
        assert first["written"] == 1
        second = job.apply_trade_dates(
            conn,
            ["20261008"],
            lambda _day: [{
                "ts_code": "600519.SH",
                "trade_date": "20261008",
                "close": None,
                "ps_ttm": None,
                "turnover_rate_f": None,
                "pe_ttm": 30,
            }],
            require_late_fields=False,
        )
        assert second["written"] == 1
        row = conn.execute(
            "SELECT close, ps_ttm, turnover_rate_f, pe_ttm, source "
            "FROM market_daily_basic WHERE trade_date='2026-10-08'"
        ).fetchone()
        assert tuple(row) == (1430.0, 8.6, 0.45, 30.0, "tushare")
    finally:
        conn.close()


def test_window_rejects_history_before_the_gap(tmp_path):
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        with pytest.raises(ValueError, match="全历史"):
            job.resolve_open_dates(conn, start="20260930", asof="20261009")
    finally:
        conn.close()


def test_apply_does_not_write_a_truncated_page(tmp_path):
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        rows = [_bar("20261008", 1)] * job.TRUNCATION_ROW_CAP
        result = job.apply_trade_dates(conn, ["20261008"], lambda _day: rows)
        assert result["written"] == 0
        assert result["stopped"]["reason"] == "truncated"
        left = conn.execute(
            "SELECT close FROM market_daily_basic WHERE trade_date='2026-10-08'"
        ).fetchone()
        assert left["close"] is None
    finally:
        conn.close()


def test_coverage_distinguishes_missing_key_from_explicit_null():
    missing = [{
        "ts_code": "600519.SH",
        "trade_date": "20261027",
        "close": 1400,
        "turnover_rate": 1.2,
        "pe": 20,
        "pb": 2,
    }]
    gap = job.payload_field_coverage(missing)
    assert gap["key_rates"]["turnover_rate_f"] == 0.0
    assert gap["key_rates"]["volume_ratio"] == 0.0
    assert gap["rates"]["close"] == 1.0
    assert gap["rates"]["turnover_rate"] == 1.0
    assert job.late_fields_ready(gap) is False

    explicit_null = [{
        **missing[0],
        "turnover_rate_f": None,
        "volume_ratio": float("nan"),
        "ps_ttm": 8,
    }]
    nulled = job.payload_field_coverage(explicit_null)
    assert nulled["key_rates"]["turnover_rate_f"] == 1.0
    assert nulled["rates"]["turnover_rate_f"] == 0.0
    assert nulled["key_rates"]["volume_ratio"] == 1.0
    assert nulled["rates"]["volume_ratio"] == 0.0
    assert job.late_fields_ready(nulled) is False

    ready = job.payload_field_coverage([{
        **explicit_null[0],
        "turnover_rate_f": 0.4,
        "volume_ratio": 0.0,
    }])
    assert ready["rates"]["volume_ratio"] == 1.0
    assert job.late_fields_ready(ready) is True


def test_apply_does_not_write_when_late_fields_are_null(tmp_path):
    path = tmp_path / "gap.db"
    _install(path)
    conn = open_connection(str(path))
    try:
        result = job.apply_trade_dates(
            conn,
            ["20261008"],
            lambda _day: [{
                "ts_code": "600519.SH",
                "trade_date": "20261008",
                "close": 1500,
                "turnover_rate": 0.4,
                "turnover_rate_f": None,
                "volume_ratio": None,
                "pe": 20,
                "pb": 7,
                "ps_ttm": 8,
            }],
        )
        assert result["written"] == 0
        assert result["stopped"]["reason"] == "late_fields"
        assert result["stopped"]["upstream"]["turnover_rate_f"] == 0.0
        assert result["stopped"]["upstream_key"]["turnover_rate_f"] == 1.0
        assert result["stopped"]["upstream_key"]["volume_ratio"] == 1.0
        row = conn.execute(
            "SELECT close, turnover_rate_f, volume_ratio, pe "
            "FROM market_daily_basic WHERE trade_date='2026-10-08'"
        ).fetchone()
        assert row["close"] is None
        assert row["turnover_rate_f"] is None
        assert row["volume_ratio"] is None
        assert row["pe"] is None
    finally:
        conn.close()


def test_probe_reports_late_upstream_without_writing(tmp_path, monkeypatch, capsys):
    path = tmp_path / "gap.db"
    _install(path)
    monkeypatch.setattr(job, "get_connection", _factory(path))

    def fetch(day: str):
        return [{
            "ts_code": "600519.SH",
            "trade_date": day,
            "close": 1430,
            "turnover_rate": 0.3,
            "pe": 20,
            "pb": 7.2,
            "ps_ttm": 8.6,
            "turnover_rate_f": None,
            "volume_ratio": None,
        }]

    monkeypatch.setattr(job, "fetch_tushare_daily_basic", fetch)
    assert job.main([
        "--asof", "20261009",
        "--start", "20261008",
        "--end", "20261008",
        "--probe",
        "--sleep", "0",
    ]) == 1
    out = capsys.readouterr().out
    assert "probe date=2026-10-08" in out
    assert "field turnover_rate_f upstream_key=1.000000 upstream=0.000000 market=0.000000" in out
    assert "field volume_ratio upstream_key=1.000000 upstream=0.000000 market=0.000000" in out
    assert "field close upstream_key=1.000000 upstream=1.000000 market=0.000000" in out
    assert "field turnover_rate upstream_key=1.000000 upstream=1.000000" in out
    assert "probe ready=0" in out
    assert "mirror_used=0" in out
    assert "written=0" in out
    conn = open_connection(str(path))
    try:
        row = conn.execute(
            "SELECT close, turnover_rate_f FROM market_daily_basic WHERE trade_date='2026-10-08'"
        ).fetchone()
        assert row["close"] is None
        assert row["turnover_rate_f"] is None
    finally:
        conn.close()


def test_probe_ready_when_late_fields_are_filled(tmp_path, monkeypatch, capsys):
    path = tmp_path / "gap.db"
    _install(path)
    monkeypatch.setattr(job, "get_connection", _factory(path))
    monkeypatch.setattr(
        job,
        "fetch_tushare_daily_basic",
        lambda day: [_bar(day, 1430)],
    )
    assert job.main([
        "--asof", "20261009",
        "--start", "20261008",
        "--end", "20261008",
        "--probe",
        "--sleep", "0",
    ]) == 0
    out = capsys.readouterr().out
    assert "upstream_ready=1" in out
    assert "probe ready=1" in out
    conn = open_connection(str(path))
    try:
        row = conn.execute(
            "SELECT close FROM market_daily_basic WHERE trade_date='2026-10-08'"
        ).fetchone()
        assert row["close"] is None
    finally:
        conn.close()


def test_probe_cannot_be_combined_with_apply(tmp_path, monkeypatch):
    path = tmp_path / "gap.db"
    _install(path)
    monkeypatch.setattr(job, "get_connection", _factory(path))
    assert job.main([
        "--asof", "20261009",
        "--probe",
        "--apply",
        "--confirm", job.CONFIRM_TOKEN,
    ]) == 2


def test_script_does_not_enable_read_switches_or_read_mirror():
    source = Path(job.__file__).read_text(encoding="utf-8")
    assert "FROM `mirror_a_daily_basic`" not in source
    assert "FROM mirror_a_daily_basic" not in source
    assert "INSERT INTO `mirror" not in source
    assert "INSERT INTO mirror" not in source
    assert "os.environ" not in source
    assert "a_eod_bundle" not in source or "不打开" in source
    assert "FIN_DATA_READ_SOURCE" not in source
    assert "FIN_DATA_A_SHARE_API_CANONICAL_SINK" not in source
