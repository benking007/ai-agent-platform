# -*- coding: utf-8 -*-
"""First-class strategy, portfolio snapshot, and evaluation APIs.

This module is intentionally additive. Existing automation tasks remain the
execution compatibility layer, while strategy revisions and portfolio
snapshots provide stable domain identities for audit and future workers.
"""
from __future__ import annotations

import json
import logging
import sqlite3
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Mapping, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StrictBool, field_validator, model_validator

from .auth import get_current_user
from .db import get_conn, table_columns
from .strategy_contract import (
    CANONICAL_STRATEGY_SECTION_FIELDS,
    build_strategy_definition,
    content_fingerprint,
    public_strategy_value,
    strategy_definition_extension_paths,
    strategy_definition_schema_version,
)
from .time_semantics import format_utc_storage

router = APIRouter(prefix="/api", tags=["strategy-platform"])
logger = logging.getLogger("myfund.strategy_platform")

_MAX_DEFINITION_BYTES = 256 * 1024
_MAX_PORTFOLIO_SNAPSHOT_BYTES = 4 * 1024 * 1024
_MAX_EVALUATION_RESULT_BYTES = 512 * 1024
_MAX_POSITIONS = 2000
_MAX_EVALUATION_HORIZONS = 8


def _now() -> str:
    return format_utc_storage()


def _json_load(value: Any, fallback: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return fallback
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return fallback
    return parsed


def _json_dump(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _validate_json_payload(
    value: Any, *, label: str, max_bytes: int
) -> None:
    try:
        encoded = _json_dump(value).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail=f"{label} 必须是可序列化且不含 NaN/Infinity 的 JSON",
        ) from exc
    if len(encoded) > max_bytes:
        raise HTTPException(
            status_code=422,
            detail=f"{label} 不能超过 {max_bytes // 1024} KiB",
        )


def _as_dict(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    if isinstance(row, dict):
        return dict(row)
    keys = row.keys() if hasattr(row, "keys") else []
    return {key: row[key] for key in keys}


def _tables_ready(conn, *names: str) -> bool:
    return all(bool(table_columns(conn, name)) for name in names)


def _domain_tables_ready(conn) -> bool:
    if not _tables_ready(conn, "strategy", "strategy_revision", "strategy_binding"):
        return False
    task_columns = table_columns(conn, "automation_task")
    return {
        "strategy_id",
        "strategy_revision_id",
        "portfolio_id",
    }.issubset(task_columns)


def _require_tables(conn, *names: str) -> None:
    missing = [name for name in names if not table_columns(conn, name)]
    if missing:
        raise HTTPException(
            status_code=503,
            detail={
                "message": "策略平台 schema 尚未完成生产迁移",
                "missing_tables": missing,
            },
        )


def _for_update(conn) -> str:
    """Use InnoDB row locking without emitting unsupported SQLite syntax."""
    return " FOR UPDATE" if hasattr(conn, "executescript_native") else ""


def _next_revision_version(conn, strategy_id: int) -> int:
    """按策略串行化分配 strategy_revision.version。

    MySQL 默认 REPEATABLE READ：普通 SELECT MAX(version) 读的是事务开始时的快照，
    看不到并发事务刚提交的新版本，两路同时保存就会撞 uq_strategy_revision_version。
    所以先锁父行 strategy（FOR UPDATE）让同一策略的分配排队，再用锁定读取 MAX。
    SQLite 没有 FOR UPDATE，用 no-op UPDATE 提前拿写锁即可。
    """
    sid = int(strategy_id)
    if hasattr(conn, "executescript_native"):
        conn.execute(
            "SELECT id FROM strategy WHERE id = ? FOR UPDATE", (sid,)
        ).fetchone()
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS version FROM strategy_revision "
            "WHERE strategy_id = ? FOR UPDATE",
            (sid,),
        ).fetchone()
    else:
        conn.execute("UPDATE strategy SET updated_at = updated_at WHERE id = ?", (sid,))
        row = conn.execute(
            "SELECT COALESCE(MAX(version), 0) AS version FROM strategy_revision "
            "WHERE strategy_id = ?",
            (sid,),
        ).fetchone()
    return int(row["version"] or 0) + 1


def _insert_revision(
    conn, strategy_id: int, sql: str, params_for: Any
) -> tuple[int, int]:
    """分配版本并插入；唯一键冲突时重新分配一次（锁之外的兜底）。返回 (id, version)。"""
    last_error: Exception | None = None
    for _attempt in range(3):
        version = _next_revision_version(conn, strategy_id)
        try:
            cur = conn.execute(sql, params_for(version))
        except sqlite3.IntegrityError as exc:
            if "version" not in str(exc).lower():
                raise
            last_error = exc
            continue
        return int(cur.lastrowid), version
    raise HTTPException(
        status_code=409, detail="策略版本分配冲突，请重试"
    ) from last_error


def _canonical_decimal(value: Any, *, field_name: str) -> str:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"{field_name} 不是有效数值") from exc
    if not number.is_finite():
        raise HTTPException(status_code=422, detail=f"{field_name} 必须是有限数值")
    if number == 0:
        return "0"
    return format(number.normalize(), "f")


def _validate_public_definition(definition: Mapping[str, Any]) -> dict[str, Any]:
    raw = dict(definition)
    public = public_strategy_value(raw)
    if public != raw:
        raise HTTPException(
            status_code=422,
            detail="策略定义禁止包含凭证、密钥或下划线开头的内部字段",
        )
    try:
        version = strategy_definition_schema_version(public)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    public["schema_version"] = version
    for section in CANONICAL_STRATEGY_SECTION_FIELDS:
        if section in public and not isinstance(public[section], Mapping):
            raise HTTPException(status_code=422, detail=f"{section} 必须是对象")
    trigger = public.get("trigger")
    if (
        isinstance(trigger, Mapping)
        and "schedule" in trigger
        and not isinstance(trigger["schedule"], Mapping)
    ):
        raise HTTPException(status_code=422, detail="trigger.schedule 必须是对象")
    _validate_json_payload(
        public, label="策略定义", max_bytes=_MAX_DEFINITION_BYTES
    )
    evaluation = public.get("evaluation")
    if evaluation is not None:
        if not isinstance(evaluation, dict):
            raise HTTPException(status_code=422, detail="evaluation 必须是对象")
        enabled = evaluation.get("enabled", False)
        if not isinstance(enabled, bool):
            raise HTTPException(status_code=422, detail="evaluation.enabled 必须是布尔值")
        horizons = evaluation.get("horizons", [])
        if not isinstance(horizons, list) or len(horizons) > _MAX_EVALUATION_HORIZONS:
            raise HTTPException(status_code=422, detail="evaluation.horizons 最多 8 项")
        for item in horizons:
            if not str(item or "").strip() or len(str(item)) > 64:
                raise HTTPException(status_code=422, detail="评估周期必须是 1-64 字符")
        if enabled and not horizons:
            raise HTTPException(status_code=422, detail="启用评估时必须提供 horizons")
    return public


def _strategy_status_for_task(task_status: Any) -> str:
    value = str(task_status or "").strip()
    if value == "active":
        return "active"
    if value == "paused":
        return "paused"
    if value in {"completed", "rejected"}:
        return "archived"
    return "draft"


