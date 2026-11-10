#!/usr/bin/env python3
"""Host-wide, no-burst Tushare limiter with adaptive 429 backoff.

The state file and its advisory lock are shared by every fin-data process on the
host.  This keeps worker and token-pool traffic inside one aggregate budget
without requiring a schema migration.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_GLOBAL_RATE_PER_MIN = 100.0
# Every process that calls Tushare must share this file. Not under /tmp: a unit
# with PrivateTmp=true (financial-collection.service) sees a different /tmp and
# would get its own quota. Production sets FIN_DATA_TUSHARE_LIMITER_STATE explicitly.
DEFAULT_STATE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "tushare-global-rate.json"
)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


class GlobalAdaptiveLimiter:
    """Reserve strictly spaced slots across processes and adapt after 429s."""

    def __init__(
        self,
        rate_per_min: float = DEFAULT_GLOBAL_RATE_PER_MIN,
        *,
        state_path: str | os.PathLike[str] | None = None,
        baseline_rate_per_min: float = DEFAULT_GLOBAL_RATE_PER_MIN,
        recovery_after_s: float | None = None,
        backoff_base_s: float | None = None,
        backoff_max_s: float | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        for name, value in (
            ("rate_per_min", rate_per_min),
            ("baseline_rate_per_min", baseline_rate_per_min),
        ):
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a finite positive number")
        self.rate_per_min = float(rate_per_min)
        self.baseline_rate_per_min = float(baseline_rate_per_min)
        self.state_path = Path(
            state_path
            or os.environ.get("FIN_DATA_TUSHARE_LIMITER_STATE", DEFAULT_STATE_PATH)
        )
        self.lock_path = self.state_path.with_suffix(self.state_path.suffix + ".lock")
        self.recovery_after_s = float(
            recovery_after_s
            if recovery_after_s is not None
            else _env_float("FIN_DATA_TUSHARE_RATE_RECOVERY_SECONDS", 1800.0)
        )
        self.backoff_base_s = float(
            backoff_base_s
            if backoff_base_s is not None
            else _env_float("FIN_DATA_TUSHARE_BACKOFF_BASE", 60.0)
        )
        self.backoff_max_s = float(
            backoff_max_s
            if backoff_max_s is not None
            else _env_float("FIN_DATA_TUSHARE_BACKOFF_MAX", 480.0)
        )
        self._clock = clock
        self._sleep = sleep
        self._events: list[dict[str, Any]] = []
        self._events_lock = threading.Lock()

    def _default_state(self) -> dict[str, Any]:
        return {
            "version": 1,
            "baseline_rate_per_min": self.baseline_rate_per_min,
            "current_rate_per_min": self.baseline_rate_per_min,
            "next_at": 0.0,
            "recover_at": 0.0,
            "rate_limit_count": 0,
            "updated_at": 0.0,
        }

    def _read_state(self) -> dict[str, Any]:
        state = self._default_state()
        try:
            loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                state.update(loaded)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass
        # The configured production ceiling is authoritative on every process.
        state["baseline_rate_per_min"] = self.baseline_rate_per_min
        current = float(state.get("current_rate_per_min") or self.baseline_rate_per_min)
        state["current_rate_per_min"] = min(current, self.baseline_rate_per_min)
        return state

    def _write_state(self, state: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(
            f".{self.state_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        tmp.write_text(
            json.dumps(state, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, self.state_path)

    def _locked_update(self, callback: Callable[[dict[str, Any]], Any]) -> Any:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock_path.open("a+", encoding="utf-8") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                state = self._read_state()
                result = callback(state)
                self._write_state(state)
                return result
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    def _tiers(self) -> list[float]:
        tiers = [self.baseline_rate_per_min, self.baseline_rate_per_min / 2.0, 20.0]
        return sorted(
            {max(1.0, min(self.baseline_rate_per_min, x)) for x in tiers}, reverse=True
        )

    def _next_lower(self, current: float) -> float:
        for tier in self._tiers():
            if tier < current - 1e-9:
                return tier
        return self._tiers()[-1]

    def _next_higher(self, current: float) -> float:
        for tier in reversed(self._tiers()):
            if tier > current + 1e-9:
                return tier
        return self.baseline_rate_per_min

    def _remember_event(self, event: dict[str, Any]) -> None:
        with self._events_lock:
            self._events.append(event)

    def drain_events(self) -> list[dict[str, Any]]:
        with self._events_lock:
            events = list(self._events)
            self._events.clear()
        return events

    def wait(self) -> float:
        """Reserve one global slot, sleep until it, and return slept seconds."""

        def reserve(state: dict[str, Any]) -> tuple[float, dict[str, Any] | None, int]:
            now = self._clock()
            current = float(state["current_rate_per_min"])
            recovery_event = None
            if current < self.baseline_rate_per_min and now >= float(
                state.get("recover_at") or 0.0
            ):
                recovered = self._next_higher(current)
                state["current_rate_per_min"] = recovered
                state["recover_at"] = now + self.recovery_after_s
                recovery_event = {
                    "kind": "rate_recovery",
                    "at": now,
                    "old_rate_per_min": current,
                    "new_rate_per_min": recovered,
                }
                current = recovered
            effective_rate = min(self.rate_per_min, current)
            slot = max(now, float(state.get("next_at") or 0.0))
            state["next_at"] = slot + 60.0 / effective_rate
            state["updated_at"] = now
            return max(0.0, slot - now), recovery_event, int(state.get("rate_limit_count") or 0)

        slept = 0.0
        while True:
            wait_s, recovery_event, generation = self._locked_update(reserve)
            if recovery_event:
                self._remember_event(recovery_event)
            if wait_s > 0:
                self._sleep(wait_s)
                slept += wait_s
            # A different collector may have received 429 while this slot slept.
            # Re-reserve after its backoff instead of releasing the stale slot.
            current = self._locked_update(lambda state: int(state.get("rate_limit_count") or 0))
            if current == generation:
                return slept

    def on_rate_limit(
        self,
        *,
        endpoint: str,
        attempt: int,
        error: BaseException,
        retry_after_s: float | None = None,
    ) -> dict[str, Any]:
        """Atomically slow the host-wide rate and reserve a backoff window."""
        backoff_s = (
            float(retry_after_s)
            if retry_after_s is not None and retry_after_s >= 0
            else min(self.backoff_max_s, self.backoff_base_s * (2 ** max(0, attempt)))
        )

        def reduce(state: dict[str, Any]) -> dict[str, Any]:
            now = self._clock()
            global_current = float(state["current_rate_per_min"])
            effective_current = min(global_current, self.rate_per_min)
            reduced = self._next_lower(effective_current)
            new_global = min(global_current, reduced)
            state["current_rate_per_min"] = new_global
            state["recover_at"] = now + self.recovery_after_s
            state["next_at"] = max(float(state.get("next_at") or 0.0), now + backoff_s)
            state["rate_limit_count"] = int(state.get("rate_limit_count") or 0) + 1
            state["updated_at"] = now
            return {
                "kind": "rate_limit_downshift",
                "at": now,
                "endpoint": endpoint,
                "attempt": attempt + 1,
                "old_rate_per_min": effective_current,
                "new_rate_per_min": min(new_global, self.rate_per_min),
                "backoff_s": backoff_s,
                "error": str(error)[:500],
            }

        return self._locked_update(reduce)

    def sleep_backoff(self, seconds: float) -> None:
        if seconds > 0:
            self._sleep(seconds)

    def snapshot(self) -> dict[str, Any]:
        """Return the persisted state without reserving a request slot."""
        return self._locked_update(lambda state: dict(state))


_singleton_lock = threading.Lock()
_singletons: dict[tuple[str, float], GlobalAdaptiveLimiter] = {}


def shared_tushare_limiter(
    rate_per_min: float = DEFAULT_GLOBAL_RATE_PER_MIN,
) -> GlobalAdaptiveLimiter:
    state_path = os.environ.get("FIN_DATA_TUSHARE_LIMITER_STATE", DEFAULT_STATE_PATH)
    key = (state_path, float(rate_per_min))
    with _singleton_lock:
        limiter = _singletons.get(key)
        if limiter is None:
            limiter = GlobalAdaptiveLimiter(
                rate_per_min=rate_per_min, state_path=state_path
            )
            _singletons[key] = limiter
        return limiter
