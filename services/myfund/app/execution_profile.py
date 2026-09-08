"""Versioned execution-profile contract and storage projection helpers.

Stage A only makes this metadata durable and consistently readable.  Runtime
routing must continue to ignore it until the later, feature-gated stages.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

EXECUTION_PROFILE_FIELD = "execution_profile"
EXECUTION_PROFILE_FIELDS = (
    "execution_kind",
    "subject_type",
    "subject_scope",
    "pipeline",
    "requires_advice_safety",
    "analysis_topk",
    "schema_version",
)

ExecutionKind = Literal[
    "screen_only",
    "screen_then_analyze",
    "screen_then_aggregate",
    "market_aggregate",
    "portfolio_diagnosis",
    "single_asset_research",
]
ExecutionSubjectType = Literal["asset", "sector", "portfolio", "market"]
ExecutionSubjectScope = Literal[
    "candidate_ref",
    "universe",
    "watchlist",
    "group",
    "single",
    "topk",
]
ExecutionPipeline = Literal["screen_list", "screen_group", "aggregate"]
PositiveStrictInt = Annotated[StrictInt, Field(ge=1)]
ExecutionProfileSchemaVersion = Annotated[StrictInt, Field(ge=1, le=1)]


class ExecutionProfileV1(BaseModel):
    """Atomic execution metadata; every field remains optional for legacy tasks."""

    model_config = ConfigDict(extra="forbid")

    execution_kind: ExecutionKind | None = None
    subject_type: ExecutionSubjectType | None = None
    subject_scope: ExecutionSubjectScope | None = None
    pipeline: ExecutionPipeline | None = None
    requires_advice_safety: StrictBool | None = None
    analysis_topk: PositiveStrictInt = 10
    schema_version: ExecutionProfileSchemaVersion = 1


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return value.model_dump(exclude_none=True, mode="json")
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _raw_profile(source: Any, *, allow_flat: bool = False) -> dict[str, Any] | None:
    mapping = _mapping(source)
    if EXECUTION_PROFILE_FIELD in mapping:
        raw = mapping[EXECUTION_PROFILE_FIELD]
        if isinstance(raw, BaseModel):
            return raw.model_dump(exclude_none=True, mode="json")
        if not isinstance(raw, Mapping):
            raise ValueError("execution_profile 必须是对象")
        return dict(raw)

    # Only template card_config stores these fields flat.  Other contracts
    # already use names such as schema_version and pipeline for unrelated data.
    if not allow_flat or not any(key in mapping for key in EXECUTION_PROFILE_FIELDS):
        return None
    return {key: mapping[key] for key in EXECUTION_PROFILE_FIELDS if key in mapping}


def execution_profile_value(
    source: Any, *, allow_flat: bool = False
) -> dict[str, Any] | None:
    """Validate one nested profile or flat card_config projection."""

    raw = _raw_profile(source, allow_flat=allow_flat)
    if raw is None:
        return None
    return ExecutionProfileV1.model_validate(raw).model_dump(
        exclude_none=True, mode="json"
    )


def project_execution_profile(
    source: Any, *, allow_flat: bool = False
) -> dict[str, dict[str, Any]]:
    """Return the single TaskDraft/package projection for profile metadata."""

    profile = execution_profile_value(source, allow_flat=allow_flat)
    if profile is None:
        return {}
    return {EXECUTION_PROFILE_FIELD: profile}


def resolve_execution_profile(
    task: Mapping[str, Any] | Any,
    package: Mapping[str, Any] | Any | None = None,
) -> dict[str, Any]:
    """Resolve the newest valid immutable profile without mutating any source.

    Authority moves forward through the durable projection chain: task
    definition snapshot -> bound strategy revision -> disk package overlay.
    An invalid historical projection is ignored so the previous valid source
    remains usable; an entirely missing profile preserves legacy behaviour.
    """

    task_map = _mapping(task)
    definition = _mapping(task_map.get("definition"))
    if not definition:
        definition = task_map
    sources = (
        definition,
        _mapping(task_map.get("_strategy_revision_definition")),
        package,
    )
    resolved: dict[str, Any] = {}
    for source in sources:
        if source is None:
            continue
        try:
            candidate = execution_profile_value(source)
        except (TypeError, ValueError):
            continue
        if candidate is not None:
            resolved = candidate
    return resolved