def _bound_automation_revision(
    conn, task_data: Mapping[str, Any]
) -> Optional[dict[str, Any]]:
    """Resolve the immutable revision selected by an automation binding."""
    task_id = int(task_data.get("id") or 0)
    user_id = int(task_data.get("user_id") or 0)
    if task_id <= 0 or user_id <= 0:
        raise ValueError("automation strategy resolution requires task id and user id")
    binding = conn.execute(
        "SELECT id, strategy_id, strategy_revision_id, portfolio_id, status "
        "FROM strategy_binding WHERE user_id = ? AND automation_task_id = ?",
        (user_id, task_id),
    ).fetchone()
    if binding is None:
        binding = conn.execute(
            "SELECT id, strategy_id, strategy_revision_id, portfolio_id, status "
            "FROM strategy_binding WHERE user_id = ? AND binding_key = ?",
            (user_id, f"automation:{task_id}"),
        ).fetchone()
    if binding is None:
        return None
    revision = conn.execute(
        "SELECT id, strategy_id, user_id, version, definition_json, definition_hash, "
        "state, created_by_type FROM strategy_revision "
        "WHERE id = ? AND strategy_id = ? AND user_id = ?",
        (
            binding["strategy_revision_id"],
            binding["strategy_id"],
            user_id,
        ),
    ).fetchone()
    if revision is None:
        raise ValueError("automation strategy binding references an invalid revision")
    return {"binding": _as_dict(binding), "revision": _as_dict(revision)}


def _bound_identity(bound: Mapping[str, Any]) -> dict[str, Any]:
    binding = bound["binding"]
    revision = bound["revision"]
    return {
        "strategy_id": int(binding["strategy_id"]),
        "strategy_revision_id": int(revision["id"]),
        "strategy_version": int(revision["version"]),
        "strategy_hash": str(revision["definition_hash"]),
        "portfolio_id": (
            int(binding["portfolio_id"]) if binding.get("portfolio_id") else None
        ),
    }


def resolve_automation_strategy(
    conn, task: Mapping[str, Any] | Any
) -> Optional[dict[str, Any]]:
    """Read an existing task binding without importing or mutating task state."""
    if not _domain_tables_ready(conn):
        return None
    bound = _bound_automation_revision(conn, _as_dict(task))
    return _bound_identity(bound) if bound is not None else None


