"""Mock-only tests for the A/HK/US adjustment-factor backfill."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.db_connection import get_connection as open_connection
from jobs.registry import list_registered, resolve_handler
from jobs.tushare_global_limiter import GlobalAdaptiveLimiter
from sync import adj_factor_backfill as backfill
from sync.canonical_sink import SHADOW_WRITE_AUDIT_DDL


class NoopLimiter:
    def wait(self) -> float:
        return 0.0


def _install_db(tmp_path):
    path = str(tmp_path / "adj-factor-backfill.db")
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TABLE mirror_adj_factor (
            ts_code TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            adj_factor REAL,
            cached_at TEXT,
            PRIMARY KEY (ts_code, trade_date)
        );
        CREATE TABLE market_adj_factor (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instrument_id INTEGER NOT NULL,
            trade_date TEXT NOT NULL,
            adj_factor REAL,
            source TEXT,
            fetched_at TEXT,
            ingest_run_id TEXT,
            raw_hash BLOB,
            quality_status TEXT,
            UNIQUE (instrument_id, trade_date)
        );
        CREATE TABLE watermark (
            target TEXT NOT NULL,
            source TEXT NOT NULL,
            watermark_key TEXT NOT NULL,
            watermark_value TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (target, source, watermark_key)
        );
        CREATE TABLE core_instruments (
            id INTEGER PRIMARY KEY,
            symbol TEXT NOT NULL,
            code TEXT NOT NULL,
            market TEXT NOT NULL,
            list_status TEXT,
            is_index INTEGER NOT NULL DEFAULT 0,
            list_date TEXT,
            delist_date TEXT
        );
        """
    )
    conn.executescript(SHADOW_WRITE_AUDIT_DDL)
    conn.commit()
    conn.close()
    return path


def _factory(path):
    return lambda: open_connection(path)


def _instrument(instrument_id, symbol, code, market):
    return backfill.Instrument(instrument_id, symbol, code, market)


def test_cumulative_factor_mapping_for_hk_and_us():
    hk = _instrument(1, "00700.HK", "00700", "HK")
    us = _instrument(2, "AAPL.US", "AAPL", "US")

    hk_rows, _ = backfill.normalize_adj_factors(
        [
            {
                "ts_code": "00700.HK",
                "trade_date": "20260901",
                "cum_adjfactor": "3.25",
                "close_price": 620.0,
            }
        ],
        endpoint="hk_adjfactor",
        instruments=(hk,),
        start_date="2025-09-02",
        end_date="2026-09-01",
    )
    us_rows, _ = backfill.normalize_adj_factors(
        [
            {
                "ts_code": "AAPL",
                "trade_date": "20260901",
                "cum_adjfactor": 1.75,
                "close_price": 230.0,
                "exchange": "NASDAQ",
            }
        ],
        endpoint="us_adjfactor",
        instruments=(us,),
        start_date="2025-09-02",
        end_date="2026-09-01",
    )

    assert hk_rows[0].adj_factor == 3.25
    assert hk_rows[0].ts_code == "00700.HK"
    assert us_rows[0].adj_factor == 1.75
    assert us_rows[0].ts_code == "AAPL"


def test_a_share_daily_response_is_called_once_and_split_in_order(tmp_path):
    path = _install_db(tmp_path)
    instruments = {
        "SZ": (_instrument(1, "000001.SZ", "000001", "SZ"),),
        "SH": (_instrument(2, "600000.SH", "600000", "SH"),),
        "BJ": (_instrument(3, "430047.BJ", "430047", "BJ"),),
    }
    calls = []

    def fetch_call(endpoint, **kwargs):
        calls.append((endpoint, kwargs))
        return [
            {"ts_code": "600000.SH", "trade_date": "20260901", "adj_factor": 2.0},
            {"ts_code": "430047.BJ", "trade_date": "20260901", "adj_factor": 3.0},
            {"ts_code": "000001.SZ", "trade_date": "20260901", "adj_factor": 1.0},
        ]

    report = backfill.run_a_share_dates(
        ("2026-09-01",),
        instruments,
        dry_run=False,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
        connection_factory=_factory(path),
        log=None,
    )

    assert len(calls) == 1
    assert calls[0][0] == "adj_factor"
    assert calls[0][1]["trade_date"] == "20260901"
    assert [batch["market"] for batch in report["batches"]] == ["SZ", "SH", "BJ"]
    assert report["canonical_upserts"] == 3
    assert report["watermarks_advanced"] == 3
    assert report["failure_count"] == 0
    conn = open_connection(path)
    try:
        keys = {
            row["watermark_key"]
            for row in conn.execute("SELECT watermark_key FROM watermark").fetchall()
        }
        assert keys == {
            "adj_factor::SZ::ALL::tushare",
            "adj_factor::SH::ALL::tushare",
            "adj_factor::BJ::ALL::tushare",
        }
    finally:
        conn.close()


