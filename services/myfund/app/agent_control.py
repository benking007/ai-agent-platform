# -*- coding: utf-8 -*-
"""Typed control context for agent runs (harness H2).

Runs historically coordinated through ~120 underscore keys in a shared
``context`` dict.  :class:`AgentControlContext` is the typed view over that
same dict: product code reads and writes named fields, while the runtime,
orchestrators and tools that still index the dict keep working unchanged.

Every underscore key must be registered in :data:`CONTROL_KEYS`; the shim
rejects unknown ones, and ``tests/test_agent_control.py`` fails when code
introduces an unregistered key.  New control state therefore lands as a typed
field here instead of another ad-hoc string.
"""
from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping, MutableMapping
from typing import Any, Generic, TypeVar, overload

T = TypeVar("T")

# Grouped by concern so each key has a single owner when a group graduates
# into its own dataclass. Keep keys sorted within a group.
CONTROL_KEY_GROUPS: dict[str, tuple[str, ...]] = {
    "identity": (
        "_agent_role", "_agent_run", "_agent_task", "_agent_thread",
    ),
    "observability": (
        "_mybot_context_audit", "_observation_sink", "_report_harness", "_report_harness_audit",
        "_resumed_from_trace_id", "_structured_emits", "_trace_tool_call",
        "_trace_writer", "_upstream_call_id", "_upstream_recorded",
    ),
    "deadlines": (
        "_automation_deadline_monotonic", "_child_soft_deadline_monotonic",
        "_final_deadline_monotonic", "_finalization_timeout_sec",
        "_hard_deadline_monotonic", "_orchestration_child_hard_timeout_sec",
        "_orchestration_child_soft_timeout_sec", "_soft_deadline_monotonic",
        "_tool_timeout_sec", "_workflow_wrapup_window_sec",
    ),
    "cancellation": ("_cancel_event", "_cancel_reason", "_run_fence"),
    "model_budget": (
        "_chat_gate_config", "_child_token_budget", "_mybot_context_budget",
        "_mybot_full_catalog", "_mybot_input_tokens", "_mybot_model",
        "_mybot_output_tokens", "_parent_supplement_token_budget",
        "_regular_token_budget",
    ),
    "delivery": (
        "_accept_short_final", "_answer_stream_phase", "_answer_streaming_enabled",
        "_reasoning_streaming_enabled",
    ),
    "work_turn": (
        "_mybot_action_id", "_mybot_tool_call_id", "_mybot_turn_approval",
        "_mybot_turn_budget", "_mybot_turn_limits", "_mybot_turn_public_cleanup_needed",
        "_mybot_turn_questions", "_mybot_turn_stage", "_mybot_turn_started_at",
        "_mybot_turn_stop_reason", "_mybot_turn_subtask", "_mybot_work_task",
        "_mybot_work_turn", "_mybot_work_turn_metrics", "_mybot_work_turn_snapshot",
    ),
    "research": (
        "_guide_snapshot_observations", "_mybot_research", "_mybot_research_completion",
        "_mybot_research_continuity_unlinked", "_mybot_research_evidence_init",
        "_mybot_research_evidence_state", "_mybot_research_finalizer",
        "_mybot_research_findings_state", "_mybot_research_guides",
        "_mybot_research_history", "_mybot_research_prior_state",
        "_mybot_research_revision", "_mybot_research_spec", "_mybot_research_system",
        "_mybot_research_tools", "_research_decision", "_research_models",
        "_research_source_count",
    ),
    "orchestration": (
        "_child_complete_events_enabled", "_child_execution_registry",
        "_child_result_written", "_dispatch_concurrency_limit",
        "_dispatch_parent_backend", "_dispatch_total_limit", "_dispatch_user_prompt",
        "_feasibility_estimate", "_force_child_dispatch", "_main_agent_single_fast_path",
        "_orchestrated_chat_child", "_orchestration_context",
        "_orchestration_history_records", "_orchestration_single_fallback_min_sec",
        "_orchestration_started_at",
        "_orchestration_summary", "_parent_supplement_dimensions",
        "_parent_supplement_observation", "_readonly_tool_boundary",
        "_resume_tool_index", "_resume_tool_observations", "_skip_todo_plan",
        "_specialist_allowed_tools", "_specialist_event_callback",
        "_specialist_subagent", "_todo_plan_model",
    ),
    "automation": (
        "_automation_assignment", "_automation_config", "_automation_output_contract",
        "_automation_prompt_context", "_automation_task_prompt",
        "_workflow_analysis_content", "_workflow_final_instruction", "_workflow_runtime",
    ),
    "workspace": (
        "_image_paths", "_mybot_artifact_candidates", "_mybot_artifact_reuse",
        "_mybot_tool_result_files", "_mybot_transcript_budget_state",
        "_parent_run_workspace", "_run_workspace",
    ),
    "mybot_delivery": (
        "_input_gate_text", "_mybot_context_overflow_recovery", "_mybot_deterministic_fallback",
        "_mybot_rejected_answers",
    ),
    "approvals": (
        "_tool_approval_grant", "_tool_approval_policy", "_tool_approval_staged",
    ),
}

CONTROL_KEYS: dict[str, str] = {
    key: group for group, keys in CONTROL_KEY_GROUPS.items() for key in keys
}