def _project_automation_strategy(
    conn,
    task_data: Mapping[str, Any],
    *,
    bound: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Project an explicit task control-plane write into a new revision."""
    task_id = int(task_data.get("id") or 0)
    user_id = int(task_data.get("user_id") or 0)
    definition = build_strategy_definition(task_data)
    definition_hash = content_fingerprint(definition)
    strategy_id = int(task_data.get("strategy_id") or 0)
    strategy_row = None
    if bound is not None:
        strategy_id = int(bound["binding"]["strategy_id"])
        strategy_row = conn.execute(
            "SELECT id, current_revision_id FROM strategy WHERE id = ? AND user_id = ?",
            (strategy_id, user_id),
        ).fetchone()
        current_revision_id = int(bound["revision"]["id"])
    else:
        if strategy_id:
            strategy_row = conn.execute(
                "SELECT id, current_revision_id FROM strategy "
                "WHERE id = ? AND user_id = ?",
                (strategy_id, user_id),
            ).fetchone()
        request_id = f"automation:{task_id}"
        if strategy_row is None:
            strategy_row = conn.execute(
                "SELECT id, current_revision_id FROM strategy "
                "WHERE user_id = ? AND client_request_id = ?",
                (user_id, request_id),
            ).fetchone()
        if strategy_row is None:
            cur = conn.execute(
                "INSERT INTO strategy "
                "(user_id, name, description, status, client_request_id, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    user_id,
                    str(task_data.get("name") or "未命名策略")[:191],
                    str(task_data.get("description") or ""),
                    _strategy_status_for_task(task_data.get("status")),
                    request_id,
                    _now(),
                ),
            )
            strategy_id = int(cur.lastrowid)
            current_revision_id = 0
        else:
            strategy_id = int(strategy_row["id"])
            current_revision_id = int(strategy_row["current_revision_id"] or 0)

    revision_row = conn.execute(
        "SELECT id, version, definition_hash FROM strategy_revision "
        "WHERE strategy_id = ? AND definition_hash = ?",
        (strategy_id, definition_hash),
    ).fetchone()
    if revision_row is None:
        revision_id, version = _insert_revision(
            conn,
            strategy_id,
            "INSERT INTO strategy_revision "
            "(strategy_id, user_id, version, definition_json, definition_hash, "
            "state, based_on_revision_id, created_by_type, change_note) "
            "VALUES (?, ?, ?, ?, ?, 'published', ?, 'automation_import', ?)",
            lambda version: (
                strategy_id,
                user_id,
                version,
                _json_dump(definition),
                definition_hash,
                current_revision_id or None,
                "由自动化任务定义同步",
            ),
        )
    else:
        revision_id = int(revision_row["id"])
        version = int(revision_row["version"])

    conn.execute(
        "UPDATE strategy SET name = ?, description = ?, status = ?, "
        "current_revision_id = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (
            str(task_data.get("name") or "未命名策略")[:191],
            str(task_data.get("description") or ""),
            _strategy_status_for_task(task_data.get("status")),
            revision_id,
            _now(),
            strategy_id,
            user_id,
        ),
    )
    portfolio_id = int(task_data.get("portfolio_id") or 0) or None
    if portfolio_id is not None:
        owned = conn.execute(
            "SELECT id FROM portfolio WHERE id = ? AND user_id = ?",
            (portfolio_id, user_id),
        ).fetchone()
        if owned is None:
            portfolio_id = None
    binding_key = f"automation:{task_id}"
    binding = conn.execute(
        "SELECT id FROM strategy_binding WHERE user_id = ? AND binding_key = ?",
        (user_id, binding_key),
    ).fetchone()
    if binding is None:
        conn.execute(
            "INSERT INTO strategy_binding "
            "(user_id, strategy_id, strategy_revision_id, portfolio_id, "
            "automation_task_id, binding_key, status, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'active', ?)",
            (
                user_id,
                strategy_id,
                revision_id,
                portfolio_id,
                task_id,
                binding_key,
                _now(),
            ),
        )
    else:
        conn.execute(
            "UPDATE strategy_binding SET strategy_id = ?, strategy_revision_id = ?, "
            "portfolio_id = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (strategy_id, revision_id, portfolio_id, _now(), binding["id"], user_id),
        )
    conn.execute(
        "UPDATE automation_task SET strategy_id = ?, strategy_revision_id = ?, "
        "portfolio_id = ? WHERE id = ? AND user_id = ?",
        (strategy_id, revision_id, portfolio_id, task_id, user_id),
    )
    return {
        "strategy_id": strategy_id,
        "strategy_revision_id": revision_id,
        "strategy_version": version,
        "strategy_hash": definition_hash,
        "portfolio_id": portfolio_id,
    }


def ensure_automation_strategy(conn, task: Mapping[str, Any] | Any) -> Optional[dict]:
    """Initialize an unbound automation once; never overwrite an existing binding."""
    if not _domain_tables_ready(conn):
        return None
    task_data = _as_dict(task)
    task_id = int(task_data.get("id") or 0)
    user_id = int(task_data.get("user_id") or 0)
    if task_id <= 0 or user_id <= 0:
        raise ValueError("automation strategy projection requires task id and user id")
    bound = _bound_automation_revision(conn, task_data)
    if bound is not None:
        return _bound_identity(bound)
    return _project_automation_strategy(conn, task_data)


def sync_automation_strategy_from_task(
    conn,
    task: Mapping[str, Any] | Any,
    *,
    changed_fields: Optional[set[str]] = None,
    definition_fields: Optional[set[str]] = None,
) -> Optional[dict]:
    """Apply an explicit legacy edit on top of the bound revision.

    A bound task row may intentionally remain stale after a strategy publish.
    Only the fields named by the task command are therefore copied from it;
    every other strategy field comes from the currently bound revision.
    """
    if not _domain_tables_ready(conn):
        return None
    task_data = _as_dict(task)
    task_id = int(task_data.get("id") or 0)
    user_id = int(task_data.get("user_id") or 0)
    if task_id <= 0 or user_id <= 0:
        raise ValueError("automation strategy projection requires task id and user id")
    bound = _bound_automation_revision(conn, task_data)
    if bound is not None and (changed_fields is not None or definition_fields):
        effective = automation_task_for_run(conn, task_data)
        for key in changed_fields or set():
            if key in task_data:
                effective[key] = task_data[key]
        effective_definition = _as_dict(effective.get("definition"))
        incoming_definition = _json_load(task_data.get("definition"), {})
        if not isinstance(incoming_definition, dict):
            incoming_definition = {}
        for key in definition_fields or set():
            if key in incoming_definition:
                effective_definition[key] = incoming_definition[key]
        if "symbols" in (changed_fields or set()):
            universe = effective_definition.get("universe")
            universe = dict(universe) if isinstance(universe, Mapping) else {}
            universe["symbols"] = _json_load(task_data.get("symbols"), [])
            effective_definition["universe"] = universe
        effective["definition"] = effective_definition
        task_data = effective
    return _project_automation_strategy(conn, task_data, bound=bound)


def automation_task_for_run(conn, task: Mapping[str, Any] | Any) -> dict[str, Any]:
    """Overlay a bound revision onto task operational fields for one execution."""
    task_data = _as_dict(task)
    if not _domain_tables_ready(conn):
        return task_data
    bound = _bound_automation_revision(conn, task_data)
    if bound is None:
        return task_data
    revision = bound["revision"]
    definition = _json_load(revision.get("definition_json"), None)
    if not isinstance(definition, dict):
        raise ValueError("bound strategy revision definition must be a JSON object")
    schema_version = strategy_definition_schema_version(definition)

    domain_sections = set(CANONICAL_STRATEGY_SECTION_FIELDS)
    canonical = any(key in definition for key in domain_sections)
    runtime_definition = dict(definition)
    if canonical:
        runtime_definition = {
            key: value
            for key, value in definition.items()
            if key
            not in domain_sections | {"schema_version", "universe", "evaluation"}
        }
        identity = definition.get("identity")
        if isinstance(identity, Mapping):
            for key in ("name", "task_type", "source", "template_id", "plugin"):
                if key in identity:
                    task_data[key] = identity[key]
        intent = definition.get("intent")
        if isinstance(intent, Mapping):
            for key in ("description", "prompt"):
                if key in intent:
                    task_data[key] = intent[key]
        universe = definition.get("universe")
        if "universe" in definition:
            runtime_definition["universe"] = universe
        if isinstance(universe, Mapping) and isinstance(universe.get("symbols"), list):
            task_data["symbols"] = list(universe["symbols"])
        trigger = definition.get("trigger")
        if isinstance(trigger, Mapping):
            for key in (
                "plan_type",
                "lifecycle_schema_version",
                "completion_policy",
            ):
                if key in trigger:
                    runtime_definition[key] = trigger[key]
            if "conditions" in trigger:
                runtime_definition["conditions"] = trigger["conditions"]
            schedule = trigger.get("schedule")
            if isinstance(schedule, Mapping):
                for source_key, task_key in (
                    ("type", "schedule_type"),
                    ("value", "schedule_value"),
                    ("timezone", "timezone"),
                ):
                    if source_key in schedule:
                        task_data[task_key] = schedule[source_key]
        analysis = definition.get("analysis")
        if isinstance(analysis, Mapping):
            for key in (
                "required_dimensions",
                "optional_dimensions",
                "metrics",
                "data_plan",
            ):
                if key in analysis:
                    runtime_definition[key] = analysis[key]
        if "parameters" in definition:
            runtime_definition["params"] = definition["parameters"]
        output = definition.get("output")
        if isinstance(output, Mapping) and "contract" in output:
            runtime_definition["output_contract"] = output["contract"]
        delivery = definition.get("delivery")
        if isinstance(delivery, Mapping) and "channel" in delivery:
            task_data["notify_channel"] = delivery["channel"]
        if "evaluation" in definition:
            runtime_definition["evaluation"] = definition["evaluation"]

        # Preserve extensions without allowing them to masquerade as interpreted
        # core fields. They remain namespaced by their canonical section.
        for section, known_fields in CANONICAL_STRATEGY_SECTION_FIELDS.items():
            value = definition.get(section)
            if known_fields is None or not isinstance(value, Mapping):
                continue
            extensions = {
                key: item for key, item in value.items() if key not in known_fields
            }
            if section == "trigger":
                schedule = value.get("schedule")
                if isinstance(schedule, Mapping):
                    schedule_extensions = {
                        key: item
                        for key, item in schedule.items()
                        if key not in {"type", "value", "timezone"}
                    }
                    if schedule_extensions:
                        extensions["schedule"] = schedule_extensions
            if extensions:
                runtime_definition[section] = extensions

        extension_paths = strategy_definition_extension_paths(definition)
        if extension_paths:
            logger.warning(
                "strategy definition v%s retained runtime extensions: %s",
                schema_version,
                ", ".join(extension_paths),
            )
    else:
        for key in (
            "name",
            "description",
            "task_type",
            "schedule_type",
            "schedule_value",
            "timezone",
            "prompt",
            "notify_channel",
            "source",
            "template_id",
            "plugin",
        ):
            if key in definition:
                task_data[key] = definition[key]
        universe = definition.get("universe")
        if isinstance(universe, Mapping) and isinstance(universe.get("symbols"), list):
            task_data["symbols"] = list(universe["symbols"])

    identity = _bound_identity(bound)
    task_data.update(identity)
    task_data["definition"] = runtime_definition
    task_data["strategy_schema_version"] = schema_version
    task_data["_strategy_revision_bound"] = True
    task_data["_strategy_revision_definition"] = definition
    return task_data


def prepare_run_identity(conn, task_id: int, user_id: int) -> dict[str, Any]:
    """Resolve an existing binding and its immutable portfolio snapshot."""
    task = conn.execute(
        "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
        (task_id, user_id),
    ).fetchone()
    if task is None:
        return {}
    identity = resolve_automation_strategy(conn, task) or {}
    portfolio_id = identity.get("portfolio_id")
    snapshot_id = None
    if portfolio_id:
        portfolio = conn.execute(
            "SELECT current_snapshot_id FROM portfolio WHERE id = ? AND user_id = ?",
            (portfolio_id, user_id),
        ).fetchone()
        snapshot_id = portfolio["current_snapshot_id"] if portfolio else None
    identity["portfolio_snapshot_id"] = snapshot_id
    return identity


def create_run_evaluations(conn, run_id: int, user_id: int, identity: Mapping[str, Any]) -> None:
    """Materialize explicit evaluation horizons; never infer signals from prose."""
    strategy_id = int(identity.get("strategy_id") or 0)
    revision_id = int(identity.get("strategy_revision_id") or 0)
    if not strategy_id or not revision_id or not table_columns(conn, "strategy_evaluation"):
        return
    revision = conn.execute(
        "SELECT definition_json FROM strategy_revision "
        "WHERE id = ? AND strategy_id = ? AND user_id = ?",
        (revision_id, strategy_id, user_id),
    ).fetchone()
    definition = _json_load(revision["definition_json"] if revision else None, {})
    contract = definition.get("evaluation") if isinstance(definition, dict) else None
    if not isinstance(contract, dict) or contract.get("enabled") is not True:
        return
    horizons = contract.get("horizons")
    if not isinstance(horizons, list):
        return
    benchmark = str(contract.get("benchmark") or "").strip()[:64] or None
    seen: set[str] = set()
    for raw in horizons[:_MAX_EVALUATION_HORIZONS]:
        horizon = str(raw or "").strip()[:64]
        if not horizon or horizon in seen:
            continue
        seen.add(horizon)
        conn.execute(
            "INSERT OR IGNORE INTO strategy_evaluation "
            "(user_id, strategy_id, strategy_revision_id, run_id, horizon, "
            "benchmark, status, contract_json, metrics_json, outcome_json, "
            "evidence_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, '{}', '{}', '[]', ?)",
            (
                user_id,
                strategy_id,
                revision_id,
                run_id,
                horizon,
                benchmark,
                _json_dump(contract),
                _now(),
            ),
        )


def portfolio_snapshot_for_run(run_id: int, user_id: int) -> Optional[dict[str, Any]]:
    """Load exactly the snapshot pinned on a run, never the portfolio's latest state."""
    with get_conn() as conn:
        if (
            "portfolio_snapshot_id" not in table_columns(conn, "automation_run")
            or not _tables_ready(conn, "portfolio", "portfolio_snapshot")
        ):
            return None
        row = conn.execute(
            "SELECT p.id AS portfolio_id, p.name AS portfolio_name, "
            "s.id AS snapshot_id, s.version, s.as_of, s.source, "
            "s.valuation_currency, s.total_value, s.positions_json, s.content_hash "
            "FROM automation_run r "
            "JOIN portfolio_snapshot s ON s.id = r.portfolio_snapshot_id "
            "JOIN portfolio p ON p.id = s.portfolio_id "
            "WHERE r.id = ? AND r.user_id = ? AND s.user_id = ? AND p.user_id = ?",
            (run_id, user_id, user_id, user_id),
        ).fetchone()
    if row is None:
        return None
    data = _as_dict(row)
    data["positions"] = _json_load(data.pop("positions_json", None), [])
    return data


class PositionIn(BaseModel):
    symbol: str = Field(min_length=1, max_length=64)
    asset_type: str = Field(default="security", min_length=1, max_length=32)
    market: str = Field(default="", max_length=32)
    currency: str = Field(default="CNY", min_length=3, max_length=8)
    quantity: Decimal
    cost_amount: Optional[Decimal] = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("symbol", "asset_type", "market", "currency")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()


class PortfolioCreate(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=191)
    description: str = Field(default="", max_length=4096)
    base_currency: str = Field(default="CNY", min_length=3, max_length=8)
    positions: list[PositionIn] = Field(default_factory=list, max_length=_MAX_POSITIONS)
    as_of: Optional[str] = Field(default=None, max_length=32)
    total_value: Optional[Decimal] = None


class SnapshotCreate(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    expected_version: int = Field(ge=0)
    positions: list[PositionIn] = Field(max_length=_MAX_POSITIONS)
    as_of: Optional[str] = Field(default=None, max_length=32)
    source: Literal["manual", "import", "broker", "automation"] = "manual"
    valuation_currency: Optional[str] = Field(default=None, min_length=3, max_length=8)
    total_value: Optional[Decimal] = None


class StrategyCreate(BaseModel):
    request_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=191)
    description: str = Field(default="", max_length=4096)
    definition: dict[str, Any]


class RevisionCreate(BaseModel):
    expected_current_revision_id: int = Field(ge=1)
    definition: dict[str, Any]
    state: Literal["draft", "validated"] = "draft"
    change_note: str = Field(default="", max_length=2048)
    created_by_type: Literal["user", "conversation"] = "user"


class StrategyPublish(BaseModel):
    revision_id: int = Field(ge=1)
    expected_current_revision_id: int = Field(ge=1)
    status: Literal["shadow", "active", "paused"] = "shadow"


class AutomationPortfolioBinding(BaseModel):
    portfolio_id: Optional[int] = Field(default=None, ge=1)
    expected_strategy_revision_id: int = Field(ge=1)


class AutomationEvaluationContract(BaseModel):
    expected_strategy_revision_id: int = Field(ge=1)
    enabled: StrictBool = False
    horizons: list[str] = Field(default_factory=list, max_length=_MAX_EVALUATION_HORIZONS)
    benchmark: str | None = Field(default=None, max_length=64)
    metrics: list[str | dict[str, Any]] = Field(default_factory=list, max_length=100)

    @field_validator("horizons")
    @classmethod
    def normalize_horizons(cls, value: list[str]) -> list[str]:
        result: list[str] = []
        for raw in value:
            item = str(raw or "").strip()
            if not item or len(item) > 64:
                raise ValueError("评估周期必须是 1-64 字符")
            if item not in result:
                result.append(item)
        return result

    @model_validator(mode="after")
    def require_horizons(self):
        if self.enabled and not self.horizons:
            raise ValueError("启用评估时必须提供 horizons")
        return self


class EvaluationComplete(BaseModel):
    metrics: dict[str, Any] = Field(default_factory=dict)
    outcome: dict[str, Any] = Field(default_factory=dict)
    evidence: list[dict[str, Any]] = Field(default_factory=list, max_length=100)


class EvaluationFeedback(BaseModel):
    rating: int = Field(ge=1, le=5)
    feedback: str = Field(default="", max_length=4096)


def _normalized_positions(positions: list[PositionIn]) -> list[dict[str, Any]]:
    normalized = []
    identities: set[tuple[str, str, str]] = set()
    for item in positions:
        key = (item.symbol.upper(), item.market.upper(), item.asset_type.lower())
        if key in identities:
            raise HTTPException(status_code=422, detail=f"持仓重复: {item.symbol}")
        identities.add(key)
        metadata = public_strategy_value(item.metadata)
        if metadata != item.metadata:
            raise HTTPException(status_code=422, detail="持仓 metadata 禁止包含凭证或内部字段")
        normalized.append(
            {
                "symbol": item.symbol.upper(),
                "asset_type": item.asset_type.lower(),
                "market": item.market.upper(),
                "currency": item.currency.upper(),
                "quantity": _canonical_decimal(item.quantity, field_name="quantity"),
                "cost_amount": (
                    _canonical_decimal(item.cost_amount, field_name="cost_amount")
                    if item.cost_amount is not None
                    else None
                ),
                "metadata": metadata,
            }
        )
    return sorted(normalized, key=lambda x: (x["market"], x["symbol"], x["asset_type"]))


def _snapshot_payload(
    *,
    positions: list[PositionIn],
    as_of: Optional[str],
    source: str,
    valuation_currency: str,
    total_value: Optional[Decimal],
) -> dict[str, Any]:
    payload = {
        "as_of": (as_of or _now()).strip(),
        "source": source,
        "valuation_currency": valuation_currency.strip().upper(),
        "total_value": (
            _canonical_decimal(total_value, field_name="total_value")
            if total_value is not None
            else None
        ),
        "positions": _normalized_positions(positions),
    }
    _validate_json_payload(
        payload,
        label="组合快照",
        max_bytes=_MAX_PORTFOLIO_SNAPSHOT_BYTES,
    )
    return payload


def _insert_snapshot(
    conn,
    *,
    portfolio: Any,
    user_id: int,
    request_id: str,
    expected_version: int,
    payload: Mapping[str, Any],
) -> Any:
    portfolio_id = int(portfolio["id"])
    content_hash = content_fingerprint(payload)
    existing = conn.execute(
        "SELECT * FROM portfolio_snapshot WHERE portfolio_id = ? AND request_id = ?",
        (portfolio_id, request_id),
    ).fetchone()
    if existing is not None:
        if existing["content_hash"] != content_hash:
            raise HTTPException(status_code=409, detail="request_id 已用于不同的组合快照")
        return existing
    actual_version = int(portfolio["version"] or 0)
    if actual_version != expected_version:
        raise HTTPException(
            status_code=409,
            detail={"message": "组合已被更新", "current_version": actual_version},
        )
    next_version = expected_version + 1
    cur = conn.execute(
        "INSERT INTO portfolio_snapshot "
        "(portfolio_id, user_id, version, request_id, as_of, source, "
        "valuation_currency, total_value, positions_json, content_hash) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            portfolio_id,
            user_id,
            next_version,
            request_id,
            payload["as_of"],
            payload["source"],
            payload["valuation_currency"],
            payload["total_value"],
            _json_dump(payload["positions"]),
            content_hash,
        ),
    )
    changed = conn.execute(
        "UPDATE portfolio SET version = ?, current_snapshot_id = ?, updated_at = ? "
        "WHERE id = ? AND user_id = ? AND version = ?",
        (next_version, cur.lastrowid, _now(), portfolio_id, user_id, expected_version),
    )
    if int(changed.rowcount or 0) != 1:
        raise HTTPException(status_code=409, detail="组合已被并发更新，请刷新后重试")
    return conn.execute(
        "SELECT * FROM portfolio_snapshot WHERE id = ?", (cur.lastrowid,)
    ).fetchone()