def test_a_share_filters_inactive_ghosts_then_fills_real_daily_hole(tmp_path):
    path = _install_db(tmp_path)
    conn = open_connection(path)
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,list_status,is_index,list_date,delist_date) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            (1, "000001.SZ", "000001", "SZ", "L", 0, "1991-04-03", None),
            (2, "000003.SZ", "000003", "SZ", "D", 0, "1991-07-03", None),
            (3, "600000.SH", "600000", "SH", "L", 0, "1999-11-10", None),
            (4, "600001.SH", "600001", "SH", "D", 0, "1998-01-22", None),
            (5, "430047.BJ", "430047", "BJ", "L", 0, "2020-07-27", None),
            (6, "832317.BJ", "832317", "BJ", "D", 0, "2020-07-27", None),
        ),
    )
    conn.commit()
    conn.close()
    instruments = {
        market: tuple(
            backfill.load_instruments(
                market=market,
                connection_factory=_factory(path),
            )
        )
        for market in backfill.A_MARKETS
    }
    assert {
        market: [item.upstream_code for item in items]
        for market, items in instruments.items()
    } == {
        "SZ": ["000001.SZ"],
        "SH": ["600000.SH"],
        "BJ": ["430047.BJ"],
    }

    calls = []

    def fetch_call(endpoint, **kwargs):
        calls.append((endpoint, kwargs))
        if endpoint == "adj_factor" and kwargs.get("trade_date") == "20250902":
            return [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": "20250902",
                    "adj_factor": 1.0,
                },
                {
                    "ts_code": "600000.SH",
                    "trade_date": "20250902",
                    "adj_factor": 2.0,
                },
            ]
        if endpoint == "daily":
            return [{"ts_code": "430047.BJ", "trade_date": "20250902"}]
        if kwargs.get("ts_code") == "430047.BJ":
            return [
                {
                    "ts_code": "430047.BJ",
                    "trade_date": "20250902",
                    "adj_factor": 3.0,
                }
            ]
        return []

    report = backfill.run_a_share_dates(
        ("2025-09-02",),
        instruments,
        dry_run=True,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
        connection_factory=_factory(path),
        log=None,
    )

    assert report["failure_count"] == 0
    assert report["api_calls"] == 3
    assert report["raw_rows"] == 3
    assert report["coverage_reference_rows"] == 1
    assert [batch["market"] for batch in report["batches"]] == ["SZ", "SH", "BJ"]
    assert report["canonical_upserts"] == 3
    assert calls[1] == ("daily", {"ttl": 0, "trade_date": "20250902"})
    assert calls[2][1] == {
        "ttl": 0,
        "ts_code": "430047.BJ",
        "start_date": "20250902",
        "end_date": "20250902",
    }
    conn = open_connection(path)
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_adj_factor").fetchone()["n"]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_adj_factor").fetchone()["n"]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) AS n FROM watermark").fetchone()["n"] == 0
    finally:
        conn.close()


