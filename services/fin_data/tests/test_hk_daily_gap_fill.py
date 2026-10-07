"""逐只补抓：mock Tushare，区分拿到 bar 与上游确认无数据。"""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from core.db_connection import _SQLiteConnectionWrapper
from jobs import hk_daily_gap_fill as gap_fill
from jobs.sync_integrity import (
    HK_LISTED_PASS_BPS,
    HK_LISTED_TARGET_BPS,
    HK_LISTED_WARN_BPS,
)

TRADE_DATE = "2026-10-06"
COMPACT = "20261006"


def test_pass_line_is_unchanged() -> None:
    assert (HK_LISTED_PASS_BPS, HK_LISTED_WARN_BPS, HK_LISTED_TARGET_BPS) == (
        7800,
        7400,
        9000,
    )


def _connection() -> _SQLiteConnectionWrapper:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    raw.executescript(
        """
        CREATE TABLE hk_basic (ts_code TEXT, list_status TEXT, name TEXT);
        CREATE TABLE mirror_hk_daily (
          ts_code TEXT, trade_date TEXT, close REAL, vol REAL
        );
        INSERT INTO hk_basic VALUES ('00001.HK','L','has bar');
        INSERT INTO hk_basic VALUES ('00002.HK','L','missing');
        INSERT INTO hk_basic VALUES ('00003.HK','D','delisted');
        INSERT INTO hk_basic VALUES ('','L','blank');
        INSERT INTO hk_basic VALUES ('00004.HK','L','iso bar');
        INSERT INTO hk_basic VALUES ('00005.HK','L','missing too');
        INSERT INTO hk_basic VALUES ('00002.HK','L','dup');
        INSERT INTO mirror_hk_daily VALUES ('00001.HK','20261006',1,10);
        INSERT INTO mirror_hk_daily VALUES ('00004.HK','2026-10-06',1,10);
        """
    )
    raw.commit()
    return _SQLiteConnectionWrapper(raw)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _fill(conn: _SQLiteConnectionWrapper, **kwargs: Any) -> dict[str, Any]:
    kwargs.setdefault("limiter_wait", lambda: 0.0)
    kwargs.setdefault("on_rate_limit", lambda _ex: None)
    kwargs.setdefault("sleeper", lambda _seconds: None)
    kwargs.setdefault("interval_seconds", 0.0)
    return gap_fill.fill_hk_daily_listed_gaps(
        TRADE_DATE, connection=conn, **kwargs
    )


def test_missing_codes_skip_delisted_and_existing_bars() -> None:
    conn = _connection()
    reason, codes, skipped = gap_fill.load_listed_missing_codes(conn, TRADE_DATE)
    assert reason is None
    assert skipped == []
    assert codes == ["00002.HK", "00005.HK"]
    assert gap_fill.load_listed_missing_codes(conn, "20261006")[1] == codes


def test_recovered_bar_is_written_and_empty_is_not() -> None:
    conn = _connection()
    written: list[list[dict[str, Any]]] = []
    calls: list[tuple[str, str]] = []

    def fetch(ts_code: str, trade_date: str) -> list[dict[str, Any]]:
        calls.append((ts_code, trade_date))
        if ts_code == "00002.HK":
            return [
                {
                    "ts_code": "00002.HK",
                    "trade_date": trade_date,
                    "close": 1.5,
                    "vol": 0,
                },
                {
                    "ts_code": "00002.HK",
                    "trade_date": "20261005",
                    "close": 9,
                    "vol": 9,
                },
            ]
        if ts_code == "00005.HK":
            return []
        raise AssertionError(ts_code)

    def write(rows: list[dict[str, Any]]) -> dict[str, Any]:
        written.append(rows)
        return {"mirror_written": len(rows), "canonical_status": "partial"}

    report = _fill(conn, fetcher=fetch, writer=write)
    assert calls == [("00002.HK", COMPACT), ("00005.HK", COMPACT)]
    assert written == [
        [
            {
                "ts_code": "00002.HK",
                "trade_date": COMPACT,
                "close": 1.5,
                "vol": 0,
            }
        ]
    ]
    assert report["recovered"] == 1
    assert report["canonical_not_ok"] == 1
    assert "canonical 不是 ok" in report["note"]
    assert report["upstream_empty"] == 1
    assert report["still_missing"] == 1
    assert report["not_attempted"] == 0
    assert report["stopped_reason"] == "complete"
    assert report["recovered_sample"] == ["00002.HK"]
    assert report["upstream_empty_sample"] == ["00005.HK"]
    assert "拿到 1" in report["note"]
    assert "上游确认无数据 1" in report["note"]
    assert "仍缺 1" in report["note"]