def _snapshot_dict(row: Any) -> Optional[dict[str, Any]]:
    if row is None:
        return None
    data = _as_dict(row)
    data["positions"] = _json_load(data.pop("positions_json", None), [])
    return data


def _portfolio_dict(conn, row: Any) -> dict[str, Any]:
    data = _as_dict(row)
    snapshot_id = data.get("current_snapshot_id")
    snapshot = None
    if snapshot_id:
        snapshot = conn.execute(
            "SELECT * FROM portfolio_snapshot WHERE id = ? AND user_id = ?",
            (snapshot_id, data["user_id"]),
        ).fetchone()
    data["current_snapshot"] = _snapshot_dict(snapshot)
    return data


def _revision_dict(row: Any) -> dict[str, Any]:
    data = _as_dict(row)
    data["definition"] = _json_load(data.pop("definition_json", None), {})
    return data


def _strategy_dict(conn, row: Any, *, include_revisions: bool = False) -> dict[str, Any]:
    data = _as_dict(row)
    binding = conn.execute(
        "SELECT portfolio_id, automation_task_id, status FROM strategy_binding "
        "WHERE strategy_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1",
        (data["id"], data["user_id"]),
    ).fetchone()
    data["binding"] = _as_dict(binding) or None
    data["execution_capability"] = (
        "automation_compat" if binding and binding["automation_task_id"] else "unbound"
    )
    if include_revisions:
        revisions = conn.execute(
            "SELECT * FROM strategy_revision WHERE strategy_id = ? AND user_id = ? "
            "ORDER BY version DESC",
            (data["id"], data["user_id"]),
        ).fetchall()
        data["revisions"] = [_revision_dict(item) for item in revisions]
    return data


