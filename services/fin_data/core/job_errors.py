#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Typed failure taxonomy shared by sync adapters and the job worker."""

from __future__ import annotations

import errno
from typing import Any


class JobExecutionError(RuntimeError):
    """Base class for failures whose retry policy is known."""


class RetryableJobError(JobExecutionError):
    """A transient failure that may succeed on a later attempt."""


class PermanentJobError(JobExecutionError):
    """A deterministic failure that must not be retried automatically."""


class JobRateLimitError(RetryableJobError):
    """An upstream quota or pacing limit was reached."""


_TRANSIENT_ERRNOS = frozenset(
    {
        errno.EAGAIN,
        errno.ECONNABORTED,
        errno.ECONNREFUSED,
        errno.ECONNRESET,
        errno.EHOSTUNREACH,
        errno.ENETDOWN,
        errno.ENETRESET,
        errno.ENETUNREACH,
        errno.ETIMEDOUT,
    }
)
_TRANSIENT_DB_CODES = frozenset({1040, 1205, 1213, 2002, 2003, 2006, 2013})
_TRANSIENT_HTTP_STATUSES = frozenset({408, 425, 429})


def _numeric_code(exc: BaseException) -> int | None:
    args = getattr(exc, "args", ())
    if args and isinstance(args[0], int):
        return args[0]
    return None


def _http_status(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if not isinstance(status, int):
        response: Any = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def is_retryable_job_error(exc: BaseException) -> bool:
    """Classify without depending on localized exception message text."""

    if isinstance(exc, PermanentJobError):
        return False
    if isinstance(exc, RetryableJobError):
        return True
    retryable_hint = getattr(exc, "retryable", None)
    if isinstance(retryable_hint, bool):
        return retryable_hint
    if isinstance(exc, (ValueError, KeyError, PermissionError, NotImplementedError)):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if isinstance(exc, OSError):
        if exc.errno in _TRANSIENT_ERRNOS:
            return True
        code = _numeric_code(exc)
        if code in _TRANSIENT_DB_CODES:
            return True

    status = _http_status(exc)
    if status is not None:
        if status in _TRANSIENT_HTTP_STATUSES or status >= 500:
            return True
        if 400 <= status < 500:
            return False

    code = _numeric_code(exc)
    if code in _TRANSIENT_DB_CODES:
        return True

    cause = exc.__cause__ or exc.__context__
    if cause is not None and cause is not exc:
        return is_retryable_job_error(cause)
    return False