def test_dry_run_does_not_call_tushare_or_write() -> None:
    conn = _connection()

    def fetch(*_args: object) -> list[dict[str, Any]]:
        raise AssertionError("dry-run called tushare")

    def write(*_args: object) -> dict[str, Any]:
        raise AssertionError("dry-run wrote")

    report = _fill(
        conn,
        dry_run=True,
        fetcher=fetch,
        writer=write,
        interval_seconds=3,
        max_codes=800,
    )
    assert report["stopped_reason"] == "dry_run"
    assert report["listed_missing_before"] == 2
    assert report["planned"] == 2
    assert report["attempted"] == 0
    assert report["recovered"] == 0
    assert report["still_missing"] == 2
    assert report["estimated_seconds"] == 6
    assert report["missing_sample"] == ["00002.HK", "00005.HK"]
    assert "不调用 Tushare" in report["note"]


def test_max_codes_and_budget_leave_the_rest_unattempted() -> None:
    conn = _connection()
    calls: list[str] = []

    def fetch(ts_code: str, _trade_date: str) -> list[dict[str, Any]]:
        calls.append(ts_code)
        return []

    capped = _fill(conn, fetcher=fetch, writer=lambda _rows: {"mirror_written": 0}, max_codes=1)
    assert calls == ["00002.HK"]
    assert capped["stopped_reason"] == "max_codes"
    assert capped["attempted"] == 1
    assert capped["upstream_empty"] == 1
    assert capped["not_attempted"] == 1
    assert capped["still_missing"] == 2

    clock = Clock()
    calls.clear()
    budgeted = _fill(
        conn,
        fetcher=fetch,
        max_codes=10,
        budget_seconds=5,
        interval_seconds=3,
        clock=clock,
        sleeper=clock.sleep,
    )
    assert calls == ["00002.HK"]
    assert budgeted["stopped_reason"] == "budget"
    assert budgeted["attempted"] == 1
    assert budgeted["not_attempted"] == 1
    assert budgeted["upstream_empty"] == 1


def test_throttle_waits_and_rate_limit_stops() -> None:
    conn = _connection()
    limited: list[str] = []
    calls: list[str] = []
    clock = Clock()

    def fetch(ts_code: str, _trade_date: str) -> list[dict[str, Any]]:
        calls.append(ts_code)
        if ts_code == "00005.HK":
            raise RuntimeError("抱歉，您每分钟最多访问该接口1次，频率超限")
        return [{"ts_code": ts_code, "trade_date": COMPACT, "close": 1, "vol": 3}]

    def write(rows: list[dict[str, Any]]) -> dict[str, Any]:
        return {"mirror_written": len(rows)}

    report = _fill(
        conn,
        fetcher=fetch,
        writer=write,
        interval_seconds=3,
        clock=clock,
        sleeper=clock.sleep,
        on_rate_limit=lambda ex: limited.append(str(ex)),
        max_codes=10,
        budget_seconds=100,
    )
    assert clock.now == 6.0
    assert calls == ["00002.HK", "00005.HK"]
    assert report["recovered"] == 1
    assert report["rate_limited"] == 1
    assert report["errors"] == 0
    assert report["stopped_reason"] == "rate_limit"
    assert report["not_attempted"] == 0
    assert report["still_missing"] == 1
    assert limited and "频率超限" in limited[0]
    assert "限频 1" in report["note"]


def test_permanent_error_and_error_streak_stop() -> None:
    conn = _connection()
    calls: list[str] = []

    def permanent(ts_code: str, _trade_date: str) -> list[dict[str, Any]]:
        calls.append(ts_code)
        raise RuntimeError("权限不足")

    report = _fill(conn, fetcher=permanent, max_codes=10)
    assert calls == ["00002.HK"]
    assert report["stopped_reason"] == "permanent"
    assert report["errors"] == 1
    assert report["not_attempted"] == 1

    streak_calls: list[int] = []

    def flaky(_ts_code: str, _trade_date: str) -> list[dict[str, Any]]:
        streak_calls.append(1)
        raise TimeoutError("timeout")

    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    raw.execute("CREATE TABLE hk_basic (ts_code TEXT, list_status TEXT)")
    raw.execute("CREATE TABLE mirror_hk_daily (ts_code TEXT, trade_date TEXT)")
    for offset in range(8):
        raw.execute(
            "INSERT INTO hk_basic VALUES (?, 'L')",
            (f"{offset:05d}.HK",),
        )
    raw.commit()
    wide = _SQLiteConnectionWrapper(raw)
    streak = _fill(wide, fetcher=flaky, max_codes=20, budget_seconds=100)
    assert len(streak_calls) == gap_fill.MAX_ERROR_STREAK
    assert streak["stopped_reason"] == "error_streak"
    assert streak["errors"] == gap_fill.MAX_ERROR_STREAK
    assert streak["not_attempted"] == 8 - gap_fill.MAX_ERROR_STREAK


