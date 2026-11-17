"""Administrator CRUD, rollback, dry-run, and trace APIs for subagents."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Mapping
from pathlib import Path as FilePath
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import config
from .automation_config import get_automation_config
from .db import get_conn
from .subagent_registry import (
    REGISTRY_CONFIG_FIELDS,
    assemble_subagent_preview,
    decode_registry_row,
    decode_version_row,
    encode_registry_values,
    invalidate_subagent_registry_cache,
    normalize_subagent_config,
    record_registry_version,
    registry_schema_ready,
    snapshot_config,
    validate_model_alias,
    verified_version_snapshot,
)
from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/subagents", tags=["subagent-admin"])
AdminUser = Annotated[dict, Depends(get_admin_user)]
_RUN_STATS_CACHE_TTL_SECONDS = 15.0
_RUN_STATS_MAX_FILES = 2000
_RUN_STATS_LOCK = threading.RLock()
_RUN_STATS_CACHE: tuple[float, str, dict[str, dict[str, Any]]] | None = None


class SubagentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9_]+$")
    display_name: str = Field(min_length=1, max_length=128)
    description: str = Field(min_length=12, max_length=512)
    enabled: StrictBool = True
    agent_type: Literal["executor"] = "executor"
    model_alias: str | None = Field(default=None, max_length=64)
    constraint_file: str | None = Field(default=None, max_length=255)
    prompt_override: str | None = Field(default=None, max_length=30000)
    tool_whitelist: list[str] = Field(default_factory=list, max_length=256)
    tool_groups_override: dict[str, StrictBool] | None = None
    readonly: StrictBool = True
    max_react_steps: int = Field(default=8, ge=1, le=100)
    token_quota: dict[str, int] | None = None
    timeout_seconds: int = Field(default=120, ge=1, le=3600)
    audit_level: Literal["strict", "trace", "summary"] = "strict"
    fallback_policy: dict[str, Any] | None = None
    params_schema: dict[str, Any] | None = None
    change_note: str = Field(default="创建子代理", max_length=2048)


class SubagentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=64)
    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, min_length=12, max_length=512)
    enabled: StrictBool | None = None
    agent_type: Literal["executor"] | None = None
    model_alias: str | None = Field(default=None, max_length=64)
    constraint_file: str | None = Field(default=None, max_length=255)
    prompt_override: str | None = Field(default=None, max_length=30000)
    tool_whitelist: list[str] | None = Field(default=None, max_length=256)
    tool_groups_override: dict[str, StrictBool] | None = None
    readonly: StrictBool | None = None
    max_react_steps: int | None = Field(default=None, ge=1, le=100)
    token_quota: dict[str, int] | None = None
    timeout_seconds: int | None = Field(default=None, ge=1, le=3600)
    audit_level: Literal["strict", "trace", "summary"] | None = None
    fallback_policy: dict[str, Any] | None = None
    params_schema: dict[str, Any] | None = None
    expected_version: int | None = Field(default=None, ge=1)
    change_note: str = Field(default="更新配置", max_length=2048)


class SubagentEnabledBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool
    expected_version: int | None = Field(default=None, ge=1)
    change_note: str = Field(default="切换启停状态", max_length=2048)


class SubagentDeleteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = Field(default=None, ge=1)
    change_note: str = Field(default="软删除", max_length=2048)


class SubagentRollbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int | None = Field(default=None, ge=1)
    change_note: str | None = Field(default=None, max_length=2048)


class SubagentDryRunBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    params: dict[str, Any] | None = None


def _require_schema(conn) -> None:
    if not registry_schema_ready(conn):
        raise HTTPException(
            status_code=503,
            detail="subagent_registry schema 尚未完成生产迁移",
        )


def _get_row(conn, subagent_id: int):
    row = conn.execute(
        "SELECT * FROM subagent_registry WHERE id = ?", (int(subagent_id),)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="子代理不存在")
    return row


def _get_version_row(conn, subagent_id: int, version: int):
    row = conn.execute(
        "SELECT * FROM subagent_registry_version WHERE subagent_id = ? AND version = ?",
        (int(subagent_id), int(version)),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="子代理版本不存在")
    return row


def _assert_unique_name(conn, name: str, *, exclude_id: int | None = None) -> None:
    sql = "SELECT id FROM subagent_registry WHERE name = ?"
    args: list[Any] = [name]
    if exclude_id is not None:
        sql += " AND id <> ?"
        args.append(int(exclude_id))
    if conn.execute(sql + " LIMIT 1", args).fetchone() is not None:
        raise HTTPException(status_code=409, detail="子代理 name 已存在")


def _normalized_or_422(payload: Mapping[str, Any]) -> dict[str, Any]:
    try:
        return normalize_subagent_config(payload)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _validate_model_or_422(conn, alias: str | None) -> None:
    try:
        validate_model_alias(conn, alias)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _row_response(row: Any, *, include_tools: bool = True) -> dict[str, Any]:
    decoded = decode_registry_row(row)
    if include_tools:
        decoded["resolved_tools"] = assemble_subagent_preview(
            decoded,
            global_groups=get_automation_config().tool_groups,
        )["tools"]
    return decoded


def invalidate_subagent_run_stats_cache() -> None:
    global _RUN_STATS_CACHE
    with _RUN_STATS_LOCK:
        _RUN_STATS_CACHE = None


def _empty_run_stats() -> dict[str, Any]:
    return {
        "trace_count": 0,
        "execution_count": 0,
        "last_trace_id": None,
        "last_parent_trace_id": None,
        "last_executed_at": None,
        "collection": "filesystem_specialist_spans",
    }


def _specialist_event_files(root: FilePath) -> tuple[list[FilePath], bool]:
    files = [
        *root.glob("*/chat/*/trace.jsonl"),
        *root.glob("*/automation/*/*/events.jsonl"),
    ]
    stamped: list[tuple[float, FilePath]] = []
    for path in files:
        try:
            stamped.append((path.stat().st_mtime, path))
        except OSError:
            continue
    stamped.sort(key=lambda item: item[0], reverse=True)
    truncated = len(stamped) > _RUN_STATS_MAX_FILES
    return [path for _mtime, path in stamped[:_RUN_STATS_MAX_FILES]], truncated


def collect_subagent_run_stats(
    names: list[str] | tuple[str, ...], *, force: bool = False
) -> dict[str, dict[str, Any]]:
    """Count terminal specialist spans in chat and automation JSONL traces."""

    global _RUN_STATS_CACHE
    requested = {
        str(name or "").strip().lower() for name in names if str(name or "").strip()
    }
    root = FilePath(config.ARTIFACTS_ROOT).expanduser().resolve()
    cache_key = str(root)
    now = time.monotonic()
    with _RUN_STATS_LOCK:
        cached = _RUN_STATS_CACHE
        if (
            not force
            and cached is not None
            and cached[0] > now
            and cached[1] == cache_key
            and requested.issubset(cached[2])
        ):
            values = cached[2]
            return {
                name: dict(values.get(name) or _empty_run_stats()) for name in requested
            }

    trace_ids: dict[str, set[str]] = {name: set() for name in requested}
    execution_ids: dict[str, set[str]] = {name: set() for name in requested}
    latest_marks: dict[str, tuple[str, int, int]] = {
        name: ("", -_RUN_STATS_MAX_FILES, -1) for name in requested
    }
    values = {name: _empty_run_stats() for name in requested}
    files, truncated = _specialist_event_files(root) if root.is_dir() else ([], False)
    for file_rank, path in enumerate(files):
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line_rank, raw in enumerate(handle):
                    if "subagent_terminal" not in raw:
                        continue
                    try:
                        record = json.loads(raw)
                    except (TypeError, ValueError):
                        continue
                    if (
                        not isinstance(record, Mapping)
                        or str(record.get("kind") or "") != "subagent_terminal"
                    ):
                        continue
                    name = str(record.get("subagent") or "").strip().lower()
                    if name not in values:
                        continue
                    span_trace = str(
                        record.get("span_trace_id") or record.get("trace_id") or ""
                    ).strip()
                    parent_trace = str(record.get("trace_id") or "").strip()
                    dispatch_id = str(record.get("dispatch_id") or "").strip()
                    trace_key = span_trace or f"{path}:{line_rank}"
                    execution_key = dispatch_id or trace_key
                    trace_ids[name].add(trace_key)
                    execution_ids[name].add(execution_key)
                    mark = (
                        str(record.get("created_at") or ""),
                        -file_rank,
                        line_rank,
                    )
                    if mark >= latest_marks[name]:
                        latest_marks[name] = mark
                        values[name].update(
                            {
                                "last_trace_id": span_trace or parent_trace or None,
                                "last_parent_trace_id": parent_trace or None,
                                "last_executed_at": record.get("created_at"),
                            }
                        )
        except OSError:
            continue
    for name, item in values.items():
        item["trace_count"] = len(trace_ids[name])
        item["execution_count"] = len(execution_ids[name])
        item["files_scanned"] = len(files)
        item["truncated"] = truncated
    with _RUN_STATS_LOCK:
        _RUN_STATS_CACHE = (
            now + _RUN_STATS_CACHE_TTL_SECONDS,
            cache_key,
            {name: dict(item) for name, item in values.items()},
        )
    return {name: dict(item) for name, item in values.items()}


def _update_row(
    conn,
    subagent_id: int,
    changes: Mapping[str, Any],
    *,
    expected_version: int | None,
    created_by: str,
    change_note: str,
) -> dict[str, Any]:
    current = decode_registry_row(_get_row(conn, subagent_id))
    current_version = int(current["version"])
    if expected_version is not None and int(expected_version) != current_version:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "子代理配置版本冲突",
                "current_version": current_version,
            },
        )
    merged = snapshot_config(current)
    merged.update(changes)
    normalized = _normalized_or_422(merged)
    _assert_unique_name(conn, normalized["name"], exclude_id=subagent_id)
    _validate_model_or_422(conn, normalized.get("model_alias"))
    next_version = current_version + 1
    assignments = ", ".join(f"{name} = ?" for name in REGISTRY_CONFIG_FIELDS)
    cursor = conn.execute(
        f"UPDATE subagent_registry SET {assignments}, "
        "updated_at = CURRENT_TIMESTAMP, version = ? "
        "WHERE id = ? AND version = ?",
        [
            *encode_registry_values(normalized),
            next_version,
            int(subagent_id),
            current_version,
        ],
    )
    if int(cursor.rowcount or 0) != 1:
        latest = _get_row(conn, subagent_id)
        raise HTTPException(
            status_code=409,
            detail={
                "message": "子代理配置已被其他请求更新",
                "current_version": int(latest["version"]),
            },
        )
    saved = _get_row(conn, subagent_id)
    record_registry_version(
        conn,
        saved,
        created_by=created_by,
        change_note=change_note,
    )
    return _row_response(saved)


@router.get("/traces/{trace_ref}")
def get_admin_chat_trace(
    _admin: AdminUser,
    trace_ref: str = Path(
        ..., min_length=8, max_length=160, pattern=r"^[A-Za-z0-9_.\-]+$"
    ),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=2000, ge=1, le=5000),
):
    from .chat_trace import load_chat_trace

    found = load_chat_trace(trace_ref, offset=offset, limit=limit)
    if found is None:
        raise HTTPException(status_code=404, detail="chat trace 不存在")
    return found


@router.get("/traces/{trace_ref}/files/{relative_path:path}")
def get_admin_chat_trace_file(
    trace_ref: str,
    relative_path: str,
    _admin: AdminUser,
):
    from .chat_trace import resolve_chat_trace_file

    try:
        target = resolve_chat_trace_file(trace_ref, relative_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if target is None:
        raise HTTPException(status_code=404, detail="chat trace 文件不存在")
    return FileResponse(target, filename=target.name)


@router.get("")
def list_admin_subagents(
    _admin: AdminUser,
    include_disabled: bool = Query(default=True),
    include_stats: bool = Query(default=False),
):
    with get_conn() as conn:
        _require_schema(conn)
        sql = "SELECT * FROM subagent_registry"
        args: list[Any] = []
        if not include_disabled:
            sql += " WHERE enabled = ?"
            args.append(1)
        rows = conn.execute(sql + " ORDER BY id", args).fetchall()
    items = [_row_response(row) for row in rows]
    if include_stats:
        stats = collect_subagent_run_stats(
            [str(item.get("name") or "") for item in items]
        )
        for item in items:
            item["run_stats"] = stats.get(
                str(item.get("name") or ""), _empty_run_stats()
            )
    return {"items": items, "total": len(items)}


@router.post("", status_code=201)
def create_admin_subagent(
    body: SubagentCreate,
    admin: AdminUser,
):
    payload = body.model_dump(exclude={"change_note"})
    normalized = _normalized_or_422(payload)
    with get_conn() as conn:
        _require_schema(conn)
        _assert_unique_name(conn, normalized["name"])
        _validate_model_or_422(conn, normalized.get("model_alias"))
        columns = ", ".join(REGISTRY_CONFIG_FIELDS)
        placeholders = ", ".join("?" for _ in REGISTRY_CONFIG_FIELDS)
        cursor = conn.execute(
            f"INSERT INTO subagent_registry ({columns}, version) "
            f"VALUES ({placeholders}, 1)",
            encode_registry_values(normalized),
        )
        saved = _get_row(conn, int(cursor.lastrowid))
        record_registry_version(
            conn,
            saved,
            created_by=f"admin:{int(admin['id'])}",
            change_note=body.change_note,
        )
        result = _row_response(saved)
    invalidate_subagent_registry_cache()
    return result


@router.get("/{subagent_id}")
def get_admin_subagent(
    subagent_id: int,
    _admin: AdminUser,
    include_stats: bool = Query(default=True),
):
    with get_conn() as conn:
        _require_schema(conn)
        result = _row_response(_get_row(conn, subagent_id))
    if include_stats:
        result["run_stats"] = collect_subagent_run_stats(
            [str(result.get("name") or "")]
        ).get(str(result.get("name") or ""), _empty_run_stats())
    return result


@router.patch("/{subagent_id}")
def update_admin_subagent(
    subagent_id: int,
    body: SubagentUpdate,
    admin: AdminUser,
):
    fields = body.model_dump(exclude_unset=True)
    expected_version = fields.pop("expected_version", None)
    change_note = str(fields.pop("change_note", "更新配置") or "更新配置")
    if not fields:
        raise HTTPException(status_code=422, detail="至少提供一个待更新字段")
    with get_conn() as conn:
        _require_schema(conn)
        result = _update_row(
            conn,
            subagent_id,
            fields,
            expected_version=expected_version,
            created_by=f"admin:{int(admin['id'])}",
            change_note=change_note,
        )
    invalidate_subagent_registry_cache()
    return result


@router.post("/{subagent_id}/enabled")
def set_admin_subagent_enabled(
    subagent_id: int,
    body: SubagentEnabledBody,
    admin: AdminUser,
):
    with get_conn() as conn:
        _require_schema(conn)
        result = _update_row(
            conn,
            subagent_id,
            {"enabled": body.enabled},
            expected_version=body.expected_version,
            created_by=f"admin:{int(admin['id'])}",
            change_note=body.change_note,
        )
    invalidate_subagent_registry_cache()
    return result


@router.delete("/{subagent_id}")
def delete_admin_subagent(
    subagent_id: int,
    admin: AdminUser,
    body: SubagentDeleteBody | None = None,
):
    request = body or SubagentDeleteBody()
    with get_conn() as conn:
        _require_schema(conn)
        result = _update_row(
            conn,
            subagent_id,
            {"enabled": False},
            expected_version=request.expected_version,
            created_by=f"admin:{int(admin['id'])}",
            change_note=request.change_note,
        )
    invalidate_subagent_registry_cache()
    return {"deleted": True, "subagent": result}


@router.get("/{subagent_id}/versions")
def list_admin_subagent_versions(
    subagent_id: int,
    _admin: AdminUser,
):
    with get_conn() as conn:
        _require_schema(conn)
        current = _get_row(conn, subagent_id)
        current_version = int(current["version"])
        rows = conn.execute(
            "SELECT id, subagent_id, version, content_hash, created_by, "
            "change_note, created_at FROM subagent_registry_version "
            "WHERE subagent_id = ? ORDER BY version DESC",
            (int(subagent_id),),
        ).fetchall()
    return {
        "subagent_id": int(subagent_id),
        "current_version": current_version,
        "versions": [
            decode_version_row(row, current_version=current_version) for row in rows
        ],
    }


@router.get("/{subagent_id}/versions/{version}")
def get_admin_subagent_version(
    subagent_id: int,
    version: int,
    _admin: AdminUser,
):
    with get_conn() as conn:
        _require_schema(conn)
        current = _get_row(conn, subagent_id)
        row = _get_version_row(conn, subagent_id, version)
    return decode_version_row(row, current_version=int(current["version"]))


@router.post("/{subagent_id}/versions/{version}/rollback")
def rollback_admin_subagent(
    subagent_id: int,
    version: int,
    body: SubagentRollbackBody,
    admin: AdminUser,
):
    with get_conn() as conn:
        _require_schema(conn)
        historical = _get_version_row(conn, subagent_id, version)
        try:
            snapshot = verified_version_snapshot(historical)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        result = _update_row(
            conn,
            subagent_id,
            snapshot_config(snapshot),
            expected_version=body.expected_version,
            created_by=f"admin:{int(admin['id'])}",
            change_note=body.change_note or f"回滚到 v{int(version)}",
        )
    invalidate_subagent_registry_cache()
    return {"rolled_back_to_version": int(version), "subagent": result}


@router.post("/{subagent_id}/dry-run")
def dry_run_admin_subagent(
    subagent_id: int,
    _admin: AdminUser,
    body: SubagentDryRunBody | None = None,
):
    with get_conn() as conn:
        _require_schema(conn)
        config_value = decode_registry_row(_get_row(conn, subagent_id))
    if not config_value.get("enabled"):
        raise HTTPException(status_code=409, detail="子代理已停用，无法试运行")
    try:
        preview = assemble_subagent_preview(
            config_value,
            params=body.params if body else None,
            global_groups=get_automation_config().tool_groups,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "ok": True,
        "sample": "registry_phase_a_smoke",
        "result": preview,
        "note": "Phase A 仅校验配置并展示组装预览；child 实际执行由 Phase B 接入。",
    }
