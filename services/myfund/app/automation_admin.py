# -*- coding: utf-8 -*-
"""Administrator APIs for global automation configuration and operations."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StrictBool

from . import config
from .auth import get_current_user
from .automation_config import (
    get_automation_config_document,
    save_automation_config,
)
from .automation_policy import AUTOMATION_TOOL_GROUPS, TYPE_SPECTRUM
from .db import get_conn
from .run_workspace import run_workspace_path
from .templates import get_admin_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["automation-admin"])
member_router = APIRouter(prefix="/api/automations", tags=["automations"])

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


class AutomationConfigBody(BaseModel):
    max_rounds: int = Field(ge=1, le=1000)
    wall_timeout_sec: float = Field(ge=300, le=1800)
    token_budget_input: int = Field(ge=50_000, le=500_000)
    token_budget_output: int = Field(ge=8_000, le=100_000)
    orchestrator_rounds: int = Field(ge=1, le=3)
    child_timeout_soft: float = Field(ge=30, le=180)
    child_timeout_hard: float = Field(ge=45, le=240)
    final_reserve_sec: float = Field(ge=60, le=120)
    child_count: int = Field(ge=1, le=4)
    child_max_rounds: int = Field(ge=4, le=100)
    llm_timeout_fallback_sec: float = Field(ge=1, le=3600)
    context_input_budget_chars: int = Field(ge=1, le=20_000_000)
    context_output_reserve_chars: int = Field(ge=0, le=20_000_000)
    context_hard_limit_chars: int = Field(ge=1, le=20_000_000)
    compress_threshold_chars: int = Field(ge=1, le=20_000_000)
    tool_result_file_threshold_chars: int = Field(ge=1, le=20_000_000)
    cache_discount_percent: int = Field(ge=0, le=100)
    retry_attempts: int = Field(ge=1, le=10)
    default_model_alias: str | None = Field(default=None, max_length=64)
    tool_groups: dict[str, StrictBool]


def _config_response(document) -> dict[str, Any]:
    result = document.to_dict()
    result["available_tool_groups"] = [
        {"key": name, "tools": list(tools)}
        for name, tools in AUTOMATION_TOOL_GROUPS.items()
    ]
    result["orchestrator_limits"] = {
        "child_count_max": 4,
        "process_child_concurrency": 4,
        "terminal_statuses": [
            "success",
            "partial",
            "failed",
            "timeout",
            "cancelled",
        ],
    }
    return result


@router.get("/automation-config")
def get_admin_automation_config(_admin: dict = Depends(get_admin_user)):
    return _config_response(get_automation_config_document())


@router.put("/automation-config")
def put_admin_automation_config(
    body: AutomationConfigBody,
    admin: dict = Depends(get_admin_user),
):
    payload = body.model_dump()
    alias = str(payload.get("default_model_alias") or "").strip()
    payload["default_model_alias"] = alias or None
    if alias:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id FROM model WHERE `key` = ? AND enabled = 1 LIMIT 1",
                (alias,),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=422, detail="默认模型 alias 不存在或未启用")
    try:
        document = save_automation_config(payload, updated_by=int(admin["id"]))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - permission failures become actionable API errors
        logger.warning("save automation_config failed", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail="automation_config 表不可写，请管理员执行手工建表 SQL 并授权",
        ) from exc
    return _config_response(document)


def _today_bounds() -> tuple[str, str]:
    start = datetime.now(_SHANGHAI_TZ).replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    )
    end = start + timedelta(days=1)
    return (
        start.strftime("%Y-%m-%d %H:%M:%S"),
        end.strftime("%Y-%m-%d %H:%M:%S"),
    )


def _selected_type(task_type: str | None) -> str | None:
    value = str(task_type or "").strip()
    if not value or value.lower() == "all":
        return None
    if len(value) > 64:
        raise HTTPException(status_code=422, detail="任务类别不能超过 64 个字符")
    return value


def _empty_group(task_type: str) -> dict[str, Any]:
    return {
        "type": task_type,
        "display_name": TYPE_SPECTRUM.get(task_type, {}).get("display_name", task_type),
        "task_total": 0,
        "today_success": 0,
        "today_failed": 0,
        "today_running": 0,
    }


def _automation_stats(
    *,
    user_id: int | None,
    task_type: str | None = Query(default=None, alias="type"),
    date: str = "today",
):
    if date != "today":
        raise HTTPException(status_code=422, detail="date 目前仅支持 today")
    selected = _selected_type(task_type)
    start, end = _today_bounds()
    task_conditions: list[str] = []
    task_args: list[Any] = []
    run_conditions = [
        "COALESCE(r.started_at, r.created_at) >= ? AND "
        "COALESCE(r.started_at, r.created_at) < ?"
    ]
    run_args: list[Any] = [start, end]
    if user_id is not None:
        task_conditions.append("user_id = ?")
        task_args.append(user_id)
        run_conditions.append("t.user_id = ? AND r.user_id = ?")
        run_args.extend((user_id, user_id))
    if selected:
        task_conditions.append("task_type = ?")
        task_args.append(selected)
        run_conditions.append("t.task_type = ?")
        run_args.append(selected)
    task_where = f" WHERE {' AND '.join(task_conditions)}" if task_conditions else ""
    run_where = " AND ".join(run_conditions)

    with get_conn() as conn:
        task_rows = conn.execute(
            "SELECT task_type, COUNT(*) AS n FROM automation_task"
            f"{task_where} GROUP BY task_type",
            task_args,
        ).fetchall()
        run_rows = conn.execute(
            "SELECT t.task_type, r.status, COUNT(*) AS n "
            "FROM automation_run r JOIN automation_task t ON t.id = r.task_id "
            f"WHERE {run_where} AND r.status IN ('success', 'failed', 'running') "
            "GROUP BY t.task_type, r.status",
            run_args,
        ).fetchall()

    group_keys = (
        [selected]
        if selected
        else sorted(
            {str(row["task_type"]) for row in task_rows}
            | {str(row["task_type"]) for row in run_rows}
        )
    )
    groups = {key: _empty_group(key) for key in group_keys if key}
    for row in task_rows:
        key = str(row["task_type"])
        groups.setdefault(key, _empty_group(key))["task_total"] = int(row["n"] or 0)
    status_keys = {
        "success": "today_success",
        "failed": "today_failed",
        "running": "today_running",
    }
    for row in run_rows:
        key = str(row["task_type"])
        status = str(row["status"])
        if status in status_keys:
            groups.setdefault(key, _empty_group(key))[status_keys[status]] = int(
                row["n"] or 0
            )
    by_type = [groups[key] for key in sorted(groups)]
    return {
        "date": "today",
        "type": selected,
        "task_total": sum(item["task_total"] for item in by_type),
        "today_success": sum(item["today_success"] for item in by_type),
        "today_failed": sum(item["today_failed"] for item in by_type),
        "today_running": sum(item["today_running"] for item in by_type),
        "by_type": by_type,
    }


def _failed_automation_runs(*, user_id: int | None, limit: int):
    start, end = _today_bounds()
    user_where = " AND r.user_id = ?" if user_id is not None else ""
    args: list[Any] = [start, end]
    if user_id is not None:
        args.append(user_id)
    args.append(limit)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT r.id AS run_id, r.task_id, "
            "COALESCE(NULLIF(r.task_name, ''), t.name, '已删除任务') AS task_name, "
            "t.task_type, r.error, r.warning, r.started_at, r.finished_at, r.created_at "
            "FROM automation_run r LEFT JOIN automation_task t ON t.id = r.task_id "
            "WHERE r.status = 'failed' "
            "AND COALESCE(r.started_at, r.created_at) >= ? "
            "AND COALESCE(r.started_at, r.created_at) < ? "
            f"{user_where} "
            "ORDER BY r.id DESC LIMIT ?",
            args,
        ).fetchall()
    return {
        "runs": [
            {
                "run_id": int(row["run_id"]),
                "task_id": int(row["task_id"]) if row["task_id"] is not None else None,
                "task_name": row["task_name"],
                "type": row["task_type"],
                "error": row["error"] or "",
                "warning": row["warning"] or "",
                "time": row["finished_at"] or row["started_at"] or row["created_at"],
            }
            for row in rows
        ]
    }


def _workspace_log(row) -> tuple[str, list[str]]:
    if row["task_id"] is None or row["user_id"] is None:
        return "", []
    try:
        root = run_workspace_path(row["user_id"], row["task_id"], row["id"])
    except Exception:
        return "", []
    if not root.is_dir():
        return "", []
    parts: list[str] = []
    sources: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        name = path.name.lower()
        if path.suffix.lower() not in {".log", ".txt"} and "stderr" not in name:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")[:200_000]
        except OSError:
            continue
        if text.strip():
            rel = str(path.relative_to(root))
            sources.append(rel)
            parts.append(f"===== {rel} =====\n{text.strip()}")
        if sum(len(item) for item in parts) >= 500_000:
            break

    # Current run workspaces persist script stderr inside derived stage JSON.
    for path in sorted((root / "derived").glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        result = payload.get("runner_result") if isinstance(payload, dict) else None
        stderr = result.get("stderr") if isinstance(result, dict) else None
        if isinstance(stderr, str) and stderr.strip():
            rel = str(path.relative_to(root)) + ":runner_result.stderr"
            sources.append(rel)
            parts.append(f"===== {rel} =====\n{stderr.strip()[:200_000]}")
    return "\n\n".join(parts), sources


def _observability_record(run_id: int) -> str:
    path = (
        Path(
            getattr(config, "OBSERVABILITY_DIR", None)
            or (config.SERVICE_DIR / "data" / "observability")
        )
        / "runs.jsonl"
    )
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - 2_000_000))
            if size > 2_000_000:
                handle.readline()
            lines = handle.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines):
        try:
            payload = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict) and int(payload.get("run_id") or 0) == run_id:
            return json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    return ""


def _automation_run_log(*, run_id: int, user_id: int | None):
    user_where = " AND user_id = ?" if user_id is not None else ""
    args: list[Any] = [run_id]
    if user_id is not None:
        args.append(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, task_id, user_id, error, warning, status "
            f"FROM automation_run WHERE id = ?{user_where}",
            args,
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="run 不存在")
    workspace_text, sources = _workspace_log(row)
    sections = []
    if workspace_text:
        sections.append(workspace_text)
    error = str(row["error"] or "").strip()
    warning = str(row["warning"] or "").strip()
    if error:
        sections.append(f"===== automation_run.error =====\n{error}")
        sources.append("automation_run.error")
    if warning:
        sections.append(f"===== automation_run.warning =====\n{warning}")
        sources.append("automation_run.warning")
    observability = _observability_record(run_id)
    if observability:
        sections.append(f"===== observability/runs.jsonl =====\n{observability}")
        sources.append("observability/runs.jsonl")
    if not sections:
        sections.append("无可用日志，automation_run.error 为空。")
    return {
        "run_id": run_id,
        "status": row["status"],
        "sources": sources,
        "log": "\n\n".join(sections),
    }


@router.get("/automation-stats")
def get_admin_automation_stats(
    task_type: str | None = Query(default=None, alias="type"),
    date: str = Query(default="today"),
    _admin: dict = Depends(get_admin_user),
):
    return _automation_stats(user_id=None, task_type=task_type, date=date)


@router.get("/automation-runs/failed")
def get_admin_failed_automation_runs(
    limit: int = Query(default=50, ge=1, le=200),
    _admin: dict = Depends(get_admin_user),
):
    return _failed_automation_runs(user_id=None, limit=limit)


@router.get("/automation-runs/{run_id}/log")
def get_admin_automation_run_log(
    run_id: int,
    _admin: dict = Depends(get_admin_user),
):
    return _automation_run_log(run_id=run_id, user_id=None)


@member_router.get("/stats")
def get_member_automation_stats(
    task_type: str | None = Query(default=None, alias="type"),
    user: dict = Depends(get_current_user),
):
    return _automation_stats(
        user_id=int(user["id"]),
        task_type=task_type,
        date="today",
    )


@member_router.get("/runs/failed")
def get_member_failed_automation_runs(
    limit: int = Query(default=50, ge=1, le=200),
    user: dict = Depends(get_current_user),
):
    return _failed_automation_runs(user_id=int(user["id"]), limit=limit)


@member_router.get("/runs/{run_id}/log")
def get_member_automation_run_log(
    run_id: int,
    user: dict = Depends(get_current_user),
):
    return _automation_run_log(run_id=run_id, user_id=int(user["id"]))