def _evaluation_dict(row: Any) -> dict[str, Any]:
    data = _as_dict(row)
    for source, target, fallback in (
        ("contract_json", "contract", {}),
        ("metrics_json", "metrics", {}),
        ("outcome_json", "outcome", {}),
        ("evidence_json", "evidence", []),
    ):
        data[target] = _json_load(data.pop(source, None), fallback)
    return data


def _portfolio_create_replay(
    conn, existing: Any, body: PortfolioCreate, request_id: str
) -> dict[str, Any]:
    initial = conn.execute(
        "SELECT content_hash, as_of FROM portfolio_snapshot "
        "WHERE portfolio_id = ? AND request_id = ?",
        (existing["id"], f"{request_id}:initial"),
    ).fetchone()
    replay_payload = _snapshot_payload(
        positions=body.positions,
        as_of=body.as_of or (initial["as_of"] if initial else None),
        source="manual",
        valuation_currency=body.base_currency,
        total_value=body.total_value,
    )
    same_request = (
        existing["name"] == body.name.strip()
        and existing["description"] == body.description.strip()
        and existing["base_currency"] == body.base_currency.strip().upper()
        and initial is not None
        and initial["content_hash"] == content_fingerprint(replay_payload)
    )
    if not same_request:
        raise HTTPException(status_code=409, detail="request_id 已用于不同的投资组合")
    return {"portfolio": _portfolio_dict(conn, existing), "idempotent_replay": True}


def _strategy_create_replay(
    conn, existing: Any, body: StrategyCreate, definition_hash: str
) -> dict[str, Any]:
    initial = conn.execute(
        "SELECT definition_hash FROM strategy_revision "
        "WHERE strategy_id = ? AND version = 1",
        (existing["id"],),
    ).fetchone()
    same_request = (
        existing["name"] == body.name.strip()
        and existing["description"] == body.description.strip()
        and initial is not None
        and initial["definition_hash"] == definition_hash
    )
    if not same_request:
        raise HTTPException(status_code=409, detail="request_id 已用于不同的策略")
    return {
        "strategy": _strategy_dict(conn, existing, include_revisions=True),
        "idempotent_replay": True,
    }


@router.post("/portfolios", status_code=201)
def create_portfolio(body: PortfolioCreate, user: dict = Depends(get_current_user)):
    user_id = int(user["id"])
    request_id = body.request_id.strip()
    with get_conn() as conn:
        _require_tables(conn, "portfolio", "portfolio_snapshot")
        payload = _snapshot_payload(
            positions=body.positions,
            as_of=body.as_of,
            source="manual",
            valuation_currency=body.base_currency,
            total_value=body.total_value,
        )
        cur = conn.execute(
            "INSERT OR IGNORE INTO portfolio "
            "(user_id, name, description, base_currency, client_request_id, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                user_id,
                body.name.strip(),
                body.description.strip(),
                body.base_currency.strip().upper(),
                request_id,
                _now(),
            ),
        )
        portfolio_id = int(cur.lastrowid or 0)
        if not portfolio_id:
            existing = conn.execute(
                "SELECT * FROM portfolio WHERE user_id = ? AND client_request_id = ?",
                (user_id, request_id),
            ).fetchone()
            if existing is None:
                raise HTTPException(status_code=409, detail="投资组合创建发生并发冲突")
            return _portfolio_create_replay(conn, existing, body, request_id)
        portfolio = conn.execute(
            "SELECT * FROM portfolio WHERE id = ?", (portfolio_id,)
        ).fetchone()
        _insert_snapshot(
            conn,
            portfolio=portfolio,
            user_id=user_id,
            request_id=f"{request_id}:initial",
            expected_version=0,
            payload=payload,
        )
        portfolio = conn.execute(
            "SELECT * FROM portfolio WHERE id = ?", (portfolio_id,)
        ).fetchone()
        return {"portfolio": _portfolio_dict(conn, portfolio), "idempotent_replay": False}


