# -*- coding: utf-8 -*-
"""Unified execution contracts for interactive and scheduled MyFund agents.

The model/tool loop lives in :mod:`agent_runtime`.  This module is the stable
control-plane boundary above it: every invocation has one identity, one
execution mode and one event correlation contract.  Chat and automation keep
their product-specific retry/finalization policy, but no longer dispatch the
runtime through unrelated ad-hoc call shapes.

The module deliberately has no dependency on ``agent_runtime`` or either
orchestrator.  Callers inject those adapters, which avoids circular imports and
keeps the existing test patch points intact during the migration.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Protocol

AGENT_RUN_CONTEXT_KEY = "_agent_run"
AGENT_RUN_SCHEMA_VERSION = 1
SUBAGENT_RUN_SCHEMA_VERSION = 1


class AgentSurface(str, Enum):
    """Product surface that owns the user-visible terminal result."""

    CHAT = "chat"
    MYBOT = "mybot_local"
    AUTOMATION = "automation"
    EXPERT = "expert"
    MICROAPP_BUILD = "microapp_build"


class AgentExecutionMode(str, Enum):
    """Control-plane route; distinct from runtime stage names such as plan."""

    ADAPTIVE = "adaptive"
    SINGLE = "single"
    DEEP_RESEARCH = "deep_research"
    ORCHESTRATED = "orchestrated"


class AgentRunStatus(str, Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


def _clean_identifier(value: Any, *, fallback: str = "", limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    return (text or fallback)[:limit]


@dataclass(frozen=True)
class AgentRunIdentity:
    """Serializable correlation identity shared by every harness adapter."""

    run_id: str
    surface: AgentSurface
    mode: AgentExecutionMode
    role: str
    backend: str
    trace_id: str = field(default_factory=lambda: f"trace-{uuid.uuid4().hex}")
    parent_run_id: str | None = None
    session_id: str | None = None
    created_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))

    @classmethod
    def create(
        cls,
        *,
        surface: AgentSurface | str,
        mode: AgentExecutionMode | str,
        role: str,
        backend: str,
        run_id: Any = None,
        trace_id: Any = None,
        parent_run_id: Any = None,
        session_id: Any = None,
    ) -> AgentRunIdentity:
        return cls(
            run_id=_clean_identifier(run_id, fallback=f"agent-{uuid.uuid4().hex}"),
            surface=AgentSurface(surface),
            mode=AgentExecutionMode(mode),
            role=_clean_identifier(role, fallback="invest", limit=64),
            backend=_clean_identifier(backend, fallback="auto", limit=128),
            trace_id=_clean_identifier(
                trace_id, fallback=f"trace-{uuid.uuid4().hex}", limit=160
            ),
            parent_run_id=(
                _clean_identifier(parent_run_id) if parent_run_id is not None else None
            ),
            session_id=(
                _clean_identifier(session_id) if session_id is not None else None
            ),
        )

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": AGENT_RUN_SCHEMA_VERSION,
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "surface": self.surface.value,
            "mode": self.mode.value,
            "role": self.role,
            "backend": self.backend,
            "created_at_ms": self.created_at_ms,
        }
        if self.parent_run_id:
            payload["parent_run_id"] = self.parent_run_id
        if self.session_id:
            payload["session_id"] = self.session_id
        return payload


@dataclass(frozen=True)
class AgentRunSpec:
    """Typed invocation request consumed by the shared harness."""

    identity: AgentRunIdentity
    prompt: str
    persona: str | None = None
    symbols: Sequence[str] | None = None
    image_paths: Sequence[str] | None = None
    history: Sequence[Mapping[str, Any]] | None = None
    context: dict[str, Any] | None = None
    max_iter: int = 12
    max_tokens: int | None = None
    tools_allowlist: Sequence[str] | None = None
    timeout_sec: float | None = None
    runtime_mode: str | None = None
    system_extra: str | None = None
    # Forwarded verbatim to the selected adapter, for strategy-specific inputs
    # (e.g. MyBot research tools) that the shared contract does not model.
    adapter_kwargs: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.prompt, str):
            raise TypeError("agent prompt must be a string")
        if int(self.max_iter) < 1:
            raise ValueError("agent max_iter must be >= 1")
        if self.timeout_sec is not None and float(self.timeout_sec) <= 0:
            raise ValueError("agent timeout_sec must be > 0")


class AsyncAgentAdapter(Protocol):
    def __call__(self, backend: str, prompt: str, **kwargs: Any) -> Awaitable[Any]: ...


@dataclass
class AgentHarnessResult:
    """Normalized harness result without changing the runtime result object."""

    identity: AgentRunIdentity
    result: Any
    context: dict[str, Any]

    @property
    def orchestration(self) -> dict[str, Any] | None:
        value = self.context.get("_orchestration_summary")
        return dict(value) if isinstance(value, Mapping) else None

    @property
    def status(self) -> AgentRunStatus:
        error = _result_field(self.result, "error")
        answer = str(_result_field(self.result, "answer") or "").strip()
        finish_reason = str(_result_field(self.result, "finish_reason") or "").lower()
        error_text = str(error or "").lower()
        if "cancel" in finish_reason or "取消" in error_text:
            return AgentRunStatus.CANCELLED
        if (
            "timeout" in finish_reason
            or "timeout" in error_text
            or "超时" in error_text
            or "截止" in error_text
        ):
            return AgentRunStatus.TIMEOUT
        if error or not answer:
            return AgentRunStatus.FAILED
        summary = self.orchestration or {}
        if summary.get("partial") or "partial" in finish_reason:
            return AgentRunStatus.PARTIAL
        return AgentRunStatus.COMPLETED

    def as_metadata(self) -> dict[str, Any]:
        payload = self.identity.as_dict()
        payload["status"] = self.status.value
        return payload


def _result_field(result: Any, key: str) -> Any:
    if isinstance(result, Mapping):
        return result.get(key)
    return getattr(result, key, None)


def bind_agent_run_context(
    context: dict[str, Any] | None,
    identity: AgentRunIdentity,
) -> dict[str, Any]:
    """Attach the canonical run envelope while preserving legacy context keys."""

    ctx = context if isinstance(context, dict) else {}
    ctx[AGENT_RUN_CONTEXT_KEY] = identity.as_dict()
    return ctx


def read_agent_run_context(
    context: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    value = context.get(AGENT_RUN_CONTEXT_KEY) if isinstance(context, Mapping) else None
    return dict(value) if isinstance(value, Mapping) else None


def _tag_event(event: Any, identity: AgentRunIdentity) -> Any:
    metadata = {
        "run_id": identity.run_id,
        "trace_id": identity.trace_id,
        "agent_surface": identity.surface.value,
        "agent_mode": identity.mode.value,
        "agent_role": identity.role,
        "agent_backend": identity.backend,
    }
    if identity.parent_run_id:
        metadata["parent_run_id"] = identity.parent_run_id
    if isinstance(event, dict):
        for key, value in metadata.items():
            event.setdefault(key, value)
        return event
    current = getattr(event, "metadata", None)
    current = dict(current) if isinstance(current, Mapping) else {}
    for key, value in metadata.items():
        current.setdefault(key, value)
    try:
        event.metadata = current
    except (AttributeError, TypeError):
        return event
    return event


def correlated_event_callback(
    identity: AgentRunIdentity,
    callback: Callable[[Any], None] | None,
) -> Callable[[Any], None]:
    """Decorate events with run identity before forwarding them to a sink."""

    def _forward(event: Any) -> None:
        tagged = _tag_event(event, identity)
        if callback is not None:
            callback(tagged)

    return _forward


def _attach_result_trace_id(result: Any, trace_id: str) -> None:
    if isinstance(result, dict):
        result.setdefault("trace_id", trace_id)
        return
    try:
        if not getattr(result, "trace_id", None):
            result.trace_id = trace_id
    except (AttributeError, TypeError):
        return


async def execute_async_agent_run(
    spec: AgentRunSpec,
    *,
    run_single: AsyncAgentAdapter,
    run_deep_research: AsyncAgentAdapter | None = None,
    run_orchestrated: AsyncAgentAdapter | None = None,
    select_mode: Callable[[AgentRunSpec], Any] | None = None,
    on_event: Callable[[Any], None] | None = None,
) -> AgentHarnessResult:
    """Dispatch one typed run through the requested product-neutral route."""

    ctx = spec.context if isinstance(spec.context, dict) else {}
    identity = spec.identity
    if identity.mode is AgentExecutionMode.ADAPTIVE:
        if select_mode is None:
            raise ValueError("adaptive mode selector is required")
        decision = select_mode(spec)
        decision_payload = (
            decision.as_dict()
            if callable(getattr(decision, "as_dict", None))
            else decision
        )
        if isinstance(decision_payload, Mapping):
            effective_mode = decision_payload.get("effective_mode")
            ctx["_research_decision"] = dict(decision_payload)
        else:
            effective_mode = decision_payload
            ctx["_research_decision"] = {
                "schema_version": 1,
                "requested_mode": AgentExecutionMode.ADAPTIVE.value,
                "effective_mode": str(effective_mode or ""),
            }
        resolved_mode = (
            effective_mode
            if isinstance(effective_mode, AgentExecutionMode)
            else AgentExecutionMode(
                str(getattr(effective_mode, "value", effective_mode) or "")
            )
        )
        if resolved_mode is AgentExecutionMode.ADAPTIVE:
            raise ValueError("adaptive selector must resolve to a concrete mode")
        identity = replace(identity, mode=resolved_mode)
    ctx = bind_agent_run_context(ctx, identity)
    event_callback = correlated_event_callback(identity, on_event)
    common = {
        "role": identity.role,
        "persona": spec.persona,
        "symbols": list(spec.symbols) if spec.symbols is not None else None,
        "history": list(spec.history) if spec.history is not None else None,
        "context": ctx,
        "max_iter": int(spec.max_iter),
        "on_event": event_callback,
    }
    if spec.adapter_kwargs:
        overlap = set(spec.adapter_kwargs) & set(common)
        if overlap:
            raise ValueError(f"adapter_kwargs cannot override harness fields: {sorted(overlap)}")
        common.update(spec.adapter_kwargs)
    if identity.mode is AgentExecutionMode.SINGLE:
        single = dict(common)
        if spec.image_paths is not None:
            single["image_paths"] = list(spec.image_paths)
        if spec.max_tokens is not None:
            single["max_tokens"] = spec.max_tokens
        if spec.tools_allowlist is not None:
            single["tools_allowlist"] = list(spec.tools_allowlist)
        if spec.system_extra is not None:
            single["system_extra"] = spec.system_extra
        if spec.runtime_mode:
            single["mode"] = spec.runtime_mode
        call = run_single(
            identity.backend,
            spec.prompt,
            **single,
        )
    elif identity.mode is AgentExecutionMode.DEEP_RESEARCH:
        if run_deep_research is None:
            raise ValueError("deep_research adapter is required")
        call = run_deep_research(
            identity.backend,
            spec.prompt,
            **common,
        )
    else:
        if run_orchestrated is None:
            raise ValueError("orchestrated adapter is required")
        call = run_orchestrated(
            identity.backend,
            spec.prompt,
            **common,
        )
    result = (
        await call
        if spec.timeout_sec is None
        else await asyncio.wait_for(call, timeout=float(spec.timeout_sec))
    )
    _attach_result_trace_id(result, identity.trace_id)
    return AgentHarnessResult(identity=identity, result=result, context=ctx)


def execute_sync_agent_run(
    spec: AgentRunSpec,
    *,
    invoke: Callable[[AgentRunSpec, dict[str, Any], Callable[[Any], None] | None], Any],
    on_event: Callable[[Any], None] | None = None,
) -> AgentHarnessResult:
    """Run a synchronous transport adapter under the same typed contract."""

    ctx = bind_agent_run_context(spec.context, spec.identity)
    result = invoke(spec, ctx, correlated_event_callback(spec.identity, on_event))
    if inspect.isawaitable(result):
        raise TypeError("sync agent adapter returned an awaitable")
    _attach_result_trace_id(result, spec.identity.trace_id)
    return AgentHarnessResult(identity=spec.identity, result=result, context=ctx)


def build_subagent_run(
    *,
    parent: Mapping[str, Any] | AgentRunIdentity | None,
    child_key: str,
    surface: AgentSurface | str,
    objective: str,
    status: str,
    summary: str = "",
    role: str,
    backend: str,
    tools: Sequence[str] | None = None,
    usage: Mapping[str, Any] | None = None,
    duration_ms: float | None = None,
    source_ref: str | None = None,
    output_format: str | None = None,
    boundaries: Sequence[str] | None = None,
    done_when: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Build the common SubagentRun record used by both orchestrators."""

    parent_payload = (
        parent.as_dict() if isinstance(parent, AgentRunIdentity) else parent
    )
    parent_run_id = _clean_identifier(
        parent_payload.get("run_id") if isinstance(parent_payload, Mapping) else None,
        fallback="unbound",
    )
    safe_child_key = _clean_identifier(child_key, fallback="child")
    digest = hashlib.sha256(
        f"{parent_run_id}\0{AgentSurface(surface).value}\0{safe_child_key}".encode()
    ).hexdigest()[:24]
    status_aliases = {
        "success": AgentRunStatus.COMPLETED.value,
        "complete": AgentRunStatus.COMPLETED.value,
        "completed": AgentRunStatus.COMPLETED.value,
        "partial": AgentRunStatus.PARTIAL.value,
        "failed": AgentRunStatus.FAILED.value,
        "error": AgentRunStatus.FAILED.value,
        "timeout": AgentRunStatus.TIMEOUT.value,
        "cancelled": AgentRunStatus.CANCELLED.value,
        "running": AgentRunStatus.RUNNING.value,
        "queued": "queued",
    }
    normalized_status = status_aliases.get(
        str(status or "").strip().lower(), AgentRunStatus.FAILED.value
    )
    subrun_id = f"subrun-{digest}"
    payload: dict[str, Any] = {
        "schema_version": SUBAGENT_RUN_SCHEMA_VERSION,
        "run_id": subrun_id,
        "trace_id": f"trace-{subrun_id}",
        "parent_run_id": parent_run_id,
        "surface": AgentSurface(surface).value,
        "target": {
            "kind": "same_family",
            "agent": "myfund",
            "role": _clean_identifier(role, fallback="executor", limit=64),
            "backend": _clean_identifier(backend, fallback="auto", limit=128),
        },
        "brief": {
            "objective": str(objective or "")[:1000],
            "output_format": str(output_format or "structured_result")[:160],
            "boundaries": [str(item)[:300] for item in (boundaries or [])[:16]],
            "done_when": [str(item)[:300] for item in (done_when or [])[:16]],
        },
        "status": normalized_status,
        "summary": str(summary or "")[:2000],
        "tool_calls": list(dict.fromkeys(str(item) for item in (tools or []) if item))[
            :64
        ],
        "usage": dict(usage or {}),
    }
    if duration_ms is not None:
        payload["duration_ms"] = max(0, int(duration_ms))
    if source_ref:
        payload["source_ref"] = str(source_ref)[:500]
    return payload


