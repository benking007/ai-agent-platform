"""港股红 K 的交易日、缺 bar 不沿用旧收盘，以及非交易日清理。"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest

from core.db_connection import _SQLiteConnectionWrapper
from crawl import crawl_hk_kline_stats as crawl
from cron.cron_store import BUILTIN_CRON_TASKS
from jobs.sync_definitions import SYNC_DEFINITIONS
from scripts import cleanup_hk_kline_nontrade_days as cleanup


def _conn() -> _SQLiteConnectionWrapper:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    return _SQLiteConnectionWrapper(raw)


def _calendar_with(*open_days: str) -> _SQLiteConnectionWrapper:
    conn = _conn()
    conn.executescript(
        """
        CREATE TABLE core_trade_calendar (
            market TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            is_trade_day INTEGER NOT NULL
        );
        """
    )
    for day in open_days:
        conn.execute(
            "INSERT INTO core_trade_calendar VALUES ('HK', ?, 1)",
            (day,),
        )
    conn.execute(
        "INSERT INTO core_trade_calendar VALUES ('HK', '2026-10-01', 0)"
    )
    conn.execute(
        "INSERT INTO core_trade_calendar VALUES ('SH', '2026-10-03', 1)"
    )
    conn.commit()
    return conn


def test_builtin_hk_kline_cron_is_monday_to_friday() -> None:
    task = BUILTIN_CRON_TASKS["hk_kline_stats"]
    assert task["cron_expr"] == "40 22 * * 0-4"
    assert task["enabled"] == 1
    # 这些 1-5 是周二至周六（本仓库 APScheduler 0=周一），不是「把工作日写错」。
    assert BUILTIN_CRON_TASKS["us_temperature_daily_snapshot"]["cron_expr"] == "30 13 * * 1-5"
    by_key = {item.key: item.cron_expr for item in SYNC_DEFINITIONS}
    assert by_key["us_daily"] == "0 10 * * 1-5"
    assert by_key["event_us_basic"] == "0 6 * * 1-5"
    assert by_key["event_us_etf"] == "20 6 * * 1-5"


def test_holiday_and_saturday_skip_without_copying_previous_day() -> None:
    conn = _calendar_with("2026-09-30", "2026-10-02", "2026-10-05", "2026-10-06")
    holiday = crawl.resolve_hk_stats_date(conn, explicit=None, today=date(2026, 10, 1))
    saturday = crawl.resolve_hk_stats_date(conn, explicit=None, today=date(2026, 10, 3))
    monday = crawl.resolve_hk_stats_date(conn, explicit=None, today=date(2026, 10, 5))
    assert holiday.action == "skip"
    assert holiday.reason == "non_trading_day"
    assert holiday.trade_date is None
    assert saturday.action == "skip"
    assert saturday.reason == "non_trading_day"
    assert monday.action == "write"
    assert monday.trade_date == "2026-10-05"
    assert monday.calendar == "core_trade_calendar"


def test_explicit_backfill_uses_calendar_and_force_is_opt_in() -> None:
    conn = _calendar_with("2026-10-05", "2026-10-06")
    backfill = crawl.resolve_hk_stats_date(
        conn, explicit="20261005", today=date(2026, 10, 7)
    )
    closed = crawl.resolve_hk_stats_date(
        conn, explicit="2026-10-01", today=date(2026, 10, 7)
    )
    forced = crawl.resolve_hk_stats_date(
        conn, explicit="2026-10-01", today=date(2026, 10, 7), force=True
    )
    assert backfill.action == "write"
    assert backfill.trade_date == "2026-10-05"
    assert closed.action == "skip"
    assert closed.reason == "not_hk_trade_day"
    assert forced.action == "write"
    assert forced.reason == "forced_explicit_date"


def test_missing_calendar_does_not_guess_a_weekday() -> None:
    conn = _conn()
    conn.executescript(
        """
        CREATE TABLE core_trade_calendar (
            market TEXT, trade_date TEXT, is_trade_day INTEGER
        );
        CREATE TABLE tushare_trade_cal (
            exchange TEXT, cal_date TEXT, is_open INTEGER
        );
        """
    )
    conn.execute(
        "INSERT INTO tushare_trade_cal VALUES ('SSE', '2026-10-03', 1)"
    )
    conn.commit()
    skipped = crawl.resolve_hk_stats_date(conn, explicit=None, today=date(2026, 10, 6))
    assert skipped.action == "skip"
    assert skipped.reason == "calendar_unavailable"

    conn.execute(
        "INSERT INTO tushare_trade_cal VALUES ('HKEX', '2026-10-06', 1)"
    )
    conn.commit()
    decided = crawl.resolve_hk_stats_date(conn, explicit=None, today=date(2026, 10, 6))
    assert decided.action == "write"
    assert decided.calendar == "tushare_trade_cal"
    assert decided.trade_date == "2026-10-06"


def test_codes_without_target_bar_are_dropped() -> None:
    rows = [
        {"ts_code": "00700.HK", "trade_date": "20261002", "open": 10, "close": 11, "pct_chg": 1},
        {"ts_code": "00700.HK", "trade_date": "2026-10-06", "open": 11, "close": 12, "pct_chg": 2},
        {"ts_code": "00001.HK", "trade_date": "20261002", "open": 5, "close": 4, "pct_chg": -1},
        {"ts_code": "00001.HK", "trade_date": "20260930", "open": 5, "close": 6, "pct_chg": 1},
    ]
    stats = crawl.build_hk_red_stats(rows, target_key="20261006", lookback=30)
    assert [item["ts_code"] for item in stats] == ["00700.HK"]
    assert stats[0]["latest_close"] == 12
    assert stats[0]["latest_date"] == "20261006"
    assert stats[0]["consecutive_red_days"] == 2


def test_backfill_does_not_use_later_bars() -> None:
    rows = [
        {"ts_code": "00700.HK", "trade_date": "20261002", "open": 10, "close": 9, "pct_chg": -1},
        {"ts_code": "00700.HK", "trade_date": "20261005", "open": 9, "close": 10, "pct_chg": 1},
        {"ts_code": "00700.HK", "trade_date": "20261006", "open": 10, "close": 8, "pct_chg": -2},
    ]
    stats = crawl.build_hk_red_stats(rows, target_key="20261005", lookback=30)
    assert len(stats) == 1
    assert stats[0]["latest_close"] == 10
    assert stats[0]["consecutive_red_days"] == 1


def test_run_skips_non_trading_day_without_writing(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _calendar_with("2026-10-02", "2026-10-06")
    conn.close = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr("core.db.get_connection", lambda *_a, **_k: conn)
    monkeypatch.setattr("core.db.init_db", lambda *_a, **_k: None)
    monkeypatch.setattr(
        crawl,
        "calc_stats_from_mirror",
        lambda **_k: (_ for _ in ()).throw(AssertionError("非交易日不应读行情")),
    )
    saved: list[str] = []
    monkeypatch.setattr(crawl, "save_stats_to_db", lambda *_a, **_k: saved.append("db"))
    result = crawl.run_hk_kline_crawl(today=date(2026, 10, 3))
    assert result == []
    assert saved == []


def test_run_refuses_stale_latest_date(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _calendar_with("2026-10-06")
    conn.close = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr("core.db.get_connection", lambda *_a, **_k: conn)
    monkeypatch.setattr("core.db.init_db", lambda *_a, **_k: None)
    monkeypatch.setattr(
        crawl,
        "calc_stats_from_mirror",
        lambda **_k: [{"ts_code": "00700.HK", "latest_date": "20261002"}],
    )
    saved: list[str] = []
    monkeypatch.setattr(crawl, "save_stats_to_db", lambda *_a, **_k: saved.append("db"))
    result = crawl.run_hk_kline_crawl(today=date(2026, 10, 6))
    assert result == []
    assert saved == []


def test_cleanup_selects_holiday_and_saturday_only() -> None:
    opened = {"20261002", "20261005", "20261006"}
    present = {"20261001", "20261002", "20261003", "20261005", "20261006"}
    bogus, protected = cleanup.select_bogus_dates(opened, present)
    assert bogus == ["20261001", "20261003"]
    assert protected == []
    limited, kept = cleanup.select_bogus_dates(
        opened, present, only={"20261001", "20261005"}
    )
    assert limited == ["20261001"]
    assert kept == ["20261005"]
    assert cleanup.select_bogus_dates(set(), present) == ([], [])


def test_cleanup_apply_deletes_only_non_trade_dates() -> None:
    conn = _conn()
    conn.executescript(
        """
        CREATE TABLE market_hk_kline_stats (
            instrument_id INTEGER, trade_date TEXT, latest_close REAL
        );
        CREATE TABLE hk_kline_stats (
            date TEXT, ts_code TEXT, latest_close REAL
        );
        INSERT INTO market_hk_kline_stats VALUES
            (1, '2026-10-01', 1),
            (2, '2026-10-03', 1),
            (3, '2026-10-06', 9);
        INSERT INTO hk_kline_stats VALUES
            ('20261001', '00001.HK', 1),
            ('2026-10-06', '00700.HK', 9);
        """
    )
    removed = cleanup.delete_dates(conn, ["20261001", "20261003"])
    conn.commit()
    left_new = [row["trade_date"] for row in conn.execute(
        "SELECT trade_date FROM market_hk_kline_stats ORDER BY trade_date"
    ).fetchall()]
    left_old = [row["date"] for row in conn.execute(
        "SELECT date FROM hk_kline_stats"
    ).fetchall()]
    assert left_new == ["2026-10-06"]
    assert left_old == ["2026-10-06"]
    assert removed["market_hk_kline_stats"] == 2
    assert removed["hk_kline_stats"] == 1


def test_cleanup_dry_run_does_not_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _calendar_with("2026-10-06")
    conn.executescript(
        """
        CREATE TABLE market_hk_kline_stats (
            instrument_id INTEGER, trade_date TEXT
        );
        CREATE TABLE hk_kline_stats (date TEXT, ts_code TEXT);
        INSERT INTO market_hk_kline_stats VALUES (1, '2026-10-01'), (2, '2026-10-06');
        INSERT INTO hk_kline_stats VALUES ('2026-10-03', '00001.HK');
        """
    )
    conn.close = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr("core.db.get_connection", lambda *_a, **_k: conn)
    monkeypatch.setattr("core.db.init_db", lambda *_a, **_k: None)
    code = cleanup.main(["--dates", "2026-10-01,2026-10-03,2026-10-06"])
    assert code == 0
    remaining = conn.execute("SELECT COUNT(*) AS n FROM market_hk_kline_stats").fetchone()["n"]
    assert remaining == 2
    applied = cleanup.main(["--dates", "2026-10-01,2026-10-06", "--apply"])
    assert applied == 0
    dates = [
        row["trade_date"]
        for row in conn.execute("SELECT trade_date FROM market_hk_kline_stats").fetchall()
    ]
    assert dates == ["2026-10-06"]
