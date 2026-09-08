# -*- coding: utf-8 -*-
"""Canonical, auditable strategy snapshots for automation executions.

The product currently persists a user-facing task definition in the database
and a compiled execution package on disk.  This module gives both layers one
stable boundary without coupling the domain contract to either storage model.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .execution_profile import EXECUTION_PROFILE_FIELD, resolve_execution_profile

STRATEGY_DEFINITION_SCHEMA_VERSION = 1
STRATEGY_SNAPSHOT_SCHEMA_VERSION = 1

CANONICAL_STRATEGY_SECTION_FIELDS: dict[str, frozenset[str] | None] = {
    "identity": frozenset(
        {"task_id", "name", "task_type", "source", "template_id", "plugin"}
    ),
    "intent": frozenset({"description", "prompt"}),
    "trigger": frozenset(
        {
            "plan_type",
            "lifecycle_schema_version",
            "completion_policy",
            "schedule",
            "conditions",
        }
    ),
    "analysis": frozenset(
        {
            "required_dimensions",
            "optional_dimensions",
            "metrics",
            "data_plan",
            "parameter_schema",
        }
    ),
    # parameters is an intentionally open user-parameter object.
    "parameters": None,
    "output": frozenset({"contract"}),
    "delivery": frozenset({"channel"}),
}
CANONICAL_STRATEGY_TOP_LEVEL_FIELDS = frozenset(
    {
        "schema_version",
        *CANONICAL_STRATEGY_SECTION_FIELDS,
        "universe",
        "evaluation",
        EXECUTION_PROFILE_FIELD,
        # Known automation compatibility sections remain opaque pass-through data.
        "notification_config",
        "template",
        "creator_task_draft",
        "completion_criteria",
        "data_requirements",
        "parameter_schema",
    }
)

_CONSUMED_TASK_DEFINITION_FIELDS = frozenset(
    {
        "schema_version",
        "source",
        "template_id",
        "plugin",
        "universe",
        "plan_type",
        "lifecycle_schema_version",
        "completion_policy",
        "conditions",
        "required_dimensions",
        "optional_dimensions",
        "metrics",
        "data_plan",
        "params",
        "parameter_schema",
        "output_contract",
        "evaluation",
        EXECUTION_PROFILE_FIELD,
        *CANONICAL_STRATEGY_SECTION_FIELDS,
    }
)

_SECRET_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "client_secret",
        "cookie",
        "credentials",
        "password",
        "private_key",
        "refresh_token",
        "secret",
        "token",
        "access_token",
        "auth_token",
    }
)


def _is_secret_key(key: Any) -> bool:
    normalized = str(key).strip().lower().replace("-", "_")
    return normalized in _SECRET_KEYS or normalized.endswith(
        ("_api_key", "_password", "_secret", "_access_token", "_auth_token")
    )


def public_strategy_value(value: Any) -> Any:
    """Return a deterministic JSON-safe value with secrets removed recursively."""
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for raw_key, item in value.items():
            key = str(raw_key)
            if key.startswith("_") or _is_secret_key(key):
                continue
            result[key] = public_strategy_value(item)
        return result
    if isinstance(value, set):
        normalized = [public_strategy_value(item) for item in value]
        return sorted(normalized, key=_canonical_json)
    if isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray)
    ):
        return [public_strategy_value(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        public_strategy_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def content_fingerprint(value: Any) -> str:
    """SHA-256 fingerprint of the public canonical representation."""
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _first(*values: Any, fallback: Any = None) -> Any:
    for value in values:
        if value is not None:
            return value
    return fallback


def strategy_definition_schema_version(definition: Mapping[str, Any]) -> int:
    """Resolve an explicit definition version; absent legacy values are v1."""
    raw = definition.get("schema_version", STRATEGY_DEFINITION_SCHEMA_VERSION)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError("strategy definition schema_version 必须是整数")
    if raw != STRATEGY_DEFINITION_SCHEMA_VERSION:
        raise ValueError(
            "不支持的 strategy definition schema_version: "
            f"{raw}（当前支持 {STRATEGY_DEFINITION_SCHEMA_VERSION}）"
        )
    return raw


def strategy_definition_extension_paths(
    definition: Mapping[str, Any],
) -> list[str]:
    """List fields retained by forward-compatible runtime pass-through."""
    paths = [
        str(key)
        for key in definition
        if key not in CANONICAL_STRATEGY_TOP_LEVEL_FIELDS
    ]
    for section, known_fields in CANONICAL_STRATEGY_SECTION_FIELDS.items():
        value = definition.get(section)
        if known_fields is None or not isinstance(value, Mapping):
            continue
        paths.extend(
            f"{section}.{key}" for key in value if key not in known_fields
        )
        if section == "trigger":
            schedule = value.get("schedule")
            if isinstance(schedule, Mapping):
                paths.extend(
                    f"trigger.schedule.{key}"
                    for key in schedule
                    if key not in {"type", "value", "timezone"}
                )
    return sorted(paths)


def build_strategy_definition(task: Mapping[str, Any] | None) -> dict[str, Any]:
    """Project a database task into the durable investment-strategy contract."""
    task_map = _mapping(task)
    definition = _mapping(task_map.get("definition"))
    symbols = _list(task_map.get("symbols"))
    universe = _first(
        definition.get("universe"),
        task_map.get("universe"),
        fallback={"mode": "snapshot", "symbols": symbols, "filters": {}},
    )
    strategy = {
        "schema_version": STRATEGY_DEFINITION_SCHEMA_VERSION,
        "identity": {
            "task_id": task_map.get("id"),
            "name": task_map.get("name") or "",
            "task_type": task_map.get("task_type") or "",
            "source": _first(
                task_map.get("source"), definition.get("source"), fallback="custom"
            ),
            "template_id": _first(
                task_map.get("template_id"), definition.get("template_id")
            ),
            "plugin": _first(task_map.get("plugin"), definition.get("plugin")),
        },
        "intent": {
            "description": task_map.get("description") or "",
            "prompt": task_map.get("prompt") or "",
        },
        "universe": universe,
        "trigger": {
            "plan_type": _first(
                definition.get("plan_type"),
                task_map.get("plan_type"),
                fallback="repeat",
            ),
            "lifecycle_schema_version": _first(
                definition.get("lifecycle_schema_version"),
                task_map.get("lifecycle_schema_version"),
                fallback=1,
            ),
            "completion_policy": _first(
                definition.get("completion_policy"),
                task_map.get("completion_policy"),
                fallback="any_terminal",
            ),
            "schedule": {
                "type": task_map.get("schedule_type"),
                "value": task_map.get("schedule_value"),
                "timezone": task_map.get("timezone") or "Asia/Shanghai",
            },
            "conditions": _first(
                definition.get("conditions"), task_map.get("conditions")
            ),
        },
        "analysis": {
            "required_dimensions": _first(
                definition.get("required_dimensions"),
                task_map.get("required_dimensions"),
                fallback=[],
            ),
            "optional_dimensions": _first(
                definition.get("optional_dimensions"),
                task_map.get("optional_dimensions"),
                fallback=[],
            ),
            "metrics": _first(
                definition.get("metrics"), task_map.get("metrics"), fallback=[]
            ),
            "data_plan": _first(
                definition.get("data_plan"),
                task_map.get("data_plan"),
                fallback={},
            ),
            "parameter_schema": _first(
                definition.get("parameter_schema"),
                task_map.get("parameter_schema"),
                fallback={},
            ),
        },
        "parameters": _first(
            definition.get("params"), task_map.get("params"), fallback={}
        ),
        "output": {
            "contract": _first(
                definition.get("output_contract"),
                task_map.get("output_contract"),
                fallback={},
            )
        },
        "delivery": {"channel": task_map.get("notify_channel")},
    }
    # Evaluation is declarative and opt-in. Omit it entirely when absent so
    # pre-evaluation v1 manifests keep the same fingerprint during recovery.
    evaluation = _first(definition.get("evaluation"), task_map.get("evaluation"))
    if evaluation is not None:
        strategy["evaluation"] = evaluation
    execution_profile = resolve_execution_profile(task_map)
    if execution_profile:
        strategy[EXECUTION_PROFILE_FIELD] = execution_profile
    # New declarative sections must survive automation import/sync even before the
    # runtime learns how to interpret them. Known flat TaskDraft fields are already
    # projected above and are intentionally not duplicated.
    for key, value in definition.items():
        if key not in _CONSUMED_TASK_DEFINITION_FIELDS and key not in strategy:
            strategy[key] = value

    # If a canonical definition was fed back through the compatibility layer,
    # preserve extensions inside its known sections as well.
    for section, known_fields in CANONICAL_STRATEGY_SECTION_FIELDS.items():
        source = definition.get(section)
        target = strategy.get(section)
        if (
            known_fields is None
            or not isinstance(source, Mapping)
            or not isinstance(target, dict)
        ):
            continue
        for key, value in source.items():
            if key not in known_fields:
                target[key] = value
        if section == "trigger":
            source_schedule = source.get("schedule")
            target_schedule = target.get("schedule")
            if isinstance(source_schedule, Mapping) and isinstance(
                target_schedule, dict
            ):
                for key, value in source_schedule.items():
                    if key not in {"type", "value", "timezone"}:
                        target_schedule[key] = value
    return public_strategy_value(strategy)


def build_strategy_snapshot(
    task: Mapping[str, Any] | None,
    runtime_definition: Mapping[str, Any] | None = None,
    *,
    execution_assets: Sequence[Mapping[str, Any]] | None = None,
    portfolio_snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the immutable definition + compiled execution snapshot for one run."""
    task_map = _mapping(task)
    bound_revision = _mapping(task_map.get("_strategy_revision_definition"))
    strategy = (
        public_strategy_value(bound_revision)
        if task_map.get("_strategy_revision_bound")
        else build_strategy_definition(task)
    )
    runtime = _mapping(runtime_definition)
    declarative = _mapping(task_map.get("definition"))
    execution = {
        "schema_version": runtime.get("schema_version"),
        "pipeline": runtime.get("pipeline") or [],
        "judge": runtime.get("judge"),
        "needs_harness": runtime.get("needs_harness"),
        "harness_role": runtime.get("harness_role"),
        "retry": runtime.get("retry"),
        "params": _first(
            runtime.get("params"),
            declarative.get("params"),
            task_map.get("params"),
            fallback={},
        ),
        "data_plan": _first(
            runtime.get("data_plan"),
            declarative.get("data_plan"),
            task_map.get("data_plan"),
            fallback={},
        ),
        "notify": _first(runtime.get("notify"), declarative.get("notify")),
        "assets": list(execution_assets or []),
    }
    snapshot = {
        "schema_version": STRATEGY_SNAPSHOT_SCHEMA_VERSION,
        "definition_hash": content_fingerprint(strategy),
        "definition": strategy,
        "execution": public_strategy_value(execution),
    }
    if portfolio_snapshot:
        portfolio = public_strategy_value(portfolio_snapshot)
        snapshot["portfolio"] = {
            "snapshot_hash": content_fingerprint(portfolio),
            "snapshot": portfolio,
        }
    return public_strategy_value(snapshot)


def strategy_definition_fingerprint(task: Mapping[str, Any] | None) -> str:
    return content_fingerprint(build_strategy_definition(task))


def strategy_fingerprint(snapshot: Mapping[str, Any]) -> str:
    return content_fingerprint(snapshot)