def test_missing_mirror_does_not_call_upstream() -> None:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    raw.execute("CREATE TABLE hk_basic (ts_code TEXT, list_status TEXT)")
    raw.execute("INSERT INTO hk_basic VALUES ('00700.HK','L')")
    raw.commit()
    conn = _SQLiteConnectionWrapper(raw)

    def fetch(*_args: object) -> list[dict[str, Any]]:
        raise AssertionError("missing mirror must not call tushare")

    report = _fill(conn, fetcher=fetch)
    assert report["stopped_reason"] == "mirror_unavailable"
    assert report["listed_missing_before"] is None
    assert report["still_missing"] is None
    assert "mirror_hk_daily" in report["note"]


def test_disabled_nightly_switch_skips_until_forced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FIN_DATA_HK_DAILY_GAP_FILL", "0")
    called = {"fetch": 0}

    def fetch(*_args: object) -> list[dict[str, Any]]:
        called["fetch"] += 1
        return []

    skipped = gap_fill.fill_hk_daily_listed_gaps(
        TRADE_DATE, fetcher=fetch, connection=_connection()
    )
    assert skipped["stopped_reason"] == "disabled"
    assert called["fetch"] == 0
    forced = _fill(_connection(), fetcher=fetch, force=True, max_codes=1)
    assert forced["attempted"] == 1
    assert called["fetch"] == 1


