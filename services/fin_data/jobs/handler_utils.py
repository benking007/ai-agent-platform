"""Shared helpers for job handler facades and implementation modules."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from core.job_errors import RetryableJobError
from jobs.job_manager import JobContext

YieldExceptionFactory = Callable[[str], Exception]


def cooperative_sleep(
    ctx: JobContext,
    seconds: float,
    yield_exception_factory: YieldExceptionFactory,
) -> None:
    """Sleep in heartbeat-aware chunks and preserve the caller's yield type."""
    remaining = max(0.0, float(seconds))
    while remaining > 0:
        chunk = min(5.0, remaining)
        time.sleep(chunk)
        remaining -= chunk
        ctx.heartbeat()
        status = ctx.should_yield()
        if status:
            raise yield_exception_factory(status)


def _raise_retryable_report_failures(
    report: dict[str, Any], label: str
) -> None:
    """Raise the scheduler's retryable error when a report retains that metadata."""
    retryable_count = sum(
        1
        for failure in report.get("failures") or []
        if failure.get("retryable")
    )
    if retryable_count:
        raise RetryableJobError(
            f"{label} has {retryable_count} retryable failure(s)"
        )
