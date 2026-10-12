from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from typing import Any, Self
from unittest.mock import Mock

import pytest

from core.db_connection import _SQLiteConnectionWrapper
from jobs import sync_integrity, sync_runtime
from jobs.sync_definitions import SYNC_DEFINITIONS, validate_definition
from jobs.sync_integrity import (
    check_dataset_day,
    resolve_check_date,
    us_daily_equity_max_gap,
)


def test_all_versioned_definitions_validate_and_start_disabled() -> None:
    assert len(SYNC_DEFINITIONS) >= 15
    assert all(item.version >= 1 for item in SYNC_DEFINITIONS)
    assert all(validate_definition(item) == [] for item in SYNC_DEFINITIONS)
    by_key = {item.key: item for item in SYNC_DEFINITIONS}
    assert by_key["a_eod_bundle"].cron_expr == "5 21 * * 0-4"
    assert by_key["hk_daily"].cron_expr == "20 20 * * 0-4"
    assert by_key["us_daily"].cron_expr == "0 10 * * 1-5"
    assert by_key["us_daily"].version == 2
    assert by_key["us_daily"].retry_policy["delay_seconds"] == 3600
    assert by_key["us_daily"].retry_policy["max_attempts"] == 7
    assert "upstream_empty" in by_key["us_daily"].retry_policy["retryable"]
    assert "upstream_empty" not in by_key["hk_daily"].retry_policy["retryable"]
    assert by_key["event_us_basic"].cron_expr == "0 6 * * 1-5"
    assert by_key["event_us_etf"].cron_expr == "20 6 * * 1-5"
    assert by_key["us_daily"].params["readiness"] == "ready"
    assert by_key["us_daily"].params["adapter"] == "us_daily_incremental"
    assert by_key["us_daily"].params["api"] == ["tushare.us_daily"]
    assert by_key["us_daily"].params["mode"] == "per_trade_date_paged"
    assert by_key["us_daily"].rate_limit["per_minute"] == 60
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
          list_date TEXT, delist_date TEXT,
          instrument_type TEXT, governance_flag TEXT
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
          (1,'600000.SH','SH',0,'EQUITY','L','1999-01-01',NULL,NULL,NULL),
          (2,'000001.SZ','SZ',0,'EQUITY','L','1991-01-01',NULL,NULL,NULL),
          (3,'510300.SH','SH',0,'ETF','L','2012-01-01',NULL,NULL,NULL);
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
        cur.execute("INSERT INTO core_trade_calendar VALUES ('SH','2099-12-31',1)")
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
    # 其它 legacy crawl 的 *_fetched 仍按原样相加，written 不计入。
    assert (
        sync_runtime._fetched_count(
            {
                "basic_fetched": 10,
                "daily_fetched": 3,
                "basic_written": 10,
                "master": {"deleted": 0},
            }
        )
        == 13
    )
    assert (
        sync_runtime._fetched_count(
            {
                "shibor_fetched": 1,
                "lpr_fetched": 2,
                "yc_fetched": 0,
                "shibor_written": 1,
            }
        )
        == 3
    )
    assert (
        sync_runtime._fetched_count(
            {"daily_fetched": 4, "top10_fetched": 5, "daily_written": 4}
        )
        == 9
    )


def test_us_etf_catalog_without_fetched_is_upstream_empty() -> None:
    """2026-10-02 event_us_etf：表已写入，但摘要只有 qualified / etf_written。"""
    produced = {
        "ok": True,
        "status": "complete",
        "qualified": 5756,
        "etf_written": 5756,
        "deleted": 0,
        "master": {"deleted": 0, "inserted": 1},
    }
    assert sync_runtime._fetched_count(produced) == 0
    counted = {**produced, "fetched": produced["qualified"]}
    # fetched 与 qualified / etf_written 同时存在时只计 fetched，避免翻倍。
    assert sync_runtime._fetched_count(counted) == 5756


def test_hk_etf_catalog_without_fetched_is_upstream_empty() -> None:
    """2026-10-02 event_hk_etf_index：hk_etf_basic 已写入，但摘要只有 qualified / etf_written。"""
    produced = {
        "ok": True,
        "mode": "hkex-list",
        "status": "complete",
        "qualified": 452,
        "etf_written": 452,
        "deleted": 0,
        "master": {"deleted": 0, "inserted": 1},
    }
    assert sync_runtime._fetched_count(produced) == 0
    counted = {**produced, "fetched": produced["qualified"]}
    # fetched 与 qualified / etf_written 同时存在时只计 fetched，避免翻倍。
    assert sync_runtime._fetched_count(counted) == 452


