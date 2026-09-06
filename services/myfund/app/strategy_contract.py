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

STRATEGY_SNAPSHOT_SCHEMA_VERSION = 1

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