def test_a_share_suspension_is_recorded_as_expected_empty(tmp_path):
    path = _install_db(tmp_path)
    instruments = {
        "SZ": (
            _instrument(1, "000001.SZ", "000001", "SZ"),
            _instrument(2, "002462.SZ", "002462", "SZ"),
        ),
        "SH": (_instrument(3, "600000.SH", "600000", "SH"),),
        "BJ": (_instrument(4, "430047.BJ", "430047", "BJ"),),
    }
    calls = []

    def fetch_call(endpoint, **kwargs):
        calls.append((endpoint, kwargs))
        rows = [
            {"ts_code": "000001.SZ", "trade_date": "20260203"},
            {"ts_code": "600000.SH", "trade_date": "20260203"},
            {"ts_code": "430047.BJ", "trade_date": "20260203"},
        ]
        if endpoint == "daily":
            return rows
        return [dict(row, adj_factor=1.0) for row in rows]

    report = backfill.run_a_share_dates(
        ("2026-02-03",),
        instruments,
        dry_run=True,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
        connection_factory=_factory(path),
        log=None,
    )

    assert [call[0] for call in calls] == ["adj_factor", "daily"]
    assert report["failure_count"] == 0
    assert report["expected_empty"] == 1
    assert report["known_gaps"] == [
        {
            "market": "SZ",
            "trade_date": "2026-02-03",
            "reason": "no_daily_bar",
            "codes": ["002462.SZ"],
            "count": 1,
        }
    ]
    assert report["canonical_upserts"] == 3


def test_a_share_traded_adj_factor_hole_remains_fail_closed(tmp_path):
    path = _install_db(tmp_path)
    instruments = {
        "SZ": (
            _instrument(1, "000001.SZ", "000001", "SZ"),
            _instrument(2, "000002.SZ", "000002", "SZ"),
        ),
    }

    def fetch_call(endpoint, **kwargs):
        if endpoint == "daily":
            return [
                {"ts_code": "000001.SZ", "trade_date": "20260203"},
                {"ts_code": "000002.SZ", "trade_date": "20260203"},
            ]
        if kwargs.get("trade_date") == "20260203":
            return [
                {
                    "ts_code": "000001.SZ",
                    "trade_date": "20260203",
                    "adj_factor": 1.0,
                }
            ]
        return []

    report = backfill.run_a_share_dates(
        ("2026-02-03",),
        instruments,
        dry_run=True,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
        connection_factory=_factory(path),
        log=None,
    )

    assert report["failure_count"] == 1
    assert report["expected_empty"] == 0
    assert report["canonical_upserts"] == 0
    assert report["failures"][0]["watermark_advanced"] is False
    assert "coverage hole remains for 000002.SZ" in report["failures"][0]["error"]


def test_hk_filters_null_status_and_records_no_daily_bar_gap(tmp_path):
    path = _install_db(tmp_path)
    conn = open_connection(path)
    conn.executemany(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,list_status,is_index,list_date,delist_date) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            (1, "00700.HK", "00700", "HK", "L", 0, "2004-06-16", None),
            (2, "00005.HK", "00005", "HK", "L", 0, "1973-03-09", None),
            (3, "08603.HK", "08603", "HK", None, 0, None, None),
        ),
    )
    conn.commit()
    conn.close()
    instruments = backfill.load_instruments(
        market="HK", connection_factory=_factory(path)
    )
    assert [item.upstream_code for item in instruments] == ["00700.HK", "00005.HK"]
    calls = []

    def fetch_call(endpoint, **kwargs):
        calls.append((endpoint, kwargs))
        if endpoint == "hk_daily":
            return [{"ts_code": "00700.HK", "trade_date": "20260630"}]
        return [
            {
                "ts_code": "00700.HK",
                "trade_date": "20260630",
                "cum_adjfactor": 3.25,
            }
        ]

    report = backfill.run_hk_dates(
        ("2026-06-30",),
        instruments,
        dry_run=True,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
        connection_factory=_factory(path),
        log=None,
    )

    assert [call[0] for call in calls] == ["hk_adjfactor", "hk_daily"]
    assert report["failure_count"] == 0
    assert report["coverage_reference_rows"] == 1
    assert report["expected_empty"] == 1
    assert report["known_gaps"] == [
        {
            "market": "HK",
            "trade_date": "2026-06-30",
            "reason": "no_daily_bar",
            "codes": ["00005.HK"],
            "count": 1,
        }
    ]
    assert report["canonical_upserts"] == 1


