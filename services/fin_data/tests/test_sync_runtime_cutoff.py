from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from core.db_connection import _SQLiteConnectionWrapper
from jobs import sync_runtime
from jobs.sync_integrity import resolve_check_date
from jobs.sync_runtime import market_cutoff_date


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        ("2026-10-01T22:10:00+00:00", "2026-10-01"),  # 美东夏令时 18:10
        ("2027-01-15T22:10:00+00:00", "2027-01-15"),  # 美东冬令时 17:10
        ("2026-10-01T17:00:00+00:00", "2026-09-30"),  # 美东盘中 13:00
    ],
)
def test_us_cutoff(instant: str, expected: str) -> None:
    assert market_cutoff_date("US", now=datetime.fromisoformat(instant)) == expected


@pytest.mark.parametrize(
    ("market", "zone", "close_hour"),
    [
        ("US", "America/New_York", 16),
        ("HK", "Asia/Hong_Kong", 16),
        ("SH", "Asia/Shanghai", 15),
        ("UNKNOWN", "Asia/Shanghai", 15),
    ],
)
@pytest.mark.parametrize("seconds_before_close", [1, 0])
def test_close_boundary(
    market: str, zone: str, close_hour: int, seconds_before_close: int
) -> None:
    close = datetime(2026, 10, 1, close_hour, tzinfo=ZoneInfo(zone))
    now = (close - timedelta(seconds=seconds_before_close)).astimezone(timezone.utc)
    expected = "2026-09-30" if seconds_before_close else "2026-10-01"
    assert market_cutoff_date(market, now=now) == expected


@pytest.mark.parametrize("day", ["2026-09-30", "2027-01-15"])
@pytest.mark.parametrize("market", ["HK", "SH", "SZ", "BJ", "A", "CN", "SH_SZ_BJ"])
def test_asian_cron_cutoff_matches_old_beijing_today(market: str, day: str) -> None:
    cron_time = "21:25" if market == "HK" else "21:05"
    beijing_now = datetime.fromisoformat(f"{day}T{cron_time}:00+08:00")
    # 北京主机在该 cron 时点的 date.today() 等于这个本地日期。
    old_cutoff = beijing_now.date().isoformat()
    assert market_cutoff_date(market, now=beijing_now.astimezone(timezone.utc)) == (
        old_cutoff
    )


def test_unknown_market_uses_shanghai_date_across_utc_midnight() -> None:
    now = datetime.fromisoformat("2026-10-01T16:30:00+00:00")
    # 上海已到 10 月 2 日 00:30，未收盘，回退到 10 月 1 日。
    assert market_cutoff_date("UNKNOWN", now=now) == "2026-10-01"


def test_default_now_uses_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime.fromisoformat("2026-10-01T22:10:00+00:00")
    monkeypatch.setattr(sync_runtime, "datetime", clock)
    assert market_cutoff_date("US") == "2026-10-01"
    clock.now.assert_called_once_with(timezone.utc)


@pytest.mark.parametrize(
    ("instant", "cutoff"),
    [
        ("2026-09-06T22:10:00+00:00", "2026-09-06"),  # 周日
        ("2026-09-07T22:10:00+00:00", "2026-09-07"),  # 劳动节休市
    ],
)
def test_calendar_rolls_back_weekend_and_holiday(instant: str, cutoff: str) -> None:
    raw = sqlite3.connect(":memory:")
    raw.row_factory = sqlite3.Row
    conn = _SQLiteConnectionWrapper(raw)
    try:
        raw.executescript(
            """
            CREATE TABLE core_trade_calendar (
                market TEXT, trade_date TEXT, is_trade_day INTEGER
            );
            INSERT INTO core_trade_calendar VALUES
                ('US', '2026-09-03', 1),
                ('US', '2026-09-04', 1),
                ('US', '2026-09-05', 0),
                ('US', '2026-09-06', 0),
                ('US', '2026-09-07', 0),
                ('US', '2026-09-08', 1),
                ('SH', '2026-09-07', 1);
            """
        )
        requested = market_cutoff_date("US", now=datetime.fromisoformat(instant))
        assert requested == cutoff
        result = resolve_check_date(conn, "US", requested=requested)
        assert result["status"] == "READY"
        assert result["trade_date"] == "2026-09-04"
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("handler_name", "market"),
    [
        ("_us_daily_incremental", "US"),
        ("_legacy_mirror_refresh", "US"),
        ("_legacy_mirror_refresh", "HK"),
        ("_legacy_mirror_refresh", "A"),
    ],
)
def test_handlers_pass_market_cutoff_to_calendar(
    monkeypatch: pytest.MonkeyPatch, handler_name: str, market: str
) -> None:
    conn = Mock()
    cutoff = Mock(return_value="2026-09-30")
    resolver = Mock(return_value={"status": "SKIP", "trade_date": None})
    monkeypatch.setattr(sync_runtime, "get_connection", lambda: conn)
    monkeypatch.setattr(sync_runtime, "market_cutoff_date", cutoff)
    monkeypatch.setattr(sync_runtime, "resolve_check_date", resolver)
    # 在读取日历后停止，避免任何真实行情请求或水位写入。
    with pytest.raises(ValueError, match="authoritative calendar unavailable"):
        getattr(sync_runtime, handler_name)(
            {"market": market, "params": {"sources": ["test_daily"]}}
        )
    cutoff.assert_called_once_with(market)
    resolver.assert_called_once_with(conn, market, requested="2026-09-30")
    conn.close.assert_called_once_with()


@pytest.mark.parametrize("market,gaps", [("HK", 10), ("A", 0), ("A", 1)])
def test_mirror_integrity_arguments_preserve_a_bundle(
    monkeypatch: pytest.MonkeyPatch, market: str, gaps: int
) -> None:
    from data_mirror import _cron

    monkeypatch.setattr(sync_runtime, "get_connection", Mock)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        Mock(return_value={"status": "READY", "trade_date": "2026-09-30"}),
    )
    sources = (
        ["hk_daily", "hk_daily"]
        if market == "HK"
        else ["a_daily", "a_daily_basic", "adj_factor"]
    )
    definition = {
        "definition_key": "hk_daily" if market == "HK" else "a_eod_bundle",
        "dataset": "hk_daily" if market == "HK" else "+".join(sources),
        "market": market,
        "params": {"sources": sources},
    }
    monkeypatch.setattr(
        _cron,
        "pull_one_day_detailed",
        Mock(
            side_effect=[
                {"rows_received": rows, "status": "ok", "canonical_status": "ok"}
                for rows in range(1, len(sources) + 1)
            ]
        ),
    )
    integrity = Mock(return_value={"status": "PASS", "gap_count": gaps})
    advance = Mock(return_value=[])
    monkeypatch.setattr(sync_runtime, "check_many", integrity)
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    monkeypatch.setattr(
        sync_runtime,
        "count_hk_daily_listed_equity_expected",
        lambda _conn: 100,
    )
    outcome = sync_runtime._legacy_mirror_refresh(definition)
    if market == "HK":
        integrity.assert_called_once_with(
            ["hk_daily"],
            "HK",
            trade_date="2026-09-30",
            expected_rows=100,
            max_gap=100,
            log_gap=False,
        )
    else:
        integrity.assert_called_once_with(sources, "A", trade_date="2026-09-30")
    if market == "A" and gaps:
        assert outcome.status == "partial"
        advance.assert_not_called()
    else:
        assert outcome.status == "success"
        advance.assert_called_once_with(definition, "2026-09-30")
