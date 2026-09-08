"""Shared, transport-neutral contracts for parent/child orchestration.

The chat and automation adapters intentionally keep their own routing and
runtime policy.  This module only owns JSON-shaped contracts and deterministic
helpers that can be reused without starting an agent, touching a workspace, or
performing I/O.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from collections.abc import Awaitable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal, NotRequired, Protocol, TypedDict

from .asset_registry import (
    get_asset_registry,
    resolve_asset_reference,
    resolve_asset_types,
)


class ResearchMode(str, Enum):
    """Internal execution route selected by the adaptive research policy."""

    AUTO = "auto"
    SINGLE = "single"
    ORCHESTRATED = "orchestrated"


class ResearchDepth(str, Enum):
    """User-goal depth; it controls fan-out and follow-up capacity."""

    QUICK = "quick"
    FOCUSED = "focused"
    COMPREHENSIVE = "comprehensive"


@dataclass(frozen=True)
class AdaptiveResearchDecision:
    """Deterministic route and goal contract consumed by the Agent Harness."""

    effective_mode: ResearchMode
    depth: ResearchDepth
    asset_research: bool
    asset_types: tuple[str, ...]
    score: int
    reasons: tuple[str, ...]
    required_dimensions: tuple[str, ...]
    initial_child_count: int
    max_waves: int
    max_followup_children: int
    guide_statuses: tuple[dict[str, str], ...] = ()
    target_count: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "requested_mode": "adaptive",
            "effective_mode": self.effective_mode.value,
            "depth": self.depth.value,
            "asset_research": self.asset_research,
            "asset_types": list(self.asset_types),
            "score": self.score,
            "reasons": list(self.reasons),
            "required_dimensions": list(self.required_dimensions),
            "initial_child_count": self.initial_child_count,
            "max_waves": self.max_waves,
            "max_followup_children": self.max_followup_children,
            "guide_statuses": [dict(item) for item in self.guide_statuses],
            "target_count": self.target_count,
        }


class ChildTerminalStatus(str, Enum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class VerdictAction(str, Enum):
    ACCEPT = "accept"
    RETRY = "retry"
    FINALIZE_PARTIAL = "finalize_partial"
    FAIL = "fail"


TERMINAL_CHILD_STATUSES = frozenset(item.value for item in ChildTerminalStatus)
VERDICT_ACTIONS = frozenset(item.value for item in VerdictAction)


class UsageItem(TypedDict):
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int
    prompt_cache_miss_tokens: int
    calls: int


class BudgetEnvelope(TypedDict, total=False):
    input_tokens: int
    output_tokens: int
    soft_timeout_sec: float
    hard_timeout_sec: float


class PlannerRequest(TypedDict, total=False):
    schema_version: int
    request_text: str
    symbols: list[str]
    required_dimensions: list[str]
    child_count: int
    parallel_limit: int
    budget: BudgetEnvelope
    context: dict[str, Any]


class ToolScopeRequest(TypedDict, total=False):
    objective: str
    suggested_tools: list[str]
    available_tools: list[str]
    denied_tools: list[str]


class ToolScopeResult(TypedDict):
    allowed_tools: list[str]
    denied_tools: list[str]
    reasons: list[str]


class AssignmentContract(TypedDict, total=False):
    packet_type: Literal["named_research_packet"]
    packet_version: int
    subtask_id: str
    public_label: str
    objective: str
    named_dimensions: list[str]
    required_dimensions: list[str]
    source_requirements: list[str]
    guide_type: str | None
    require_source_fallback: bool
    require_dual_source: bool
    delegation_reason: str
    target_gap_ids: list[str]
    suggested_tools: list[str]
    tool_scope: ToolScopeResult
    scope_hash: str
    budget: BudgetEnvelope


class PlannerPlan(TypedDict, total=False):
    schema_version: int
    tasks: list[AssignmentContract]
    planning_notes: str
    budget: BudgetEnvelope


class CoverageContract(TypedDict):
    required_dimensions: list[str]
    covered_dimensions: list[str]
    missing_dimensions: list[str]
    score: float


class ChildResultContract(TypedDict, total=False):
    schema_version: int
    run_id: str
    round: int
    child_id: str
    subtask_id: str
    scope_hash: str
    objective: str
    target_gap_ids: list[str]
    status: Literal["success", "partial", "failed", "timeout", "cancelled"]
    coverage: CoverageContract
    facts: list[dict[str, Any]]
    calculations: list[dict[str, Any]]
    gaps: list[dict[str, Any]]
    errors: list[dict[str, Any]]
    summary: str
    runtime: dict[str, Any]
    budget: BudgetEnvelope
    usage: UsageItem


GateVerdictContract = TypedDict(
    "GateVerdictContract",
    {
        "schema_version": int,
        "round": int,
        "pass": bool,
        "usable": bool,
        "recommended_action": Literal["accept", "retry", "finalize_partial", "fail"],
        "accepted_facts": list[dict[str, Any]],
        "accepted_claims": list[dict[str, Any]],
        "coverage": CoverageContract,
        "unresolved_gaps": list[dict[str, Any]],
        "conflicts": list[dict[str, Any]],
        "violations": list[dict[str, Any]],
        "terminal_counts": dict[str, int],
        "usable_results": list[ChildResultContract],
    },
    total=False,
)


class HarnessMaterial(TypedDict, total=False):
    result_path: str
    accepted_result: ChildResultContract
    evidence_references: list[dict[str, Any]]


class HarnessWriterContract(TypedDict, total=False):
    schema_version: int
    original_request: str
    accepted_materials: list[HarnessMaterial]
    readonly_tools: list[str]
    required_dimensions: list[str]
    report_instructions: list[str]
    output_format: str
    forbid_internal_references: bool
    body_only: bool


class PlannerProtocol(Protocol):
    def __call__(self, request: PlannerRequest) -> Awaitable[PlannerPlan]: ...


class ToolScopeProtocol(Protocol):
    def __call__(self, request: ToolScopeRequest) -> ToolScopeResult: ...


class GateProtocol(Protocol):
    def __call__(
        self, results: Sequence[ChildResultContract]
    ) -> GateVerdictContract: ...


class HarnessWriterProtocol(Protocol):
    def __call__(self, contract: HarnessWriterContract) -> Awaitable[str]: ...


@dataclass(frozen=True)
class CoverageAssessment:
    required_dimensions: tuple[str, ...]
    covered_dimensions: tuple[str, ...]
    missing_dimensions: tuple[str, ...]
    score: float

    @property
    def complete(self) -> bool:
        return bool(self.required_dimensions) and not self.missing_dimensions

    def as_contract(self) -> CoverageContract:
        return {
            "required_dimensions": list(self.required_dimensions),
            "covered_dimensions": list(self.covered_dimensions),
            "missing_dimensions": list(self.missing_dimensions),
            "score": self.score,
        }


@dataclass(frozen=True)
class BudgetAllocation:
    child_count: int
    parallel_limit: int
    child: BudgetEnvelope
    finalization: BudgetEnvelope


class FeasibilityEstimate(TypedDict):
    schema_version: int
    inputs: dict[str, Any]
    history: dict[str, Any]
    single: dict[str, Any]
    delegated: dict[str, Any]
    decision: dict[str, Any]


class GapHandlingDecision(TypedDict):
    schema_version: int
    action: Literal["complete", "self_supplement", "followup_child", "disclose_gap"]
    reason: str
    gap_ids: list[str]
    dimensions: list[str]
    attempt: int
    max_attempts: int
    terminal: bool


def _safe_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def normalize_string_list(
    value: Any,
    *,
    limit: int,
    allowed: set[str] | frozenset[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Normalize an untrusted JSON array without iterating scalar values."""

    safe_limit = max(0, _safe_int(limit, 0))
    if not isinstance(value, list) or safe_limit == 0:
        return []
    allow = set(allowed) if allowed is not None else None
    normalized: list[str] = []
    for item in value:
        if item is None or isinstance(item, (bool, Mapping, list, tuple, set)):
            continue
        text = str(item).strip()
        if not text or (allow is not None and text not in allow):
            continue
        if text not in normalized:
            normalized.append(text)
        if len(normalized) >= safe_limit:
            break
    return normalized


def narrow_tool_scope(request: ToolScopeRequest) -> ToolScopeResult:
    """Intersect a child suggestion with the parent's available/denied tools."""

    available = normalize_string_list(request.get("available_tools"), limit=512)
    denied = normalize_string_list(request.get("denied_tools"), limit=512)
    denied_set = set(denied)
    candidates = [item for item in available if item not in denied_set]
    suggested = normalize_string_list(
        request.get("suggested_tools"), limit=512, allowed=set(candidates)
    )
    allowed = suggested or candidates
    reasons: list[str] = []
    if suggested:
        reasons.append("suggested_tools_intersected_with_parent_allowlist")
    else:
        reasons.append("parent_allowlist_used")
    if denied_set:
        reasons.append("parent_denied_tools_removed")
    return {
        "allowed_tools": allowed,
        "denied_tools": [item for item in denied if item in set(available)],
        "reasons": reasons,
    }