def test_legacy_crawl_records_hk_etf_fetched_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "ok": True,
        "mode": "hkex-list",
        "status": "complete",
        "fetched": 452,
        "qualified": 452,
        "etf_written": 452,
        "deleted": 0,
    }
    definition = {
        "dataset": "hk_etf_basic",
        "market": "HK",
        "source_policy": {"primary": "existing_crawl"},
        "params": {
            "source_id": "hk_etf_index",
            "completion_probes": [
                {"table": "hk_etf_basic", "date_column": "cached_at"}
            ],
        },
    }

    def _completed(stdout: str) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=stdout + "\n", stderr="")

    monkeypatch.setattr(
        sync_runtime.subprocess,
        "run",
        lambda *_args, **_kwargs: _completed(
            '{"ok": true}\n' + json.dumps(payload)
        ),
    )
    monkeypatch.setattr(
        sync_runtime,
        "_completion_probes",
        lambda _specs: [
            {
                "table": "hk_etf_basic",
                "date_column": "cached_at",
                "max_date": "2026-10-02 16:45:00",
            }
        ],
    )
    monkeypatch.setattr(
        sync_runtime,
        "_advance_event_watermark",
        lambda *_args, **_kwargs: "hk_etf_basic:HK:ALL:existing_crawl",
    )
    outcome = sync_runtime._legacy_crawl(definition)
    assert outcome.status == "success"
    assert outcome.summary is not None
    assert outcome.summary["fetched"] == 452
    assert outcome.summary["source_id"] == "hk_etf_index"

    monkeypatch.setattr(
        sync_runtime.subprocess,
        "run",
        lambda *_args, **_kwargs: _completed(
            json.dumps({"ok": True, "mode": "hkex-list", "qualified": 452, "etf_written": 452})
        ),
    )
    with pytest.raises(RuntimeError, match="upstream empty crawl payload source=hk_etf_index"):
        sync_runtime._legacy_crawl(definition)


def test_legacy_crawl_records_us_etf_fetched_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {
        "ok": True,
        "status": "complete",
        "fetched": 5756,
        "qualified": 5756,
        "etf_written": 5756,
        "deleted": 0,
    }
    definition = {
        "dataset": "us_etf_basic",
        "market": "US",
        "source_policy": {"primary": "existing_crawl"},
        "params": {
            "source_id": "us_etf",
            "completion_probes": [
                {"table": "us_etf_basic", "date_column": "cached_at"}
            ],
        },
    }

    def _completed(stdout: str) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=stdout + "\n", stderr="")

    monkeypatch.setattr(
        sync_runtime.subprocess,
        "run",
        lambda *_args, **_kwargs: _completed(
            '{"ok": true}\n' + json.dumps(payload)
        ),
    )
    monkeypatch.setattr(
        sync_runtime,
        "_completion_probes",
        lambda _specs: [
            {
                "table": "us_etf_basic",
                "date_column": "cached_at",
                "max_date": "2026-10-02 06:20:00",
            }
        ],
    )
    monkeypatch.setattr(
        sync_runtime,
        "_advance_event_watermark",
        lambda *_args, **_kwargs: "us_etf_basic:US:ALL:existing_crawl",
    )
    outcome = sync_runtime._legacy_crawl(definition)
    assert outcome.status == "success"
    assert outcome.summary is not None
    assert outcome.summary["fetched"] == 5756
    assert outcome.summary["source_id"] == "us_etf"

    monkeypatch.setattr(
        sync_runtime.subprocess,
        "run",
        lambda *_args, **_kwargs: _completed(
            json.dumps({"ok": True, "qualified": 5756, "etf_written": 5756})
        ),
    )
    with pytest.raises(RuntimeError, match="upstream empty crawl payload source=us_etf"):
        sync_runtime._legacy_crawl(definition)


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


