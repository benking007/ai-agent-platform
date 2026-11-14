"""Normalized run event stream consumed by SSE, mobile clients and audit."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ._serde import Serializable


class EventKind(str, Enum):
    RUN_STARTED = "run_started"
    STATUS_CHANGED = "status_changed"
    THINKING = "thinking"
    ANSWER_DELTA = "answer_delta"
    ANSWER = "answer"
    TOOL_STARTED = "tool_started"
    TOOL_COMPLETED = "tool_completed"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_RESOLVED = "approval_resolved"
    CHILD_STARTED = "child_started"
    CHILD_COMPLETED = "child_completed"
    USAGE = "usage"
    ERROR = "error"
    RUN_FINISHED = "run_finished"


@dataclass(frozen=True)
class RunEvent(Serializable):
    """One event. ``seq`` is gap-free per run so clients can resume by seq."""

    kind: EventKind
    run_id: str
    trace_id: str
    seq: int
    ts_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    parent_run_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
