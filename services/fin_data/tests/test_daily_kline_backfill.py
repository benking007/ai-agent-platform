"""Mock-only tests for the Tushare-only HK/US daily-kline backfill."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.db_connection import get_connection as open_connection
from jobs.registry import list_registered, resolve_handler
from jobs.tushare_global_limiter import GlobalAdaptiveLimiter
from sync import daily_kline_backfill as backfill
from sync.canonical_sink import SHADOW_WRITE_AUDIT_DDL


class NoopLimiter:
    def wait(self) -> float:
        return 0.0


class CountingConnection:
    def __init__(self, conn, factory):
        self._conn = conn
        self._factory = factory

    def commit(self):
        self._factory.commits += 1
        return self._conn.commit()

    def __getattr__(self, name):
        return getattr(self._conn, name)


class CountingFactory:
    def __init__(self, path):
        self.path = path
        self.commits = 0

    def __call__(self):
        return CountingConnection(open_connection(self.path), self)


def _install_db(tmp_path):
    path = str(tmp_path / "daily-kline-backfill.db")
    conn = open_connection(path)
    conn.executescript(
        """
        CREATE TABLE market_daily_kline (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            instrument_id INTEGER NOT NULL,
            trade_date TEXT NOT NULL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            pre_close REAL,
            change REAL,
            pct_chg REAL,
            vol REAL,
            amount REAL,
            vwap REAL,
            cached_at TEXT,
            source TEXT,
            fetched_at TEXT,
            ingest_run_id TEXT,
            raw_hash BLOB,
            quality_status TEXT,
            UNIQUE (instrument_id, trade_date)
        );
        CREATE TABLE mirror_hk_daily (
            ts_code TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            open REAL,
            high REAL,
            low REAL,
            close REAL,
            pre_close REAL,
            change REAL,
            pct_chg REAL,
            vol REAL,
            amount REAL,
            cached_at TEXT,
            PRIMARY KEY (ts_code, trade_date)
        );
        CREATE TABLE mirror_us_daily (
            ts_code TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            close REAL,
            open REAL,
            high REAL,
            low REAL,
            pre_close REAL,
            pct_change REAL,
            vol REAL,
            amount REAL,
            vwap REAL,
            source TEXT,
            fetched_at TEXT,
            as_of TEXT,
            cached_at TEXT,
            PRIMARY KEY (ts_code, trade_date)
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
        CREATE TABLE core_trade_calendar (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            market TEXT NOT NULL,
            trade_date TEXT NOT NULL,
            is_trade_day INTEGER NOT NULL DEFAULT 0,
            UNIQUE (market, trade_date)
        );
        """
    )
    conn.executescript(SHADOW_WRITE_AUDIT_DDL)
    conn.commit()
    conn.close()
    return path


def _factory(path):
    return lambda: open_connection(path)


def _instrument(
    instrument_id,
    symbol,
    code,
    market,
    *,
    list_date=None,
    delist_date=None,
):
    return backfill.Instrument(
        instrument_id,
        symbol,
        code,
        market,
        "L" if market == "HK" else None,
        list_date,
        delist_date,
    )


def _bar(ts_code, trade_date, close=101.0, *, market="US"):
    return {
        "ts_code": ts_code,
        "trade_date": trade_date,
        "open": close - 1,
        "high": close + 1,
        "low": close - 2,
        "close": close,
        "pre_close": close - 1,
        "change": 1,
        "pct_change" if market == "US" else "pct_chg": 1.0,
        "vol": 1000,
        "amount": 100_000,
        "vwap": close - 0.25,
    }


def test_hk_date_shards_are_five_days_and_each_day_commits(tmp_path):
    path = _install_db(tmp_path)
    conn = open_connection(path)
    conn.execute(
        "INSERT INTO core_instruments "
        "(id,symbol,code,market,list_status,is_index,list_date) "
        "VALUES (1,'00700.HK','00700','HK','L',0,'2004-06-16')"
    )
    dates = [f"2026-08-{day:02d}" for day in range(10, 22)]
    conn.executemany(
        "INSERT INTO core_trade_calendar (market,trade_date,is_trade_day) "
        "VALUES ('HK',%s,1)",
        [(date,) for date in dates],
    )
    conn.commit()
    conn.close()

    prepared = backfill.prepare_run(
        mode="full",
        phases=("hk",),
        start_date=dates[0],
        end_date=dates[-1],
        date_shard_size=5,
        connection_factory=_factory(path),
        fetch_call=lambda *_args, **_kwargs: [],
    )
    assert [len(shard.dates) for shard in prepared.shards] == [5, 5, 2]

    calls = []

    def fetch_call(endpoint, **kwargs):
        calls.append((endpoint, kwargs))
        return [_bar("00700.HK", kwargs["trade_date"], market="HK")]

    counting_factory = CountingFactory(path)
    report = backfill.run_hk_dates(
        (dates[0], dates[1]),
        prepared.instruments_by_market["HK"],
        dry_run=False,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
        connection_factory=counting_factory,
        resume_from_watermarks=False,
        log=None,
    )

    assert [call[1]["trade_date"] for call in calls] == [
        dates[0].replace("-", ""),
        dates[1].replace("-", ""),
    ]
    assert counting_factory.commits == 2
    assert [batch["trade_date"] for batch in report["batches"]] == dates[:2]
    assert report["watermarks_advanced"] == 2
    conn = open_connection(path)
    try:
        watermark = conn.execute(
            "SELECT watermark_value FROM watermark WHERE watermark_key=%s",
            ("hk_daily::HK::ALL::tushare",),
        ).fetchone()
        assert watermark["watermark_value"] == dates[1]
    finally:
        conn.close()


def test_hk_unknown_directory_codes_are_recorded_as_known_gaps(tmp_path):
    path = _install_db(tmp_path)
    instrument = _instrument(1, "00700.HK", "00700", "HK")
    unknown_codes = (
        "00011.HK",
        "00207.HK",
        "00459.HK",
        "00489.HK",
        "01263.HK",
        "01730.HK",
        "02066.HK",
        "06638.HK",
        "08083.HK",
        "08257.HK",
        "08476.HK",
        "09666.HK",
        "09956.HK",
        "09997.HK",
        "80011.HK",
    )
    raw_rows = [_bar("00700.HK", "20250902", market="HK")]
    raw_rows.extend(_bar(code, "20250902", market="HK") for code in unknown_codes)

    report = backfill.run_hk_dates(
        ("2025-09-02",),
        (instrument,),
        dry_run=True,
        limiter=NoopLimiter(),
        fetch_call=lambda *_args, **_kwargs: raw_rows,
        connection_factory=_factory(path),
        log=None,
    )

    assert report["failure_count"] == 0
    assert report["unknown_codes"] == 15
    assert report["known_gap_count"] == 15
    assert report["known_gaps"] == [
        {
            "market": "HK",
            "trade_date": "2025-09-02",
            "reason": "missing_core_instrument",
            "codes": sorted(unknown_codes),
            "count": 15,
        }
    ]
    assert report["canonical_upserts"] == 1
    conn = open_connection(path)
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) AS n FROM watermark").fetchone()["n"] == 0
    finally:
        conn.close()


def test_us_uses_one_window_per_symbol_and_skips_future_ghost(tmp_path):
    path = _install_db(tmp_path)
    instruments = (
        _instrument(1, "AAPL.US", "AAPL", "US"),
        _instrument(2, "MSFT.US", "MSFT", "US"),
        _instrument(3, "FUTURE.US", "FUTURE", "US", list_date="2027-01-01"),
    )
    calls = []

    def fetch_call(endpoint, **kwargs):
        calls.append((endpoint, kwargs))
        return [_bar(kwargs["ts_code"], "20260901")]

    report = backfill.run_us_symbols(
        instruments,
        start_date="2025-09-02",
        end_date="2026-09-01",
        dry_run=False,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
        connection_factory=_factory(path),
        resume_from_watermarks=False,
        log=None,
    )

    assert [(call[0], call[1]["ts_code"]) for call in calls] == [
        ("us_daily", "AAPL"),
        ("us_daily", "MSFT"),
    ]
    assert all(call[1]["start_date"] == "20250902" for call in calls)
    assert all(call[1]["end_date"] == "20260901" for call in calls)
    assert report["expected_empty"] == 1
    assert report["watermarks_advanced"] == 2


def test_us_mirror_is_explicitly_tushare_with_fetched_at_and_as_of(tmp_path):
    path = _install_db(tmp_path)
    instrument = _instrument(7, "AAPL.US", "AAPL", "US")
    report = backfill.run_us_symbols(
        (instrument,),
        start_date="2026-09-01",
        end_date="2026-09-01",
        dry_run=False,
        limiter=NoopLimiter(),
        fetch_call=lambda *_args, **_kwargs: [_bar("AAPL", "20260901")],
        connection_factory=_factory(path),
        resume_from_watermarks=False,
        log=None,
    )

    assert report["failure_count"] == 0
    conn = open_connection(path)
    try:
        mirror = conn.execute(
            "SELECT ts_code,trade_date,pct_change,source,fetched_at,as_of "
            "FROM mirror_us_daily"
        ).fetchone()
        canonical = conn.execute(
            "SELECT instrument_id,trade_date,pct_chg,vwap FROM market_daily_kline"
        ).fetchone()
        assert tuple(mirror) == (
            "AAPL",
            "20260901",
            1.0,
            "tushare",
            mirror["fetched_at"],
            "2026-09-01",
        )
        assert mirror["fetched_at"]
        assert tuple(canonical) == (7, "2026-09-01", 1.0, 100.75)
    finally:
        conn.close()


def test_us_zero_turnover_invalid_close_is_known_gap_and_keeps_valid_rows(tmp_path):
    path = _install_db(tmp_path)
    instrument = _instrument(7, "AABVF.US", "AABVF", "US")
    no_trade = _bar("AABVF", "20260731", close=float("nan"))
    no_trade.update({"vol": 0, "amount": 0})

    report = backfill.run_us_symbols(
        (instrument,),
        start_date="2026-07-30",
        end_date="2026-07-31",
        dry_run=True,
        limiter=NoopLimiter(),
        fetch_call=lambda *_args, **_kwargs: [
            _bar("AABVF", "20260730"),
            no_trade,
        ],
        connection_factory=_factory(path),
        log=None,
    )

    assert report["failure_count"] == 0
    assert report["canonical_upserts"] == 1
    assert report["expected_empty"] == 1
    assert report["known_gap_count"] == 1
    assert report["known_gaps"] == [
        {
            "market": "US",
            "symbol": "AABVF",
            "reason": "no_valid_close",
            "trade_dates": ["2026-07-31"],
            "count": 1,
        }
    ]
    assert report["batches"][0]["status"] == "written_with_known_gaps"


def test_us_all_zero_turnover_invalid_close_is_known_gap_without_write(tmp_path):
    path = _install_db(tmp_path)
    instrument = _instrument(7, "AABVF.US", "AABVF", "US")
    raw_rows = []
    for date, close in (("20260730", 0.0), ("20260731", float("nan"))):
        row = _bar("AABVF", date, close=close)
        row.update({"vol": 0, "amount": 0})
        raw_rows.append(row)

    report = backfill.run_us_symbols(
        (instrument,),
        start_date="2026-07-30",
        end_date="2026-07-31",
        dry_run=True,
        limiter=NoopLimiter(),
        fetch_call=lambda *_args, **_kwargs: raw_rows,
        connection_factory=_factory(path),
        log=None,
    )

    assert report["failure_count"] == 0
    assert report["canonical_upserts"] == 0
    assert report["known_gap_count"] == 2
    assert report["batches"][0]["status"] == "known_gap"


def test_us_positive_volume_invalid_close_remains_fail_closed(tmp_path):
    path = _install_db(tmp_path)
    instrument = _instrument(7, "AABVF.US", "AABVF", "US")
    invalid = _bar("AABVF", "20260731", close=float("nan"))
    invalid.update({"vol": 1, "amount": 0})

    report = backfill.run_us_symbols(
        (instrument,),
        start_date="2026-07-31",
        end_date="2026-07-31",
        dry_run=True,
        limiter=NoopLimiter(),
        fetch_call=lambda *_args, **_kwargs: [invalid],
        connection_factory=_factory(path),
        log=None,
    )

    assert report["failure_count"] == 1
    assert report["failures"][0]["kind"] == "mapping_or_write"
    assert report["known_gap_count"] == 0
    assert report["canonical_upserts"] == 0


def test_dual_write_replay_is_idempotent_with_zero_new_keys(tmp_path):
    path = _install_db(tmp_path)
    rows, unknown, no_valid_close = backfill.normalize_daily_rows(
        [_bar("AAPL", "20260901")],
        endpoint="us_daily",
        instruments=(_instrument(7, "AAPL.US", "AAPL", "US"),),
        start_date="2026-09-01",
        end_date="2026-09-01",
    )
    assert not unknown
    assert not no_valid_close

    first = backfill.write_daily_rows(
        rows,
        endpoint="us_daily",
        market="US",
        covered_through="2026-09-01",
        watermark_instrument="AAPL",
        connection_factory=_factory(path),
        replay=True,
    )
    second = backfill.write_daily_rows(
        rows,
        endpoint="us_daily",
        market="US",
        covered_through="2026-09-01",
        watermark_instrument="AAPL",
        connection_factory=_factory(path),
    )

    assert first.mirror_new_keys == first.canonical_new_keys == 1
    assert first.replay_new_keys == 0
    assert second.mirror_new_keys == second.canonical_new_keys == 0
    conn = open_connection(path)
    try:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
            == 1
        )
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM mirror_us_daily").fetchone()["n"]
            == 1
        )
    finally:
        conn.close()


def test_empty_and_truncated_us_responses_never_advance_watermark(tmp_path):
    path = _install_db(tmp_path)
    instruments = (
        _instrument(1, "EMPTY.US", "EMPTY", "US"),
        _instrument(2, "FULL.US", "FULL", "US"),
    )

    def fetch_call(_endpoint, **kwargs):
        if kwargs["ts_code"] == "EMPTY":
            return []
        return [_bar("FULL", "20260901")] * backfill.ROW_LIMITS["us_daily"]

    report = backfill.run_us_symbols(
        instruments,
        start_date="2025-09-02",
        end_date="2026-09-01",
        dry_run=False,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
        connection_factory=_factory(path),
        resume_from_watermarks=False,
        log=None,
    )

    assert [item["kind"] for item in report["failures"]] == [
        "permanent_unsupported",
        "truncated",
    ]
    assert report["permanent_unsupported"] == 1
    assert report["retryable_failure_count"] == 1
    conn = open_connection(path)
    try:
        assert conn.execute("SELECT COUNT(*) AS n FROM watermark").fetchone()["n"] == 0
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM market_daily_kline").fetchone()["n"]
            == 0
        )
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("market", "endpoint", "now"),
    (
        ("HK", "hk_tradecal", datetime(2026, 9, 2, 7, 0, tzinfo=timezone.utc)),
        ("US", "us_tradecal", datetime(2026, 9, 2, 15, 0, tzinfo=timezone.utc)),
    ),
)
def test_calendar_fallback_converges_to_last_closed_session(
    tmp_path, market, endpoint, now
):
    path = _install_db(tmp_path)
    calls = []

    def fetch_call(called_endpoint, **kwargs):
        calls.append((called_endpoint, kwargs))
        return [
            {"cal_date": "20260901", "is_open": 1},
            {"cal_date": "20260902", "is_open": 1},
        ]

    dates = backfill.load_trade_dates(
        market=market,
        start_date="2026-08-31",
        end_date="2026-09-02",
        connection_factory=_factory(path),
        now=now,
        limiter=NoopLimiter(),
        fetch_call=fetch_call,
    )

    assert dates == ["2026-09-01"]
    assert calls[0][0] == endpoint
    assert calls[0][1]["end_date"] == "20260901"


def test_429_downshifts_shared_global_limiter_then_retries(tmp_path):
    instrument = _instrument(7, "AAPL.US", "AAPL", "US")
    attempts = 0

    def fetch_call(_endpoint, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise RuntimeError("HTTP 429 rate limit")
        return [_bar("AAPL", "20260901")]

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
    report = backfill.run_us_symbols(
        (instrument,),
        start_date="2025-09-02",
        end_date="2026-09-01",
        dry_run=True,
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


def test_daily_kline_handler_is_registered():
    handler = resolve_handler(
        {"type": "backfill", "scope": "tushare_daily_kline", "params": {}}
    )
    assert handler is not None
    assert handler.__name__ == "tushare_daily_kline_backfill"
    assert "tushare_daily_kline_backfill" in list_registered()["named"]