@pytest.fixture
def us_paged_runtime(monkeypatch: pytest.MonkeyPatch) -> tuple[dict, Mock, Mock, Mock]:
    from data_mirror import _cron

    definition = {"definition_key": "us_daily", "dataset": "us_daily", "market": "US"}
    monkeypatch.setattr(sync_runtime, "get_connection", Mock)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        lambda *_args, **_kwargs: {"status": "READY", "trade_date": "2026-09-29"},
    )
    pull = Mock(
        return_value={
            "rows_received": 17913,
            "mirror_written": 17913,
            "canonical_status": "ok",
            "status": "ok",
            "page_rows": [8000, 8000, 1913],
        }
    )
    integrity = Mock(return_value={"status": "PASS", "gap_count": 0})
    advance = Mock(return_value=["us_daily::US::ALL::tushare"])
    # Full-market pull is larger than the listed-equity universe the gate uses.
    equity_expected = Mock(return_value=10379)
    monkeypatch.setattr(_cron, "pull_one_day_detailed", pull)
    monkeypatch.setattr(sync_runtime, "check_many", integrity)
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    monkeypatch.setattr(
        sync_runtime, "count_us_daily_listed_equity_expected", equity_expected
    )
    monkeypatch.setattr(sync_runtime, "_repair_us_daily_lookback", lambda *_a, **_k: [])
    monkeypatch.setattr(
        sync_runtime,
        "assess_us_daily_coverage",
        lambda *_a, **_k: {"status": "PASS", "gap_count": 0, "upstream_short": False},
    )
    return definition, pull, integrity, advance


def test_us_daily_incremental_uses_paged_pull_and_advances_after_integrity(
    us_paged_runtime: tuple[dict, Mock, Mock, Mock],
) -> None:
    definition, pull, integrity, advance = us_paged_runtime
    calls = Mock()
    calls.attach_mock(pull, "pull")
    calls.attach_mock(integrity, "integrity")
    calls.attach_mock(advance, "advance")

    outcome = sync_runtime._us_daily_incremental(definition)

    assert outcome.status == "success"
    pull.assert_called_once_with("us_daily", "20260929", page_size=8000)
    integrity.assert_called_once_with(
        ["us_daily"],
        "US",
        trade_date="2026-09-29",
        expected_rows=10379,
        max_gap=us_daily_equity_max_gap(10379, floor=sync_runtime.CLOSED_LOOP_MAX_GAP),
    )
    advance.assert_called_once_with(definition, "2026-09-29")
    assert [call[0] for call in calls.mock_calls] == ["pull", "integrity", "advance"]
    assert outcome.summary is not None
    assert outcome.summary["report"] == pull.return_value
    assert outcome.summary["watermarks_advanced"] == ["us_daily::US::ALL::tushare"]


@pytest.mark.parametrize(
    ("report", "message"),
    [
        ({"rows_received": 0, "status": "ok"}, "upstream empty"),
        ({"rows_received": 0, "status": "fail:TimeoutError"}, "upstream failure"),
        ({"rows_received": 8000, "status": "fail:RuntimeError"}, "upstream failure"),
    ],
)
def test_us_daily_incremental_failure_never_advances_global_watermark(
    us_paged_runtime: tuple[dict, Mock, Mock, Mock],
    report: dict,
    message: str,
) -> None:
    definition, pull, integrity, advance = us_paged_runtime
    pull.return_value = report
    with pytest.raises(RuntimeError, match=message):
        sync_runtime._us_daily_incremental(definition)
    integrity.assert_not_called()
    advance.assert_not_called()


def test_us_daily_upstream_empty_is_delayed_retry_and_does_not_advance(
    us_paged_runtime: tuple[dict, Mock, Mock, Mock],
) -> None:
    from core.job_errors import is_retryable_job_error

    definition, pull, integrity, advance = us_paged_runtime
    definition["retry_policy"] = {"delay_seconds": 3600, "max_attempts": 3}
    pull.return_value = {"rows_received": 0, "status": "ok"}
    with pytest.raises(
        sync_runtime.UpstreamEmptyRetry, match="upstream empty"
    ) as caught:
        sync_runtime._us_daily_incremental(definition)
    assert caught.value.retry_after_seconds == 3600
    assert sync_runtime.classify_failure(caught.value) == "upstream_empty"
    assert is_retryable_job_error(caught.value) is True
    integrity.assert_not_called()
    advance.assert_not_called()


def test_us_daily_missing_calendar_is_not_an_empty_retry(
    us_paged_runtime: tuple[dict, Mock, Mock, Mock],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.job_errors import is_retryable_job_error

    definition, pull, integrity, advance = us_paged_runtime
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        lambda *_args, **_kwargs: {
            "status": "SKIP",
            "trade_date": None,
            "reason": "no_open_day_in_core_trade_calendar",
        },
    )
    with pytest.raises(ValueError, match="authoritative calendar"):
        sync_runtime._us_daily_incremental(definition)
    pull.assert_not_called()
    integrity.assert_not_called()
    advance.assert_not_called()
    assert (
        is_retryable_job_error(ValueError("authoritative calendar unavailable"))
        is False
    )


