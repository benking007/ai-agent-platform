"""Mock-only coverage for the Tushare latest-snapshot synchronizer."""

from __future__ import annotations

from datetime import datetime

import pytest

from core.db_connection import get_connection as open_connection
from sync import rt_snapshot


def _a_raw(ts_code: str, name: str, close: float) -> dict:
    return {
        "ts_code": ts_code,
        "name": name,
        "pre_close": close - 0.1,
        "high": close + 0.2,
        "open": close - 0.05,
        "low": close - 0.2,
        "close": close,
        "vol": 123456,
        "amount": 987654.3,
        "num": 4321,
    }


def _install_a_table(tmp_path):
    path = str(tmp_path / "rt-snapshot.db")
    conn = open_connection(path)
    conn.execute(
        """
        CREATE TABLE rt_a_kline_snapshot (
            ts_code TEXT PRIMARY KEY,
            name TEXT,
            pre_close REAL,
            high REAL,
            open REAL,
            low REAL,
            close REAL,
            vol REAL,
            amount REAL,
            num INTEGER,
            snapshot_id TEXT NOT NULL,
            session_date TEXT NOT NULL,
            as_of TEXT NOT NULL,
            fetched_at TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()
    return path


def _factory(path):
    return lambda: open_connection(path)


def test_normalize_maps_all_four_adapters():
    fetched = datetime(2026, 9, 2, 10, 1, tzinfo=rt_snapshot.BJ_TZ)

    a_row = rt_snapshot.normalize_snapshot(
        "rt_k", [_a_raw("000001.sz", "平安银行", 12.34)], fetched_at=fetched
    )[0]
    hk_row = rt_snapshot.normalize_snapshot(
        "rt_hk_k",
        [
            {
                "ts_code": "00700.hk",
                "pre_close": "601.0",
                "close": "605.5",
                "high": "608",
                "open": "602",
                "low": "599",
                "vol": "10000",
                "amount": "6040000.5",
            }
        ],
        fetched_at=fetched,
    )[0]
    etf_row = rt_snapshot.normalize_snapshot(
        "rt_etf_sz_iopv",
        [
            {
                "trade_time": "2026-09-02 10:00:01",
                "ts_code": "159001.SZ",
                "vol": 12.5,
                "num": "7",
                "amount": 99.1,
                "price": 1.01,
                "iopv": 1.02,
                "pre_iopv": 1.0,
                "buy_num": 2,
                "buy_vol": 3.25,
                "sell_num": 4,
                "sell_vol": 5.5,
            }
        ],
        fetched_at=fetched,
    )[0]
    sw_row = rt_snapshot.normalize_snapshot(
        "rt_sw_k",
        [
            {
                "ts_code": "801010.SI",
                "name": "农林牧渔",
                "trade_time": "2026-09-02 10:00:02",
                "close": 3000.1,
                "pre_close": 2990.0,
                "high": 3010.0,
                "open": 2995.0,
                "low": 2980.0,
                "vol": 123,
                "amount": 456,
                "pct_change": 0.34,
            }
        ],
        fetched_at=fetched,
    )[0]

    assert a_row["ts_code"] == "000001.SZ"
    assert a_row["num"] == 4321
    assert a_row["as_of"] == datetime(
        2026, 9, 2, 10, 1, tzinfo=rt_snapshot.BJ_TZ
    ).replace(tzinfo=None)
    assert hk_row["ts_code"] == "00700.HK"
    assert hk_row["close"] == 605.5
    assert etf_row["trade_time"] == datetime(
        2026, 9, 2, 10, 0, 1, tzinfo=rt_snapshot.BJ_TZ
    ).replace(tzinfo=None)
    assert etf_row["as_of"] == etf_row["trade_time"]
    assert etf_row["buy_vol"] == 3.25
    assert sw_row["trade_time"] == datetime(
        2026, 9, 2, 10, 0, 2, tzinfo=rt_snapshot.BJ_TZ
    ).replace(tzinfo=None)
    assert sw_row["pct_change"] == 0.34


def test_replace_snapshot_removes_symbols_missing_from_new_round(tmp_path, caplog):
    path = _install_a_table(tmp_path)
    first = rt_snapshot.normalize_snapshot(
        "rt_k",
        [
            _a_raw("000001.SZ", "平安银行", 12.3),
            _a_raw("600000.SH", "浦发银行", 10.2),
        ],
        snapshot_id="round-1",
        fetched_at=datetime(2026, 9, 2, 10, 0, tzinfo=rt_snapshot.BJ_TZ),
    )
    second = rt_snapshot.normalize_snapshot(
        "rt_k",
        [_a_raw("600000.SH", "浦发银行-new", 10.5)],
        snapshot_id="round-2",
        fetched_at=datetime(2026, 9, 2, 10, 1, tzinfo=rt_snapshot.BJ_TZ),
    )

    assert (
        rt_snapshot.replace_snapshot("rt_k", first, connection_factory=_factory(path))
        == 2
    )
    assert (
        rt_snapshot.replace_snapshot("rt_k", second, connection_factory=_factory(path))
        == 1
    )

    conn = open_connection(path)
    rows = [
        dict(row)
        for row in conn.execute(
            "SELECT ts_code, name, snapshot_id FROM rt_a_kline_snapshot"
        ).fetchall()
    ]
    conn.close()
    assert rows == [
        {
            "ts_code": "600000.SH",
            "name": "浦发银行-new",
            "snapshot_id": "round-2",
        }
    ]

    assert (
        rt_snapshot.replace_snapshot("rt_k", [], connection_factory=_factory(path)) == 0
    )
    conn = open_connection(path)
    assert conn.execute("SELECT COUNT(*) FROM rt_a_kline_snapshot").fetchone()[0] == 1
    conn.close()
    assert "empty snapshot rejected" in caplog.text
    assert "freshness=stale" in caplog.text


def test_replace_snapshot_rolls_back_if_prune_fails(tmp_path):
    path = _install_a_table(tmp_path)
    old_rows = rt_snapshot.normalize_snapshot(
        "rt_k",
        [_a_raw("000001.SZ", "old", 12.3)],
        snapshot_id="old-round",
        fetched_at=datetime(2026, 9, 2, 10, 0, tzinfo=rt_snapshot.BJ_TZ),
    )
    rt_snapshot.replace_snapshot("rt_k", old_rows, connection_factory=_factory(path))

    class FailOnDelete:
        def __init__(self):
            self.conn = open_connection(path)

        def executemany(self, sql, values):
            return self.conn.executemany(sql, values)

        def execute(self, sql, params=None):
            if sql.lstrip().upper().startswith("DELETE"):
                raise RuntimeError("injected prune failure")
            return self.conn.execute(sql, params)

        def commit(self):
            return self.conn.commit()

        def rollback(self):
            return self.conn.rollback()

        def close(self):
            return self.conn.close()

    new_rows = rt_snapshot.normalize_snapshot(
        "rt_k",
        [_a_raw("600000.SH", "new", 10.5)],
        snapshot_id="new-round",
        fetched_at=datetime(2026, 9, 2, 10, 1, tzinfo=rt_snapshot.BJ_TZ),
    )
    with pytest.raises(RuntimeError, match="injected prune failure"):
        rt_snapshot.replace_snapshot("rt_k", new_rows, connection_factory=FailOnDelete)

    conn = open_connection(path)
    rows = [
        dict(row)
        for row in conn.execute(
            "SELECT ts_code, name, snapshot_id FROM rt_a_kline_snapshot"
        ).fetchall()
    ]
    conn.close()
    assert rows == [{"ts_code": "000001.SZ", "name": "old", "snapshot_id": "old-round"}]


class _FakeLimiter:
    def __init__(self):
        self.waits = 0
        self.rate_limits = []
        self.backoffs = []

    def wait(self):
        self.waits += 1

    def drain_events(self):
        return []

    def on_rate_limit(self, **kwargs):
        self.rate_limits.append(kwargs)
        return {"backoff_s": 0.25, "new_rate_per_min": 50.0}

    def sleep_backoff(self, seconds):
        self.backoffs.append(seconds)


def test_429_downshifts_shared_limiter_then_retries():
    limiter = _FakeLimiter()
    calls = []

    def fetch(endpoint, **kwargs):
        calls.append((endpoint, kwargs))
        if len(calls) == 1:
            raise RuntimeError("HTTP 429 Too Many Requests")
        return [_a_raw("000001.SZ", "平安银行", 12.3)]

    rows = rt_snapshot.fetch_snapshot(
        "rt_k",
        fetch_call=fetch,
        limiter=limiter,
        fetched_at=datetime(2026, 9, 2, 10, 0, tzinfo=rt_snapshot.BJ_TZ),
        rate_limit_retries=1,
    )

    assert len(rows) == 1
    assert limiter.waits == 2
    assert len(limiter.rate_limits) == 1
    assert limiter.rate_limits[0]["endpoint"] == "rt_k"
    assert limiter.backoffs == [0.25]
    assert calls[0][1]["ttl"] == 0
    assert calls[0][1]["ts_code"] == "3*.SZ,6*.SH,0*.SZ,9*.BJ"


class _Calendar:
    def __init__(self, is_open):
        self.is_open = is_open
        self.calls = []

    def is_trade_day(self, market, target):
        self.calls.append((market, target))
        return self.is_open


def test_lunch_break_skips_before_calendar_or_fetch():
    calendar = _Calendar(True)

    def unexpected_fetch(*_args, **_kwargs):
        raise AssertionError("outside-session run must not call Tushare")

    result = rt_snapshot.run_once(
        "rt_k",
        dry_run=True,
        now=datetime(2026, 9, 2, 12, 0, tzinfo=rt_snapshot.BJ_TZ),
        calendar=calendar,
        fetch_call=unexpected_fetch,
    )

    assert result["status"] == "skipped_outside_session"
    assert calendar.calls == []


def test_session_end_does_not_include_the_rest_of_the_end_minute():
    calendar = _Calendar(True)

    assert rt_snapshot.is_trading_session(
        "rt_k",
        now=datetime(2026, 9, 2, 11, 30, 0, tzinfo=rt_snapshot.BJ_TZ),
        calendar=calendar,
    )
    assert not rt_snapshot.is_trading_session(
        "rt_k",
        now=datetime(2026, 9, 2, 11, 30, 1, tzinfo=rt_snapshot.BJ_TZ),
        calendar=calendar,
    )


def test_closed_trade_day_skips_fetch_during_clock_window():
    calendar = _Calendar(False)

    def unexpected_fetch(*_args, **_kwargs):
        raise AssertionError("closed trade day must not call Tushare snapshot")

    result = rt_snapshot.run_once(
        "rt_hk_k",
        dry_run=True,
        now=datetime(2026, 9, 2, 10, 0, tzinfo=rt_snapshot.BJ_TZ),
        calendar=calendar,
        fetch_call=unexpected_fetch,
    )

    assert result["status"] == "skipped_outside_session"
    assert calendar.calls == [
        ("HK", datetime(2026, 9, 2, tzinfo=rt_snapshot.BJ_TZ).date())
    ]


def test_empty_upstream_skips_write_and_marks_snapshot_stale(caplog):
    def unexpected_connection():
        raise AssertionError("empty snapshot must not open a write connection")

    result = rt_snapshot.run_once(
        "rt_k",
        force=True,
        now=datetime(2026, 9, 2, 10, 0, tzinfo=rt_snapshot.BJ_TZ),
        fetch_call=lambda *_args, **_kwargs: [],
        limiter=_FakeLimiter(),
        connection_factory=unexpected_connection,
    )

    assert result["status"] == "skipped_empty"
    assert result["freshness"] == "stale"
    assert result["row_count"] == 0
    assert result["snapshot_id"] is None
    assert "empty snapshot skipped" in caplog.text
    assert "alert=empty_snapshot" in caplog.text
