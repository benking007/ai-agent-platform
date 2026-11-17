"""Immutable automation-task definition snapshots and task.json rollback helpers."""

from __future__ import annotations

import hashlib
import json
import shutil
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from . import config
from .db import table_columns

AUTOMATION_VERSION_SCHEMA = 1
RESTORABLE_TASK_FIELDS = (
    "name",
    "description",
    "task_type",
    "schedule_type",
    "schedule_value",
    "symbols",
    "timezone",
    "prompt",
    "notify_channel",
    "definition",
    "source",
    "template_id",
    "plugin",
)
_JSON_TASK_FIELDS = {"symbols", "definition"}


def _as_dict(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    if isinstance(row, dict):
        return dict(row)
    keys = row.keys() if hasattr(row, "keys") else []
    return {key: row[key] for key in keys}


def _json_load(value: Any, fallback: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str) or not value.strip():
        return fallback
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def _json_dump(value: Any, *, pretty: bool = False) -> str:
    options: dict[str, Any] = {
        "ensure_ascii": False,
        "sort_keys": True,
        "allow_nan": False,
    }
    if pretty:
        options["indent"] = 2
    else:
        options["separators"] = (",", ":")
    return json.dumps(value, **options)


def automation_version_schema_ready(conn) -> bool:
    task_columns = table_columns(conn, "automation_task")
    return "definition_version" in task_columns and bool(
        table_columns(conn, "automation_task_version")
    )


def require_automation_version_schema(conn) -> None:
    if not automation_version_schema_ready(conn):
        raise HTTPException(
            status_code=503,
            detail="自动化任务版本 schema 尚未完成生产迁移",
        )


def _task_json_path(task_id: int) -> Path:
    return config.tasks_root() / str(int(task_id)) / "task.json"


def read_task_package(task_id: int) -> dict[str, Any] | None:
    path = _task_json_path(task_id)
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def capture_task_package_bytes(task_id: int) -> bytes | None:
    path = _task_json_path(task_id)
    return path.read_bytes() if path.is_file() else None


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.rollback.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(payload)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def restore_task_package_bytes(task_id: int, payload: bytes | None) -> None:
    path = _task_json_path(task_id)
    if payload is None:
        path.unlink(missing_ok=True)
        return
    _atomic_write_bytes(path, payload)


def restore_task_package(task_id: int, package: Any) -> None:
    """Restore the historical task.json and make template pipeline assets available."""
    if package is None:
        restore_task_package_bytes(task_id, None)
        return
    if not isinstance(package, dict):
        raise ValueError("版本中的 task_json 必须是 JSON 对象或 null")
    path = _task_json_path(task_id)
    _atomic_write_bytes(
        path,
        (_json_dump(package, pretty=True) + "\n").encode("utf-8"),
    )
    pipeline = package.get("pipeline")
    if not isinstance(pipeline, list):
        return
    scripts_dir = path.parent / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    for raw_name in pipeline:
        name = Path(str(raw_name or "")).name
        if not name or name != str(raw_name):
            continue
        source = config.TASK_SCRIPTS_TEMPLATE_DIR / name
        if source.is_file():
            shutil.copy2(source, scripts_dir / name)
    common = config.TASK_SCRIPTS_TEMPLATE_DIR / "_common.py"
    if common.is_file():
        shutil.copy2(common, scripts_dir / "_common.py")


def _snapshot_content(conn, row: Any) -> dict[str, Any]:
    raw = _as_dict(row)
    effective = raw
    try:
        from .strategy_platform import automation_task_for_run

        effective = automation_task_for_run(conn, raw)
    except ValueError:
        # A damaged strategy binding must not erase the legacy task definition
        # from the audit trail; execution will still surface the binding error.
        effective = raw

    raw_definition = _json_load(raw.get("definition"), {})
    effective_definition = _json_load(effective.get("definition"), {})
    definition = dict(raw_definition) if isinstance(raw_definition, Mapping) else {}
    if isinstance(effective_definition, Mapping):
        definition.update(effective_definition)

    task: dict[str, Any] = {}
    for field in RESTORABLE_TASK_FIELDS:
        value = effective.get(field)
        if field == "symbols":
            value = _json_load(value, [])
            value = value if isinstance(value, list) else []
        elif field == "definition":
            value = definition
        task[field] = value
    return {
        "schema_version": AUTOMATION_VERSION_SCHEMA,
        "task": task,
        "task_json": read_task_package(int(raw["id"])),
    }


def _version_dict(row: Any, *, current_version: int | None = None) -> dict[str, Any]:
    data = _as_dict(row)
    if "content_json" in data:
        data["content"] = _json_load(data.pop("content_json"), {})
    version = int(data.get("version") or 0)
    if current_version is not None:
        data["is_current"] = version == int(current_version)
    return data


def record_automation_task_version(
    conn,
    task_id: int,
    user_id: int,
    *,
    created_by: str,
    change_note: str,
) -> dict[str, Any] | None:
    """Append one snapshot; return None during a DBA-first rolling migration."""
    if not automation_version_schema_ready(conn):
        return None
    changed = conn.execute(
        "UPDATE automation_task SET definition_version = definition_version + 1 "
        "WHERE id = ? AND user_id = ?",
        (int(task_id), int(user_id)),
    )
    if int(changed.rowcount or 0) != 1:
        raise ValueError("自动化任务不存在或版本推进失败")
    task = conn.execute(
        "SELECT * FROM automation_task WHERE id = ? AND user_id = ?",
        (int(task_id), int(user_id)),
    ).fetchone()
    if task is None:
        raise ValueError("自动化任务不存在")
    version = int(task["definition_version"])
    content = _snapshot_content(conn, task)
    content_json = _json_dump(content)
    content_hash = hashlib.sha256(content_json.encode("utf-8")).hexdigest()
    cursor = conn.execute(
        "INSERT INTO automation_task_version "
        "(task_id, user_id, version, content_json, content_hash, "
        "strategy_revision_id, created_by, change_note) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            int(task_id),
            int(user_id),
            version,
            content_json,
            content_hash,
            task["strategy_revision_id"],
            str(created_by or "system")[:64],
            str(change_note or "")[:2048],
        ),
    )
    saved = conn.execute(
        "SELECT * FROM automation_task_version WHERE id = ?",
        (cursor.lastrowid,),
    ).fetchone()
    return _version_dict(saved, current_version=version)