def test_hk_traded_adj_factor_hole_remains_fail_closed(tmp_path):
    path = _install_db(tmp_path)
    instruments = (
        _instrument(1, "00700.HK", "00700", "HK"),
        _instrument(2, "00005.HK", "00005", "HK"),
    )

    def fetch_call(endpoint, **kwargs):
        if endpoint == "hk_daily":
            return [
                {"ts_code": "00700.HK", "trade_date": "20260630"},
                {"ts_code": "00005.HK", "trade_date": "20260630"},
            ]
        if kwargs.get("trade_date") == "20260630":
            return [
                {
                    "ts_code": "00700.HK",
                    "trade_date": "20260630",
                    "cum_adjfactor": 3.25,
                }
            ]
        return []

    report = backfill.run_hk_dates(
        ("2026-06-30",),
        instruments,
        dry_run=True,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
        connection_factory=_factory(path),
        log=None,
    )

    assert report["failure_count"] == 1
    assert report["expected_empty"] == 0
    assert report["canonical_upserts"] == 0
    assert "coverage hole remains for 00005.HK" in report["failures"][0]["error"]


def test_dual_write_is_idempotent_and_replay_adds_no_keys(tmp_path):
    path = _install_db(tmp_path)
    rows = [backfill.AdjFactorRow(2, "AAPL", "2026-08-31", 1.5)]

    first = backfill.write_adj_factor_rows(
        rows,
        endpoint="us_adjfactor",
        market="US",
        watermark_instrument="AAPL",
        covered_through="2026-09-01",
        connection_factory=_factory(path),
        replay=True,
    )
    second = backfill.write_adj_factor_rows(
        rows,
        endpoint="us_adjfactor",
        market="US",
        watermark_instrument="AAPL",
        covered_through="2026-09-01",
        connection_factory=_factory(path),
    )

    assert first.mirror_new_keys == first.canonical_new_keys == 1
    assert first.replay_new_keys == 0
    assert second.mirror_new_keys == second.canonical_new_keys == 0
    conn = open_connection(path)
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_adj_factor").fetchone()["n"]
            == 1
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_adj_factor").fetchone()["n"]
            == 1
        )
        watermark = conn.execute(
            "SELECT watermark_value FROM watermark WHERE watermark_key=%s",
            ("us_adjfactor::US::AAPL::tushare",),
        ).fetchone()
        assert watermark["watermark_value"] == "2026-09-01"
    finally:
        conn.close()


def test_canonical_failure_keeps_mirror_and_records_replay_audit(tmp_path):
    path = _install_db(tmp_path)
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TRIGGER reject_canonical BEFORE INSERT ON market_adj_factor
        BEGIN
          SELECT RAISE(ABORT, 'injected canonical failure');
        END;
        """
    )
    conn.commit()
    conn.close()

    result = backfill.write_adj_factor_rows(
        [backfill.AdjFactorRow(1, "00700.HK", "2026-09-01", 2.0)],
        endpoint="hk_adjfactor",
        market="HK",
        covered_through="2026-09-01",
        connection_factory=_factory(path),
    )

    conn = open_connection(path)
    try:
        assert result.mirror_upserts == 1
        assert result.canonical_upserts == 0
        assert result.watermark_advanced is False
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_adj_factor").fetchone()["n"]
            == 1
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_adj_factor").fetchone()["n"]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) AS n FROM watermark").fetchone()["n"] == 0
        audit = conn.execute(
            "SELECT source_key,status,row_count,skipped_count,payload_json "
            "FROM shadow_write_audit"
        ).fetchone()
        assert tuple(audit)[:4] == ("adj_factor", "FAILED", 1, 1)
        assert "00700.HK" in audit["payload_json"]
    finally:
        conn.close()


def test_a_share_canonical_failure_rolls_back_mirror_and_watermark(tmp_path):
    path = _install_db(tmp_path)
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TRIGGER reject_canonical BEFORE INSERT ON market_adj_factor
        BEGIN
          SELECT RAISE(ABORT, 'injected canonical failure');
        END;
        """
    )
    conn.commit()
    conn.close()

    with pytest.raises(backfill.AdjFactorBackfillError, match="mirror not committed"):
        backfill.write_adj_factor_rows(
            [backfill.AdjFactorRow(1, "600519.SH", "2026-09-01", 1.2)],
            endpoint="adj_factor",
            market="SH",
            covered_through="2026-09-01",
            connection_factory=_factory(path),
        )

    conn = open_connection(path)
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_adj_factor").fetchone()["n"]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_adj_factor").fetchone()["n"]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) AS n FROM watermark").fetchone()["n"] == 0
        audit = conn.execute(
            "SELECT source_key,status,payload_json FROM shadow_write_audit"
        ).fetchone()
        assert audit["source_key"] == "adj_factor"
        assert audit["status"] == "FAILED"
        assert "600519.SH" in audit["payload_json"]
    finally:
        conn.close()


