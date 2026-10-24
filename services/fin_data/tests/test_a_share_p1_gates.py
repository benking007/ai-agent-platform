"""P1 A 股硬门：列完整性打分 + 全日 mirror_only + quality 接线。"""

from __future__ import annotations

import os
import sys
from datetime import date as real_date
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.db_connection import get_connection as open_connection  # noqa: E402
from quality import quality_runner as qr  # noqa: E402
from quality.a_share_gates import (  # noqa: E402
    apply_column_gate_to_pull,
    assess_a_share_mirror_only,
    assess_daily_basic_columns,
    evaluate_daily_basic_column_gate,
    score_column_rates,
    to_compact_trade_date,
    to_iso_trade_date,
)
from quality.quality_store import DEFAULT_CHECKS  # noqa: E402


class _FrozenDate(real_date):
    @classmethod
    def today(cls):
        return real_date(2026, 9, 30)


def test_ps_ttm_sparse_is_warn_only_when_close_and_turnover_are_healthy() -> None:
    verdict = score_column_rates(
        {
            "trade_date": "2026-09-30",
            "n": 5500,
            "close_nn": 5498,
            "turnover_rate_f_nn": 5497,
            "ps_ttm_nn": 24,
            "source_nn": 5500,
        },
        hard_fields=("close", "turnover_rate_f", "source"),
        warn_fields=("ps_ttm",),
    )
    assert verdict["hard_fail"] is False
    assert verdict["result"] == "warn"
    assert verdict["warnings"] == ["ps_ttm"]
    assert verdict["hard_failures"] == []
    assert verdict["ps_ttm_policy"] == "warn_only"


def test_close_or_turnover_below_threshold_is_hard_fail() -> None:
    close_fail = score_column_rates(
        {"n": 5000, "close_nn": 10, "turnover_rate_f_nn": 5000, "ps_ttm_nn": 5000}
    )
    assert close_fail["hard_fail"] is True
    assert close_fail["result"] == "fail"
    assert "close" in close_fail["hard_failures"]

    trf_fail = score_column_rates(
        {"n": 5000, "close_nn": 5000, "turnover_rate_f_nn": 0, "ps_ttm_nn": 4990}
    )
    assert trf_fail["hard_fail"] is True
    assert "turnover_rate_f" in trf_fail["hard_failures"]


def test_empty_day_is_hard_fail() -> None:
    verdict = score_column_rates({"n": 0, "close_nn": 0, "turnover_rate_f_nn": 0})
    assert verdict["hard_fail"] is True
    assert verdict["result"] == "fail"


def test_apply_column_gate_to_pull_only_fails_on_hard() -> None:
    ok = {"source": "a_daily_basic", "canonical_status": "ok", "status": "ok"}
    assert apply_column_gate_to_pull(ok, {"hard_fail": False, "result": "warn"})[
        "canonical_status"
    ] == "ok"
    failed = apply_column_gate_to_pull(ok, {"hard_fail": True, "result": "fail"})
    assert failed["canonical_status"] == "failed"
    assert failed["status"] == "fail:daily_basic_columns"


def test_date_helpers() -> None:
    assert to_iso_trade_date("20260930") == "2026-09-30"
    assert to_compact_trade_date("2026-09-30") == "20260930"