class UnknownControlKey(KeyError):
    """An underscore context key that is not registered in CONTROL_KEYS."""


def _check_key(key: str) -> str:
    if isinstance(key, str) and key.startswith("_") and key not in CONTROL_KEYS:
        raise UnknownControlKey(f"unregistered agent control key: {key}")
    return key


class _Field(Generic[T]):
    """Typed accessor for one registered control key."""

    def __init__(self, key: str, default: Any = None) -> None:
        if key not in CONTROL_KEYS:
            raise UnknownControlKey(key)
        self.key = key
        self.default = default

    @overload
    def __get__(self, obj: None, owner: type) -> _Field[T]: ...
    @overload
    def __get__(self, obj: AgentControlContext, owner: type) -> T: ...
    def __get__(self, obj, owner):
        if obj is None:
            return self
        return obj.data.get(self.key, self.default)

    def __set__(self, obj: AgentControlContext, value: T) -> None:
        if value is None:
            obj.data.pop(self.key, None)
        else:
            obj.data[self.key] = value


class AgentControlContext(MutableMapping[str, Any]):
    """Typed, validating view over a run's context dict.

    The wrapped dict is shared, not copied: ``control.data`` is passed on to
    runtime code that still expects a plain context mapping.
    """

    agent_run: _Field[Mapping[str, Any] | None] = _Field("_agent_run")
    model_key: _Field[str | None] = _Field("_mybot_model")
    input_tokens: _Field[int | None] = _Field("_mybot_input_tokens")
    todo_plan_model: _Field[str | None] = _Field("_todo_plan_model")
    full_catalog: _Field[bool] = _Field("_mybot_full_catalog", False)
    accept_short_final: _Field[bool] = _Field("_accept_short_final", False)
    answer_streaming: _Field[bool] = _Field("_answer_streaming_enabled", False)
    reasoning_streaming: _Field[bool] = _Field("_reasoning_streaming_enabled", False)
    image_paths: _Field[list[str] | None] = _Field("_image_paths")
    research_models: _Field[list | None] = _Field("_research_models")
    research_findings_state: _Field[dict | None] = _Field("_mybot_research_findings_state")
    research_prior_state: _Field[dict | None] = _Field("_mybot_research_prior_state")
    transcript_budget_state: _Field[dict | None] = _Field("_mybot_transcript_budget_state")
    cancel_event: _Field[asyncio.Event | None] = _Field("_cancel_event")
    cancel_reason: _Field[str | None] = _Field("_cancel_reason")
    run_fence: _Field[Any] = _Field("_run_fence")
    hard_deadline: _Field[float | None] = _Field("_hard_deadline_monotonic")
    soft_deadline: _Field[float | None] = _Field("_soft_deadline_monotonic")
    final_deadline: _Field[float | None] = _Field("_final_deadline_monotonic")
    work_turn: _Field[Any] = _Field("_mybot_work_turn")
    work_turn_stage: _Field[str | None] = _Field("_mybot_turn_stage")
    turn_started_at: _Field[str | None] = _Field("_mybot_turn_started_at")
    chat_gate_config: _Field[Mapping[str, Any] | None] = _Field("_chat_gate_config")
    approval_policy: _Field[Mapping[str, Any] | None] = _Field("_tool_approval_policy")
    approvals_staged: _Field[list[int] | None] = _Field("_tool_approval_staged")

    __slots__ = ("data",)

    def __init__(self, data: dict[str, Any] | None = None, /, **public: Any) -> None:
        self.data: dict[str, Any] = data if isinstance(data, dict) else {}
        for key, value in public.items():
            self[key] = value

    @classmethod
    def wrap(cls, context: AgentControlContext | dict[str, Any] | None) -> AgentControlContext:
        if isinstance(context, AgentControlContext):
            return context
        return cls(context if isinstance(context, dict) else None)

    @property
    def user_id(self) -> int:
        return int(self.data.get("user_id") or 0)

    @property
    def bot_id(self) -> int:
        return int(self.data.get("bot_id") or 0)

    @property
    def surface(self) -> str:
        return str(self.data.get("surface") or "")

    @property
    def cancelled(self) -> bool:
        event = self.cancel_event
        return bool(event is not None and event.is_set())

    def request_cancel(self, reason: str) -> None:
        """Signal cooperative cancellation to the runtime, tools and children."""
        if self.cancel_event is None:
            self.cancel_event = asyncio.Event()
        self.cancel_reason = str(reason or "cancelled")[:200]
        self.cancel_event.set()

    def update_control(self, values: Mapping[str, Any]) -> None:
        """Bulk-assign keys, validating every underscore key first."""
        for key in values:
            _check_key(key)
        self.data.update(values)

    def __getitem__(self, key: str) -> Any:
        return self.data[_check_key(key)]

    def __setitem__(self, key: str, value: Any) -> None:
        self.data[_check_key(key)] = value

    def __delitem__(self, key: str) -> None:
        del self.data[_check_key(key)]

    def __iter__(self) -> Iterator[str]:
        return iter(self.data)

    def __len__(self) -> int:
        return len(self.data)

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(_check_key(key), default)

    def __repr__(self) -> str:
        controls = sorted(key for key in self.data if key.startswith("_"))
        return f"AgentControlContext(surface={self.surface!r}, controls={controls})"
