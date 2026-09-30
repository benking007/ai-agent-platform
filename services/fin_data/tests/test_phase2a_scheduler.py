from __future__ import annotations

import sqlite3
from types import SimpleNamespace
from typing import Any, Self

import pytest

from core.db_connection import _SQLiteConnectionWrapper
from jobs import sync_runtime
from jobs.sync_definitions import SYNC_DEFINITIONS, validate_definition
from jobs.sync_integrity import check_dataset_day, resolve_check_date


def test_all_versioned_definitions_validate_and_start_disabled() -> None:
    assert len(SYNC_DEFINITIONS) >= 15
    assert all(item.version >= 1 for item in SYNC_DEFINITIONS)
    assert all(validate_definition(item) == [] for item in SYNC_DEFINITIONS)
    by_key = {item.key: item for item in SYNC_DEFINITIONS}
    assert by_key["a_eod_bundle"].cron_expr == "5 21 * * 0-4"
    assert by_key["hk_daily"].cron_expr == "25 21 * * 0-4"
    assert by_key["us_daily"].cron_expr == "10 6 * * 1-5"
    assert by_key["us_daily"].version == 2
    assert by_key["us_daily"].params["readiness"] == "ready"
    assert by_key["us_daily"].params["adapter"] == "us_daily_incremental"
    assert by_key["us_daily"].params["api"] == ["tushare.us_daily"]
    assert by_key["conditional_repair"].cron_expr == "10 22 * * 0-4"
    assert by_key["quality_gate"].cron_expr == "30 23 * * *"


def _integrity_connection() -> _SQLiteConnectionWrapper:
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
          list_date TEXT, delist_date TEXT
        );
        CREATE TABLE market_daily_kline (
          id INTEGER PRIMARY KEY, instrument_id INTEGER NOT NULL, trade_date TEXT NOT NULL
        );
        CREATE TABLE market_daily_basic (
          id INTEGER PRIMARY KEY, instrument_id INTEGER NOT NULL, trade_date TEXT NOT NULL
        );
        CREATE TABLE market_adj_factor (
          id INTEGER PRIMARY KEY, instrument_id INTEGER NOT NULL, trade_date TEXT NOT NULL
        );
        INSERT INTO core_trade_calendar VALUES ('SH','2026-09-03',1);
        INSERT INTO core_trade_calendar VALUES ('SZ','2026-09-03',1);
        INSERT INTO core_instruments VALUES
          (1,'600000.SH','SH',0,'EQUITY','L','1999-01-01',NULL),
          (2,'000001.SZ','SZ',0,'EQUITY','L','1991-01-01',NULL),
          (3,'510300.SH','SH',0,'ETF','L','2012-01-01',NULL);
        INSERT INTO market_daily_kline VALUES (1,1,'2026-09-03');
        """
    )
    return _SQLiteConnectionWrapper(raw)


def test_integrity_uses_trade_calendar_and_effective_equity_keys() -> None:
    conn = _integrity_connection()
    try:
        result = check_dataset_day(
            "a_daily",
            "A",
            trade_date="2026-09-03",
            connection=conn,
        )
    finally:
        conn.close()
    assert result["status"] == "FAIL"
    assert result["expected_count"] == 2
    assert result["actual_count"] == 1
    assert result["gap_count"] == 1
    assert result["gap_sample"] == [{"instrument_id": 2, "symbol": "000001.SZ"}]


def test_integrity_classifies_missing_key_with_structured_exception() -> None:
    conn = _integrity_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE ops_sync_integrity_exceptions (
              dataset TEXT NOT NULL, market TEXT NOT NULL,
              instrument_id INTEGER NOT NULL, symbol TEXT NOT NULL,
              valid_from TEXT NOT NULL, valid_to TEXT,
              reason_code TEXT NOT NULL, evidence_source TEXT NOT NULL,
              evidence_ref TEXT, active INTEGER NOT NULL
            )
            """
        )
        cur.execute(
            """
            INSERT INTO ops_sync_integrity_exceptions VALUES
              ('a_daily','A',2,'000001.SZ','2026-09-03','2026-09-03',
               'UPSTREAM_SUSPENDED','TUSHARE_SUSPEND_D','trade_date=20260903',1)
            """
        )
        conn.commit()
        result = check_dataset_day(
            "a_daily",
            "A",
            trade_date="2026-09-03",
            connection=conn,
        )
    finally:
        conn.close()
    assert result["status"] == "PASS"
    assert result["raw_expected_count"] == 2
    assert result["expected_count"] == 1
    assert result["actual_count"] == 1
    assert result["raw_gap_count"] == 1
    assert result["exception_count"] == 1
    assert result["gap_count"] == 0
    assert result["gap_sample"] == []
    assert result["exception_sample"] == [
        {
            "instrument_id": 2,
            "symbol": "000001.SZ",
            "reason_code": "UPSTREAM_SUSPENDED",
            "valid_from": "2026-09-03",
            "valid_to": "2026-09-03",
            "evidence_source": "TUSHARE_SUSPEND_D",
            "evidence_ref": "trade_date=20260903",
        }
    ]