def test_cli_dry_run_passes_trade_date(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    seen: dict[str, Any] = {}

    def fake(trade_date: str, **kwargs: Any) -> dict[str, Any]:
        seen["trade_date"] = trade_date
        seen["kwargs"] = kwargs
        return {"note": "dry-run 计划补抓", "stopped_reason": "dry_run"}

    monkeypatch.setattr(gap_fill, "fill_hk_daily_listed_gaps", fake)
    assert gap_fill.main(
        ["--trade-date", "2026-10-06", "--dry-run", "--max-codes", "20", "--budget-seconds", "90"]
    ) == 0
    assert seen["trade_date"] == "2026-10-06"
    assert seen["kwargs"]["dry_run"] is True
    assert seen["kwargs"]["force"] is True
    assert seen["kwargs"]["max_codes"] == 20
    assert seen["kwargs"]["budget_seconds"] == 90
    assert seen["kwargs"]["nightly"] is False
    assert seen["kwargs"]["include_inactive"] is False
    captured = capsys.readouterr()
    assert "dry-run" in captured.err
    assert "dry_run" in captured.out


def test_default_limits_match_documented_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FIN_DATA_HK_DAILY_GAP_FILL_MAX_CODES", raising=False)
    monkeypatch.delenv("FIN_DATA_HK_DAILY_GAP_FILL_BUDGET_SECONDS", raising=False)
    monkeypatch.delenv("FIN_DATA_HK_DAILY_GAP_FILL_INTERVAL", raising=False)
    # CLI 一次跑完仍是 800 只 / 2400 秒。20:20 任务单独夹到 240 只 / 720 秒。
    assert gap_fill._resolve_limits(None, None, None) == (800, 2400.0, 3.0)
    assert gap_fill._resolve_limits(None, None, None, nightly=True) == (240, 720.0, 3.0)
    assert gap_fill._resolve_limits(800, 2400.0, 3.0, nightly=True) == (240, 720.0, 3.0)
    monkeypatch.setenv("FIN_DATA_HK_DAILY_GAP_FILL_MAX_CODES", "900")
    monkeypatch.setenv("FIN_DATA_HK_DAILY_GAP_FILL_BUDGET_SECONDS", "5000")
    assert gap_fill._resolve_limits(None, None, None, nightly=True)[:2] == (240, 720.0)
    monkeypatch.setenv("FIN_DATA_HK_DAILY_GAP_FILL_MAX_CODES", "10")
    monkeypatch.setenv("FIN_DATA_HK_DAILY_GAP_FILL_BUDGET_SECONDS", "30")
    assert gap_fill._resolve_limits(None, None, None, nightly=True)[:2] == (10, 30.0)
    monkeypatch.setenv("FIN_DATA_HK_DAILY_GAP_FILL_INTERVAL", "0.01")
    assert gap_fill._resolve_limits(None, None, None)[2] == gap_fill.MIN_ENV_INTERVAL_SECONDS


def _history_connection() -> _SQLiteConnectionWrapper:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    raw.executescript(
        """
        CREATE TABLE hk_basic (ts_code TEXT, list_status TEXT, name TEXT);
        CREATE TABLE mirror_hk_daily (
          ts_code TEXT, trade_date TEXT, close REAL, vol REAL
        );
        INSERT INTO hk_basic VALUES ('00001.HK','L','has today');
        INSERT INTO hk_basic VALUES ('00002.HK','L','no history');
        INSERT INTO hk_basic VALUES ('00007.HK','L','traded');
        INSERT INTO hk_basic VALUES ('00008.HK','L','halted');
        INSERT INTO hk_basic VALUES ('00009.HK','L','null vol');
        INSERT INTO mirror_hk_daily VALUES ('00001.HK','20261006',1,10);
        INSERT INTO mirror_hk_daily VALUES ('00007.HK','20261001',2,100);
        INSERT INTO mirror_hk_daily VALUES ('00008.HK','20261001',2,50);
        INSERT INTO mirror_hk_daily VALUES ('00008.HK','2026-10-03',2,0);
        INSERT INTO mirror_hk_daily VALUES ('00009.HK','20261005',2,NULL);
        """
    )
    raw.commit()
    return _SQLiteConnectionWrapper(raw)


def test_skips_latest_non_positive_volume_and_calls_active_first() -> None:
    conn = _history_connection()
    reason, codes, skipped = gap_fill.load_listed_missing_codes(conn, TRADE_DATE)
    assert reason is None
    assert codes == ["00007.HK", "00002.HK", "00009.HK"]
    assert skipped == ["00008.HK"]

    calls: list[str] = []

    def fetch(ts_code: str, trade_date: str) -> list[dict[str, Any]]:
        calls.append(ts_code)
        return [{"ts_code": ts_code, "trade_date": trade_date, "close": 1, "vol": 3}]

    report = _fill(
        conn,
        fetcher=fetch,
        writer=lambda rows: {"mirror_written": len(rows)},
    )
    assert calls == ["00007.HK", "00002.HK", "00009.HK"]
    assert report["listed_missing_before"] == 4
    assert report["skipped_likely_inactive"] == 1
    assert report["recovered"] == 3
    assert report["still_missing"] == 1
    assert report["not_attempted"] == 1
    assert report["planned"] == 3
    assert "成交量≤0" in report["note"]

    forced_calls: list[str] = []

    def fetch_all(ts_code: str, trade_date: str) -> list[dict[str, Any]]:
        forced_calls.append(ts_code)
        return []

    forced = _fill(
        _history_connection(),
        fetcher=fetch_all,
        include_inactive=True,
        dry_run=True,
    )
    assert forced["skipped_likely_inactive"] == 0
    assert forced["planned"] == 4
    assert forced["missing_sample"][-1] == "00008.HK"
    live = _fill(
        _history_connection(),
        fetcher=fetch_all,
        include_inactive=True,
        max_codes=10,
    )
    assert forced_calls == ["00007.HK", "00002.HK", "00009.HK", "00008.HK"]
    assert live["upstream_empty"] == 4
    assert live["still_missing"] == 4


def test_missing_vol_column_falls_back_without_skipping() -> None:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    raw.executescript(
        """
        CREATE TABLE hk_basic (ts_code TEXT, list_status TEXT);
        CREATE TABLE mirror_hk_daily (ts_code TEXT, trade_date TEXT);
        INSERT INTO hk_basic VALUES ('00002.HK','L');
        INSERT INTO hk_basic VALUES ('00005.HK','L');
        """
    )
    raw.commit()
    conn = _SQLiteConnectionWrapper(raw)
    reason, codes, skipped = gap_fill.load_listed_missing_codes(conn, TRADE_DATE)
    assert reason is None
    assert codes == ["00002.HK", "00005.HK"]
    assert skipped == []