def test_plain_upstream_empty_runtime_error_is_not_retried() -> None:
    from core.job_errors import is_retryable_job_error

    exc = RuntimeError("upstream empty source=hk_daily trade_date=2026-10-02")
    assert sync_runtime.classify_failure(exc) == "upstream_empty"
    assert is_retryable_job_error(exc) is False


def test_pending_retry_not_before_blocks_until_stamp() -> None:
    from datetime import datetime, timedelta, timezone

    from jobs.job_manager import pending_retry_ready

    beijing = timezone(timedelta(hours=8))
    job = {"params": {"retry_not_before": "2026-10-06 11:00:00"}}
    before = datetime(2026, 10, 6, 10, 59, 59, tzinfo=beijing)
    ready = datetime(2026, 10, 6, 11, 0, tzinfo=beijing)
    assert pending_retry_ready(job, before) is False
    assert pending_retry_ready(job, ready) is True
    assert pending_retry_ready({"params": {}}, ready) is True
    assert pending_retry_ready({"params": {"retry_not_before": "not-a-time"}}) is True


def test_worker_requeues_us_daily_empty_with_delay_until_max_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from jobs import job_worker
    from jobs.sync_runtime import UpstreamEmptyRetry

    calls: dict[str, list] = {"requeue": [], "failed": []}

    def get_job(job_id: int) -> dict:
        return {
            "id": job_id,
            "status": "running",
            "retry_count": calls.get("retry_count", 0),
            "max_retry": 3,
            "params": {"handler": "versioned_sync"},
        }

    monkeypatch.setattr(job_worker, "get_job", get_job)
    monkeypatch.setattr(sync_runtime, "record_worker_failure", lambda *_a, **_k: None)
    monkeypatch.setattr(job_worker, "append_log", lambda *_a, **_k: None)

    def requeue(job_id: int, error: str, *, delay_seconds: int | None = None) -> dict:
        calls["requeue"].append((job_id, delay_seconds, error))
        return {"id": job_id, "status": "pending"}

    monkeypatch.setattr(job_worker, "requeue_for_retry", requeue)
    monkeypatch.setattr(
        job_worker,
        "mark_failed",
        lambda job_id, error: calls["failed"].append((job_id, error)),
    )

    job_worker._handle_failure(
        7, UpstreamEmptyRetry("upstream empty", retry_after_seconds=3600)
    )
    assert calls["requeue"] == [(7, 3600, "UpstreamEmptyRetry: upstream empty")]
    assert calls["failed"] == []

    calls["retry_count"] = 3
    job_worker._handle_failure(
        7, UpstreamEmptyRetry("upstream empty", retry_after_seconds=3600)
    )
    assert len(calls["requeue"]) == 1
    assert calls["failed"] and calls["failed"][0][0] == 7


def test_worker_does_not_delay_unrelated_retryable_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.job_errors import RetryableJobError
    from jobs import job_worker

    monkeypatch.setattr(
        job_worker,
        "get_job",
        lambda job_id: {
            "id": job_id,
            "status": "running",
            "retry_count": 0,
            "max_retry": 3,
            "params": {},
        },
    )
    monkeypatch.setattr(job_worker, "append_log", lambda *_a, **_k: None)
    seen: list[int | None] = []
    monkeypatch.setattr(
        job_worker,
        "requeue_for_retry",
        lambda job_id, error, *, delay_seconds=None: (
            seen.append(delay_seconds) or {"id": job_id}
        ),
    )
    monkeypatch.setattr(job_worker, "mark_failed", lambda *_a, **_k: None)
    job_worker._handle_failure(1, RetryableJobError("rate limit"))
    assert seen == [None]


@pytest.mark.parametrize("status,gaps", [("FAIL", 51), ("SKIP", 0)])
def test_us_daily_incremental_integrity_gate_blocks_watermarks(
    us_paged_runtime: tuple[dict, Mock, Mock, Mock],
    status: str,
    gaps: int,
) -> None:
    definition, _pull, integrity, advance = us_paged_runtime
    integrity.return_value = {"status": status, "gap_count": gaps}
    outcome = sync_runtime._us_daily_incremental(definition)
    assert outcome.status == "partial"
    assert outcome.gap_count == gaps
    advance.assert_not_called()


