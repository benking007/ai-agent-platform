"""us_daily closed-loop expected_rows follows listed equity, not the full mirror."""

from __future__ import annotations

import sqlite3
from typing import Any
from unittest.mock import Mock

import pytest

from core.db_connection import _SQLiteConnectionWrapper
from data_mirror._schema import MIRROR_US_DAILY_DDL
from jobs import sync_integrity, sync_runtime
from jobs.sync_integrity import (
    check_many,
    count_us_daily_listed_equity_expected,
)

TRADE_DATE = "2026-09-30"
# Production-shaped full-market pull: equity + ETF + other.
FULL_MARKET_ROWS = 17796
EQUITY_SYMBOLS = ("AAPL.US", "MSFT.US", "BRK.B.US")


def _connection(*, extra_equity_missing: int = 0) -> _SQLiteConnectionWrapper:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    raw.executescript(
        """
        CREATE TABLE core_trade_calendar (
          market TEXT NOT NULL, trade_date TEXT NOT NULL, is_trade_day INTEGER NOT NULL
        );
        CREATE TABLE core_instruments (
          id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, market TEXT NOT NULL,
          is_index INTEGER NOT NULL, asset_type TEXT, list_status TEXT,
          instrument_type TEXT, governance_flag TEXT
        );
        CREATE TABLE market_daily_kline (
          id INTEGER PRIMARY KEY, instrument_id INTEGER NOT NULL, trade_date TEXT NOT NULL
        );
        CREATE TABLE mirror_us_daily (
          ts_code TEXT NOT NULL, trade_date TEXT NOT NULL
        );
        INSERT INTO core_trade_calendar VALUES ('US','2026-09-30',1);
        INSERT INTO core_instruments VALUES
          (1,'AAPL.US','US',0,'EQUITY','L','equity','active'),
          (2,'MSFT.US','US',0,'EQUITY','L',NULL,NULL),
          (3,'BRK.B.US','US',0,'EQUITY','L','equity','active'),
          (4,'SPY.US','US',0,'ETF','L','etf','active'),
          (5,'GSPC.US','US',1,'EQUITY','L','equity','active'),
          (6,'BAD.US','US',0,'EQUITY','L','equity','quarantine'),
          (7,'FUND.US','US',0,'EQUITY','L','other','active'),
          (8,'600000.SH','SH',0,'EQUITY','L','equity','active');
        INSERT INTO market_daily_kline VALUES
          (1,1,'2026-09-30'),
          (2,2,'2026-09-30'),
          (3,3,'2026-09-30'),
          (4,4,'2026-09-30'),
          (5,5,'2026-09-30'),
          (6,6,'2026-09-30'),
          (7,7,'2026-09-30');
        INSERT INTO mirror_us_daily VALUES
          ('AAPL','20260930'),
          ('AAPL.US','2026-09-30'),
          ('msft','20260930'),
          ('BRK.B','20260930'),
          ('brk.b','20260930'),
          ('SPY','20260930'),
          ('GSPC','20260930'),
          ('BAD','20260930'),
          ('FUND','20260930'),
          ('600000.SH','20260930'),
          ('XYZ','20260930'),
          ('AAPL','20260929'),
          ('msft','20260929'),
          ('BRK.B','20260929');
        """
    )
    if extra_equity_missing:
        cur = raw.cursor()
        for offset in range(extra_equity_missing):
            instrument_id = 100 + offset
            symbol = f"EQ{offset:03d}.US"
            cur.execute(
                "INSERT INTO core_instruments VALUES (?,?, 'US', 0, 'EQUITY', 'L', 'equity', 'active')",
                (instrument_id, symbol),
            )
            code = symbol.removesuffix(".US")
            # Prior session is the independent book. Today's mirror row alone
            # must not define expected_rows; canonical still lacks these names.
            cur.execute(
                "INSERT INTO mirror_us_daily VALUES (?, '20260929')",
                (code,),
            )
            cur.execute(
                "INSERT INTO mirror_us_daily VALUES (?, '20260930')",
                (code,),
            )
        raw.commit()
    return _SQLiteConnectionWrapper(raw)


def test_listed_equity_expected_matches_equity_keys_not_full_mirror(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_integrity, "get_connection", _connection)
    conn = _connection()
    try:
        expected = count_us_daily_listed_equity_expected(conn, TRADE_DATE)
    finally:
        conn.close()
    aligned = check_many(
        ["us_daily"],
        "US",
        trade_date=TRADE_DATE,
        expected_rows=expected,
        max_gap=50,
    )
    raw_mirror = check_many(
        ["us_daily"],
        "US",
        trade_date=TRADE_DATE,
        expected_rows=FULL_MARKET_ROWS,
        max_gap=50,
    )

    assert expected == len(EQUITY_SYMBOLS)
    detail = aligned["checks"][0]
    assert detail["actual_count"] == len(EQUITY_SYMBOLS)
    assert detail["expected_rows"] == len(EQUITY_SYMBOLS)
    assert aligned["status"] == "PASS"
    assert aligned["gap_count"] == 0
    assert raw_mirror["status"] == "FAIL"
    assert raw_mirror["gap_count"] == FULL_MARKET_ROWS - len(EQUITY_SYMBOLS)
    assert raw_mirror["checks"][0]["actual_count"] == len(EQUITY_SYMBOLS)