def _token_count(value: Any) -> int:
    try:
        if isinstance(value, bool):
            return 0
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def normalize_usage(usage: Any) -> dict[str, int] | None:
    """Normalize provider/harness usage without importing runtime config."""

    if not isinstance(usage, dict):
        return None

    def first_number(*keys: str) -> int | None:
        for key in keys:
            if key not in usage or isinstance(usage[key], bool):
                continue
            try:
                value = int(usage[key])
            except (TypeError, ValueError, OverflowError):
                continue
            if value >= 0:
                return value
        return None

    input_tokens = first_number(
        "input_tokens",
        "inputTokens",
        "tokensInput",
        "prompt_tokens",
        "promptTokens",
        "input",
    )
    output_tokens = first_number(
        "output_tokens",
        "outputTokens",
        "tokensOutput",
        "completion_tokens",
        "completionTokens",
        "output",
    )
    cached_input_tokens = first_number(
        "cached_input_tokens",
        "cachedInputTokens",
        "cached_tokens",
        "prompt_cache_hit_tokens",
    )
    details = usage.get("prompt_tokens_details")
    if cached_input_tokens is None and isinstance(details, dict):
        value = details.get("cached_tokens")
        if not isinstance(value, bool):
            try:
                parsed = int(value)
            except (TypeError, ValueError, OverflowError):
                parsed = -1
            if parsed >= 0:
                cached_input_tokens = parsed
    if input_tokens is None and output_tokens is None:
        return None
    return {
        "input_tokens": input_tokens if input_tokens is not None else 0,
        "output_tokens": output_tokens if output_tokens is not None else 0,
        "cached_input_tokens": (
            cached_input_tokens if cached_input_tokens is not None else 0
        ),
    }


def billable_input_tokens(
    input_tokens: int,
    cached_input_tokens: int,
    cache_discount_percent: int,
) -> float:
    """Apply a cache discount without changing reported real token totals."""

    total = _token_count(input_tokens)
    cached = min(total, _token_count(cached_input_tokens))
    discount = max(0, min(100, _token_count(cache_discount_percent)))
    return float(total - cached) + cached * discount / 100.0


def empty_usage_item() -> UsageItem:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "prompt_cache_miss_tokens": 0,
        "calls": 0,
    }


def _merge_usage(target: UsageItem, usage: Any, *, calls: int = 1) -> None:
    normalized = normalize_usage(usage) or {}
    input_tokens = max(0, int(normalized.get("input_tokens") or 0))
    cached = min(input_tokens, max(0, int(normalized.get("cached_input_tokens") or 0)))
    target["input_tokens"] += input_tokens
    target["output_tokens"] += max(0, int(normalized.get("output_tokens") or 0))
    target["cached_input_tokens"] += cached
    if isinstance(usage, Mapping):
        target["prompt_cache_miss_tokens"] += max(
            0, int(usage.get("prompt_cache_miss_tokens") or 0)
        )
    target["calls"] += max(0, int(calls))