def _install_basic(path: Path) -> None:
    conn = open_connection(str(path))
    conn.executescript(
        """
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY,
          symbol TEXT NOT NULL,
          code TEXT NOT NULL,
          market TEXT NOT NULL,
          instrument_type TEXT,
          asset_type TEXT,
          governance_flag TEXT,
          is_index INTEGER,
          list_status TEXT
        );
        INSERT INTO core_instruments
          (id, symbol, code, market, instrument_type, asset_type, governance_flag, is_index, list_status)
        VALUES
          (1, '600000.SH', '600000', 'SH', 'equity', 'EQUITY', 'active', 0, 'L'),
          (2, '000001.SZ', '000001', 'SZ', 'equity', 'EQUITY', 'active', 0, 'L'),
          (3, '830001.BJ', '830001', 'BJ', 'equity', 'EQUITY', 'active', 0, 'L'),
          (4, '510300.SH', '510300', 'SH', 'etf', 'ETF', 'active', 0, 'L'),
          (5, 'AAPL.US', 'AAPL', 'US', 'equity', 'EQUITY', 'active', 0, 'L');

        CREATE TABLE market_daily_basic (
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL,
          close REAL,
          ps_ttm REAL,
          turnover_rate_f REAL,
          source TEXT
        );
        CREATE TABLE market_daily_kline (
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL
        );
        CREATE TABLE market_adj_factor (
          instrument_id INTEGER NOT NULL,
          trade_date TEXT NOT NULL
        );
        CREATE TABLE mirror_a_daily (
          ts_code TEXT NOT NULL,
          trade_date TEXT NOT NULL
        );
        CREATE TABLE mirror_a_daily_basic (
          ts_code TEXT NOT NULL,
          trade_date TEXT NOT NULL
        );
        CREATE TABLE mirror_adj_factor (
          ts_code TEXT NOT NULL,
          trade_date TEXT NOT NULL
        );
        CREATE TABLE core_trade_calendar (
          market TEXT NOT NULL,
          trade_date TEXT NOT NULL,
          is_trade_day INTEGER NOT NULL
        );
        INSERT INTO core_trade_calendar (market, trade_date, is_trade_day)
        VALUES ('SH', '2026-09-30', 1);
        """
    )
    conn.commit()
    conn.close()


def test_assess_daily_basic_columns_uses_a_share_equity(tmp_path: Path) -> None:
    path = tmp_path / "cols.db"
    _install_basic(path)
    conn = open_connection(str(path))
    try:
        conn.execute(
            "INSERT INTO market_daily_basic "
            "(instrument_id, trade_date, close, ps_ttm, turnover_rate_f, source) VALUES "
            "(1, '2026-09-30', 10, NULL, 1.1, 'tushare'),"
            "(2, '2026-09-30', 11, NULL, 1.2, 'tushare'),"
            "(3, '2026-09-30', 12, 3.0, 1.3, 'tushare'),"
            "(4, '2026-09-30', NULL, NULL, NULL, NULL),"
            "(5, '2026-09-30', NULL, NULL, NULL, NULL)"
        )
        conn.commit()
        verdict = assess_daily_basic_columns(conn, "20260930")
    finally:
        conn.close()
    assert verdict["n"] == 3
    assert verdict["universe"] == "a_share_listed_equity"
    assert verdict["source_tracked"] is True
    assert verdict["hard_fail"] is False
    assert verdict["result"] == "warn"
    assert verdict["warnings"] == ["ps_ttm"]
    assert verdict["rates"]["close"] == 1.0
    assert verdict["rates"]["turnover_rate_f"] == 1.0


def test_assess_daily_basic_columns_fails_when_close_is_empty(tmp_path: Path) -> None:
    path = tmp_path / "empty-close.db"
    _install_basic(path)
    conn = open_connection(str(path))
    try:
        conn.execute(
            "INSERT INTO market_daily_basic "
            "(instrument_id, trade_date, close, ps_ttm, turnover_rate_f, source) VALUES "
            "(1, '2026-10-08', NULL, NULL, NULL, NULL),"
            "(2, '2026-10-08', NULL, NULL, NULL, NULL),"
            "(3, '2026-10-08', NULL, NULL, NULL, NULL)"
        )
        conn.commit()
        verdict = assess_daily_basic_columns(conn, "2026-10-08")
    finally:
        conn.close()
    assert verdict["hard_fail"] is True
    assert "close" in verdict["hard_failures"]
    assert "turnover_rate_f" in verdict["hard_failures"]


def test_evaluate_gate_fail_loud_on_query_error(tmp_path: Path) -> None:
    def boom():
        raise RuntimeError("db down")

    verdict = evaluate_daily_basic_column_gate(
        "2026-09-30", connection_factory=boom
    )
    assert verdict["hard_fail"] is True
    assert "query_failed" in verdict["message"]