def test_row_limit_is_fail_closed_without_watermark(tmp_path):
    path = _install_db(tmp_path)
    instrument = _instrument(2, "AAPL.US", "AAPL", "US")
    raw = {
        "ts_code": "AAPL",
        "trade_date": "20260901",
        "cum_adjfactor": 1.0,
    }

    report = backfill.run_symbol_ranges(
        (instrument,),
        endpoint="us_adjfactor",
        start_date="2025-09-02",
        end_date="2026-09-01",
        dry_run=False,
        advance_instrument_watermarks=True,
        limiter=NoopLimiter(),
        fetch_call=lambda *_args, **_kwargs: (
            [raw] * backfill.ROW_LIMITS["us_adjfactor"]
        ),
        connection_factory=_factory(path),
        log=None,
    )

    assert report["failure_count"] == 1
    assert report["failures"][0]["kind"] == "truncated"
    conn = open_connection(path)
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM watermark").fetchone()["n"] == 0
    finally:
        conn.close()


def test_429_downshifts_global_limiter_then_retries(tmp_path):
    instrument = _instrument(2, "AAPL.US", "AAPL", "US")
    attempts = 0

    def fetch_call(_endpoint, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise RuntimeError("HTTP 429 rate limit")
        return [
            {
                "ts_code": "AAPL",
                "trade_date": "20260901",
                "cum_adjfactor": 1.0,
            }
        ]

    limiter = GlobalAdaptiveLimiter(
        rate_per_min=100,
        baseline_rate_per_min=100,
        state_path=tmp_path / "limiter.json",
        recovery_after_s=3600,
        backoff_base_s=0,
        backoff_max_s=0,
        clock=lambda: 1000.0,
        sleep=lambda _seconds: None,
    )
    report = backfill.run_symbol_ranges(
        (instrument,),
        endpoint="us_adjfactor",
        start_date="2025-09-02",
        end_date="2026-09-01",
        dry_run=True,
        advance_instrument_watermarks=True,
        limiter=limiter,
        fetch_call=fetch_call,
        log=None,
    )

    assert attempts == 3
    assert report["failure_count"] == 0
    assert report["api_calls"] == 3
    first, second = report["rate_limit_events"]
    assert (first["old_rate_per_min"], first["new_rate_per_min"]) == (100, 50)
    assert (second["old_rate_per_min"], second["new_rate_per_min"]) == (50, 20)


def test_us_calendar_fallback_excludes_not_yet_closed_session(tmp_path):
    path = _install_db(tmp_path)
    calls = []

    def fetch_call(endpoint, **kwargs):
        calls.append((endpoint, kwargs))
        return [
            {"cal_date": "20260901", "is_open": 1},
            {"cal_date": "20260902", "is_open": 1},
        ]

    dates = backfill.load_trade_dates(
        market="US",
        start_date="2026-08-31",
        end_date="2026-09-02",
        connection_factory=_factory(path),
        now=datetime(2026, 9, 2, 15, 0, tzinfo=timezone.utc),
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
    )

    assert dates == ["2026-09-01"]
    assert calls[0][0] == "us_tradecal"
    assert calls[0][1]["end_date"] == "20260901"


def test_adj_factor_handler_is_registered():
    handler = resolve_handler(
        {"type": "backfill", "scope": "tushare_adj_factor", "params": {}}
    )
    assert handler is not None
    assert handler.__name__ == "tushare_adj_factor_backfill"
    assert "tushare_adj_factor_backfill" in list_registered()["named"]