class UsageAccumulator:
    """Thread-safe usage ledger grouped by stage, round, child, and model."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._total = empty_usage_item()
        self._by_stage: dict[str, UsageItem] = {}
        self._by_round: dict[str, UsageItem] = {}
        self._by_child: dict[str, UsageItem] = {}
        self._by_model: dict[str, UsageItem] = {}

    def add(
        self,
        usage: Any,
        *,
        stage: str,
        round_no: int | None = None,
        child_id: str | None = None,
        model: str | None = None,
    ) -> None:
        if normalize_usage(usage) is None:
            return
        with self._lock:
            _merge_usage(self._total, usage)
            stage_item = self._by_stage.setdefault(str(stage), empty_usage_item())
            _merge_usage(stage_item, usage)
            if round_no is not None:
                round_item = self._by_round.setdefault(
                    str(int(round_no)), empty_usage_item()
                )
                _merge_usage(round_item, usage)
            if child_id:
                child_item = self._by_child.setdefault(
                    str(child_id), empty_usage_item()
                )
                _merge_usage(child_item, usage)
            model_key = (
                str(model or "configured-default").strip() or "configured-default"
            )
            model_item = self._by_model.setdefault(model_key, empty_usage_item())
            _merge_usage(model_item, usage)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "total": dict(self._total),
                "by_stage": {key: dict(value) for key, value in self._by_stage.items()},
                "by_round": {key: dict(value) for key, value in self._by_round.items()},
                "by_child": {key: dict(value) for key, value in self._by_child.items()},
                "by_model": {key: dict(value) for key, value in self._by_model.items()},
            }


def _positive_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _usage_total_tokens(value: Any) -> float | None:
    payload = value.get("total") if isinstance(value, Mapping) else None
    if isinstance(payload, Mapping):
        value = payload
    normalized = normalize_usage(value)
    if normalized is None:
        return None
    total = int(normalized.get("input_tokens") or 0) + int(
        normalized.get("output_tokens") or 0
    )
    return float(total) if total > 0 else None


def _history_observation(value: Any) -> dict[str, Any] | None:
    """Normalize chat JSONL or automation observability into one sample."""

    if not isinstance(value, Mapping):
        return None
    orchestration = value.get("orchestration")
    payload = orchestration if isinstance(orchestration, Mapping) else value
    estimate = payload.get("feasibility_estimate")
    estimate_inputs = (
        estimate.get("inputs")
        if isinstance(estimate, Mapping) and isinstance(estimate.get("inputs"), Mapping)
        else {}
    )
    decision = payload.get("research_decision")
    decision = decision if isinstance(decision, Mapping) else {}
    dimension_count = _positive_number(estimate_inputs.get("dimension_count"))
    if dimension_count is None:
        dimensions = decision.get("required_dimensions")
        if isinstance(dimensions, Sequence) and not isinstance(
            dimensions, (str, bytes)
        ):
            dimension_count = _positive_number(len(dimensions))
    child_runs = payload.get("subagent_runs")
    if (
        dimension_count is None
        and isinstance(child_runs, Sequence)
        and not isinstance(child_runs, (str, bytes))
    ):
        historical_dimensions = {
            str(dimension).strip()
            for item in child_runs
            if isinstance(item, Mapping)
            for dimension in (
                item.get("done_when")
                if isinstance(item.get("done_when"), Sequence)
                and not isinstance(item.get("done_when"), (str, bytes))
                else ()
            )
            if str(dimension).strip()
        }
        dimension_count = _positive_number(len(historical_dimensions))
    source_count = _positive_number(estimate_inputs.get("source_count"))
    if source_count is None:
        source_count = _positive_number(payload.get("source_count"))
    if (
        source_count is None
        and isinstance(child_runs, Sequence)
        and not isinstance(child_runs, (str, bytes))
    ):
        historical_sources = {
            str(tool).strip()
            for item in child_runs
            if isinstance(item, Mapping)
            for tool in (
                item.get("tools")
                if isinstance(item.get("tools"), Sequence)
                and not isinstance(item.get("tools"), (str, bytes))
                else ()
            )
            if str(tool).strip() and str(tool).strip() != "load_analysis_guide"
        }
        source_count = _positive_number(len(historical_sources))
    if dimension_count is None or source_count is None:
        return None
    usage_candidates = (
        payload.get("usage_actual"),
        payload.get("usage_breakdown"),
        payload.get("usage"),
        value.get("usage_actual"),
        value.get("usage_breakdown"),
        value.get("usage"),
    )
    tokens = next(
        (
            amount
            for candidate in usage_candidates
            if (amount := _usage_total_tokens(candidate)) is not None
        ),
        None,
    )
    duration_ms = _positive_number(payload.get("duration_ms")) or _positive_number(
        value.get("duration_ms")
    )
    if (
        duration_ms is None
        and isinstance(child_runs, Sequence)
        and not isinstance(child_runs, (str, bytes))
    ):
        child_durations = [
            number
            for item in child_runs
            if isinstance(item, Mapping)
            and (number := _positive_number(item.get("duration_ms"))) is not None
        ]
        if child_durations:
            duration_ms = max(child_durations)
    if tokens is None or duration_ms is None:
        return None
    child_total = _safe_int(payload.get("child_total"), -1)
    mode = str(payload.get("execution_strategy") or "").strip().lower()
    if mode not in {"single", "delegated"}:
        mode = "single" if child_total == 0 else "delegated"
    units = max(1.0, dimension_count * source_count)
    return {
        "mode": mode,
        "tokens_per_unit": tokens / units,
        "duration_ms_per_unit": duration_ms / units,
    }


def _percentile(values: Sequence[float], percentile: float) -> float | None:
    samples = sorted(float(item) for item in values if item > 0)
    if not samples:
        return None
    position = (len(samples) - 1) * min(1.0, max(0.0, percentile))
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return samples[lower]
    weight = position - lower
    return samples[lower] * (1.0 - weight) + samples[upper] * weight


def estimate_research_feasibility(
    *,
    dimension_count: int,
    source_count: int,
    available_tokens: int,
    available_time_ms: int,
    history_records: Sequence[Mapping[str, Any]] | None = None,
    percentile: float = 0.75,
    parallel_limit: int = 2,
    max_single_units: int = 8,
    single_tokens_per_unit: int = 7_500,
    single_duration_ms_per_unit: int = 9_000,
    delegated_tokens_per_unit: int = 9_000,
    delegated_duration_ms_per_unit: int = 10_000,
    delegated_base_tokens: int = 12_000,
    delegated_base_duration_ms: int = 18_000,
) -> FeasibilityEstimate:
    """Estimate main-agent solo work versus bounded parallel assistance.

    Rules always provide the baseline.  Compatible historical chat and
    automation observations replace per-unit rules at the requested percentile;
    malformed or incomplete records are ignored and surfaced as a fallback.
    No asset-specific dimension or module knowledge lives in this estimator.
    """

    dimensions = max(1, _safe_int(dimension_count, 1))
    sources = max(1, _safe_int(source_count, 1))
    units = dimensions * sources
    available_token_count = max(0, _safe_int(available_tokens, 0))
    available_duration = max(0, _safe_int(available_time_ms, 0))
    workers = max(1, _safe_int(parallel_limit, 1))
    percentile_value = min(1.0, max(0.0, float(percentile)))

    observations = [
        observation
        for item in history_records or ()
        if (observation := _history_observation(item)) is not None
    ]
    by_mode = {
        mode: [item for item in observations if item["mode"] == mode]
        for mode in ("single", "delegated")
    }
    rule_single_tokens_per_unit = max(1.0, float(single_tokens_per_unit))
    rule_single_duration_per_unit = max(1.0, float(single_duration_ms_per_unit))
    rule_delegated_tokens_per_unit = max(1.0, float(delegated_tokens_per_unit))
    rule_delegated_duration_per_unit = max(
        1.0, float(delegated_duration_ms_per_unit)
    )
    delegated_token_overhead = max(0, _safe_int(delegated_base_tokens, 0))
    delegated_duration_overhead = max(
        0, _safe_int(delegated_base_duration_ms, 0)
    )
    single_token_unit = _percentile(
        [item["tokens_per_unit"] for item in by_mode["single"]], percentile_value
    )
    single_duration_unit = _percentile(
        [item["duration_ms_per_unit"] for item in by_mode["single"]],
        percentile_value,
    )
    delegated_token_unit = _percentile(
        [item["tokens_per_unit"] for item in by_mode["delegated"]],
        percentile_value,
    )
    delegated_duration_unit = _percentile(
        [item["duration_ms_per_unit"] for item in by_mode["delegated"]],
        percentile_value,
    )
    single_tokens = math.ceil(
        units * (single_token_unit or rule_single_tokens_per_unit)
    )
    single_duration_ms = math.ceil(
        units * (single_duration_unit or rule_single_duration_per_unit)
    )
    delegated_tokens = math.ceil(
        delegated_token_overhead
        + units * (delegated_token_unit or rule_delegated_tokens_per_unit)
    )
    delegated_duration_ms = math.ceil(
        delegated_duration_overhead
        + math.ceil(units / workers)
        * (delegated_duration_unit or rule_delegated_duration_per_unit)
    )
    single_feasible = bool(
        units <= max(1, _safe_int(max_single_units, 1))
        and single_tokens <= available_token_count
        and single_duration_ms <= available_duration
    )
    reasons: list[str] = []
    if units > max(1, _safe_int(max_single_units, 1)):
        reasons.append("complexity_exceeds_single_unit_limit")
    if single_tokens > available_token_count:
        reasons.append("single_token_estimate_exceeds_budget")
    if single_duration_ms > available_duration:
        reasons.append("single_time_estimate_exceeds_budget")
    if not reasons:
        reasons.append("single_within_complexity_token_and_time_limits")
    return {
        "schema_version": 1,
        "inputs": {
            "dimension_count": dimensions,
            "source_count": sources,
            "complexity_units": units,
            "available_tokens": available_token_count,
            "available_time_ms": available_duration,
            "parallel_limit": workers,
        },
        "history": {
            "percentile": percentile_value,
            "accepted_samples": len(observations),
            "single_samples": len(by_mode["single"]),
            "delegated_samples": len(by_mode["delegated"]),
            "basis": "rules+history" if observations else "rules",
            "fallback_reason": "" if observations else "no_compatible_history",
        },
        "single": {
            "estimated_tokens": single_tokens,
            "estimated_duration_ms": single_duration_ms,
            "feasible": single_feasible,
            "basis": "history_percentile" if by_mode["single"] else "rules",
        },
        "delegated": {
            "estimated_tokens": delegated_tokens,
            "estimated_duration_ms": delegated_duration_ms,
            "feasible": delegated_tokens <= available_token_count
            and delegated_duration_ms <= available_duration,
            "basis": "history_percentile" if by_mode["delegated"] else "rules",
        },
        "decision": {
            "recommended_strategy": "single" if single_feasible else "delegated",
            "reason_codes": reasons,
            "estimated_parallel_time_saved_ms": max(
                0, single_duration_ms - delegated_duration_ms
            ),
            "estimated_delegation_token_overhead": max(
                0, delegated_tokens - single_tokens
            ),
        },
    }


def decide_gap_handling(
    unresolved_gaps: Sequence[Mapping[str, Any]] | None,
    *,
    available_main_tools: Sequence[str] | None,
    followup_capacity: int,
    attempt: int,
    max_attempts: int,
    remaining_time_ms: int | None,
    budget_overrun: bool,
    prefer_followup: bool = False,
) -> GapHandlingDecision:
    """Choose one bounded, auditable main-agent response to evidence gaps."""

    gaps = [dict(item) for item in unresolved_gaps or () if isinstance(item, Mapping)]
    gap_ids = [
        str(item.get("gap_id") or f"gap-{index}") for index, item in enumerate(gaps, 1)
    ]
    dimensions = list(
        dict.fromkeys(
            str(item.get("dimension") or "").strip()
            for item in gaps
            if str(item.get("dimension") or "").strip()
        )
    )
    safe_attempt = max(0, _safe_int(attempt, 0))
    safe_max = max(0, _safe_int(max_attempts, 0))
    tool_count = len(normalize_string_list(list(available_main_tools or ()), limit=512))
    capacity = max(0, _safe_int(followup_capacity, 0))
    remaining = (
        None if remaining_time_ms is None else max(0, _safe_int(remaining_time_ms, 0))
    )

    def result(
        action: Literal[
            "complete", "self_supplement", "followup_child", "disclose_gap"
        ],
        reason: str,
        *,
        terminal: bool,
    ) -> GapHandlingDecision:
        return {
            "schema_version": 1,
            "action": action,
            "reason": reason,
            "gap_ids": gap_ids,
            "dimensions": dimensions,
            "attempt": safe_attempt,
            "max_attempts": safe_max,
            "terminal": terminal,
        }

    if not gaps:
        return result("complete", "no_unresolved_gap", terminal=True)
    if budget_overrun:
        return result("disclose_gap", "token_budget_overrun", terminal=True)
    if remaining is not None and remaining < 10_000:
        return result("disclose_gap", "insufficient_wall_clock", terminal=True)
    if prefer_followup and capacity > 0 and safe_attempt < safe_max:
        return result(
            "followup_child", "failed_or_timed_out_packet_needs_retry", terminal=False
        )
    if tool_count > 0:
        return result(
            "self_supplement", "main_agent_readonly_tools_available", terminal=True
        )
    if capacity > 0 and safe_attempt < safe_max:
        return result(
            "followup_child", "main_agent_lacks_required_readonly_tool", terminal=False
        )
    if safe_attempt >= safe_max:
        return result("disclose_gap", "followup_retry_limit_reached", terminal=True)
    return result("disclose_gap", "no_safe_supplement_route", terminal=True)


class TokenBudget:
    """Concurrent token budget using the same cache discount as point billing."""

    def __init__(
        self,
        input_limit: int,
        output_limit: int,
        *,
        final_input_reserve: int = 20_000,
        final_output_reserve: int = 4_096,
        fallback_input_reserve: int = 0,
        fallback_output_reserve: int = 0,
        cache_discount_percent: int = 50,
    ) -> None:
        self.input_limit = max(0, int(input_limit))
        self.output_limit = max(0, int(output_limit))
        self.final_input_reserve = min(
            self.input_limit, max(0, int(final_input_reserve))
        )
        self.final_output_reserve = min(
            self.output_limit, max(0, int(final_output_reserve))
        )
        self.fallback_input_reserve = min(
            max(0, self.input_limit - self.final_input_reserve),
            max(0, int(fallback_input_reserve)),
        )
        self.fallback_output_reserve = min(
            max(0, self.output_limit - self.final_output_reserve),
            max(0, int(fallback_output_reserve)),
        )
        self.cache_discount_percent = max(0, min(100, int(cache_discount_percent)))
        self._lock = threading.Lock()
        self._next_id = 1
        self._reserved: dict[int, tuple[int, int, str]] = {}
        self._actual_input = 0
        self._reported_input = 0
        self._reported_cached_input = 0
        self._actual_output = 0
        self._overrun = False
        self._reservation_misses = 0

    def _caps(self, tier: str) -> tuple[int, int]:
        if tier == "fallback":
            return self.input_limit, self.output_limit
        if tier == "final":
            return (
                self.input_limit - self.fallback_input_reserve,
                self.output_limit - self.fallback_output_reserve,
            )
        return (
            self.input_limit
            - self.final_input_reserve
            - self.fallback_input_reserve,
            self.output_limit
            - self.final_output_reserve
            - self.fallback_output_reserve,
        )

    def reserve(
        self,
        input_tokens: int,
        output_tokens: int,
        *,
        final: bool = False,
        fallback: bool = False,
    ) -> int | None:
        """Reserve one budget layer.

        Regular work cannot borrow from either finalization layer.  Final
        synthesis may use its own layer but not the fallback layer, while the
        fallback distill call may use any remaining total capacity.
        """
        input_need = max(0, int(input_tokens))
        output_need = max(0, int(output_tokens))
        tier = "fallback" if fallback else "final" if final else "regular"
        with self._lock:
            reserved_input = sum(item[0] for item in self._reserved.values())
            reserved_output = sum(item[1] for item in self._reserved.values())
            input_cap, output_cap = self._caps(tier)
            if self._actual_input + reserved_input + input_need > input_cap:
                return None
            if self._actual_output + reserved_output + output_need > output_cap:
                return None
            reservation = self._next_id
            self._next_id += 1
            self._reserved[reservation] = (input_need, output_need, tier)
            return reservation

    def allocate_children(self, requested_children: int) -> dict[str, int]:
        """Return an equal hard allowance from the child/parent work layer."""
        count = max(1, int(requested_children))
        with self._lock:
            reserved_input = sum(item[0] for item in self._reserved.values())
            reserved_output = sum(item[1] for item in self._reserved.values())
            input_cap, output_cap = self._caps("regular")
            return {
                "input_tokens": max(
                    0, input_cap - self._actual_input - reserved_input
                )
                // count,
                "output_tokens": max(
                    0, output_cap - self._actual_output - reserved_output
                )
                // count,
            }

    def commit(self, reservation: int | None, usage: Any) -> None:
        normalized = normalize_usage(usage) or {}
        with self._lock:
            expected = (
                self._reserved.pop(int(reservation), (0, 0, "regular"))
                if reservation
                else (0, 0, "regular")
            )
            reported_input = max(0, int(normalized.get("input_tokens") or 0))
            cached_input = min(
                reported_input,
                max(0, int(normalized.get("cached_input_tokens") or 0)),
            )
            actual_input = math.ceil(
                billable_input_tokens(
                    reported_input,
                    cached_input,
                    self.cache_discount_percent,
                )
            )
            actual_output = max(0, int(normalized.get("output_tokens") or 0))
            self._reported_input += reported_input
            self._reported_cached_input += cached_input
            self._actual_input += actual_input
            self._actual_output += actual_output
            if actual_input > expected[0] or actual_output > expected[1]:
                self._reservation_misses += 1
            input_cap, output_cap = self._caps(expected[2])
            if self._actual_input > input_cap or self._actual_output > output_cap:
                self._overrun = True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "limit": {
                    "input_tokens": self.input_limit,
                    "output_tokens": self.output_limit,
                },
                "actual": {
                    "input_tokens": self._actual_input,
                    "output_tokens": self._actual_output,
                },
                "reported_actual": {
                    "input_tokens": self._reported_input,
                    "cached_input_tokens": self._reported_cached_input,
                    "output_tokens": self._actual_output,
                },
                "cache_discount_percent": self.cache_discount_percent,
                "reserved": {
                    "input_tokens": sum(item[0] for item in self._reserved.values()),
                    "output_tokens": sum(item[1] for item in self._reserved.values()),
                },
                "final_reserve": {
                    "input_tokens": self.final_input_reserve,
                    "output_tokens": self.final_output_reserve,
                },
                "fallback_reserve": {
                    "input_tokens": self.fallback_input_reserve,
                    "output_tokens": self.fallback_output_reserve,
                },
                "work_cap": {
                    "input_tokens": self._caps("regular")[0],
                    "output_tokens": self._caps("regular")[1],
                },
                "overrun": self._overrun,
                "reservation_misses": self._reservation_misses,
            }


def allocate_child_budget(
    input_tokens: int,
    output_tokens: int,
    *,
    requested_children: int = 2,
    max_children: int = 3,
    parallel_limit: int = 2,
    final_input_reserve: int = 20_000,
    final_output_reserve: int = 4_096,
    child_soft_timeout_sec: float = 120.0,
    child_hard_timeout_sec: float = 150.0,
) -> BudgetAllocation:
    """Deterministically split a future chat-orchestration budget."""

    safe_max = max(1, int(max_children))
    child_count = max(1, min(safe_max, int(requested_children)))
    concurrency = max(1, min(child_count, int(parallel_limit)))
    total_input = max(0, int(input_tokens))
    total_output = max(0, int(output_tokens))
    reserve_input = min(total_input, max(0, int(final_input_reserve)))
    reserve_output = min(total_output, max(0, int(final_output_reserve)))
    soft = max(0.0, float(child_soft_timeout_sec))
    hard = max(soft, float(child_hard_timeout_sec))
    return BudgetAllocation(
        child_count=child_count,
        parallel_limit=concurrency,
        child={
            "input_tokens": (total_input - reserve_input) // child_count,
            "output_tokens": (total_output - reserve_output) // child_count,
            "soft_timeout_sec": soft,
            "hard_timeout_sec": hard,
        },
        finalization={
            "input_tokens": reserve_input,
            "output_tokens": reserve_output,
        },
    )


def assignment_scope_hash(assignment: Mapping[str, Any]) -> str:
    normalized = {
        "packet_type": str(assignment.get("packet_type") or ""),
        "objective": re.sub(
            r"\s+", " ", str(assignment.get("objective") or "")
        ).strip(),
        "named_dimensions": sorted(
            normalize_string_list(assignment.get("named_dimensions"), limit=64)
        ),
        "required_dimensions": sorted(
            normalize_string_list(assignment.get("required_dimensions"), limit=64)
        ),
        "source_requirements": sorted(
            normalize_string_list(assignment.get("source_requirements"), limit=32)
        ),
        "guide_type": str(assignment.get("guide_type") or ""),
        "require_source_fallback": bool(
            assignment.get("require_source_fallback")
        ),
        "require_dual_source": bool(assignment.get("require_dual_source")),
        "delegation_reason": str(assignment.get("delegation_reason") or ""),
        "target_gap_ids": sorted(
            normalize_string_list(assignment.get("target_gap_ids"), limit=16)
        ),
    }
    # Stage metadata is additive: legacy assignments keep byte-identical hashes,
    # while future D2 assignments cannot deduplicate across snapshot scopes.
    from .assignment_contract import assignment_stage_value

    stage_fields = assignment_stage_value(assignment)
    normalized.update(
        {key: value for key, value in stage_fields.items() if value is not None}
    )
    if "group_keys" in normalized:
        normalized["group_keys"] = sorted(normalized["group_keys"])
    encoded = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def assess_coverage(
    required_dimensions: Any,
    covered_dimensions: Any,
    *,
    has_material: bool = True,
    limit: int = 64,
) -> CoverageAssessment:
    required = normalize_string_list(required_dimensions, limit=limit)
    covered_candidates = normalize_string_list(covered_dimensions, limit=limit)
    required_set = set(required)
    covered = (
        [item for item in covered_candidates if item in required_set]
        if has_material
        else []
    )
    covered_set = set(covered)
    missing = [item for item in required if item not in covered_set]
    score = (len(covered) / len(required)) if required else 0.0
    return CoverageAssessment(tuple(required), tuple(covered), tuple(missing), score)


REPORT_BODY_INTERNAL_REFERENCE_RE = re.compile(
    r"(?:\bchild(?:ren)?(?:_[0-9]+)?\b|\bevidence(?:_path|_locator)?\b|"
    r"\bderived(?:/|\b)|result\.json|accepted_child_materials|"
    r"维度核对|结论边界|成稿降级原因|必答维度|分项材料|"
    r"已有分项材料支持|未覆盖该维度|审计字段|成稿机制)",
    re.IGNORECASE,
)


def report_body_contains_internal_reference(value: str) -> bool:
    """Return True when a reader-facing body leaks harness audit locators."""

    return bool(REPORT_BODY_INTERNAL_REFERENCE_RE.search(str(value or "")))


def sanitize_report_body(value: str) -> str:
    """Remove reader-facing audit/process leakage without rewriting analysis."""

    text = str(value or "")
    text = re.sub(r"(?im)^.*\[证据已落盘\].*(?:\n|$)", "", text)
    text = "\n".join(
        line
        for line in text.splitlines()
        if not REPORT_BODY_INTERNAL_REFERENCE_RE.search(line)
    )
    text = REPORT_BODY_INTERNAL_REFERENCE_RE.sub("", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*$\n?", "", text)
    text = re.sub(r"[ \t]+$", "", text, flags=re.MULTILINE)
    return re.sub(r"\n{3,}", "\n\n", text).strip(" -_:：\n")


_DSML_TOOL_MARKER_RE = re.compile(r"[|｜]{2}\s*DSML\s*[|｜]{2}", re.IGNORECASE)
_TOOL_CALL_XML_SIGNAL_RE = re.compile(
    r"<\s*/?\s*(?:tool_calls?|invoke|parameter)\b", re.IGNORECASE
)
_TOOL_CALL_XML_BLOCK_RES = (
    re.compile(
        r"<\s*tool_calls?\b[^>]*>.*?<\s*/\s*tool_calls?\s*>",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"<\s*invoke\b[^>]*>.*?<\s*/\s*invoke\s*>",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"<\s*parameter\b[^>]*>.*?<\s*/\s*parameter\s*>",
        re.IGNORECASE | re.DOTALL,
    ),
)
_UNCLOSED_TOOL_CALL_XML_RE = re.compile(
    r"<\s*(?:tool_calls?|invoke|parameter)\b[^>]*>.*\Z",
    re.IGNORECASE | re.DOTALL,
)


def strip_unparsed_tool_call_xml(value: Any) -> str:
    """Remove model-emitted tool-call XML while retaining surrounding prose."""

    text = str(value or "")
    normalized = _DSML_TOOL_MARKER_RE.sub("", text)
    if not _TOOL_CALL_XML_SIGNAL_RE.search(normalized):
        return text
    for block_re in _TOOL_CALL_XML_BLOCK_RES:
        normalized = block_re.sub("", normalized)
    normalized = _UNCLOSED_TOOL_CALL_XML_RE.sub("", normalized)
    return "\n".join(
        line.rstrip()
        for line in normalized.splitlines()
        if line.strip() and not _TOOL_CALL_XML_SIGNAL_RE.search(line)
    ).strip()


_NUM_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")


def collect_numeric_tokens(*texts: str, limit: int = 40) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for match in _NUM_RE.finditer(text or ""):
            token = match.group(0)
            if token in seen:
                continue
            seen.add(token)
            found.append(token)
            if len(found) >= max(0, int(limit)):
                return found
    return found


_DEPTH_RE = re.compile(r"全面(?:分析|评估)|深度(?:分析|研究|评估)|完整分析")
_CROSS_SOURCE_RE = re.compile(
    r"多源|多渠道|交叉(?:验证|核验|对照)|多个来源|"
    r"(?:两|2|多)轮核验|行情.*(?:公告|研报|新闻|资金)|"
    r"(?:公告|研报|新闻|资金).*(?:行情|公告|研报|新闻|资金)"
)
_COMPARE_RE = re.compile(r"比较|对比|横向|产业链|上中下游|同业")
_LONG_REPORT_RE = re.compile(
    r"长报告|完整(?:的)?(?:分析)?报告|详细(?:的)?报告|深度报告|"
    r"完整详实|结构化(?:的)?\s*Markdown|对比表"
)
_QUICK_LOOKUP_RE = re.compile(
    r"(?:查(?:一下|询)?|看一下|告诉我)?\s*"
    r"(?:最新|现在|当前|今日|今天)?\s*"
    r"(?:价格|现价|行情|涨跌|涨幅|净值|估值|成交量|代码|公告|研报)"
    r"|(?:现在|当前|今天).{0,8}(?:多少|多少钱|涨|跌)"
    r"|最近(?:表现|走势)(?:如何|怎么样|怎么)?"
)
_EXPLICIT_SINGLE_SOURCE_RE = re.compile(
    r"(?:只|仅)(?:查|看|用|基于|参考).{0,16}"
    r"(?:行情|公告|研报|新闻|资金流|净值|网页|来源|数据源)"
    r"|单一(?:来源|数据源)"
)
_QUANTIFIED_TARGET_RE = re.compile(
    r"(?P<count>[2-9]|两|二|三|四|五|六|七|八|九)"
    r"\s*(?:只|个|类)\s*(?:A股|港股|美股|股票|基金|ETF|etf|标的|代表)",
    re.IGNORECASE,
)
_EXPLICIT_MULTI_TARGET_RE = re.compile(
    r"(?:比较|对比|横向|综合).{0,12}(?:这些|上述|以下|两者|三者|它们|多(?:只|个|类))"
    r"|(?:这些|上述|以下|两者|三者|它们|多(?:只|个|类)).{0,12}(?:比较|对比|横向|综合)",
    re.IGNORECASE,
)
_CHINESE_COUNT = {
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def _canonical_target_symbol(value: str) -> str:
    normalized = str(value or "").strip().upper()
    reference = resolve_asset_reference(normalized)
    return reference.canonical if reference is not None else normalized


def _target_descriptor(value: Any) -> tuple[str, set[str]] | None:
    raw_values: list[str] = []
    if isinstance(value, Mapping):
        for key in ("symbol", "code", "ticker", "name", "asset_name"):
            raw = value.get(key)
            if isinstance(raw, str) and raw.strip():
                raw_values.append(raw.strip())
    elif isinstance(value, str) and value.strip():
        raw_values.append(value.strip())
    if not raw_values:
        return None

    aliases: set[str] = set()
    symbol_ids: list[str] = []
    for raw in raw_values:
        upper = raw.upper()
        aliases.add(upper)
        for located in get_asset_registry().find_references(raw):
            symbol_id = located.reference.canonical
            if symbol_id:
                symbol_ids.append(symbol_id)
                aliases.add(symbol_id)
        for part in re.split(r"[\s,，/|()（）\[\]]+", upper):
            part = part.strip()
            if len(part) >= 2:
                aliases.add(part)
    identity = symbol_ids[0] if symbol_ids else raw_values[0].strip().upper()
    return identity, aliases


def _target_is_mentioned(
    descriptor: tuple[str, set[str]], request_text: str, request_symbols: set[str]
) -> bool:
    identity, aliases = descriptor
    if _canonical_target_symbol(identity) in request_symbols:
        return True
    upper_text = request_text.upper()
    for alias in aliases:
        canonical = _canonical_target_symbol(alias)
        if canonical in request_symbols:
            return True
        if re.fullmatch(r"[A-Z0-9.$:]+", alias):
            if re.search(rf"(?<![A-Z0-9]){re.escape(alias)}(?![A-Z0-9])", upper_text):
                return True
        elif len(alias) >= 2 and alias in upper_text:
            return True
    return False


def _target_count(
    request_text: str, symbols: Sequence[str] | None, context: Mapping[str, Any] | None
) -> int:
    rule_indicators = {
        str(value or "").strip().upper()
        for item in extract_structured_rule_contract(request_text).get("indicators")
        or []
        if isinstance(item, Mapping)
        for value in (item.get("raw"), item.get("name"))
    }
    request_symbols = {
        item.reference.canonical
        for item in get_asset_registry().find_references(request_text)
        if item.reference.raw.upper() not in rule_indicators
    }
    targets = set(request_symbols)
    candidates: list[Any] = list(symbols or [])
    if isinstance(context, Mapping):
        for key in ("symbols", "targets", "entities"):
            value = context.get(key)
            if isinstance(value, Sequence) and not isinstance(
                value, (str, bytes, bytearray)
            ):
                candidates.extend(value)
        explicit = context.get("asset_count")
        if not isinstance(explicit, bool):
            try:
                explicit_count = max(0, int(explicit))
            except (TypeError, ValueError, OverflowError):
                explicit_count = 0
            if explicit_count > len(targets) and _EXPLICIT_MULTI_TARGET_RE.search(
                request_text
            ):
                targets.update(f"__TARGET_{i}" for i in range(explicit_count))
    for candidate in candidates:
        descriptor = _target_descriptor(candidate)
        if descriptor and _target_is_mentioned(
            descriptor, request_text, request_symbols
        ):
            targets.add(descriptor[0])
    for match in _QUANTIFIED_TARGET_RE.finditer(request_text):
        raw_count = match.group("count")
        quantified = _CHINESE_COUNT.get(
            raw_count, int(raw_count) if raw_count.isdigit() else 0
        )
        if quantified > len(targets):
            targets.update(f"__QUANTIFIED_{i}" for i in range(quantified))
    if re.search(r"多(?:只|个)\s*(?:股票|基金|ETF|etf|标的)", request_text):
        targets.update({"__MULTIPLE_0", "__MULTIPLE_1"})
    if _EXPLICIT_MULTI_TARGET_RE.search(request_text) and len(targets) < 2:
        targets.update({"__MULTIPLE_0", "__MULTIPLE_1"})
    return len(targets)


def evaluate_research_mode(
    request_text: str,
    symbols: Sequence[str] | None = None,
    context: Mapping[str, Any] | None = None,
) -> tuple[str, int, list[str]]:
    """Recommend single/orchestrated mode without mutating effective routing.

    The raw additive score remains observable, while explicit quick/single-source
    requests are held to ``single`` even if a comparison happens to reach the
    upgrade threshold.  This conservative guard is the M1 precision policy.
    """

    text = " ".join(str(request_text or "").split())
    reasons: list[str] = []
    score = 0
    depth = bool(_DEPTH_RE.search(text))
    if depth:
        score += 2
        reasons.append("depth_intent:+2")
    target_count = _target_count(text, symbols, context)
    if target_count >= 2:
        score += 2
        reasons.append(f"multiple_targets:{target_count}:+2")
    cross_source = bool(_CROSS_SOURCE_RE.search(text))
    if cross_source:
        score += 2
        reasons.append("cross_source_verification:+2")
    comparison = bool(_COMPARE_RE.search(text))
    if comparison:
        score += 1
        reasons.append("comparison_or_value_chain:+1")
    long_report = bool(_LONG_REPORT_RE.search(text))
    if long_report:
        score += 1
        reasons.append("long_report:+1")

    quick_context = (
        bool(context.get("is_quick_lookup")) if isinstance(context, Mapping) else False
    )
    single_context = (
        bool(context.get("single_source")) if isinstance(context, Mapping) else False
    )
    quick_guard = bool(_QUICK_LOOKUP_RE.search(text)) or quick_context
    single_source_guard = (
        bool(_EXPLICIT_SINGLE_SOURCE_RE.search(text)) or single_context
    )
    if quick_guard and not (depth or cross_source or long_report):
        reasons.append("quick_lookup_guard:single")
        return ResearchMode.SINGLE.value, score, reasons
    if single_source_guard and not cross_source:
        reasons.append("single_source_guard:single")
        return ResearchMode.SINGLE.value, score, reasons
    mode = ResearchMode.ORCHESTRATED.value if score >= 3 else ResearchMode.SINGLE.value
    reasons.append(f"threshold:{score}/3:{mode}")
    return mode, score, reasons


_ASSET_ANALYSIS_INTENT_RE = re.compile(
    r"分析|研究|评估|诊断|比较|对比|筛选|配置|复盘|估值|基本面|"
    r"持仓|组合|策略|建议|机会|风险|相关性|回撤|收益|完整报告|深度报告|"
    r"收集|汇总|监测|跟踪|追踪|新闻|资讯|快讯|规则|指标|信号|触发|结论",
    re.IGNORECASE,
)
_RESEARCH_ACTION_RE = re.compile(
    r"分析|研究|评估|诊断|比较|对比|筛选|配置|复盘|策略|建议|"
    r"判断|核验|计算|规则|信号|触发|结论|完整报告|深度报告",
    re.IGNORECASE,
)
_COMPREHENSIVE_RESEARCH_RE = re.compile(
    r"全面|深度|完整|详实|系统性|多维|多源|交叉|组合|持仓|配置|"
    r"同业|产业链|上中下游|情景|压力测试|归因|筛选|排名|报告",
    re.IGNORECASE,
)
_RULE_SCOPE_PREFIX_RE = re.compile(r"按(?:照)?|根据|基于")
_RULE_CUE_RE = re.compile(r"按(?:照)?|根据|基于|规则|条件|信号|触发|判断|结论")
_RULE_INDICATOR_RES = (
    re.compile(
        r"(?<![A-Za-z0-9])(?P<name>[A-Za-z][A-Za-z0-9_.-]{1,31})\s*"
        r"[（(]\s*(?P<period>\d+(?:\.\d+)?)\s*"
        r"(?P<unit>分钟|小时|日|周|月|年)?\s*[)）]"
    ),
    re.compile(
        r"(?<![A-Za-z0-9])(?P<name>[A-Za-z][A-Za-z_.-]{0,31})"
        r"(?P<period>\d+(?:\.\d+)?)(?P<unit>分钟|小时|日|周|月|年)?"
        r"(?![A-Za-z0-9])"
    ),
    re.compile(r"(?<![A-Z0-9])(?P<name>[A-Z][A-Z0-9_.-]{1,31})(?![A-Z0-9])"),
)
_RULE_OPERATOR_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gte", (">=", "≥", "大于等于", "不低于")),
    ("lte", ("<=", "≤", "小于等于", "不高于")),
    ("gt", (">", "高于", "大于", "突破", "上穿", "向上穿越")),
    ("lt", ("<", "低于", "小于", "跌破", "下穿", "向下穿越")),
    ("eq", ("==", "=", "等于")),
    ("ne", ("!=", "≠", "不等于")),
)
_RULE_SIGNAL_SPLIT_RE = re.compile(r"[\s+/，,。；;、|]+|(?:与|和|及|或)")
_RULE_SIGNAL_PREFIX_RE = re.compile(
    r"^(?:请|帮我|需要|要求|并|且|再|同时|当|若|则|在|以|用)+"
)
_RULE_SIGNAL_SUFFIX_RE = re.compile(r"(?:规则|信号|状态|条件)$")
_RULE_OUTPUT_INSTRUCTION_RE = re.compile(
    r"(?:给出?|输出|说明|判断|核验|计算|分析)(?:最终|操作|交易)?(?:结论|结果)?.*$"
)


def _signal_alternatives(value: str) -> list[str]:
    """Split compact alternatives only when their shared morphology is explicit."""

    text = str(value or "").strip()
    if len(text) == 4 and text[1] == text[3]:
        return [text[:2], text[2:]]
    return [text] if text else []


def extract_structured_rule_contract(request_text: str) -> dict[str, Any]:
    """Extract request-defined indicators, periods, operators, and signals.

    Indicator names and periods are parsed from syntax rather than a maintained
    indicator vocabulary.  The resulting dimensions therefore grow or shrink
    with the rule written by the user instead of selecting a fixed strategy.
    """

    text = " ".join(str(request_text or "").split())
    scope_prefix = _RULE_SCOPE_PREFIX_RE.search(text)
    clause = text[scope_prefix.end() :] if scope_prefix is not None else text
    located: list[tuple[int, int, dict[str, Any]]] = []
    occupied: list[tuple[int, int]] = []
    for pattern in _RULE_INDICATOR_RES:
        for match in pattern.finditer(clause):
            span = match.span()
            if any(span[0] < end and span[1] > start for start, end in occupied):
                continue
            name = str(match.groupdict().get("name") or "").strip()
            period = str(match.groupdict().get("period") or "").strip()
            unit = str(match.groupdict().get("unit") or "").strip()
            if not name:
                continue
            occupied.append(span)
            raw = match.group(0).strip()
            normalized_name = name.upper()
            aliases = [raw]
            if period:
                aliases.extend(
                    [
                        f"{normalized_name}{period}",
                        f"{normalized_name}({period}{unit})",
                        f"{normalized_name}（{period}{unit}）",
                    ]
                )
            else:
                aliases.append(normalized_name)
            label = f"指标 {normalized_name}"
            if period:
                label += f"（周期 {period}{unit}）"
            located.append(
                (
                    span[0],
                    span[1],
                    {
                        "raw": raw,
                        "name": normalized_name,
                        "period": period or None,
                        "period_unit": unit or None,
                        "aliases": list(dict.fromkeys(aliases)),
                        "label": label,
                    },
                )
            )
    indicators = [
        item
        for _start, _end, item in sorted(located, key=lambda entry: entry[0])
    ]
    indicators = list(
        {
            (item["name"], item.get("period"), item.get("period_unit")): item
            for item in indicators
        }.values()
    )

    operator_matches: list[tuple[int, int, str, str, tuple[str, ...]]] = []
    for canonical, aliases in _RULE_OPERATOR_ALIASES:
        for alias in aliases:
            operator_matches.extend(
                (match.start(), match.end(), canonical, alias, aliases)
                for match in re.finditer(re.escape(alias), clause, re.IGNORECASE)
            )
    operators: list[dict[str, Any]] = []
    operator_spans: list[tuple[int, int]] = []
    seen_operators: set[str] = set()
    for start, end, canonical, raw, aliases in sorted(
        operator_matches, key=lambda item: (item[0], -(item[1] - item[0]))
    ):
        if canonical in seen_operators or any(
            start < occupied_end and end > occupied_start
            for occupied_start, occupied_end in operator_spans
        ):
            continue
        operator_spans.append((start, end))
        seen_operators.add(canonical)
        operators.append(
            {
                "raw": raw,
                "canonical": canonical,
                "aliases": list(aliases),
                "label": f"运算符 {raw}",
            }
        )

    residual = (
        clause[min(start for start, _end, _item in located) :]
        if scope_prefix is None and located
        else clause
    )
    for item in indicators:
        residual = re.sub(
            re.escape(str(item["raw"])), " ", residual, flags=re.IGNORECASE
        )
    for _canonical, aliases in _RULE_OPERATOR_ALIASES:
        for alias in aliases:
            residual = residual.replace(alias, " ")
    residual = _RULE_OUTPUT_INSTRUCTION_RE.sub(" ", residual)
    signals: list[dict[str, Any]] = []
    for raw_part in _RULE_SIGNAL_SPLIT_RE.split(residual):
        value = _RULE_SIGNAL_PREFIX_RE.sub("", raw_part.strip())
        value = _RULE_SIGNAL_SUFFIX_RE.sub("", value).strip("：:'\"“”()（）")
        if len(value) < 2 or not re.search(r"[A-Za-z\u4e00-\u9fff]", value):
            continue
        alternatives = _signal_alternatives(value)
        signals.append(
            {
                "raw": value,
                "alternatives": alternatives,
                "aliases": list(dict.fromkeys([value, *alternatives])),
                "label": f"信号 {value}",
            }
        )
    signals = list({item["raw"]: item for item in signals}.values())
    applicable = bool(
        indicators and (operators or (_RULE_CUE_RE.search(text) and signals))
    )
    dimensions = [
        str(item["label"])
        for item in [*indicators, *operators, *signals]
        if applicable
    ]
    return {
        "schema_version": 1,
        "applicable": applicable,
        "indicators": indicators,
        "operators": operators,
        "signals": signals,
        "dimensions": dimensions,
    }
_EXPLICIT_RESEARCH_DEPTH_PATTERNS: tuple[tuple[ResearchDepth, re.Pattern[str]], ...] = (
    (
        ResearchDepth.QUICK,
        re.compile(
            r"简答|(?:简单|简短|简要|精简)(?:点|些|地)?(?:回答|回复|分析|说明)?|"
            r"快速(?:答|回答|回复|分析|说)|速答",
            re.IGNORECASE,
        ),
    ),
    (
        ResearchDepth.FOCUSED,
        re.compile(r"重点(?:分析|看|回答)|聚焦(?:分析)?|专项分析", re.IGNORECASE),
    ),
    (
        ResearchDepth.COMPREHENSIVE,
        re.compile(
            r"深入(?:分析|研究|评估)?|深度(?:分析|研究|评估)?|"
            r"全面(?:分析|研究|评估)?|完整(?:分析|研究|评估)",
            re.IGNORECASE,
        ),
    ),
)
_FINANCIAL_RESEARCH_CONTEXT_RE = re.compile(
    r"投资价值|配置价值|投资机会|买入|卖出|加仓|减仓|股价|市值|"
    r"市盈率|市净率|财报|盈利|分红|股息|净值|收益率|回撤|"
    r"行业|板块|赛道|资产|证券",
    re.IGNORECASE,
)
def detect_asset_types(
    request_text: str, symbols: Sequence[str] | None = None
) -> tuple[str, ...]:
    """Classify only types that materially affect a research goal contract."""

    text = " ".join(str(request_text or "").split())
    detected = list(
        resolve_asset_types(
            text,
            tuple(str(item) for item in symbols) if symbols is not None else None,
        )
    )
    if (
        not detected
        and _RESEARCH_ACTION_RE.search(text)
        and _FINANCIAL_RESEARCH_CONTEXT_RE.search(text)
    ):
        # Named companies, sectors, or assets often arrive without a ticker or
        # an explicit word such as “股票”. The planner may refine the guide
        # type later; the Harness still needs to recognize the research goal.
        fallback = get_asset_registry().fallback_type("financial_research")
        if fallback:
            detected.append(fallback)
    return tuple(dict.fromkeys(detected))


_REQUEST_FOCUS_SPLIT_RE = re.compile(
    r"[：:，,。；;、]|(?:以及|并且|同时|与|和|及)|"
    r"(?:并)?(?:分析|评估|判断|核验)"
)
_REQUEST_FOCUS_LEADING_RE = re.compile(
    r"^(?:请|帮我|给我|看看|一下|全面|完整|详细|深度|复盘|研究|"
    r"是否|有没有|有无|以及|并|且|再)+"
)
_REQUEST_FOCUS_GRAMMAR_RE = re.compile(r"有没有|是否|有无|哪些|怎么样|如何|怎么|需要")


def extract_request_focus_dimensions(request_text: str) -> tuple[str, ...]:
    """Turn explicitly written question clauses into deterministic dimensions."""

    text = " ".join(str(request_text or "").split())
    if ":" in text or "：" in text:
        text = re.split(r"[：:]", text, maxsplit=1)[1]
    dimensions: list[str] = []
    for part in _REQUEST_FOCUS_SPLIT_RE.split(text):
        focus = _REQUEST_FOCUS_LEADING_RE.sub("", part.strip())
        focus = _REQUEST_FOCUS_GRAMMAR_RE.sub("", focus)
        focus = re.sub(r"\s+", "", focus).strip("的？?！!。；;，,")
        if len(focus) >= 2:
            dimensions.append(focus[:80])
    return tuple(dict.fromkeys(dimensions))


def asset_research_dimensions(
    request_text: str,
    *,
    depth: ResearchDepth | str,
    asset_types: Sequence[str],
    limit: int = 64,
) -> tuple[str, ...]:
    """Load the current guide-defined report dimensions for detected assets."""

    # Depth controls the execution tier (budget, fan-out, and report detail),
    # never the research contract.  A focused run still needs the complete
    # asset baseline so valuation/capital/event evidence cannot disappear
    # before planning and validation.
    ResearchDepth(depth)
    types = tuple(dict.fromkeys(str(item) for item in asset_types if str(item)))
    if not types:
        return ()
    # Lazy import avoids the guides admin router -> auth -> points -> core
    # initialization cycle while retaining guides_files as the sole parser.
    from .guides_files import guide_report_modules_for_request

    dimensions = [
        str(module.get("label") or module.get("title") or "").strip()
        for asset_type in types
        for module in guide_report_modules_for_request(asset_type, request_text)
        if isinstance(module, Mapping)
        and str(module.get("label") or module.get("title") or "").strip()
    ]
    registry = get_asset_registry()
    if any(
        registry.planning_registration(asset_type).get("request_dimensions")
        == "clauses"
        for asset_type in types
    ):
        dimensions.extend(extract_request_focus_dimensions(request_text))
    return tuple(dict.fromkeys(dimensions))[: max(1, int(limit))]


def asset_guide_status(asset_types: Sequence[str]) -> tuple[dict[str, str], ...]:
    """Expose guide/fallback state so callers can audit generic degradation."""

    from .guides_files import guide_report_contract

    statuses: list[dict[str, str]] = []
    for asset_type in dict.fromkeys(
        str(item).strip().lower() for item in asset_types if str(item).strip()
    ):
        contract = guide_report_contract(asset_type)
        statuses.append(
            {
                "asset_type": asset_type,
                "status": str(contract.get("status") or "generic_fallback"),
                "reason": str(contract.get("reason") or "guide_unavailable"),
            }
        )
    return tuple(statuses)


def detect_explicit_research_depth(request_text: str) -> ResearchDepth | None:
    """Return the user's last explicit depth instruction, if any.

    Depth language is deliberately small and deterministic.  Considering the
    last match makes corrections such as ``不要深入，简单回答`` resolve to the
    final instruction without asking a classifier to infer conversation state.
    """

    matches: list[tuple[int, int, ResearchDepth]] = []
    text = str(request_text or "")
    for depth, pattern in _EXPLICIT_RESEARCH_DEPTH_PATTERNS:
        matches.extend(
            (match.start(), match.end(), depth) for match in pattern.finditer(text)
        )
    if not matches:
        return None
    return max(matches, key=lambda item: (item[0], item[1]))[2]


def resolve_wave_policy(
    depth: ResearchDepth | str,
    wave_profile: Mapping[str, Any] | None = None,
    *,
    child_cap: int = 3,
) -> dict[str, int]:
    """Resolve a bounded research-depth fan-out policy with legacy defaults."""

    try:
        selected = ResearchDepth(depth)
    except (TypeError, ValueError):
        selected = ResearchDepth.FOCUSED
    defaults = {
        ResearchDepth.FOCUSED.value: {
            "initial_child_count": 1,
            "max_waves": 2,
            "max_followup_children": 1,
        },
        ResearchDepth.COMPREHENSIVE.value: {
            "initial_child_count": 2,
            "max_waves": 3,
            "max_followup_children": 1,
        },
    }
    if selected is ResearchDepth.QUICK:
        return {
            "initial_child_count": 0,
            "max_waves": 1,
            "max_followup_children": 0,
        }
    policy = dict(defaults[selected.value])
    configured = (
        wave_profile.get(selected.value)
        if isinstance(wave_profile, Mapping)
        else None
    )
    if isinstance(configured, Mapping):
        for key in policy:
            if key in configured:
                policy[key] = _safe_int(configured[key], policy[key])
    safe_cap = max(1, _safe_int(child_cap, 3))
    policy["initial_child_count"] = max(
        1, min(safe_cap, policy["initial_child_count"])
    )
    policy["max_waves"] = max(1, min(10, policy["max_waves"]))
    policy["max_followup_children"] = max(
        0, min(safe_cap, policy["max_followup_children"])
    )
    return policy


def retarget_research_decision(
    previous: AdaptiveResearchDecision | Mapping[str, Any],
    depth: ResearchDepth | str,
    *,
    explicit: bool,
    wave_profile: Mapping[str, Any] | None = None,
    child_cap: int = 3,
) -> AdaptiveResearchDecision | None:
    """Reuse a prior research goal while changing only its execution depth.

    Returning ``None`` for a non-research predecessor is the guard that keeps a
    normal chat continuation on the ordinary adaptive classifier.
    """

    payload = (
        previous.as_dict()
        if isinstance(previous, AdaptiveResearchDecision)
        else previous
    )
    if not isinstance(payload, Mapping) or payload.get("asset_research") is not True:
        return None
    try:
        selected_depth = ResearchDepth(depth)
    except (TypeError, ValueError):
        return None

    raw_types = payload.get("asset_types")
    asset_types = (
        tuple(dict.fromkeys(str(item) for item in raw_types if str(item).strip()))
        if isinstance(raw_types, Sequence) and not isinstance(raw_types, (str, bytes))
        else ()
    )
    if not asset_types:
        asset_types = ("market",)
    raw_dimensions = payload.get("required_dimensions")
    prior_dimensions = (
        tuple(
            dict.fromkeys(
                str(item)
                for item in raw_dimensions
                if isinstance(item, str) and item.strip()
            )
        )
        if isinstance(raw_dimensions, Sequence)
        and not isinstance(raw_dimensions, (str, bytes))
        else ()
    )
    baseline = asset_research_dimensions(
        "", depth=selected_depth, asset_types=asset_types
    )
    required_dimensions = tuple(dict.fromkeys([*prior_dimensions, *baseline]))[:64]
    raw_reasons = payload.get("reasons")
    reasons = (
        [str(item)[:120] for item in raw_reasons if str(item).strip()]
        if isinstance(raw_reasons, Sequence)
        and not isinstance(raw_reasons, (str, bytes))
        else []
    )
    reason_kind = "override" if explicit else "inherited"
    reasons.append(f"continuation_depth_{reason_kind}:{selected_depth.value}")
    guide_statuses = asset_guide_status(asset_types)
    reasons.extend(
        f"guide_fallback:{item['asset_type']}:{item['reason']}"
        for item in guide_statuses
        if item["status"] != "guide"
    )
    try:
        score = max(0, int(payload.get("score") or 0))
    except (TypeError, ValueError, OverflowError):
        score = 0
    orchestrated = selected_depth is not ResearchDepth.QUICK
    wave_policy = resolve_wave_policy(
        selected_depth, wave_profile, child_cap=child_cap
    )
    return AdaptiveResearchDecision(
        effective_mode=(
            ResearchMode.ORCHESTRATED if orchestrated else ResearchMode.SINGLE
        ),
        depth=selected_depth,
        asset_research=True,
        asset_types=asset_types,
        score=score,
        reasons=tuple(dict.fromkeys(reasons)),
        required_dimensions=required_dimensions,
        initial_child_count=wave_policy["initial_child_count"] if orchestrated else 0,
        max_waves=wave_policy["max_waves"] if orchestrated else 1,
        max_followup_children=(
            wave_policy["max_followup_children"] if orchestrated else 0
        ),
        guide_statuses=guide_statuses,
        target_count=max(1, _safe_int(payload.get("target_count"), 1)),
    )


def decide_adaptive_research(
    request_text: str,
    symbols: Sequence[str] | None = None,
    context: Mapping[str, Any] | None = None,
    *,
    wave_profile: Mapping[str, Any] | None = None,
    child_cap: int = 3,
) -> AdaptiveResearchDecision:
    """Choose fan-out from the goal, never from a user-facing mode switch."""

    text = " ".join(str(request_text or "").split())
    recommended, score, base_reasons = evaluate_research_mode(text, symbols, context)
    asset_types = detect_asset_types(text, symbols)
    guide_statuses = asset_guide_status(asset_types)
    analysis_intent = bool(_ASSET_ANALYSIS_INTENT_RE.search(text))
    task_creation = bool(
        context.get("task_creation") if isinstance(context, Mapping) else False
    )
    factor_lookup = bool(
        context.get("factor_lookup") if isinstance(context, Mapping) else False
    )
    quick = factor_lookup or (
        bool(_QUICK_LOOKUP_RE.search(text))
        and not bool(_COMPREHENSIVE_RESEARCH_RE.search(text))
        and not bool(_RESEARCH_ACTION_RE.search(text))
    )
    asset_research = bool(
        asset_types and analysis_intent and not quick and not task_creation
    )
    reasons = list(base_reasons)
    if task_creation:
        reasons.append("task_creation_guard:single")
    if factor_lookup:
        reasons.append("explicit_factor_lookup:single")
    reasons.extend(
        f"guide_fallback:{item['asset_type']}:{item['reason']}"
        for item in guide_statuses
        if item["status"] != "guide"
    )

    target_count = _target_count(text, symbols, context)
    if quick or task_creation or not asset_research:
        reasons.append("adaptive_goal:quick_or_non_asset_single")
        return AdaptiveResearchDecision(
            effective_mode=ResearchMode.SINGLE,
            depth=ResearchDepth.QUICK,
            asset_research=False,
            asset_types=asset_types,
            score=score,
            reasons=tuple(reasons),
            required_dimensions=(),
            initial_child_count=0,
            max_waves=1,
            max_followup_children=0,
            guide_statuses=guide_statuses,
            target_count=target_count,
        )

    comprehensive = bool(
        recommended == ResearchMode.ORCHESTRATED.value
        or _COMPREHENSIVE_RESEARCH_RE.search(text)
        or target_count >= 2
    )
    # The legacy evaluator deliberately treated terms such as ``估值`` as a
    # possible point lookup. Once the adaptive classifier establishes an
    # asset-analysis goal, that guard is no longer the effective decision and
    # must not leave contradictory telemetry behind.
    reasons = [reason for reason in reasons if reason != "quick_lookup_guard:single"]
    depth = ResearchDepth.COMPREHENSIVE if comprehensive else ResearchDepth.FOCUSED
    reasons.append(f"adaptive_asset_research:{depth.value}")
    rule_contract = extract_structured_rule_contract(text)
    rule_dimensions = tuple(str(item) for item in rule_contract["dimensions"])
    if rule_contract["applicable"]:
        reasons.append(f"structured_rule_contract:{len(rule_dimensions)}")
    wave_policy = resolve_wave_policy(depth, wave_profile, child_cap=child_cap)
    return AdaptiveResearchDecision(
        effective_mode=ResearchMode.ORCHESTRATED,
        depth=depth,
        asset_research=True,
        asset_types=asset_types,
        score=score,
        reasons=tuple(reasons),
        required_dimensions=rule_dimensions
        or asset_research_dimensions(text, depth=depth, asset_types=asset_types),
        initial_child_count=wave_policy["initial_child_count"],
        max_waves=wave_policy["max_waves"],
        max_followup_children=wave_policy["max_followup_children"],
        guide_statuses=guide_statuses,
        target_count=target_count or 1,
    )


class ChildStartedEvent(TypedDict):
    kind: Literal["child_started"]
    schema_version: int
    card_type: Literal["research_child_result"]
    card_key: str
    child_label: str
    objective_summary: str
    status: Literal["running"]
    start_ts: int
    duration_ms: int
    tool_calls: list[str]
    token_usage: dict[str, int]


class ChildCompleteEvent(TypedDict):
    kind: Literal["child_complete"]
    schema_version: int
    card_type: Literal["research_child_result"]
    card_key: str
    child_label: str
    objective_summary: str
    key_findings: list[str]
    confidence: Literal["high", "medium", "low"]
    status: Literal["success", "partial", "timeout"]
    duration_ms: int
    tool_calls: list[str]
    token_usage: dict[str, int]
    evidence_note: str
    data_status: NotRequired[dict[str, Any]]
    start_ts: NotRequired[int]


def extract_key_findings(text: str, *, limit: int = 5) -> list[str]:
    """Prefer concise numeric statements, then fill with other material lines."""

    candidates: list[str] = []
    clean_text = strip_unparsed_tool_call_xml(text)
    for raw in re.split(r"(?:\n+|(?<=[。！？；;!?])\s*)", clean_text):
        item = re.sub(r"^\s*(?:[-*•]|\d+[.)、])\s*", "", raw).strip()
        if item and item not in candidates:
            candidates.append(item[:240])
    numeric = [item for item in candidates if _NUM_RE.search(item)]
    other = [item for item in candidates if item not in numeric]
    return (numeric + other)[: max(0, min(5, int(limit)))]


def _public_child_label(value: str) -> str:
    label = re.sub(r"(?i)\bchild_[0-9]{2}\b", "", str(value or "")).strip(" -_:：")
    return label[:80] or "分项研究"


def _child_card_key(child_label: str, objective_summary: str) -> str:
    """Build a stable opaque key without exposing internal child identifiers."""

    public_label = _public_child_label(child_label)
    objective = str(objective_summary or "")[:240]
    digest = hashlib.sha256(f"{public_label}\0{objective}".encode()).hexdigest()
    return f"research-child-{digest[:16]}"


def build_child_started_event(
    *,
    child_label: str,
    objective_summary: str,
    start_ts: int,
) -> ChildStartedEvent:
    """Build the public running card emitted when a research child starts."""

    public_label = _public_child_label(child_label)
    objective = str(objective_summary or "")[:240]
    return {
        "kind": "child_started",
        "schema_version": 1,
        "card_type": "research_child_result",
        "card_key": _child_card_key(public_label, objective),
        "child_label": public_label,
        "objective_summary": objective,
        "status": "running",
        "start_ts": max(0, int(start_ts)),
        "duration_ms": 0,
        "tool_calls": [],
        "token_usage": {},
    }


def build_child_complete_event(
    *,
    child_label: str,
    objective_summary: str,
    key_findings: Sequence[str],
    confidence: str,
    status: str,
    duration_ms: int,
    tool_calls: Sequence[str],
    token_usage: Mapping[str, Any] | None,
    evidence_note: str,
    data_status: Mapping[str, Any] | None = None,
    card_key: str | None = None,
    start_ts: int | None = None,
) -> ChildCompleteEvent:
    safe_status = status if status in {"success", "partial", "timeout"} else "partial"
    safe_confidence = confidence if confidence in {"high", "medium", "low"} else "low"
    findings = []
    for item in key_findings:
        finding = strip_unparsed_tool_call_xml(item).strip()
        if finding:
            findings.append(finding[:240])
        if len(findings) >= 5:
            break
    usage = normalize_usage(token_usage) or {}
    public_label = _public_child_label(child_label)
    objective = str(objective_summary or "")[:240]
    expected_card_key = _child_card_key(public_label, objective)
    safe_card_key = (
        str(card_key)
        if re.fullmatch(r"research-child-[0-9a-f]{16}", str(card_key or ""))
        else expected_card_key
    )
    card: ChildCompleteEvent = {
        "kind": "child_complete",
        "schema_version": 1,
        "card_type": "research_child_result",
        "card_key": safe_card_key,
        "child_label": public_label,
        "objective_summary": objective,
        "key_findings": findings,
        "confidence": safe_confidence,  # type: ignore[typeddict-item]
        "status": safe_status,  # type: ignore[typeddict-item]
        "duration_ms": max(0, int(duration_ms)),
        "tool_calls": normalize_string_list(list(tool_calls), limit=64),
        "token_usage": {
            "input_tokens": max(0, int(usage.get("input_tokens") or 0)),
            "output_tokens": max(0, int(usage.get("output_tokens") or 0)),
            "cached_input_tokens": max(0, int(usage.get("cached_input_tokens") or 0)),
        },
        "evidence_note": str(evidence_note or "")[:500],
    }
    if start_ts is not None:
        card["start_ts"] = max(0, int(start_ts))
    if data_status is not None:
        card["data_status"] = {
            "state": str(data_status.get("state") or "partial")[:32],
            "reason_codes": normalize_string_list(
                list(data_status.get("reason_codes") or []), limit=16
            ),
            "message": str(data_status.get("message") or "")[:300],
        }
    return card


def summarize_child_card_events(
    events: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Summarize the latest public state of each paired research-child card."""

    cards: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for event in events:
        kind = str(event.get("kind") or "")
        if kind not in {"child_started", "child_complete"}:
            continue
        child_label = _public_child_label(str(event.get("child_label") or ""))
        objective = str(event.get("objective_summary") or "")[:240]
        raw_key = str(event.get("card_key") or "")
        card_key = (
            raw_key
            if re.fullmatch(r"research-child-[0-9a-f]{16}", raw_key)
            else _child_card_key(child_label, objective)
        )
        if card_key not in cards:
            order.append(card_key)
        cards[card_key] = {
            "card_key": card_key,
            "child_label": child_label,
            "objective_summary": objective,
            "status": (
                "running"
                if kind == "child_started"
                else str(event.get("status") or "partial")
            ),
            "start_ts": max(0, int(event.get("start_ts") or event.get("ts") or 0)),
        }

    terminal_counts = {status: 0 for status in TERMINAL_CHILD_STATUSES}
    running_children: list[dict[str, Any]] = []
    for card_key in order:
        card = cards[card_key]
        status = str(card["status"])
        if status == "running":
            running_children.append(dict(card))
        else:
            terminal_counts[
                status if status in TERMINAL_CHILD_STATUSES else "partial"
            ] += 1
    return {
        "child_total": len(cards),
        "child_running": len(running_children),
        "running_children": running_children,
        "child_terminal_counts": terminal_counts,
    }


def child_complete_events_enabled(context: Mapping[str, Any] | None) -> bool:
    """Prototype feature switch; absent/false means no event and zero UI change."""

    return bool(
        isinstance(context, Mapping)
        and context.get("_child_complete_events_enabled") is True
    )
