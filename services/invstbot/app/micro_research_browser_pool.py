"""Admission control and health for the micro-research browser workers.

Every self test, business acceptance, screenshot capture and web read spawns a
disposable Chromium. Without a bound, a burst of generations launches one
browser per check and the host runs out of memory long before the model budget
is spent. The pool caps concurrent browsers per process, queues a bounded
number of waiters, and opens a circuit after consecutive launch failures so a
broken browser runtime fails runs fast and retryably instead of burning repair
rounds on errors the generated app cannot fix.
"""
from __future__ import annotations

import asyncio
import collections
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Callable

PINNED_PLAYWRIGHT_VERSION = "1.58.0"
POOL_EXHAUSTED = "browser_pool_exhausted"
CIRCUIT_OPEN = "browser_unavailable"
POOL_ERRORS = frozenset({POOL_EXHAUSTED, CIRCUIT_OPEN})


class BrowserPoolError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        return default
    return max(low, min(high, value))


def is_launch_failure(result: Any) -> bool:
    """True only for failures of the browser runtime itself, never the page."""
    if not isinstance(result, dict) or result.get("ok") is not False:
        return False
    for error in result.get("errors") or []:
        error = str(error)
        if (error.startswith("browser_runner_unavailable") or error.endswith(":BrowserLaunchError")
                or error.startswith("qa_unavailable")):
            return True
    return False


def pool_failure(*results: Any) -> str | None:
    for result in results:
        if isinstance(result, dict):
            for error in result.get("errors") or []:
                if error in POOL_ERRORS:
                    return error
    return None


def playwright_version_status() -> dict:
    try:
        from importlib.metadata import PackageNotFoundError, version
        installed = version("playwright")
    except PackageNotFoundError:
        return {"ok": False, "reason": "playwright_not_installed", "pinned": PINNED_PLAYWRIGHT_VERSION}
    except Exception:
        return {"ok": False, "reason": "playwright_version_unknown", "pinned": PINNED_PLAYWRIGHT_VERSION}
    if installed != PINNED_PLAYWRIGHT_VERSION:
        return {"ok": False, "reason": "playwright_version_mismatch", "installed": installed,
                "pinned": PINNED_PLAYWRIGHT_VERSION}
    return {"ok": True, "installed": installed, "pinned": PINNED_PLAYWRIGHT_VERSION}


class BrowserPool:
    def __init__(self, *, slots: int | None = None, queue_limit: int | None = None,
                 wait_seconds: float | None = None, failure_threshold: int = 3,
                 cooldown_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self._configured = (slots, queue_limit, wait_seconds)
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self.reset()

    def reset(self) -> None:
        slots, queue_limit, wait_seconds = self._configured
        self.slots = slots if slots is not None else _env_int("MYBOT_MICRO_BROWSER_SLOTS", 2, 1, 16)
        self.queue_limit = (queue_limit if queue_limit is not None
                            else _env_int("MYBOT_MICRO_BROWSER_QUEUE", 8, 0, 200))
        self.wait_seconds = (wait_seconds if wait_seconds is not None
                             else float(_env_int("MYBOT_MICRO_BROWSER_WAIT_SECONDS", 45, 1, 600)))
        self.in_use = 0
        self._waiters: collections.deque[asyncio.Future] = collections.deque()
        self.consecutive_failures = 0
        self.open_until = 0.0
        self.counters = {"leases": 0, "rejected_queue_full": 0, "rejected_wait_timeout": 0,
                         "rejected_circuit_open": 0, "launch_failures": 0, "circuit_opened": 0}
        self._wait_ms: collections.deque[float] = collections.deque(maxlen=200)
        self._hold_ms: collections.deque[float] = collections.deque(maxlen=200)

    def circuit_open(self) -> bool:
        return self._clock() < self.open_until

    def _wake_next(self) -> None:
        while self._waiters:
            waiter = self._waiters.popleft()
            if not waiter.done():
                waiter.set_result(None)
                return

    async def _acquire(self) -> None:
        if self.in_use < self.slots and not self._waiters:
            self.in_use += 1
            return
        if len(self._waiters) >= self.queue_limit:
            self.counters["rejected_queue_full"] += 1
            raise BrowserPoolError(POOL_EXHAUSTED)
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.append(waiter)
        try:
            await asyncio.wait_for(asyncio.shield(waiter), self.wait_seconds)
        except BaseException as exc:
            if waiter.done() and not waiter.cancelled():
                # Handed a slot at the deadline or on cancel; pass it on rather than leak it.
                self._release()
            else:
                waiter.cancel()
            if isinstance(exc, asyncio.TimeoutError):
                self.counters["rejected_wait_timeout"] += 1
                raise BrowserPoolError(POOL_EXHAUSTED) from None
            raise
        finally:
            try:
                self._waiters.remove(waiter)
            except ValueError:
                pass
        # A woken waiter inherits the releasing lease's slot; in_use is unchanged.

    def _release(self) -> None:
        if any(not waiter.done() for waiter in self._waiters):
            self._wake_next()
        else:
            self.in_use = max(0, self.in_use - 1)

    @asynccontextmanager
    async def lease(self):
        if self.circuit_open():
            self.counters["rejected_circuit_open"] += 1
            raise BrowserPoolError(CIRCUIT_OPEN)
        queued_at = self._clock()
        await self._acquire()
        acquired_at = self._clock()
        self._wait_ms.append((acquired_at - queued_at) * 1000)
        self.counters["leases"] += 1
        try:
            yield
        finally:
            self._hold_ms.append((self._clock() - acquired_at) * 1000)
            self._release()

    def record(self, result: Any) -> None:
        if is_launch_failure(result):
            self.counters["launch_failures"] += 1
            self.consecutive_failures += 1
            if self.consecutive_failures >= self.failure_threshold:
                if not self.circuit_open():
                    self.counters["circuit_opened"] += 1
                self.open_until = self._clock() + self.cooldown_seconds
        else:
            self.consecutive_failures = 0
            self.open_until = 0.0

    def snapshot(self) -> dict:
        def summary(values):
            ordered = sorted(values)
            if not ordered:
                return {"p50": None, "p95": None, "max": None}
            pick = lambda q: round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 1)
            return {"p50": pick(0.5), "p95": pick(0.95), "max": round(ordered[-1], 1)}

        circuit = "open" if self.circuit_open() else (
            "half_open" if self.consecutive_failures >= self.failure_threshold else "closed")
        return {"slots": self.slots, "in_use": self.in_use,
                "waiting": sum(not waiter.done() for waiter in self._waiters),
                "queue_limit": self.queue_limit, "wait_seconds": self.wait_seconds,
                "circuit": circuit, "consecutive_failures": self.consecutive_failures,
                **self.counters, "wait_ms": summary(self._wait_ms), "hold_ms": summary(self._hold_ms)}


POOL = BrowserPool()


def browser_health() -> dict:
    from .micro_research_validation import browser_preflight

    preflight = browser_preflight()
    version = playwright_version_status()
    pool = POOL.snapshot()
    return {"ok": bool(preflight.get("ok")) and version["ok"] and pool["circuit"] != "open",
            "preflight": preflight, "playwright": version, "pool": pool}
