"""Structured stage telemetry for micro research runs.

Every stage boundary of a generation emits one ``micro_research.stage`` log
line with ``app_id / run_id / version / stage / duration_ms / error_code`` and
feeds a bounded in-process aggregate. The aggregate is per API process; the
database-derived :func:`run_health` is the cross-process view.

Nothing here records prompts, file bodies, URLs, model output or credentials.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

logger = logging.getLogger("app.micro_research.telemetry")

_SAMPLE_LIMIT = 256
_SAFE_KEYS = ("app_id", "run_id", "version", "stage", "duration_ms", "error_code", "attempt",
              "outcome", "trace_id", "surface", "resumed", "calls_used", "repairs")


@dataclass
class _StageStats:
    count: int = 0
    failures: int = 0
    total_ms: int = 0
    max_ms: int = 0
    samples: deque = field(default_factory=lambda: deque(maxlen=_SAMPLE_LIMIT))

    def add(self, duration_ms: int, failed: bool) -> None:
        self.count += 1
        self.failures += int(failed)
        self.total_ms += duration_ms
        self.max_ms = max(self.max_ms, duration_ms)
        self.samples.append(duration_ms)

    def as_dict(self) -> dict[str, Any]:
        ordered = sorted(self.samples)
        return {"count": self.count, "failures": self.failures, "max_ms": self.max_ms,
                "avg_ms": int(self.total_ms / self.count) if self.count else 0,
                "p50_ms": _percentile(ordered, 0.5), "p95_ms": _percentile(ordered, 0.95)}


def _percentile(ordered: list[int], fraction: float) -> int:
    if not ordered:
        return 0
    return ordered[min(len(ordered) - 1, int(round(fraction * (len(ordered) - 1))))]


class _Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.stages: dict[str, _StageStats] = {}
        self.outcomes: dict[str, int] = {}
        self.started_at = time.time()

    def reset(self) -> None:
        with self._lock:
            self.stages, self.outcomes, self.started_at = {}, {}, time.time()

    def stage(self, stage: str, duration_ms: int, failed: bool) -> None:
        with self._lock:
            self.stages.setdefault(stage, _StageStats()).add(duration_ms, failed)

    def outcome(self, code: str) -> None:
        with self._lock:
            self.outcomes[code] = self.outcomes.get(code, 0) + 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"since": int(self.started_at),
                    "stages": {name: stats.as_dict() for name, stats in sorted(self.stages.items())},
                    "outcomes": dict(sorted(self.outcomes.items()))}


METRICS = _Metrics()


def emit(event: str, **fields: Any) -> dict[str, Any]:
    payload = {"event": event, **{key: fields[key] for key in _SAFE_KEYS if fields.get(key) is not None}}
    logger.info("micro_research.%s %s", event, json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return payload


class StageClock:
    """Times consecutive stages of one worker epoch.

    ``enter`` closes the previous stage (if different) and opens the next.
    ``finish`` closes the open stage and records the run outcome. A resumed
    worker starts a new clock; the database keeps the per-run wall time.
    """

    def __init__(self, *, app_id: str, run_id: str, trace_id: str | None = None,
                 resumed: bool = False, clock=time.monotonic) -> None:
        self.app_id, self.run_id, self.trace_id, self.resumed = app_id, run_id, trace_id, resumed
        self._clock = clock
        self._started = clock()
        self._stage: str | None = None
        self._stage_started = self._started
        self.durations: dict[str, int] = {}

    def elapsed_ms(self) -> int:
        return int((self._clock() - self._started) * 1000)

    def _close(self, *, failed: bool = False, error_code: str | None = None) -> None:
        if self._stage is None:
            return
        duration = int((self._clock() - self._stage_started) * 1000)
        self.durations[self._stage] = self.durations.get(self._stage, 0) + duration
        METRICS.stage(self._stage, duration, failed)
        emit("stage", app_id=self.app_id, run_id=self.run_id, stage=self._stage, duration_ms=duration,
             error_code=error_code, trace_id=self.trace_id, surface="microapp_build")
        self._stage = None

    def enter(self, stage: str) -> None:
        if stage == self._stage:
            return
        self._close()
        self._stage, self._stage_started = stage, self._clock()

    def finish(self, outcome: str, *, error_code: str | None = None, version: int | None = None,
               calls_used: int | None = None, repairs: int | None = None) -> dict[str, Any]:
        self._close(failed=outcome != "passed", error_code=error_code)
        METRICS.outcome(error_code or outcome)
        return emit("run", app_id=self.app_id, run_id=self.run_id, outcome=outcome, error_code=error_code,
                    duration_ms=self.elapsed_ms(), version=version, trace_id=self.trace_id,
                    surface="microapp_build", resumed=self.resumed, calls_used=calls_used, repairs=repairs)


def run_health(hours: int = 24) -> dict[str, Any]:
    """Cross-process success rate and failure mix over a recent window."""
    from .db import get_conn
    from .micro_research_state import classify_failure
    from .micro_research_store import _ensure
    from .time_semantics import format_utc_storage, parse_timestamp, utc_now

    hours = max(1, min(int(hours), 24 * 14))
    _ensure()
    since = format_utc_storage(utc_now() - timedelta(hours=hours))
    with get_conn() as conn:
        rows = conn.execute("SELECT status,error,created_at,updated_at FROM micro_research_run WHERE created_at>=?",
                            (since,)).fetchall()
    by_status: dict[str, int] = {}
    by_error: dict[str, int] = {}
    durations: list[int] = []
    succeeded = failed = 0
    for row in rows:
        status = str(row["status"])
        by_status[status] = by_status.get(status, 0) + 1
        if status in {"passed", "saved", "published", "discarded"}:
            succeeded += 1
        elif status == "failed":
            failed += 1
            code = classify_failure(row["error"]).code
            by_error[code] = by_error.get(code, 0) + 1
        if status not in {"queued", "running"}:
            try:
                seconds = (parse_timestamp(row["updated_at"]) - parse_timestamp(row["created_at"])).total_seconds()
                durations.append(max(0, int(seconds)))
            except (TypeError, ValueError):
                pass
    settled = succeeded + failed
    durations.sort()
    return {"window_hours": hours, "runs": len(rows), "by_status": dict(sorted(by_status.items())),
            "failures": dict(sorted(by_error.items(), key=lambda item: (-item[1], item[0]))),
            "success_rate": round(succeeded / settled, 4) if settled else None,
            "retryable_failures": sum(count for code, count in by_error.items() if classify_failure(code).retryable),
            "duration_seconds": {"p50": _percentile(durations, 0.5), "p95": _percentile(durations, 0.95),
                                 "max": durations[-1] if durations else 0}}
