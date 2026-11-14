"""Run identity, lifecycle and the typed run request/result."""
from __future__ import annotations

import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ._serde import Serializable, clean_identifier
from .policy import ApprovalProfile

CONTRACT_VERSION = 1
CONTRACT_HEADER = "InvstBot-Contract"


class Surface(str, Enum):
    """Product surface that owns the user-visible terminal result."""

    BOT_CHAT = "bot_chat"
    ROUTINE = "routine"
    MICROAPP_BUILD = "microapp_build"
    EXPERT = "expert"


class OrchestrationRole(str, Enum):
    ROOT = "root"
    CHILD = "child"
    EXPERT = "expert"


class Trigger(str, Enum):
    """What started the run. External triggers never widen permissions."""

    USER = "user"
    SCHEDULE = "schedule"
    WEBHOOK = "webhook"
    PARENT = "parent"

    @property
    def external(self) -> bool:
        return self is Trigger.WEBHOOK


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_USER = "waiting_user"
    PAUSED = "paused"
    FINALIZING = "finalizing"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in TERMINAL_STATUSES


TERMINAL_STATUSES = frozenset(
    {
        RunStatus.COMPLETED,
        RunStatus.PARTIAL,
        RunStatus.FAILED,
        RunStatus.TIMEOUT,
        RunStatus.CANCELLED,
    }
)

# queued → running → waiting_user | paused → finalizing → terminal.
# Any non-terminal state may fail, time out or be cancelled directly.
_ABORT = frozenset({RunStatus.FAILED, RunStatus.TIMEOUT, RunStatus.CANCELLED})
ALLOWED_TRANSITIONS: Mapping[RunStatus, frozenset[RunStatus]] = {
    RunStatus.QUEUED: frozenset({RunStatus.RUNNING}) | _ABORT,
    RunStatus.RUNNING: frozenset(
        {RunStatus.WAITING_USER, RunStatus.PAUSED, RunStatus.FINALIZING}
    )
    | _ABORT,
    RunStatus.WAITING_USER: frozenset({RunStatus.RUNNING}) | _ABORT,
    RunStatus.PAUSED: frozenset({RunStatus.RUNNING}) | _ABORT,
    RunStatus.FINALIZING: frozenset({RunStatus.COMPLETED, RunStatus.PARTIAL}) | _ABORT,
    **{status: frozenset() for status in TERMINAL_STATUSES},
}


def can_transition(current: RunStatus, target: RunStatus) -> bool:
    return target in ALLOWED_TRANSITIONS[current]


@dataclass(frozen=True)
class RunIdentity(Serializable):
    """Correlation identity carried by every event, tool call and child run."""

    run_id: str
    surface: Surface
    trace_id: str = ""
    parent_run_id: str | None = None
    session_id: str | None = None
    bot_id: str | None = None
    user_id: str | None = None
    created_at_ms: int = 0

    @classmethod
    def new(
        cls,
        *,
        surface: Surface | str,
        run_id: str | None = None,
        trace_id: str | None = None,
        parent_run_id: str | None = None,
        session_id: str | None = None,
        bot_id: Any = None,
        user_id: Any = None,
    ) -> RunIdentity:
        return cls(
            run_id=clean_identifier(run_id, fallback=f"run-{uuid.uuid4().hex}"),
            surface=Surface(surface),
            trace_id=clean_identifier(trace_id, fallback=f"trace-{uuid.uuid4().hex}"),
            parent_run_id=clean_identifier(parent_run_id) or None,
            session_id=clean_identifier(session_id) or None,
            bot_id=clean_identifier(bot_id) or None,
            user_id=clean_identifier(user_id) or None,
            created_at_ms=int(time.time() * 1000),
        )

    def child(self, *, surface: Surface | str = Surface.EXPERT) -> RunIdentity:
        return RunIdentity.new(
            surface=surface,
            trace_id=self.trace_id,
            parent_run_id=self.run_id,
            session_id=self.session_id,
            bot_id=self.bot_id,
            user_id=self.user_id,
        )


@dataclass(frozen=True)
class RunDimensions(Serializable):
    """The concerns a single overloaded ``role`` string used to carry."""

    persona_role: str = "invest_assistant"
    orchestration_role: OrchestrationRole = OrchestrationRole.ROOT
    tool_policy_id: str = "readonly_market"
    output_contract_id: str = "chat_markdown"
    approval_profile: ApprovalProfile = field(default_factory=ApprovalProfile)


@dataclass(frozen=True)
class ChatMessage(Serializable):
    role: str
    content: str


@dataclass(frozen=True)
class RunSpec(Serializable):
    """Typed request to start one run."""

    identity: RunIdentity
    prompt: str
    dimensions: RunDimensions = field(default_factory=RunDimensions)
    trigger: Trigger = Trigger.USER
    history: tuple[ChatMessage, ...] = ()
    model_ref: str | None = None
    strategy: str | None = None
    max_steps: int = 8
    timeout_sec: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.prompt, str):
            raise TypeError("prompt must be a string")
        if int(self.max_steps) < 1:
            raise ValueError("max_steps must be >= 1")
        if self.timeout_sec is not None and float(self.timeout_sec) <= 0:
            raise ValueError("timeout_sec must be > 0")


@dataclass(frozen=True)
class Usage(Serializable):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
        )


@dataclass(frozen=True)
class RunResult(Serializable):
    run_id: str
    trace_id: str
    status: RunStatus
    answer: str = ""
    finish_reason: str = ""
    error: str | None = None
    model_ref: str | None = None
    usage: Usage = field(default_factory=Usage)
    tool_calls: tuple[str, ...] = ()