def subagent_runs_from_events(
    events: Sequence[Mapping[str, Any]],
    *,
    parent: Mapping[str, Any] | AgentRunIdentity | None,
    surface: AgentSurface | str,
    role: str,
    backend: str,
) -> list[dict[str, Any]]:
    """Recover terminal/running SubagentRun records from public child events."""

    latest: dict[str, Mapping[str, Any]] = {}
    order: list[str] = []
    for event in events:
        if str(event.get("kind") or "") not in {"child_started", "child_complete"}:
            continue
        key = _clean_identifier(
            event.get("card_key"),
            fallback=(
                f"{event.get('child_label') or 'child'}:"
                f"{event.get('objective_summary') or ''}"
            ),
        )
        if key not in latest:
            order.append(key)
        latest[key] = event
    records: list[dict[str, Any]] = []
    for key in order:
        event = latest[key]
        raw_status = (
            "running"
            if str(event.get("kind") or "") == "child_started"
            else str(event.get("status") or "partial")
        )
        records.append(
            build_subagent_run(
                parent=parent,
                child_key=key,
                surface=surface,
                objective=str(event.get("objective_summary") or ""),
                status=raw_status,
                summary="\n".join(
                    str(item) for item in event.get("key_findings") or []
                ),
                role=role,
                backend=backend,
                tools=event.get("tool_calls") or [],
                usage=(
                    event.get("token_usage")
                    if isinstance(event.get("token_usage"), Mapping)
                    else None
                ),
                duration_ms=event.get("duration_ms"),
                output_format="research_child_result/v1",
            )
        )
    return records