@router.get("/portfolios")
def list_portfolios(user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        _require_tables(conn, "portfolio", "portfolio_snapshot")
        rows = conn.execute(
            "SELECT * FROM portfolio WHERE user_id = ? ORDER BY id DESC", (user["id"],)
        ).fetchall()
        return {"portfolios": [_portfolio_dict(conn, row) for row in rows]}


@router.get("/portfolios/{portfolio_id}")
def get_portfolio(portfolio_id: int, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        _require_tables(conn, "portfolio", "portfolio_snapshot")
        row = conn.execute(
            "SELECT * FROM portfolio WHERE id = ? AND user_id = ?",
            (portfolio_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="投资组合不存在")
        snapshots = conn.execute(
            "SELECT * FROM portfolio_snapshot WHERE portfolio_id = ? AND user_id = ? "
            "ORDER BY version DESC LIMIT 100",
            (portfolio_id, user["id"]),
        ).fetchall()
        data = _portfolio_dict(conn, row)
        data["snapshots"] = [_snapshot_dict(item) for item in snapshots]
        return {"portfolio": data}


@router.post("/portfolios/{portfolio_id}/snapshots", status_code=201)
def create_portfolio_snapshot(
    portfolio_id: int,
    body: SnapshotCreate,
    user: dict = Depends(get_current_user),
):
    user_id = int(user["id"])
    with get_conn() as conn:
        _require_tables(conn, "portfolio", "portfolio_snapshot")
        portfolio = conn.execute(
            "SELECT * FROM portfolio WHERE id = ? AND user_id = ?" + _for_update(conn),
            (portfolio_id, user_id),
        ).fetchone()
        if portfolio is None:
            raise HTTPException(status_code=404, detail="投资组合不存在")
        existing = conn.execute(
            "SELECT as_of FROM portfolio_snapshot WHERE portfolio_id = ? AND request_id = ?",
            (portfolio_id, body.request_id.strip()),
        ).fetchone()
        payload = _snapshot_payload(
            positions=body.positions,
            as_of=body.as_of or (existing["as_of"] if existing else None),
            source=body.source,
            valuation_currency=body.valuation_currency or portfolio["base_currency"],
            total_value=body.total_value,
        )
        snapshot = _insert_snapshot(
            conn,
            portfolio=portfolio,
            user_id=user_id,
            request_id=body.request_id.strip(),
            expected_version=body.expected_version,
            payload=payload,
        )
        return {"snapshot": _snapshot_dict(snapshot)}


@router.post("/strategies", status_code=201)
def create_strategy(body: StrategyCreate, user: dict = Depends(get_current_user)):
    user_id = int(user["id"])
    definition = _validate_public_definition(body.definition)
    definition_hash = content_fingerprint(definition)
    request_id = body.request_id.strip()
    with get_conn() as conn:
        _require_tables(conn, "strategy", "strategy_revision", "strategy_binding")
        cur = conn.execute(
            "INSERT OR IGNORE INTO strategy "
            "(user_id, name, description, status, client_request_id, updated_at) "
            "VALUES (?, ?, ?, 'draft', ?, ?)",
            (user_id, body.name.strip(), body.description.strip(), request_id, _now()),
        )
        strategy_id = int(cur.lastrowid or 0)
        if not strategy_id:
            existing = conn.execute(
                "SELECT * FROM strategy WHERE user_id = ? AND client_request_id = ?",
                (user_id, request_id),
            ).fetchone()
            if existing is None:
                raise HTTPException(status_code=409, detail="策略创建发生并发冲突")
            return _strategy_create_replay(conn, existing, body, definition_hash)
        rev = conn.execute(
            "INSERT INTO strategy_revision "
            "(strategy_id, user_id, version, definition_json, definition_hash, state, "
            "created_by_type, change_note) VALUES (?, ?, 1, ?, ?, 'draft', 'user', ?)",
            (strategy_id, user_id, _json_dump(definition), definition_hash, "初始版本"),
        )
        conn.execute(
            "UPDATE strategy SET current_revision_id = ? WHERE id = ? AND user_id = ?",
            (rev.lastrowid, strategy_id, user_id),
        )
        row = conn.execute("SELECT * FROM strategy WHERE id = ?", (strategy_id,)).fetchone()
        return {"strategy": _strategy_dict(conn, row, include_revisions=True), "idempotent_replay": False}


@router.get("/strategies")
def list_strategies(user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        _require_tables(conn, "strategy", "strategy_revision", "strategy_binding")
        rows = conn.execute(
            "SELECT * FROM strategy WHERE user_id = ? ORDER BY id DESC", (user["id"],)
        ).fetchall()
        return {"strategies": [_strategy_dict(conn, row) for row in rows]}


@router.get("/strategies/{strategy_id}")
def get_strategy(strategy_id: int, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        _require_tables(conn, "strategy", "strategy_revision", "strategy_binding")
        row = conn.execute(
            "SELECT * FROM strategy WHERE id = ? AND user_id = ?",
            (strategy_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="策略不存在")
        return {"strategy": _strategy_dict(conn, row, include_revisions=True)}


@router.post("/strategies/{strategy_id}/revisions", status_code=201)
def create_strategy_revision(
    strategy_id: int,
    body: RevisionCreate,
    user: dict = Depends(get_current_user),
):
    user_id = int(user["id"])
    definition = _validate_public_definition(body.definition)
    definition_hash = content_fingerprint(definition)
    with get_conn() as conn:
        _require_tables(conn, "strategy", "strategy_revision", "strategy_binding")
        strategy = conn.execute(
            "SELECT * FROM strategy WHERE id = ? AND user_id = ?" + _for_update(conn),
            (strategy_id, user_id),
        ).fetchone()
        if strategy is None:
            raise HTTPException(status_code=404, detail="策略不存在")
        current_id = int(strategy["current_revision_id"] or 0)
        duplicate = conn.execute(
            "SELECT * FROM strategy_revision WHERE strategy_id = ? AND definition_hash = ?",
            (strategy_id, definition_hash),
        ).fetchone()
        if duplicate is not None:
            if int(duplicate["id"]) == current_id:
                return {"revision": _revision_dict(duplicate), "idempotent_replay": True}
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "策略定义与历史版本相同；如需回退请发布该历史版本",
                    "revision_id": int(duplicate["id"]),
                    "current_revision_id": current_id,
                },
            )
        if current_id != body.expected_current_revision_id:
            raise HTTPException(
                status_code=409,
                detail={"message": "策略已被更新", "current_revision_id": current_id},
            )
        new_revision_id, _version = _insert_revision(
            conn,
            strategy_id,
            "INSERT INTO strategy_revision "
            "(strategy_id, user_id, version, definition_json, definition_hash, state, "
            "based_on_revision_id, created_by_type, change_note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            lambda version: (
                strategy_id,
                user_id,
                version,
                _json_dump(definition),
                definition_hash,
                body.state,
                current_id,
                body.created_by_type,
                body.change_note.strip(),
            ),
        )
        changed = conn.execute(
            "UPDATE strategy SET current_revision_id = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ? AND current_revision_id = ?",
            (new_revision_id, _now(), strategy_id, user_id, current_id),
        )
        if int(changed.rowcount or 0) != 1:
            raise HTTPException(status_code=409, detail="策略已被并发更新，请刷新后重试")
        revision = conn.execute(
            "SELECT * FROM strategy_revision WHERE id = ?", (new_revision_id,)
        ).fetchone()
        return {"revision": _revision_dict(revision), "idempotent_replay": False}


@router.post("/strategies/{strategy_id}/publish")
def publish_strategy(
    strategy_id: int,
    body: StrategyPublish,
    user: dict = Depends(get_current_user),
):
    user_id = int(user["id"])
    with get_conn() as conn:
        _require_tables(conn, "strategy", "strategy_revision", "strategy_binding")
        strategy = conn.execute(
            "SELECT * FROM strategy WHERE id = ? AND user_id = ?" + _for_update(conn),
            (strategy_id, user_id),
        ).fetchone()
        if strategy is None:
            raise HTTPException(status_code=404, detail="策略不存在")
        current_id = int(strategy["current_revision_id"] or 0)
        if current_id != body.expected_current_revision_id:
            raise HTTPException(
                status_code=409,
                detail={"message": "策略已被更新", "current_revision_id": current_id},
            )
        revision = conn.execute(
            "SELECT id FROM strategy_revision WHERE id = ? AND strategy_id = ? AND user_id = ?",
            (body.revision_id, strategy_id, user_id),
        ).fetchone()
        if revision is None:
            raise HTTPException(status_code=404, detail="策略版本不存在")
        changed = conn.execute(
            "UPDATE strategy SET current_revision_id = ?, status = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ? AND current_revision_id = ?",
            (
                body.revision_id,
                body.status,
                _now(),
                strategy_id,
                user_id,
                body.expected_current_revision_id,
            ),
        )
        if int(changed.rowcount or 0) != 1:
            raise HTTPException(status_code=409, detail="策略已被并发更新，请刷新后重试")
        conn.execute(
            "UPDATE strategy_revision SET state = 'published' WHERE id = ? AND strategy_id = ?",
            (body.revision_id, strategy_id),
        )
        bindings = conn.execute(
            "SELECT automation_task_id FROM strategy_binding "
            "WHERE strategy_id = ? AND user_id = ?",
            (strategy_id, user_id),
        ).fetchall()
        from .automation_versions import (
            ensure_initial_automation_task_version,
            record_automation_task_version,
        )

        for binding in bindings:
            task_id = binding["automation_task_id"]
            if task_id is not None:
                ensure_initial_automation_task_version(conn, task_id, user_id)
        conn.execute(
            "UPDATE strategy_binding SET strategy_revision_id = ?, updated_at = ? "
            "WHERE strategy_id = ? AND user_id = ?",
            (body.revision_id, _now(), strategy_id, user_id),
        )
        # Keep only compatibility pointers in sync. The legacy task definition is
        # deliberately left untouched; bound executions read the revision above.
        for binding in bindings:
            task_id = binding["automation_task_id"]
            if task_id is not None:
                conn.execute(
                    "UPDATE automation_task SET strategy_id = ?, "
                    "strategy_revision_id = ? "
                    "WHERE id = ? AND user_id = ?",
                    (strategy_id, body.revision_id, task_id, user_id),
                )
                record_automation_task_version(
                    conn,
                    task_id,
                    user_id,
                    created_by=f"user:{user_id}",
                    change_note=f"发布策略 revision {body.revision_id}",
                )
        row = conn.execute("SELECT * FROM strategy WHERE id = ?", (strategy_id,)).fetchone()
        return {"strategy": _strategy_dict(conn, row, include_revisions=True)}


@router.post("/strategies/import/automations/{task_id}")
def import_automation_strategy(task_id: int, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        _require_tables(conn, "strategy", "strategy_revision", "strategy_binding")
        task = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
            (task_id, user["id"]),
        ).fetchone()
        if task is None:
            raise HTTPException(status_code=404, detail="自动化任务不存在")
        identity = ensure_automation_strategy(conn, task)
        if identity is None:
            raise HTTPException(status_code=503, detail="策略领域 schema 尚未迁移")
        row = conn.execute(
            "SELECT * FROM strategy WHERE id = ? AND user_id = ?",
            (identity["strategy_id"], user["id"]),
        ).fetchone()
        return {"strategy": _strategy_dict(conn, row, include_revisions=True)}


@router.post("/strategies/import/automations")
def import_all_automation_strategies(user: dict = Depends(get_current_user)):
    """Idempotently migrate all of the current user's legacy task definitions."""
    with get_conn() as conn:
        _require_tables(conn, "strategy", "strategy_revision", "strategy_binding")
        if not _domain_tables_ready(conn):
            raise HTTPException(status_code=503, detail="自动化任务关联列尚未迁移")
        tasks = conn.execute(
            "SELECT * FROM automation_task WHERE user_id = ? ORDER BY id",
            (user["id"],),
        ).fetchall()
        identities = [ensure_automation_strategy(conn, task) for task in tasks]
        return {
            "imported": len([item for item in identities if item is not None]),
            "task_count": len(tasks),
            "strategies": identities,
        }


@router.post("/strategies/automations/{task_id}/portfolio-binding")
def bind_automation_portfolio(
    task_id: int,
    body: AutomationPortfolioBinding,
    user: dict = Depends(get_current_user),
):
    """Bind an owned portfolio to an automation strategy with optimistic locking."""
    user_id = int(user["id"])
    with get_conn() as conn:
        _require_tables(
            conn, "strategy", "strategy_revision", "strategy_binding", "portfolio"
        )
        task = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        if task is None:
            raise HTTPException(status_code=404, detail="自动化任务不存在")
        identity = ensure_automation_strategy(conn, task)
        if identity is None:
            raise HTTPException(status_code=503, detail="策略领域 schema 尚未迁移")
        current_revision_id = int(identity["strategy_revision_id"])
        if current_revision_id != body.expected_strategy_revision_id:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "策略已被更新",
                    "current_revision_id": current_revision_id,
                },
            )
        if body.portfolio_id is not None:
            portfolio = conn.execute(
                "SELECT id FROM portfolio WHERE id = ? AND user_id = ? AND status = 'active'",
                (body.portfolio_id, user_id),
            ).fetchone()
            if portfolio is None:
                raise HTTPException(status_code=404, detail="可绑定的投资组合不存在")
        changed = conn.execute(
            "UPDATE automation_task SET portfolio_id = ? WHERE id = ? AND user_id = ? "
            "AND strategy_revision_id = ?",
            (body.portfolio_id, task_id, user_id, current_revision_id),
        )
        if int(changed.rowcount or 0) != 1:
            raise HTTPException(status_code=409, detail="策略绑定已被并发更新")
        binding_changed = conn.execute(
            "UPDATE strategy_binding SET portfolio_id = ?, updated_at = ? "
            "WHERE automation_task_id = ? AND user_id = ? "
            "AND strategy_revision_id = ?",
            (body.portfolio_id, _now(), task_id, user_id, current_revision_id),
        )
        if int(binding_changed.rowcount or 0) != 1:
            raise HTTPException(status_code=409, detail="策略绑定已被并发更新")
        refreshed = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        updated = resolve_automation_strategy(conn, refreshed) or identity
        return {
            "task_id": task_id,
            "strategy_id": updated["strategy_id"],
            "strategy_revision_id": updated["strategy_revision_id"],
            "portfolio_id": updated.get("portfolio_id"),
        }


@router.put("/strategies/automations/{task_id}/evaluation-contract")
def update_automation_evaluation_contract(
    task_id: int,
    body: AutomationEvaluationContract,
    user: dict = Depends(get_current_user),
):
    """Create a new task-backed revision with an explicit evaluation contract."""
    user_id = int(user["id"])
    with get_conn() as conn:
        _require_tables(conn, "strategy", "strategy_revision", "strategy_binding")
        task = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        if task is None:
            raise HTTPException(status_code=404, detail="自动化任务不存在")
        identity = ensure_automation_strategy(conn, task)
        if identity is None:
            raise HTTPException(status_code=503, detail="策略领域 schema 尚未迁移")
        current_revision_id = int(identity["strategy_revision_id"])
        if current_revision_id != body.expected_strategy_revision_id:
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "策略已被更新",
                    "current_revision_id": current_revision_id,
                },
            )
        from .automation_versions import ensure_initial_automation_task_version

        ensure_initial_automation_task_version(conn, task_id, user_id)
        definition = _json_load(task["definition"], {})
        if not isinstance(definition, dict):
            definition = {}
        definition["evaluation"] = {
            "enabled": bool(body.enabled),
            "horizons": body.horizons,
            "benchmark": (body.benchmark or "").strip() or None,
            "metrics": body.metrics,
        }
        _validate_public_definition(definition)
        changed = conn.execute(
            "UPDATE automation_task SET definition = ? WHERE id = ? AND user_id = ? "
            "AND strategy_revision_id = ?",
            (_json_dump(definition), task_id, user_id, current_revision_id),
        )
        if int(changed.rowcount or 0) != 1:
            raise HTTPException(status_code=409, detail="策略已被并发更新")
        refreshed = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        updated = sync_automation_strategy_from_task(
            conn, refreshed, definition_fields={"evaluation"}
        )
        if updated is None:
            raise HTTPException(status_code=503, detail="策略领域 schema 尚未迁移")
        from .automation_versions import record_automation_task_version

        record_automation_task_version(
            conn,
            task_id,
            user_id,
            created_by=f"user:{user_id}",
            change_note="更新评估契约",
        )
        return {
            "task_id": task_id,
            "strategy_id": updated["strategy_id"],
            "strategy_revision_id": updated["strategy_revision_id"],
            "strategy_version": updated["strategy_version"],
            "evaluation": definition["evaluation"],
        }


