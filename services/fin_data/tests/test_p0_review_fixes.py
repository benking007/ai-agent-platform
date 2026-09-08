#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Regression tests for the fin-data P0 code-review fixes."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.eastmoney_config import DEFAULT_EM_UT_TOKEN, eastmoney_ut_token
from jobs import handlers
from jobs.bounded_call import (
    BlockingCallSaturated,
    BlockingCallTimeout,
    BoundedCallRunner,
)
from jobs.errors import (
    JobRateLimitError,
    PermanentJobError,
    RetryableJobError,
    is_retryable_job_error,
)
from jobs.job_worker import _retryable


def test_eastmoney_token_supports_environment_override(monkeypatch):
    monkeypatch.delenv("FIN_DATA_EM_UT_TOKEN", raising=False)
    assert eastmoney_ut_token() == DEFAULT_EM_UT_TOKEN
    monkeypatch.setenv("FIN_DATA_EM_UT_TOKEN", "rotated-public-token")
    assert eastmoney_ut_token() == "rotated-public-token"
    monkeypatch.setenv("FIN_DATA_EM_UT_TOKEN", "  ")
    assert eastmoney_ut_token() == DEFAULT_EM_UT_TOKEN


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
        (_DbFailure(2006, "server gone"), True),
        (_DbFailure(1045, "access denied"), False),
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
