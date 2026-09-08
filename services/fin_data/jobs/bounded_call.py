#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bounded execution for blocking fallback calls.

Python cannot safely kill a running thread.  A timeout therefore releases the
caller but lets that one daemon thread finish naturally.  The capacity gate is
held until it exits, which prevents repeated timeouts from creating an
unbounded number of lingering threads.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from typing import Any


class BlockingCallTimeout(TimeoutError):
    """A blocking fallback exceeded its caller wait budget."""


class BlockingCallSaturated(TimeoutError):
    """All bounded fallback slots are occupied by unfinished calls."""


def _capacity_from_env() -> int:
    raw = os.getenv("FIN_DATA_FALLBACK_TIMEOUT_THREADS", "4")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 4
    return max(1, min(value, 16))


class BoundedCallRunner:
    """Run blocking callables in at most ``capacity`` daemon threads."""

    def __init__(self, capacity: int) -> None:
        self.capacity = max(1, int(capacity))
        self._slots = threading.BoundedSemaphore(self.capacity)
        self._state_lock = threading.Lock()
        self._active = 0

    @property
    def active(self) -> int:
        with self._state_lock:
            return self._active

    def call(
        self,
        fn: Callable[..., Any],
        timeout_s: float,
        *args: Any,
    ) -> Any:
        timeout = max(0.001, float(timeout_s))
        label = getattr(fn, "__name__", fn.__class__.__name__)
        if not self._slots.acquire(blocking=False):
            raise BlockingCallSaturated(
                f"{label} timeout capacity exhausted ({self.capacity})"
            )

        done = threading.Event()
        box: dict[str, Any] = {}
        with self._state_lock:
            self._active += 1

        def _run() -> None:
            try:
                box["ok"] = fn(*args)
            except BaseException as exc:  # propagate on the caller thread
                box["err"] = exc
            finally:
                with self._state_lock:
                    self._active -= 1
                self._slots.release()
                done.set()

        try:
            thread = threading.Thread(
                target=_run,
                name="fin-job-timeout",
                daemon=True,
            )
            thread.start()
        except BaseException:
            with self._state_lock:
                self._active -= 1
            self._slots.release()
            raise

        if not done.wait(timeout):
            raise BlockingCallTimeout(f"{label} timeout {timeout:g}s")
        if "err" in box:
            raise box["err"]
        return box.get("ok")


fallback_call_runner = BoundedCallRunner(_capacity_from_env())


def call_with_timeout(
    fn: Callable[..., Any],
    timeout_s: float,
    *args: Any,
) -> Any:
    return fallback_call_runner.call(fn, timeout_s, *args)