def test_integrity_does_not_apply_expired_or_other_dataset_exception() -> None:
    conn = _integrity_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE ops_sync_integrity_exceptions (
              dataset TEXT NOT NULL, market TEXT NOT NULL,
              instrument_id INTEGER NOT NULL, symbol TEXT NOT NULL,
              valid_from TEXT NOT NULL, valid_to TEXT,
              reason_code TEXT NOT NULL, evidence_source TEXT NOT NULL,
              evidence_ref TEXT, active INTEGER NOT NULL
            )
            """
        )
        cur.execute(
            """
            INSERT INTO ops_sync_integrity_exceptions VALUES
              ('a_daily_basic','A',2,'000001.SZ','2026-09-01','2026-09-02',
               'UPSTREAM_SUSPENDED','TUSHARE_SUSPEND_D','expired',1)
            """
        )
        conn.commit()
        result = check_dataset_day(
            "a_daily",
            "A",
            trade_date="2026-09-03",
            connection=conn,
        )
    finally:
        conn.close()
    assert result["status"] == "FAIL"
    assert result["raw_gap_count"] == 1
    assert result["exception_count"] == 0
    assert result["gap_count"] == 1


def test_calendar_resolution_never_selects_a_future_open_day() -> None:
    conn = _integrity_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO core_trade_calendar VALUES ('SH','2099-12-31',1)"
        )
        conn.commit()
        result = resolve_check_date(conn, "A")
    finally:
        conn.close()
    assert result["status"] == "READY"
    assert result["trade_date"] == "2026-09-03"


def test_integrity_never_passes_without_hk_calendar() -> None:
    conn = _integrity_connection()
    try:
        result = check_dataset_day("hk_daily", "HK", connection=conn)
    finally:
        conn.close()
    assert result["status"] == "SKIP"
    assert result["reason"] == "authoritative_calendar_missing"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (RuntimeError("upstream empty"), "upstream_empty"),
        (RuntimeError("429 rate limit"), "rate_limit"),
        (TimeoutError("timed out"), "timeout"),
        (sync_runtime.LeaseBusyError("busy"), "concurrency"),
        (sync_runtime.PartialSyncError("gap_count=3"), "data_gap"),
        (ValueError("bad option"), "config_error"),
    ],
)
def test_failure_taxonomy(error: BaseException, expected: str) -> None:
    assert sync_runtime.classify_failure(error) == expected


def test_nested_crawl_summary_counts_upstream_rows() -> None:
    assert (
        sync_runtime._fetched_count(
            {
                "ok": True,
                "basic_fetched": 2783,
                "events": {
                    "dividend": {"fetched": 2},
                    "repurchase": {"fetched": 0},
                },
            }
        )
        == 2785
    )
    assert sync_runtime._fetched_count({"ok": True, "written": 0}) == 0


def test_dry_run_does_not_advance_watermark(monkeypatch: pytest.MonkeyPatch) -> None:
    definition = {
        "definition_key": "a_daily",
        "version": 1,
        "dataset": "a_daily",
        "market": "A",
        "activation_state": "registered",
        "enabled": False,
        "params": {"adapter": "bundle_component", "readiness": "ready"},
    }
    monkeypatch.setattr(
        sync_runtime,
        "check_many",
        lambda *_args, **_kwargs: {"status": "PASS", "gap_count": 0, "checks": []},
    )
    monkeypatch.setattr(
        sync_runtime,
        "_advance_all_watermarks",
        lambda *_args, **_kwargs: pytest.fail("dry-run advanced watermark"),
    )
    outcome = sync_runtime._dry_run(definition)
    assert outcome.status == "success"
    assert outcome.summary is not None
    assert outcome.summary["no_upstream_calls"] is True
    assert outcome.summary["watermark_advanced"] is False


def test_partial_outcome_cannot_mark_job_done(monkeypatch: pytest.MonkeyPatch) -> None:
    definition = {
        "id": 1,
        "definition_key": "a_daily",
        "version": 1,
        "dataset": "a_daily",
        "market": "A",
        "concurrency_key": "tushare:A:eod",
        "params": {"adapter": "bundle_component"},
    }
    updates: list[tuple[str, int, str | None]] = []

    class FakeLease:
        def __init__(self, *_args: Any, **_kwargs: Any):
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> None:
            pass

    class FakeContext:
        job_id = 91

        def params(self) -> dict[str, Any]:
            return {
                "sync_definition_key": "a_daily",
                "sync_definition_version": 1,
                "dry_run": True,
            }

        def step(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def progress(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def log(self, *_args: Any, **_kwargs: Any) -> None:
            pass

    monkeypatch.setattr(sync_runtime, "get_sync_definition", lambda *_args: definition)
    monkeypatch.setattr(sync_runtime, "LeaseGuard", FakeLease)
    monkeypatch.setattr(
        sync_runtime,
        "_execute_adapter",
        lambda *_args: sync_runtime.SyncOutcome("partial", gap_count=7, summary={}),
    )
    monkeypatch.setattr(
        sync_runtime,
        "_set_run",
        lambda _job_id, status, gap_count=0, **kwargs: updates.append(
            (status, gap_count, kwargs.get("error_class"))
        ),
    )
    with pytest.raises(sync_runtime.PartialSyncError):
        sync_runtime.versioned_sync(FakeContext())  # type: ignore[arg-type]
    assert updates == [("running", 0, None), ("partial", 7, "data_gap")]


def test_detailed_mirror_pull_exposes_empty_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from data_mirror import _cron

    monkeypatch.setattr(_cron, "_tushare_call", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(_cron, "_df_to_records", lambda value: value)
    monkeypatch.setattr(
        _cron,
        "_upsert_mirror_result",
        lambda *_args, **_kwargs: SimpleNamespace(
            mirror_written=0,
            canonical_written=0,
            canonical_status="ok",
            ingest_run_id="test-run",
            audit_ids=[],
        ),
    )
    result = _cron.pull_one_day_detailed("a_daily", "20260903")
    assert result["rows_received"] == 0
    assert result["mirror_written"] == 0
    assert result["status"] == "ok"


def test_legacy_mirror_cron_has_explicit_cutover_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from data_mirror import _cron

    class Scheduler:
        def add_job(self, *_args: Any, **_kwargs: Any) -> None:
            pytest.fail("disabled legacy mirror cron was registered")

    monkeypatch.setenv("FIN_DATA_MIRROR_CRON_ENABLED", "0")
    assert _cron.register_cron(Scheduler()) is False


def test_empty_mirror_response_never_advances_watermark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from data_mirror import _cron

    class FakeConnection:
        def close(self) -> None:
            pass

    monkeypatch.setattr(sync_runtime, "get_connection", FakeConnection)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        lambda *_args, **_kwargs: {"status": "READY", "trade_date": "2026-09-03"},
    )
    monkeypatch.setattr(
        _cron,
        "pull_one_day_detailed",
        lambda *_args: {
            "source": "a_daily",
            "rows_received": 0,
            "status": "ok",
        },
    )
    monkeypatch.setattr(
        sync_runtime,
        "_advance_all_watermarks",
        lambda *_args, **_kwargs: pytest.fail("empty response advanced watermark"),
    )
    with pytest.raises(RuntimeError, match="upstream empty"):
        sync_runtime._legacy_mirror_refresh(
            {
                "definition_key": "a_daily",
                "dataset": "a_daily",
                "market": "A",
                "params": {"sources": ["a_daily"]},
            }
        )


def test_scheduler_registers_only_active_definitions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cron import scheduler
    from jobs import sync_definitions

    monkeypatch.setattr(
        sync_definitions,
        "list_sync_definitions",
        lambda **_kwargs: [
            {
                "definition_key": "a_eod_bundle",
                "version": 1,
                "cron_expr": "5 21 * * 0-4",
            }
        ],
    )

    class FakeScheduler:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def add_job(self, *_args: Any, **kwargs: Any) -> None:
            self.calls.append(kwargs)

    fake = FakeScheduler()
    assert scheduler._register_versioned_sync_cron(fake) == 1
    assert fake.calls[0]["id"] == "syncdef_a_eod_bundle_v1"
    assert fake.calls[0]["max_instances"] == 1
    assert fake.calls[0]["coalesce"] is True


def test_reload_jobs_records_registration_failure_and_continues(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from cron import cron_store, scheduler

    class FakeScheduler:
        def remove_all_jobs(self) -> None:
            pass

    def fail_ops(_sched: Any) -> None:
        raise RuntimeError("ops registration broke")

    monkeypatch.setattr(cron_store, "init_cron_tables", lambda *_args: None)
    monkeypatch.setattr(cron_store, "list_tasks", lambda *_args: [])
    monkeypatch.setattr(scheduler, "get_scheduler", FakeScheduler)
    monkeypatch.setattr(scheduler, "_register_ops_cron", fail_ops)
    monkeypatch.setattr(scheduler, "_register_versioned_sync_cron", lambda _sched: 3)
    monkeypatch.setattr(
        scheduler,
        "_registration_health",
        {
            "status": "not_run",
            "ops_cron": {"status": "not_run", "error": None},
            "versioned_sync_cron": {"status": "not_run", "error": None},
        },
    )

    with caplog.at_level("ERROR", logger="fin-data.scheduler"):
        scheduler.reload_jobs()

    health = scheduler.get_registration_health()
    assert health["status"] == "degraded"
    assert health["ops_cron"] == {
        "status": "error",
        "error": "ops registration broke",
    }
    assert health["versioned_sync_cron"] == {
        "status": "ok",
        "error": None,
        "registered": 3,
    }
    assert "ops cron 注册失败" in caplog.text


def test_us_daily_incremental_uses_full_universe_and_advances_only_after_integrity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sync import daily_kline_backfill

    class FakeConnection:
        def close(self) -> None:
            pass

    definition = {
        "definition_key": "us_daily",
        "dataset": "us_daily",
        "market": "US",
        "rate_limit": {"per_minute": 60},
    }
    received: dict[str, Any] = {}
    monkeypatch.setattr(sync_runtime, "get_connection", lambda: FakeConnection())
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        lambda *_args, **_kwargs: {"status": "READY", "trade_date": "2026-09-29"},
    )
    monkeypatch.setattr(daily_kline_backfill, "load_instruments", lambda **_kwargs: [1, 2])

    def run_us_symbols(instruments: list[int], **kwargs: Any) -> dict[str, Any]:
        received["instruments"] = instruments
        received.update(kwargs)
        return {"failure_count": 0, "yielded": None, "api_calls": 2}

    monkeypatch.setattr(daily_kline_backfill, "run_us_symbols", run_us_symbols)
    monkeypatch.setattr(
        sync_runtime,
        "check_many",
        lambda *_args, **_kwargs: {"status": "PASS", "gap_count": 0},
    )
    monkeypatch.setattr(
        sync_runtime,
        "_advance_all_watermarks",
        lambda *_args, **_kwargs: ["us_daily::US::ALL::tushare"],
    )

    outcome = sync_runtime._us_daily_incremental(definition)

    assert outcome.status == "success"
    assert received["instruments"] == [1, 2]
    assert received["start_date"] == received["end_date"] == "2026-09-29"
    assert received["dry_run"] is False
    assert received["rate_per_min"] == 60.0
    assert outcome.summary is not None
    assert outcome.summary["watermarks_advanced"] == ["us_daily::US::ALL::tushare"]


def test_us_daily_incremental_failure_never_advances_global_watermark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sync import daily_kline_backfill

    class FakeConnection:
        def close(self) -> None:
            pass

    definition = {"definition_key": "us_daily", "dataset": "us_daily", "market": "US"}
    monkeypatch.setattr(sync_runtime, "get_connection", lambda: FakeConnection())
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        lambda *_args, **_kwargs: {"status": "READY", "trade_date": "2026-09-29"},
    )
    monkeypatch.setattr(daily_kline_backfill, "load_instruments", lambda **_kwargs: [1])
    monkeypatch.setattr(
        daily_kline_backfill,
        "run_us_symbols",
        lambda *_args, **_kwargs: {"failure_count": 1, "yielded": None},
    )
    monkeypatch.setattr(
        sync_runtime,
        "_advance_all_watermarks",
        lambda *_args, **_kwargs: pytest.fail("partial US sync advanced global watermark"),
    )

    outcome = sync_runtime._us_daily_incremental(definition)

    assert outcome.status == "partial"
    assert outcome.gap_count == 1
