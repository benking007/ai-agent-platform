#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for the fin-data P0 code-review fixes."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from importlib import reload
from pathlib import Path

import pymysql
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.eastmoney_config import DEFAULT_EM_UT_TOKEN, eastmoney_ut_token
from core.job_errors import (
    JobRateLimitError,
    PermanentJobError,
    RetryableJobError,
    is_retryable_job_error,
)
from jobs import handlers
from jobs.bounded_call import (
    BlockingCallSaturated,
    BlockingCallTimeout,
    BoundedCallRunner,
)
from jobs.job_worker import _retryable
from sync.daily_kline_backfill import RateLimitError as DailyRateLimitError
from sync.us_daily import USFetchError
from sync import us_daily


def test_sync_module_import_does_not_trigger_jobs_registry_cycle():
    proc = subprocess.run(
        [sys.executable, "-c", "from sync import us_daily; print('ok')"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_eastmoney_token_supports_environment_override(monkeypatch):
    monkeypatch.delenv("FIN_DATA_EM_UT_TOKEN", raising=False)
    assert eastmoney_ut_token() == DEFAULT_EM_UT_TOKEN
    monkeypatch.setenv("FIN_DATA_EM_UT_TOKEN", "rotated-public-token")
    assert eastmoney_ut_token() == "rotated-public-token"
    monkeypatch.setenv("FIN_DATA_EM_UT_TOKEN", "  ")
    assert eastmoney_ut_token() == DEFAULT_EM_UT_TOKEN


def test_realtime_services_consume_eastmoney_environment_override(monkeypatch):
    from services import realtime_hsgt_em, realtime_sge_em

    monkeypatch.setenv("FIN_DATA_EM_UT_TOKEN", "runtime-rotated-token")
    try:
        assert reload(realtime_hsgt_em).UT_TOKEN == "runtime-rotated-token"
        assert reload(realtime_sge_em).UT_TOKEN == "runtime-rotated-token"
    finally:
        monkeypatch.delenv("FIN_DATA_EM_UT_TOKEN", raising=False)
        reload(realtime_hsgt_em)
        reload(realtime_sge_em)


def test_bounded_call_returns_and_propagates_errors():
    runner = BoundedCallRunner(1)
    assert runner.call(lambda value: value + 1, 0.1, 2) == 3

    def fail():
        raise ValueError("bad input")

    with pytest.raises(ValueError, match="bad input"):
        runner.call(fail, 0.1)
    assert runner.active == 0


def test_bounded_call_caps_lingering_timeout_threads():
    runner = BoundedCallRunner(2)
    release = threading.Event()

    def block():
        release.wait(2)

    try:
        with pytest.raises(BlockingCallTimeout):
            runner.call(block, 0.01)
        with pytest.raises(BlockingCallTimeout):
            runner.call(block, 0.01)
        assert runner.active == 2
        with pytest.raises(BlockingCallSaturated):
            runner.call(block, 0.01)
        assert runner.active == runner.capacity
    finally:
        release.set()

    deadline = time.monotonic() + 1
    while runner.active and time.monotonic() < deadline:
        time.sleep(0.005)
    assert runner.active == 0
    assert runner.call(lambda: "recovered", 0.1) == "recovered"


def test_bounded_call_releases_slot_when_thread_construction_fails(monkeypatch):
    runner = BoundedCallRunner(1)
    with monkeypatch.context() as scoped:
        scoped.setattr(
            "jobs.bounded_call.threading.Thread",
            lambda **_kwargs: (_ for _ in ()).throw(MemoryError("no thread")),
        )
        with pytest.raises(MemoryError, match="no thread"):
            runner.call(lambda: None, 0.1)
    assert runner.active == 0
    assert runner.call(lambda: "recovered", 0.1) == "recovered"


def test_bounded_call_releases_slot_when_thread_start_fails(monkeypatch):
    runner = BoundedCallRunner(1)

    class BrokenThread:
        def __init__(self, **_kwargs):
            pass

        def start(self):
            raise RuntimeError("start failed")

    with monkeypatch.context() as scoped:
        scoped.setattr("jobs.bounded_call.threading.Thread", BrokenThread)
        with pytest.raises(RuntimeError, match="start failed"):
            runner.call(lambda: None, 0.1)
    assert runner.active == 0
    assert runner.call(lambda: "recovered", 0.1) == "recovered"


class _HttpFailure(RuntimeError):
    def __init__(self, status_code: int):
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}")


class _DbFailure(RuntimeError):
    pass


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (RetryableJobError("temporary"), True),
        (JobRateLimitError("quota"), True),
        (PermanentJobError("invalid"), False),
        (TimeoutError("deadline"), True),
        (ConnectionError("reset"), True),
        (ValueError("参数错误"), False),
        (KeyError("missing"), False),
        (_HttpFailure(429), True),
        (_HttpFailure(503), True),
        (_HttpFailure(403), False),
        (pymysql.err.OperationalError(1040, "Too many connections"), True),
        (_DbFailure(2006, "server gone"), True),
        (_DbFailure(1045, "access denied"), False),
        (DailyRateLimitError("rate limit retries exhausted"), True),
        (USFetchError("transient providers", retryable=True), True),
        (USFetchError("unsupported providers"), False),
        # Localized text alone is intentionally not a retry contract.
        (RuntimeError("频率超限"), False),
    ],
)
def test_retry_classifier_uses_types_and_codes(exc, expected):
    assert is_retryable_job_error(exc) is expected
    assert _retryable(exc) is expected