def test_expected_count_reads_trade_date_without_expression_join() -> None:
    """Baseline-day codes use equality on trade_date; equity match is not a SQL join."""

    conn = _connection()
    statements: list[str] = []
    real_cursor = conn.cursor

    class _RecordingCursor:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def execute(self, sql: str, params: Any = None) -> Any:
            statements.append(sql)
            if params is None:
                return self._inner.execute(sql)
            return self._inner.execute(sql, params)

        def fetchall(self) -> list[Any]:
            return self._inner.fetchall()

        def fetchone(self) -> Any:
            return self._inner.fetchone()

    conn.cursor = lambda: _RecordingCursor(real_cursor())  # type: ignore[method-assign]
    try:
        expected = count_us_daily_listed_equity_expected(conn, TRADE_DATE)
        empty = count_us_daily_listed_equity_expected(conn, "2026-01-02")
    finally:
        conn.close()

    assert expected == len(EQUITY_SYMBOLS)
    assert empty == 0
    assert statements
    assert any("trade_date IN" in sql for sql in statements)
    assert any("core_instruments" in sql for sql in statements)
    for sql in statements:
        assert "JOIN" not in sql.upper()
        assert "REPLACE(" not in sql.upper()
    assert "idx_mirror_us_daily_trade_date" in MIRROR_US_DAILY_DDL


def test_expected_count_ignores_symbols_only_on_the_requested_day() -> None:
    """A name written only on the session being checked must not raise expected."""

    conn = _connection()
    try:
        conn.execute(
            "INSERT INTO core_instruments VALUES "
            "(9,'ONLY.US','US',0,'EQUITY','L','equity','active')"
        )
        conn.execute("INSERT INTO mirror_us_daily VALUES ('ONLY','20260930')")
        conn.commit()
        expected = count_us_daily_listed_equity_expected(conn, TRADE_DATE)
    finally:
        conn.close()
    assert expected == len(EQUITY_SYMBOLS)


def _run_incremental(
    monkeypatch: pytest.MonkeyPatch, *, extra_equity_missing: int = 0
):
    from data_mirror import _cron

    def connect() -> _SQLiteConnectionWrapper:
        return _connection(extra_equity_missing=extra_equity_missing)

    monkeypatch.setattr(sync_runtime, "get_connection", connect)
    monkeypatch.setattr(sync_integrity, "get_connection", connect)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        lambda *_args, **_kwargs: {"status": "READY", "trade_date": TRADE_DATE},
    )
    pull = Mock(
        return_value={
            "rows_received": FULL_MARKET_ROWS,
            "mirror_written": FULL_MARKET_ROWS,
            "canonical_status": "ok",
            "status": "ok",
        }
    )
    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    advance = Mock(return_value=["us_daily::US::ALL::tushare"])
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    outcome = sync_runtime._us_daily_incremental(
        {"definition_key": "us_daily", "dataset": "us_daily", "market": "US"}
    )
    return outcome, pull, advance


def test_us_daily_incremental_passes_when_equity_keys_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outcome, pull, advance = _run_incremental(monkeypatch)

    pull.assert_called_once_with("us_daily", "20260930", page_size=8000)
    assert outcome.status == "success"
    assert outcome.gap_count == 0
    check = outcome.summary["integrity"]["checks"][0]
    assert check["expected_rows"] == len(EQUITY_SYMBOLS)
    assert check["actual_count"] == len(EQUITY_SYMBOLS)
    assert check["expected_rows"] != FULL_MARKET_ROWS
    assert outcome.summary["report"]["rows_received"] == FULL_MARKET_ROWS
    assert outcome.summary["integrity"]["status"] == "PASS"
    advance.assert_called_once()


def test_us_daily_incremental_equity_shortfall_still_blocks_watermark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Canonical lag versus the prior-day equity book still blocks the watermark.

    The shortfall is against the independent baseline, not symbols inserted
    only into today's mirror. ``max_gap`` stays 50 for this small book, so the
    extra missing names have to clear that floor.
    """

    missing = sync_runtime.CLOSED_LOOP_MAX_GAP + 1
    outcome, _pull, advance = _run_incremental(
        monkeypatch, extra_equity_missing=missing
    )

    check = outcome.summary["integrity"]["checks"][0]
    assert check["expected_rows"] == len(EQUITY_SYMBOLS) + missing
    assert check["actual_count"] == len(EQUITY_SYMBOLS)
    assert outcome.summary["integrity"]["status"] == "FAIL"
    assert outcome.status == "partial"
    assert outcome.gap_count == missing
    advance.assert_not_called()