@router.get("/strategy-evaluations")
def list_strategy_evaluations(
    status: Optional[Literal["pending", "processing", "completed", "failed", "cancelled"]] = None,
    run_id: Optional[int] = Query(default=None, ge=1),
    strategy_id: Optional[int] = Query(default=None, ge=1),
    limit: int = Query(default=100, ge=1, le=500),
    user: dict = Depends(get_current_user),
):
    sql = "SELECT * FROM strategy_evaluation WHERE user_id = ?"
    params: list[Any] = [user["id"]]
    if status:
        sql += " AND status = ?"
        params.append(status)
    if run_id is not None:
        sql += " AND run_id = ?"
        params.append(run_id)
    if strategy_id is not None:
        sql += " AND strategy_id = ?"
        params.append(strategy_id)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with get_conn() as conn:
        _require_tables(conn, "strategy_evaluation")
        rows = conn.execute(sql, params).fetchall()
        return {"evaluations": [_evaluation_dict(row) for row in rows]}


@router.get("/strategy-evaluations/{evaluation_id}")
def get_strategy_evaluation(evaluation_id: int, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        _require_tables(conn, "strategy_evaluation")
        row = conn.execute(
            "SELECT * FROM strategy_evaluation WHERE id = ? AND user_id = ?",
            (evaluation_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="评估记录不存在")
        return {"evaluation": _evaluation_dict(row)}


@router.post("/strategy-evaluations/{evaluation_id}/complete")
def complete_strategy_evaluation(
    evaluation_id: int,
    body: EvaluationComplete,
    user: dict = Depends(get_current_user),
):
    for value, name in ((body.metrics, "metrics"), (body.outcome, "outcome"), (body.evidence, "evidence")):
        if public_strategy_value(value) != value:
            raise HTTPException(status_code=422, detail=f"{name} 禁止包含凭证或内部字段")
    _validate_json_payload(
        {
            "metrics": body.metrics,
            "outcome": body.outcome,
            "evidence": body.evidence,
        },
        label="评估结果",
        max_bytes=_MAX_EVALUATION_RESULT_BYTES,
    )
    with get_conn() as conn:
        _require_tables(conn, "strategy_evaluation")
        row = conn.execute(
            "SELECT status FROM strategy_evaluation WHERE id = ? AND user_id = ?",
            (evaluation_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="评估记录不存在")
        if row["status"] == "completed":
            current = conn.execute(
                "SELECT * FROM strategy_evaluation WHERE id = ?", (evaluation_id,)
            ).fetchone()
            if (
                _json_load(current["metrics_json"], {}) != body.metrics
                or _json_load(current["outcome_json"], {}) != body.outcome
                or _json_load(current["evidence_json"], []) != body.evidence
            ):
                raise HTTPException(status_code=409, detail="评估已经以不同结果完成")
            return {"evaluation": _evaluation_dict(current), "idempotent_replay": True}
        if row["status"] not in {"pending", "processing", "failed"}:
            raise HTTPException(status_code=409, detail=f"当前评估状态不可完成: {row['status']}")
        changed = conn.execute(
            "UPDATE strategy_evaluation SET status = 'completed', metrics_json = ?, "
            "outcome_json = ?, evidence_json = ?, error = NULL, evaluated_at = ?, "
            "updated_at = ? WHERE id = ? AND user_id = ? AND status IN "
            "('pending', 'processing', 'failed')",
            (
                _json_dump(body.metrics),
                _json_dump(body.outcome),
                _json_dump(body.evidence),
                _now(),
                _now(),
                evaluation_id,
                user["id"],
            ),
        )
        if int(changed.rowcount or 0) != 1:
            raise HTTPException(status_code=409, detail="评估记录已被并发更新")
        current = conn.execute(
            "SELECT * FROM strategy_evaluation WHERE id = ?", (evaluation_id,)
        ).fetchone()
        return {"evaluation": _evaluation_dict(current), "idempotent_replay": False}


@router.patch("/strategy-evaluations/{evaluation_id}/feedback")
def update_strategy_evaluation_feedback(
    evaluation_id: int,
    body: EvaluationFeedback,
    user: dict = Depends(get_current_user),
):
    with get_conn() as conn:
        _require_tables(conn, "strategy_evaluation")
        changed = conn.execute(
            "UPDATE strategy_evaluation SET user_rating = ?, user_feedback = ?, updated_at = ? "
            "WHERE id = ? AND user_id = ?",
            (body.rating, body.feedback.strip(), _now(), evaluation_id, user["id"]),
        )
        if int(changed.rowcount or 0) != 1:
            raise HTTPException(status_code=404, detail="评估记录不存在")
        row = conn.execute(
            "SELECT * FROM strategy_evaluation WHERE id = ?", (evaluation_id,)
        ).fetchone()
        return {"evaluation": _evaluation_dict(row)}