@pytest.mark.parametrize("dataset", ["a_daily", "a_daily_basic", "adj_factor"])
def test_none_expected_rows_preserves_a_share_integrity(dataset: str) -> None:
    conn = _integrity_connection()
    try:
        original = check_dataset_day(dataset, "A", connection=conn)
        explicit = check_dataset_day(
            dataset, "A", connection=conn, expected_rows=None, max_gap=50
        )
    finally:
        conn.close()
    assert explicit == original
    assert explicit["status"] == "FAIL"
    assert explicit["gap_count"] > 0


def _closed_loop_connection(market: str) -> _SQLiteConnectionWrapper:
    conn = _integrity_connection()
    cur = conn.cursor()
    cur.execute("INSERT INTO core_trade_calendar VALUES (%s,'2026-09-29',1)", (market,))
    # A delisted equity counts; suspended/missing equities do not define expectations.
    cur.execute(
        "INSERT INTO core_instruments VALUES "
        "(4,'VALID',%s,0,'EQUITY','D','2020-01-01','2026-01-01',NULL,NULL),"
        "(5,'SUSPENDED',%s,0,'EQUITY','L',NULL,NULL,NULL,NULL),"
        "(6,'FUND',%s,0,'ETF','L',NULL,NULL,NULL,NULL),"
        "(7,'INDEX',%s,1,'EQUITY','L',NULL,NULL,NULL,NULL)",
        (market,) * 4,
    )
    cur.execute(
        "INSERT INTO market_daily_kline VALUES "
        "(2,4,'2026-09-29'),(3,4,'2026-09-29'),"
        "(4,6,'2026-09-29'),(5,7,'2026-09-29'),"
        "(6,1,'2026-09-29'),(7,5,'2026-09-28')"
    )
    conn.commit()
    return conn


@pytest.mark.parametrize("market", ["US", "HK"])
@pytest.mark.parametrize(
    "expected,gap,status",
    [
        (0, 0, "PASS"),
        (1, 0, "PASS"),
        (11, 10, "PASS"),
        (51, 50, "PASS"),
        (52, 51, "FAIL"),
    ],
)
def test_closed_loop_integrity_and_runtime_watermarks(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    market: str,
    expected: int,
    gap: int,
    status: str,
) -> None:
    from data_mirror import _cron

    dataset = f"{market.lower()}_daily"
    monkeypatch.setattr(
        sync_integrity, "get_connection", lambda: _closed_loop_connection(market)
    )
    result = sync_integrity.check_many(
        [dataset], market, trade_date="2026-09-29", expected_rows=expected, max_gap=50
    )
    assert result["status"] == status
    assert result["gap_count"] == gap
    detail = result["checks"][0]
    assert detail["actual_count"] == 1
    assert detail["expected_rows"] == expected
    assert detail["max_gap"] == 50
    assert detail["gap_sample"] == []
    if gap:
        assert detail["reason"] == "upstream_closed_loop_gap"
        assert any(
            r.levelname == "WARNING" and "upstream_closed_loop_gap" in r.message
            for r in caplog.records
        )
    else:
        assert not caplog.records
    if market == "HK":
        # 港股水位改走上市覆盖率，不再用 max_gap=50 的上游行数闭环。
        return

    monkeypatch.setattr(sync_runtime, "get_connection", Mock)
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        Mock(return_value={"status": "READY", "trade_date": "2026-09-29"}),
    )
    monkeypatch.setattr(sync_runtime, "_repair_us_daily_lookback", lambda *_a, **_k: [])
    monkeypatch.setattr(
        sync_runtime,
        "assess_us_daily_coverage",
        lambda *_a, **_k: {"status": "PASS", "gap_count": 0, "upstream_short": False},
    )
    monkeypatch.setattr(
        _cron,
        "pull_one_day_detailed",
        Mock(
            return_value={
                "rows_received": expected,
                "status": "ok",
                "canonical_status": "ok",
            }
        ),
    )
    advance = Mock(return_value=[f"{dataset}::{market}::ALL::tushare"])
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    monkeypatch.setattr(
        sync_runtime,
        "count_us_daily_listed_equity_expected",
        lambda _conn, _day: expected,
    )
    definition = {
        "definition_key": dataset,
        "dataset": dataset,
        "market": market,
        "params": {"sources": [dataset]},
    }
    handler = (
        sync_runtime._us_daily_incremental
        if market == "US"
        else sync_runtime._legacy_mirror_refresh
    )
    if expected == 0:
        with pytest.raises(RuntimeError, match="upstream empty"):
            handler(definition)
        advance.assert_not_called()
        return
    outcome = handler(definition)
    assert outcome.summary["integrity"] == result
    if status == "PASS":
        assert outcome.status == "success"
        # Tolerated gaps live in summary, not the scheduler's blocking gap_count.
        assert outcome.gap_count == 0
        advance.assert_called_once_with(definition, "2026-09-29")
    else:
        assert outcome.status == "partial"
        assert outcome.gap_count == gap
        advance.assert_not_called()