def ensure_initial_automation_task_version(
    conn,
    task_id: int,
    user_id: int,
    *,
    created_by: str = "system",
    change_note: str = "初始版本",
) -> dict[str, Any] | None:
    if not automation_version_schema_ready(conn):
        return None
    if not hasattr(conn, "executescript_native"):
        conn.execute(
            "UPDATE automation_task SET definition_version = definition_version "
            "WHERE id = ? AND user_id = ?",
            (int(task_id), int(user_id)),
        )
    row = conn.execute(
        "SELECT definition_version FROM automation_task WHERE id = ? AND user_id = ?"
        + (" FOR UPDATE" if hasattr(conn, "executescript_native") else ""),
        (int(task_id), int(user_id)),
    ).fetchone()
    if row is None:
        raise ValueError("自动化任务不存在")
    current = int(row["definition_version"] or 0)
    if current > 0:
        existing = conn.execute(
            "SELECT * FROM automation_task_version "
            "WHERE task_id = ? AND user_id = ? AND version = ?",
            (int(task_id), int(user_id), current),
        ).fetchone()
        return _version_dict(existing, current_version=current) if existing else None
    return record_automation_task_version(
        conn,
        task_id,
        user_id,
        created_by=created_by,
        change_note=change_note,
    )


def list_automation_task_versions(conn, task_id: int, user_id: int) -> dict[str, Any]:
    require_automation_version_schema(conn)
    task = conn.execute(
        "SELECT definition_version FROM automation_task WHERE id = ? AND user_id = ?",
        (int(task_id), int(user_id)),
    ).fetchone()
    if task is None:
        raise HTTPException(status_code=404, detail="自动化任务不存在")
    current = int(task["definition_version"] or 0)
    rows = conn.execute(
        "SELECT id, task_id, user_id, version, content_hash, strategy_revision_id, "
        "created_by, change_note, created_at FROM automation_task_version "
        "WHERE task_id = ? AND user_id = ? ORDER BY version DESC",
        (int(task_id), int(user_id)),
    ).fetchall()
    return {
        "task_id": int(task_id),
        "current_version": current,
        "versions": [_version_dict(row, current_version=current) for row in rows],
    }


def get_automation_task_version(
    conn, task_id: int, user_id: int, version: int
) -> dict[str, Any]:
    require_automation_version_schema(conn)
    row = conn.execute(
        "SELECT * FROM automation_task_version "
        "WHERE task_id = ? AND user_id = ? AND version = ?",
        (int(task_id), int(user_id), int(version)),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="自动化任务版本不存在")
    return _version_dict(row)


def snapshot_task_values(content: Mapping[str, Any]) -> dict[str, Any]:
    task = content.get("task")
    if not isinstance(task, Mapping):
        raise ValueError("版本快照缺少 task 契约")
    result: dict[str, Any] = {}
    for field in RESTORABLE_TASK_FIELDS:
        if field not in task:
            raise ValueError(f"版本快照缺少字段：{field}")
        value = task[field]
        if field == "symbols" and not isinstance(value, list):
            raise ValueError("版本快照 symbols 必须是数组")
        if field == "definition" and not isinstance(value, dict):
            raise ValueError("版本快照 definition 必须是对象")
        result[field] = value
    return result


def encode_task_value(field: str, value: Any) -> Any:
    if field in _JSON_TASK_FIELDS:
        return _json_dump(value)
    return value
