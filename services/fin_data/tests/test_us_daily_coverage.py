"""us_daily coverage uses an earlier session, not the rows just written."""

from __future__ import annotations

import sqlite3
from unittest.mock import Mock

import pytest

from core.db_connection import _SQLiteConnectionWrapper
from jobs import sync_integrity, sync_runtime
from jobs.sync_integrity import (
    assess_us_daily_coverage,
    classify_us_daily_coverage,
    count_us_daily_listed_equity_expected,
    resolve_us_daily_row_baseline,
    us_daily_equity_max_gap,
)

TODAY = "2026-10-08"
PRIOR = "2026-10-07"
OLDER = "2026-10-06"


def _wrap(raw: sqlite3.Connection) -> _SQLiteConnectionWrapper:
    raw.row_factory = sqlite3.Row
    return _SQLiteConnectionWrapper(raw)


def _base() -> sqlite3.Connection:
    raw = sqlite3.connect(":memory:")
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
        INSERT INTO core_trade_calendar VALUES
          ('US','2026-10-06',1),
          ('US','2026-10-07',1),
          ('US','2026-10-08',1);
        """
    )
    return raw


def _db(
    *,
    older: int = 100,
    prior: int = 100,
    today: int = 100,
    equity: bool = False,
) -> _SQLiteConnectionWrapper:
    raw = _base()
    cur = raw.cursor()
    width = max(older, prior, today)
    if equity:
        for offset in range(width):
            cur.execute(
                "INSERT INTO core_instruments VALUES "
                "(?, ?, 'US', 0, 'EQUITY', 'L', 'equity', 'active')",
                (offset + 1, f"S{offset:04d}.US"),
            )
    kline_id = 1

    def bars(day: str, n: int) -> None:
        nonlocal kline_id
        if n <= 0:
            return
        compact = day.replace("-", "")
        for offset in range(n):
            cur.execute(
                "INSERT INTO mirror_us_daily VALUES (?, ?)",
                (f"S{offset:04d}", compact),
            )
            if equity:
                cur.execute(
                    "INSERT INTO market_daily_kline VALUES (?, ?, ?)",
                    (kline_id, offset + 1, day),
                )
                kline_id += 1

    bars(OLDER, older)
    bars(PRIOR, prior)
    bars(TODAY, today)
    raw.commit()
    return _wrap(raw)


def test_classify_coverage_boundaries() -> None:
    assert classify_us_daily_coverage(10000, 9500)["status"] == "PASS"
    just_under = classify_us_daily_coverage(10000, 9499)
    assert just_under["status"] == "FAIL"
    assert just_under["reason"] == "us_daily_coverage_fail"

    exact_drop = classify_us_daily_coverage(10000, 8000)
    assert exact_drop["status"] == "FAIL"
    assert exact_drop["reason"] == "us_daily_coverage_fail"

    partial = classify_us_daily_coverage(17600, 10463)
    assert partial["status"] == "FAIL"
    assert partial["reason"] == "us_daily_coverage_drop"
    assert partial["coverage"] == pytest.approx(10463 / 17600)

    missing = classify_us_daily_coverage(None, 10463)
    assert missing["status"] == "FAIL"
    assert missing["reason"] == "us_daily_baseline_unavailable"
    assert classify_us_daily_coverage(0, 100)["reason"] == "us_daily_baseline_unavailable"


def test_equity_gap_floor_keeps_small_books_and_opens_full_books() -> None:
    assert us_daily_equity_max_gap(52, floor=50) == 50
    assert us_daily_equity_max_gap(10379, floor=50) == 518


def test_baseline_uses_fullest_prior_day_not_latest_partial() -> None:
    conn = _db(older=100, prior=50, today=50)
    try:
        baseline = resolve_us_daily_row_baseline(conn, TODAY)
    finally:
        conn.close()
    assert baseline["source"] == "prior_open_day"
    assert baseline["baseline_date"] == OLDER
    assert baseline["baseline_rows"] == 100
    verdict = classify_us_daily_coverage(baseline["baseline_rows"], 50)
    assert verdict["reason"] == "us_daily_coverage_drop"


def test_expected_equity_follows_baseline_day_not_todays_partial_write() -> None:
    conn = _db(older=0, prior=10, today=6, equity=True)
    try:
        expected = count_us_daily_listed_equity_expected(conn, TODAY)
        verdict = assess_us_daily_coverage(conn, TODAY, rows_received=6)
    finally:
        conn.close()
    assert expected == 10
    assert verdict["status"] == "FAIL"
    assert verdict["actual_rows"] == 6
    assert verdict["baseline_rows"] == 10
    assert verdict["baseline_date"] == PRIOR


def test_us_basic_is_fallback_only_without_mirror_history() -> None:
    raw = _base()
    raw.execute("DELETE FROM mirror_us_daily")
    raw.executescript(
        """
        CREATE TABLE us_basic (
          ts_code TEXT, accepted INTEGER, list_status TEXT, delist_date TEXT
        );
        INSERT INTO us_basic VALUES
          ('AAPL', 1, 'L', NULL),
          ('MSFT', 1, 'L', ''),
          ('DEAD', 1, 'D', '20200101'),
          ('SKIP', 0, 'L', NULL);
        """
    )
    raw.execute("INSERT INTO mirror_us_daily VALUES ('N0', '20261008')")
    raw.commit()
    conn = _wrap(raw)
    try:
        baseline = resolve_us_daily_row_baseline(conn, TODAY)
        short = assess_us_daily_coverage(conn, TODAY, rows_received=2)
        assert count_us_daily_listed_equity_expected(conn, TODAY) == 0
    finally:
        conn.close()
    assert baseline["source"] == "us_basic_listed"
    assert baseline["baseline_rows"] == 2
    assert baseline["baseline_date"] is None
    assert short["actual_rows"] == 1
    assert short["status"] == "FAIL"


def test_stored_complete_day_passes_when_this_pull_is_short() -> None:
    """REPLACE does not delete omitted symbols, so a full store still passes."""

    conn = _db(older=0, prior=100, today=100)
    try:
        verdict = assess_us_daily_coverage(conn, TODAY, rows_received=60)
    finally:
        conn.close()
    assert verdict["status"] == "PASS"
    assert verdict["actual_rows"] == 100
    assert verdict["upstream_short"] is True


def _run(monkeypatch: pytest.MonkeyPatch, factory, received: int):
    from data_mirror import _cron

    monkeypatch.setattr(sync_runtime, "get_connection", factory)
    monkeypatch.setattr(sync_integrity, "get_connection", factory)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        lambda *_args, **_kwargs: {"status": "READY", "trade_date": TODAY},
    )
    pull = Mock(
        return_value={
            "rows_received": received,
            "mirror_written": received,
            "canonical_status": "ok",
            "status": "ok",
            "page_rows": [received],
        }
    )
    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    advance = Mock(return_value=["us_daily::US::ALL::tushare"])
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    return pull, advance


def test_partial_upstream_retries_and_does_not_advance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def factory() -> _SQLiteConnectionWrapper:
        return _db(older=100, prior=100, today=59, equity=True)

    pull, advance = _run(monkeypatch, factory, 59)
    with pytest.raises(sync_runtime.UpstreamEmptyRetry, match="upstream incomplete") as caught:
        sync_runtime._us_daily_incremental(
            {
                "definition_key": "us_daily",
                "dataset": "us_daily",
                "market": "US",
                "retry_policy": {"delay_seconds": 3600, "max_attempts": 7},
            }
        )
    assert caught.value.retry_after_seconds == 3600
    assert sync_runtime.classify_failure(caught.value) == "upstream_empty"
    advance.assert_not_called()
    pull.assert_called_once_with("us_daily", "20261008", page_size=8000)


def test_full_day_advances_after_coverage_and_equity_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def factory() -> _SQLiteConnectionWrapper:
        return _db(older=100, prior=100, today=96, equity=True)

    _pull, advance = _run(monkeypatch, factory, 96)
    outcome = sync_runtime._us_daily_incremental(
        {"definition_key": "us_daily", "dataset": "us_daily", "market": "US"}
    )
    assert outcome.status == "success"
    assert outcome.summary["us_daily_coverage"]["status"] == "PASS"
    assert outcome.summary["us_daily_coverage"]["baseline_rows"] == 100
    check = outcome.summary["integrity"]["checks"][0]
    assert check["expected_rows"] == 100
    assert check["actual_count"] == 96
    advance.assert_called_once()


def test_lookback_refetches_recent_short_day_without_deleting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def factory() -> _SQLiteConnectionWrapper:
        return _db(older=100, prior=40, today=100, equity=False)

    pull, advance = _run(monkeypatch, factory, 100)
    outcome = sync_runtime._us_daily_incremental(
        {"definition_key": "us_daily", "dataset": "us_daily", "market": "US"}
    )
    assert outcome.status == "success"
    assert pull.call_args_list[0].args == ("us_daily", "20261007")
    assert pull.call_args_list[0].kwargs == {"page_size": 8000}
    assert pull.call_args_list[1].args == ("us_daily", "20261008")
    assert pull.call_args_list[1].kwargs == {"page_size": 8000}
    lookback = outcome.summary["us_daily_lookback"]
    refetched = [item for item in lookback if item["action"] == "refetch"]
    assert [item["trade_date"] for item in refetched] == [PRIOR]
    assert refetched[0]["after"]["status"] == "FAIL"
    advance.assert_called_once()


def test_regime_shift_uses_settled_recent_multi_page_baseline() -> None:
    raw = _base()
    cur = raw.cursor()
    cur.execute(
        "INSERT INTO core_trade_calendar VALUES "
        "('US','2026-10-01',1),('US','2026-10-02',1),('US','2026-10-05',1)"
    )
    # Older session had inflated 17,952 rows; recent 2 sessions settled around 11,400-11,568
    cur.executemany(
        "INSERT INTO mirror_us_daily VALUES (?, '20261001')",
        [(f"OLD{i}",) for i in range(17952)],
    )
    cur.executemany(
        "INSERT INTO mirror_us_daily VALUES (?, '20261006')",
        [(f"R1_{i}",) for i in range(11352)],
    )
    cur.executemany(
        "INSERT INTO mirror_us_daily VALUES (?, '20261007')",
        [(f"R2_{i}",) for i in range(11568)],
    )
    cur.executemany(
        "INSERT INTO mirror_us_daily VALUES (?, '20261008')",
        [(f"R3_{i}",) for i in range(11437)],
    )
    conn = _wrap(raw)
    report = assess_us_daily_coverage(conn, "2026-10-08", rows_received=11437)
    assert report["baseline_rows"] == 11568
    assert report["baseline_date"] == "2026-10-07"
    assert report["status"] == "PASS"