@pytest.mark.parametrize("market", ["US"])
@pytest.mark.parametrize(
    "canonical_report,expected,actual,status",
    [
        pytest.param({}, 100, 0, "FAIL", id="missing"),
        pytest.param({"canonical_status": None}, 100, 0, "FAIL", id="none"),
        pytest.param({"canonical_status": "failed"}, 100, 0, "FAIL", id="failed"),
        pytest.param(
            {"canonical_status": "not_attempted"}, 100, 0, "FAIL", id="not-attempted"
        ),
        pytest.param(
            {"canonical_status": "partial"}, 51, 1, "PASS", id="partial-gap-50"
        ),
        pytest.param(
            {"canonical_status": "partial"}, 52, 1, "FAIL", id="partial-gap-51"
        ),
        pytest.param({"canonical_status": "ok"}, 1, 1, "PASS", id="ok"),
    ],
)
def test_canonical_status_defers_to_integrity_before_advancing_watermarks(
    monkeypatch: pytest.MonkeyPatch,
    market: str,
    canonical_report: dict,
    expected: int,
    actual: int,
    status: str,
) -> None:
    from data_mirror import _cron

    def canonical_connection() -> _SQLiteConnectionWrapper:
        conn = _closed_loop_connection(market)
        if actual == 0:
            conn.cursor().execute("DELETE FROM market_daily_kline")
            conn.commit()
        return conn

    canonical_status = canonical_report.get("canonical_status")
    pull_status = (
        "ok" if canonical_status == "ok" else f"mirror_ok:canonical_{canonical_status}"
    )
    dataset = f"{market.lower()}_daily"
    definition = {
        "definition_key": dataset,
        "dataset": dataset,
        "market": market,
        "params": {"sources": [dataset]},
    }
    monkeypatch.setattr(sync_integrity, "get_connection", canonical_connection)
    monkeypatch.setattr(sync_runtime, "get_connection", Mock)
    monkeypatch.setattr(sync_runtime, "_repair_us_daily_lookback", lambda *_a, **_k: [])
    monkeypatch.setattr(
        sync_runtime,
        "assess_us_daily_coverage",
        lambda *_a, **_k: {"status": "PASS", "gap_count": 0, "upstream_short": False},
    )
    monkeypatch.setattr(
        sync_runtime,
        "resolve_check_date",
        Mock(return_value={"status": "READY", "trade_date": "2026-09-29"}),
    )
    monkeypatch.setattr(
        _cron,
        "pull_one_day_detailed",
        Mock(
            return_value={
                "rows_received": expected,
                "status": pull_status,
                **canonical_report,
            }
        ),
    )
    integrity = Mock(wraps=sync_integrity.check_many)
    advance = Mock(return_value=[f"{dataset}::{market}::ALL::tushare"])
    calls = Mock()
    calls.attach_mock(integrity, "integrity")
    calls.attach_mock(advance, "advance")
    monkeypatch.setattr(sync_runtime, "check_many", integrity)
    monkeypatch.setattr(sync_runtime, "_advance_all_watermarks", advance)
    monkeypatch.setattr(
        sync_runtime,
        "count_us_daily_listed_equity_expected",
        lambda _conn, _day: expected,
    )
    handler = (
        sync_runtime._us_daily_incremental
        if market == "US"
        else sync_runtime._legacy_mirror_refresh
    )

    outcome = handler(definition)

    integrity.assert_called_once_with(
        [dataset], market, trade_date="2026-09-29", expected_rows=expected, max_gap=50
    )
    assert outcome.summary is not None
    result = outcome.summary["integrity"]
    assert result["status"] == status
    assert result["gap_count"] == expected - actual
    assert result["checks"][0]["actual_count"] == actual
    if status == "PASS":
        assert outcome.status == "success"
        assert outcome.gap_count == 0
        advance.assert_called_once_with(definition, "2026-09-29")
        assert outcome.summary["watermarks_advanced"] == advance.return_value
        assert [call[0] for call in calls.mock_calls] == ["integrity", "advance"]
    else:
        assert outcome.status == "partial"
        assert outcome.gap_count == expected - actual
        assert "watermarks_advanced" not in outcome.summary
        advance.assert_not_called()