class _Context:
    max_retry = 0

    def log(self, *_args):
        return None

    def heartbeat(self):
        return None

    def should_yield(self):
        return False


def test_tushare_boundary_normalizes_rate_limit(monkeypatch):
    monkeypatch.setattr(handlers, "pace", lambda _api: 0)
    monkeypatch.setattr(
        handlers,
        "tushare_call",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("频率超限")),
    )
    with pytest.raises(JobRateLimitError):
        handlers._tushare_with_retry(_Context(), "daily")


def test_tushare_boundary_normalizes_permanent_failure(monkeypatch):
    monkeypatch.setattr(handlers, "pace", lambda _api: 0)
    monkeypatch.setattr(
        handlers,
        "tushare_call",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("权限不足")),
    )
    with pytest.raises(PermanentJobError):
        handlers._tushare_with_retry(_Context(), "daily")


def test_tushare_unavailable_without_transient_cause_is_permanent(monkeypatch):
    from clients.tushare_client_pool import TushareSkillUnavailable

    monkeypatch.setattr(handlers, "pace", lambda _api: 0)
    monkeypatch.setattr(
        handlers,
        "tushare_call",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            TushareSkillUnavailable(
                "tushare package not installed; pip install tushare"
            )
        ),
    )
    with pytest.raises(PermanentJobError):
        handlers._tushare_with_retry(_Context(), "daily")


def test_a_share_fetch_preserves_retryable_failure(monkeypatch):
    monkeypatch.setattr(
        handlers,
        "_tushare_with_retry",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            JobRateLimitError("quota")
        ),
    )
    failed: list[str] = []
    with pytest.raises(JobRateLimitError):
        handlers._fetch_symbol_kline(
            _Context(),
            "600519.SH",
            "2026-09-01",
            "2026-09-02",
            failed,
        )
    assert failed == ["600519.SH:quota"]


def test_a_share_auxiliary_fetch_preserves_retryable_failure(monkeypatch):
    def fetch(_ctx, api_name, **_kwargs):
        if api_name == "daily":
            return [{"ts_code": "600519.SH"}]
        raise JobRateLimitError("aux quota")

    monkeypatch.setattr(handlers, "_tushare_with_retry", fetch)
    monkeypatch.setattr(handlers, "_records_issue", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(handlers, "_map_recs", lambda *_args, **_kwargs: [(1,)])

    with pytest.raises(JobRateLimitError, match="aux quota"):
        handlers._a_day_batch(
            _Context(),
            "2026-09-02",
            {"600519": 1},
            True,
            False,
            [],
        )


def test_retryable_report_failure_is_not_aggregated_to_runtime_error():
    with pytest.raises(RetryableJobError, match="2 retryable"):
        handlers._raise_retryable_report_failures(
            {
                "failures": [
                    {"retryable": True},
                    {"retryable": False},
                    {"retryable": True},
                ]
            },
            "shard",
        )
    handlers._raise_retryable_report_failures(
        {"failures": [{"retryable": False}]},
        "shard",
    )


def test_sync_reports_preserve_retryable_failure_metadata():
    from types import SimpleNamespace

    from sync import adj_factor_backfill, tushare_financial_backfill

    adj_report = {"failures": []}
    adj_factor_backfill._record_failure(
        adj_report,
        market="A",
        endpoint="adj_factor",
        key="2026-09-02",
        kind="rate_limit",
        exc=DailyRateLimitError("quota"),
    )
    assert adj_report["failures"][0]["retryable"] is True

    financial_report = {"failures": []}
    tushare_financial_backfill._record_failure(
        financial_report,
        SimpleNamespace(market="A", upstream_code="600519.SH"),
        "fina_indicator",
        "rate_limit",
        JobRateLimitError("quota"),
    )
    assert financial_report["failures"][0]["retryable"] is True


def test_us_provider_retryability_is_derived_from_exception_type():
    with pytest.raises(USFetchError) as permanent:
        us_daily._fetch_in_order(
            "AAPL.US",
            "2026-09-02",
            providers={
                "tushare": lambda *_args: (_ for _ in ()).throw(
                    ValueError("unsupported symbol")
                )
            },
            start_for_source=lambda _source: "2026-09-01",
            log=None,
        )
    assert permanent.value.retryable is False
    assert _retryable(permanent.value) is False

    with pytest.raises(USFetchError) as transient:
        us_daily._fetch_in_order(
            "AAPL.US",
            "2026-09-02",
            providers={
                "tushare": lambda *_args: (_ for _ in ()).throw(
                    TimeoutError("provider timeout")
                )
            },
            start_for_source=lambda _source: "2026-09-01",
            log=None,
        )
    assert transient.value.retryable is True
    assert _retryable(transient.value) is True