def test_mirror_only_fails_only_on_full_day_samples(tmp_path: Path) -> None:
    path = tmp_path / "mirror.db"
    _install_basic(path)
    conn = open_connection(str(path))
    try:
        conn.execute(
            "INSERT INTO core_instruments "
            "(id, symbol, code, market, instrument_type, asset_type, governance_flag, is_index, list_status) "
            "VALUES (10, '600002.SH', '600002', 'SH', 'equity', 'EQUITY', 'active', 0, 'L')"
        )
        conn.execute(
            "INSERT INTO mirror_a_daily (ts_code, trade_date) VALUES "
            "('600000.SH', '20260930'), ('600002.SH', '20260930')"
        )
        conn.execute(
            "INSERT INTO market_daily_kline (instrument_id, trade_date) VALUES (1, '2026-09-30')"
        )
        conn.commit()
        sparse = assess_a_share_mirror_only(conn, "2026-09-30", full_day_min=5000)
        assert sparse["hard_fail"] is False
        assert sparse["result"] == "pass"
        assert sparse["datasets"]["kline"]["mirror_only"] >= 1
        assert sparse["datasets"]["kline"]["full_day"] is False

        full = assess_a_share_mirror_only(conn, "2026-09-30", full_day_min=1)
        assert full["hard_fail"] is True
        assert full["result"] == "fail"
        assert "kline" in full["hard_failures"]
    finally:
        conn.close()


def test_quality_runner_wires_new_check_types(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "qc.db"
    _install_basic(path)
    conn = open_connection(str(path))
    try:
        conn.execute(
            "INSERT INTO market_daily_basic "
            "(instrument_id, trade_date, close, ps_ttm, turnover_rate_f, source) VALUES "
            "(1, '2026-09-30', 10, 2.0, 1.1, 'tushare')"
        )
        conn.execute(
            "INSERT INTO market_daily_kline (instrument_id, trade_date) VALUES (1, '2026-09-30')"
        )
        conn.execute(
            "INSERT INTO market_adj_factor (instrument_id, trade_date) VALUES (1, '2026-09-30')"
        )
        conn.execute(
            "INSERT INTO mirror_a_daily (ts_code, trade_date) VALUES ('600000.SH', '20260930')"
        )
        conn.execute(
            "INSERT INTO mirror_a_daily_basic (ts_code, trade_date) VALUES ('600000.SH', '20260930')"
        )
        conn.execute(
            "INSERT INTO mirror_adj_factor (ts_code, trade_date) VALUES ('600000.SH', '20260930')"
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(qr, "get_connection", lambda: open_connection(str(path)))
    monkeypatch.setattr(qr, "date", _FrozenDate)
    columns = qr._check_daily_basic_columns(
        {"threshold": 0.99, "rule": {"trade_date": "2026-09-30"}}
    )
    assert columns["result"] == "pass"
    assert columns["details"]["universe"] == "a_share_listed_equity"

    mirror = qr._check_a_share_mirror_only(
        {"rule": {"trade_date": "2026-09-30", "full_day_min": 5000}}
    )
    assert mirror["result"] == "pass"
    assert mirror["details"]["sparse_mirror_policy"] == "pass_unless_full_day"


def test_default_checks_include_p1_gates() -> None:
    names = {(item["scope"], item["name"], item["check_type"]) for item in DEFAULT_CHECKS}
    assert ("daily_basic", "column_completeness", "daily_basic_columns") in names
    assert ("a_share_triad", "mirror_only", "a_share_mirror_only") in names
    columns = next(
        item for item in DEFAULT_CHECKS if item["check_type"] == "daily_basic_columns"
    )
    assert columns["rule"]["ps_ttm_policy"] == "warn_only"
    assert "daily_basic_columns" in qr.CHECK_FUNCS
    assert "a_share_mirror_only" in qr.CHECK_FUNCS
