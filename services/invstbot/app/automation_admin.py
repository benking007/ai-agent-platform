# -*- coding: utf-8 -*-
"""Administrator APIs for global automation configuration and operations."""

from __future__ import annotations

import json
import logging
import re
from datetime import date as date_type
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from . import config
from .auth import get_current_user
from .automation_config import (
    get_automation_config_document,
    save_automation_config,
)
from .automation_policy import AUTOMATION_TOOL_GROUPS, TYPE_SPECTRUM
from .db import get_conn
from .package_view import ALLOWED_EXTS, MAX_FILE_BYTES, _normalize_rel
from .run_workspace import (
    RunWorkspaceError,
    RunWorkspacePathError,
    resolve_run_file,
    run_workspace_path,
)
from .templates import get_admin_user
from .time_semantics import format_utc_storage
from .validation_contracts import report_artifact_relpath

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["automation-admin"])
member_router = APIRouter(prefix="/api/automations", tags=["automations"])

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ROUND_DIR_RE = re.compile(r"^round_(\d{2})$")
_CHILD_DIR_RE = re.compile(r"^child_(\d{2})$")
_RAW_OUTPUT_CHARS = 8_000
_REPORT_EXCERPT_CHARS = 4_000
_RESULT_JSON_CHARS = 80_000


class WaveProfileItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initial_child_count: int = Field(ge=1, le=8)
    max_waves: int = Field(ge=1, le=10)
    max_followup_children: int = Field(ge=0, le=8)


class WaveProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    focused: WaveProfileItem
    comprehensive: WaveProfileItem


class ChildResultLimitsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    facts: int = Field(ge=1, le=100_000)
    calculations: int = Field(ge=1, le=100_000)
    gaps: int = Field(ge=1, le=100_000)
    errors: int = Field(ge=1, le=100_000)
    target_gap_ids: int = Field(ge=1, le=100_000)
    required_dimensions: int = Field(ge=1, le=100_000)
    summary_chars: int = Field(ge=1, le=100_000)


class NumericToleranceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    absolute: float = Field(ge=0, le=1_000_000_000)
    relative: float = Field(ge=0, le=1_000_000_000)


class MetricUnitToleranceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence: NumericToleranceBody | None = None
    conflict: NumericToleranceBody | None = None


class NumericTolerancesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence: NumericToleranceBody
    conflict: NumericToleranceBody
    by_metric_unit: dict[str, MetricUnitToleranceBody]


class ReportQualityBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dimension_limit: int = Field(ge=1, le=4_096)
    keyword_coverage_threshold: float = Field(ge=0, le=1)


class ArtifactValidationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_min_chars_without_heading: int = Field(ge=1, le=100_000)
    analysis_min_chars: int = Field(ge=1, le=100_000)


class ValidationContractBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    child_result_limits: ChildResultLimitsBody
    numeric_tolerances: NumericTolerancesBody
    report_quality: ReportQualityBody
    artifact_validation: ArtifactValidationBody


class NotificationConfigBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(ge=1, le=10)
    backoff_seconds: float = Field(ge=0, le=3600)
    cross_channel_fallback: StrictBool
    retry_poll_interval_sec: float = Field(ge=5, le=300)


class AutomationConfigBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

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
    stall_similarity: float = Field(ge=0, le=1)
    feasibility_history_percentile: float = Field(ge=0, le=1)
    feasibility_single_tokens_per_unit: int = Field(ge=1, le=1_000_000)
    feasibility_single_duration_ms_per_unit: int = Field(ge=1, le=3_600_000)
    feasibility_delegated_tokens_per_unit: int = Field(ge=1, le=1_000_000)
    feasibility_delegated_duration_ms_per_unit: int = Field(ge=1, le=3_600_000)
    feasibility_delegated_base_tokens: int = Field(ge=0, le=1_000_000)
    feasibility_delegated_base_duration_ms: int = Field(ge=0, le=3_600_000)
    feasibility_max_single_units: int = Field(ge=1, le=100)
    quality_warn_below: int = Field(ge=0, le=100)
    quality_observe_below: int = Field(ge=0, le=100)
    quality_to_outcome: StrictBool
    child_cap: int = Field(ge=1, le=8)
    concurrency_cap: int = Field(ge=1, le=8)
    wave_profile: WaveProfileBody
    news_request_stale_days: int = Field(ge=0, le=30)
    default_model_alias: str | None = Field(default=None, max_length=64)
    tool_groups: dict[str, StrictBool]
    validation_contract: ValidationContractBody
    notify: NotificationConfigBody


def automation_config_response(document) -> dict[str, Any]:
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
    return automation_config_response(get_automation_config_document())


@router.put("/automation-config")
def put_admin_automation_config(
    body: AutomationConfigBody,
    admin: dict = Depends(get_admin_user),
):
    payload = body.model_dump(exclude_none=True)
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
    return automation_config_response(document)


def _date_bounds(date: str | None = "today") -> tuple[str, str, str]:
    """Parse today|YYYY-MM-DD in Asia/Shanghai. Returns (start, end, date_key)."""
    raw = str(date or "today").strip()
    if not raw or raw.lower() == "today":
        day = datetime.now(_SHANGHAI_TZ).date()
        date_key = "today"
    elif _DATE_RE.fullmatch(raw):
        try:
            day = date_type.fromisoformat(raw)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail="date 仅支持 today 或 YYYY-MM-DD",
            ) from exc
        date_key = raw
    else:
        raise HTTPException(status_code=422, detail="date 仅支持 today 或 YYYY-MM-DD")
    start = datetime(day.year, day.month, day.day, tzinfo=_SHANGHAI_TZ)
    end = start + timedelta(days=1)
    return (
        format_utc_storage(start),
        format_utc_storage(end),
        date_key,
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
        "today_partial": 0,
        "today_failed": 0,
        "today_running": 0,
    }


def _automation_stats(
    *,
    user_id: int | None,
    task_type: str | None = None,
    date: str = "today",
):
    selected = _selected_type(task_type)
    start, end, date_key = _date_bounds(date)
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
            f"WHERE {run_where} "
            "AND r.status IN ('success', 'partial', 'failed', 'running') "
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
        "partial": "today_partial",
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
    from .creator_observability import creator_quality_summary

    return {
        "date": date_key,
        "type": selected,
        "task_total": sum(item["task_total"] for item in by_type),
        "today_success": sum(item["today_success"] for item in by_type),
        "today_partial": sum(item["today_partial"] for item in by_type),
        "today_failed": sum(item["today_failed"] for item in by_type),
        "today_running": sum(item["today_running"] for item in by_type),
        "by_type": by_type,
        "creator_quality_7d": creator_quality_summary(
            days=7,
            user_id=user_id,
            task_type=selected,
        ),
    }


def _listed_automation_runs(
    *,
    user_id: int | None,
    status: str,
    limit: int,
    date: str = "today",
    task_type: str | None = None,
):
    if status not in {"success", "partial", "failed"}:
        raise HTTPException(
            status_code=422,
            detail="status 仅支持 success、partial 或 failed",
        )
    start, end, date_key = _date_bounds(date)
    selected = _selected_type(task_type)
    conditions = [
        "r.status = ?",
        "COALESCE(r.started_at, r.created_at) >= ?",
        "COALESCE(r.started_at, r.created_at) < ?",
    ]
    args: list[Any] = [status, start, end]
    if user_id is not None:
        conditions.append("r.user_id = ?")
        args.append(user_id)
    if selected:
        conditions.append("t.task_type = ?")
        args.append(selected)
    args.append(limit)
    where = " AND ".join(conditions)
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT r.id AS run_id, r.task_id, "
            "COALESCE(NULLIF(r.task_name, ''), t.name, '已删除任务') AS task_name, "
            "t.task_type, r.error, r.warning, r.outcome_status, "
            "r.report_quality_score, r.report_quality_band, "
            "r.started_at, r.finished_at, r.created_at "
            "FROM automation_run r LEFT JOIN automation_task t ON t.id = r.task_id "
            f"WHERE {where} "
            "ORDER BY r.id DESC LIMIT ?",
            args,
        ).fetchall()
    return {
        "date": date_key,
        "type": selected,
        "status": status,
        "runs": [
            {
                "run_id": int(row["run_id"]),
                "task_id": int(row["task_id"]) if row["task_id"] is not None else None,
                "task_name": row["task_name"],
                "type": row["task_type"],
                "error": row["error"] or "",
                "warning": row["warning"] or "",
                "outcome_status": row["outcome_status"] or (
                    "success" if status == "success" else None
                ),
                "report_quality_score": row["report_quality_score"],
                "report_quality_band": row["report_quality_band"],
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


def _get_run_row(*, run_id: int, user_id: int | None):
    user_where = " AND r.user_id = ?" if user_id is not None else ""
    args: list[Any] = [run_id]
    if user_id is not None:
        args.append(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT r.id, r.task_id, r.user_id, r.task_name, r.status, r.error, "
            "r.warning, r.started_at, r.finished_at, r.created_at, r.output_path, "
            "r.output_name, r.outcome_status, r.report_quality_score, "
            "r.report_quality_band, t.task_type, t.prompt, t.name AS live_task_name "
            "FROM automation_run r LEFT JOIN automation_task t ON t.id = r.task_id "
            f"WHERE r.id = ?{user_where}",
            args,
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="run 不存在")
    return row


def _run_root(row) -> Path | None:
    if row["task_id"] is None or row["user_id"] is None:
        return None
    try:
        root = run_workspace_path(row["user_id"], row["task_id"], row["id"])
    except (RunWorkspaceError, RunWorkspacePathError, ValueError, TypeError):
        return None
    return root if root.is_dir() else None


def _load_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return payload


def _read_text_excerpt(path: Path, limit: int) -> str:
    if not path.is_file():
        return ""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…[已截断，原长 {len(text)} 字]"


def _compact_json(payload: Any, limit: int = _RESULT_JSON_CHARS) -> Any:
    if payload is None:
        return None
    if not isinstance(payload, dict):
        return payload
    encoded = json.dumps(payload, ensure_ascii=False, default=str)
    if len(encoded) <= limit:
        return payload
    return {
        "status": payload.get("status"),
        "summary": payload.get("summary"),
        "coverage": payload.get("coverage"),
        "gaps": payload.get("gaps"),
        "errors": payload.get("errors"),
        "truncated": True,
    }


def _plan_summary(plan: Any) -> dict[str, Any]:
    if not isinstance(plan, dict):
        return {}
    tasks = []
    for item in plan.get("tasks") or []:
        if not isinstance(item, dict):
            continue
        tasks.append(
            {
                "subtask_id": item.get("subtask_id"),
                "objective": item.get("objective"),
                "required_dimensions": item.get("required_dimensions"),
            }
        )
    return {
        "planning_notes": plan.get("planning_notes") or "",
        "tasks": tasks,
    }


def _verdict_summary(verdict: Any) -> dict[str, Any]:
    if not isinstance(verdict, dict):
        return {}
    return {
        "round": verdict.get("round"),
        "action": verdict.get("action"),
        "reason": verdict.get("reason") or "",
        "accepted_child_ids": verdict.get("accepted_child_ids") or [],
        "completed_subtask_ids": verdict.get("completed_subtask_ids") or [],
        "unresolved_gaps": verdict.get("unresolved_gaps") or [],
        "retry_tasks": verdict.get("retry_tasks") or [],
    }


def _finalization_summary(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    return {
        "action": payload.get("action"),
        "method": payload.get("method"),
        "warning": payload.get("warning") or "",
        "errors": payload.get("errors") or [],
        "unresolved_gaps": payload.get("unresolved_gaps") or [],
    }


def _gate_summary(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    return {
        "round": payload.get("round"),
        "pass": payload.get("pass"),
        "usable": payload.get("usable"),
        "recommended_action": payload.get("recommended_action"),
        "valid_child_ids": payload.get("valid_child_ids") or [],
        "terminal_counts": payload.get("terminal_counts") or {},
        "unresolved_gaps": payload.get("unresolved_gaps") or [],
        "conflicts": payload.get("conflicts") or [],
        "violations": payload.get("violations") or [],
        "warnings": payload.get("warnings") or [],
    }


def _artifact_entry(rel: str, size: Any = None, source: str | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"path": rel}
    if size is not None:
        item["size"] = size
    if source:
        item["source"] = source
    return item


def _collect_artifacts(root: Path, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(rel: Any, size: Any = None, source: str | None = None) -> None:
        path = str(rel or "").strip().replace("\\", "/")
        if not path or path in seen:
            return
        seen.add(path)
        if size is None:
            candidate = root / path
            if candidate.is_file():
                try:
                    size = candidate.stat().st_size
                except OSError:
                    size = None
        files.append(_artifact_entry(path, size, source))

    buckets = manifest.get("files")
    buckets = buckets if isinstance(buckets, dict) else {}
    for bucket in ("inputs", "derived", "children", "final"):
        for item in buckets.get(bucket) or []:
            if isinstance(item, dict):
                add(item.get("path"), item.get("size"), item.get("source"))
    orch = manifest.get("orchestration")
    orch = orch if isinstance(orch, dict) else {}
    add(orch.get("plan_path"), source="orchestration_plan")
    add(orch.get("finalization_path"), source="orchestration_finalization")
    for rnd in orch.get("rounds") or []:
        if not isinstance(rnd, dict):
            continue
        add(rnd.get("gate_path"), source="orchestration_gate")
        add(rnd.get("verdict_path"), source="orchestration_verdict")
    add(report_artifact_relpath(manifest.get("output_contract")), source="final_report")
    add("manifest.json", source="manifest")
    return files


def _orchestration_detail(root: Path) -> dict[str, Any]:
    manifest = _load_json(root / "manifest.json")
    manifest = manifest if isinstance(manifest, dict) else {}
    orch = manifest.get("orchestration")
    orch = orch if isinstance(orch, dict) else {}
    plan_rel = str(orch.get("plan_path") or "derived/orchestration/plan.json")
    plan = _load_json(root / plan_rel)
    gates: list[dict[str, Any]] = []
    verdicts: list[dict[str, Any]] = []
    gate_by_round: dict[int, dict[str, Any]] = {}
    for rnd in orch.get("rounds") or []:
        if not isinstance(rnd, dict):
            continue
        round_no = int(rnd.get("round") or 0)
        gate_rel = str(rnd.get("gate_path") or "")
        verdict_rel = str(rnd.get("verdict_path") or "")
        if gate_rel:
            gate = _gate_summary(_load_json(root / gate_rel))
            if gate:
                gate["path"] = gate_rel
                gates.append(gate)
                if round_no:
                    gate_by_round[round_no] = gate
        if verdict_rel:
            verdict = _verdict_summary(_load_json(root / verdict_rel))
            if verdict:
                verdict["path"] = verdict_rel
                verdicts.append(verdict)
    if not gates:
        for path in sorted((root / "derived" / "orchestration").glob("round_*_gate.json")):
            gate = _gate_summary(_load_json(path))
            if gate:
                gate["path"] = str(path.relative_to(root))
                gates.append(gate)
                if gate.get("round"):
                    gate_by_round[int(gate["round"])] = gate
    if not verdicts:
        for path in sorted((root / "derived" / "orchestration").glob("round_*_verdict.json")):
            verdict = _verdict_summary(_load_json(path))
            if verdict:
                verdict["path"] = str(path.relative_to(root))
                verdicts.append(verdict)
    finalization_rel = str(
        orch.get("finalization_path") or "derived/orchestration/finalization.json"
    )
    children: list[dict[str, Any]] = []
    children_root = root / "children"
    if children_root.is_dir():
        for round_dir in sorted(children_root.iterdir()):
            if not round_dir.is_dir():
                continue
            round_match = _ROUND_DIR_RE.fullmatch(round_dir.name)
            if not round_match:
                continue
            round_no = int(round_match.group(1))
            for child_dir in sorted(round_dir.iterdir()):
                if not child_dir.is_dir() or not _CHILD_DIR_RE.fullmatch(child_dir.name):
                    continue
                child_manifest = _load_json(child_dir / "manifest.json")
                child_manifest = (
                    child_manifest if isinstance(child_manifest, dict) else {}
                )
                assignment = child_manifest.get("assignment")
                assignment = assignment if isinstance(assignment, dict) else {}
                result = _compact_json(_load_json(child_dir / "derived" / "result.json"))
                rel_prefix = f"children/{round_dir.name}/{child_dir.name}"
                children.append(
                    {
                        "round": int(child_manifest.get("round") or round_no),
                        "child_id": child_manifest.get("child_id") or child_dir.name,
                        "subtask_id": child_manifest.get("subtask_id")
                        or assignment.get("subtask_id"),
                        "status": child_manifest.get("status"),
                        "assignment": assignment,
                        "result": result,
                        "raw_output": _read_text_excerpt(
                            child_dir / "derived" / "raw_output.txt",
                            _RAW_OUTPUT_CHARS,
                        ),
                        "gate": gate_by_round.get(round_no) or {},
                        "paths": {
                            "manifest": f"{rel_prefix}/manifest.json",
                            "result": f"{rel_prefix}/derived/result.json",
                            "raw_output": f"{rel_prefix}/derived/raw_output.txt",
                        },
                    }
                )
    task_definition = manifest.get("task_definition")
    task_definition = task_definition if isinstance(task_definition, dict) else {}
    report_rel = report_artifact_relpath(manifest.get("output_contract"))
    report_path = root / report_rel
    return {
        "manifest": {
            "schema_version": manifest.get("schema_version"),
            "task_definition": {
                "name": task_definition.get("name"),
                "task_type": task_definition.get("task_type"),
                "data_plan": task_definition.get("data_plan"),
            },
            "orchestration": {
                "enabled": bool(orch.get("enabled")),
                "state": orch.get("state"),
                "current_round": orch.get("current_round"),
                "final_action": orch.get("final_action"),
            },
        },
        "orchestrator": {
            "input": {
                "task_prompt": "",
                "plan": _plan_summary(plan),
                "plan_path": plan_rel if (root / plan_rel).is_file() else None,
            },
            "output": {
                "verdict": verdicts[-1] if verdicts else {},
                "verdicts": verdicts,
                "finalization": _finalization_summary(_load_json(root / finalization_rel)),
                "finalization_path": (
                    finalization_rel if (root / finalization_rel).is_file() else None
                ),
            },
        },
        "gates": gates,
        "children": children,
        "report": {
            "path": report_rel,
            "exists": report_path.is_file(),
            "excerpt": _read_text_excerpt(report_path, _REPORT_EXCERPT_CHARS),
        },
        "artifacts": _collect_artifacts(root, manifest),
    }


def _automation_run_detail(*, run_id: int, user_id: int | None):
    row = _get_run_row(run_id=run_id, user_id=user_id)
    task_name = row["task_name"] or row["live_task_name"] or "已删除任务"
    detail = {
        "run": {
            "run_id": int(row["id"]),
            "task_id": int(row["task_id"]) if row["task_id"] is not None else None,
            "user_id": int(row["user_id"]) if row["user_id"] is not None else None,
            "task_name": task_name,
            "type": row["task_type"],
            "status": row["status"],
            "outcome_status": row["outcome_status"] or (
                "success" if row["status"] == "success" else None
            ),
            "report_quality_score": row["report_quality_score"],
            "report_quality_band": row["report_quality_band"],
            "error": row["error"] or "",
            "warning": row["warning"] or "",
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "created_at": row["created_at"],
            "output_path": row["output_path"] or "",
            "output_name": row["output_name"] or "",
        },
        "workspace": {"exists": False},
        "orchestrator": {
            "input": {
                "task_prompt": str(row["prompt"] or ""),
                "plan": {},
                "plan_path": None,
            },
            "output": {
                "verdict": {},
                "verdicts": [],
                "finalization": {},
                "finalization_path": None,
            },
        },
        "gates": [],
        "children": [],
        "report": {"path": report_artifact_relpath(None), "exists": False, "excerpt": ""},
        "artifacts": [],
    }
    root = _run_root(row)
    if root is None:
        return detail
    workspace = _orchestration_detail(root)
    prompt = str(detail["orchestrator"]["input"].get("task_prompt") or "")
    detail.update(workspace)
    detail["workspace"] = {"exists": True}
    if prompt:
        detail["orchestrator"]["input"]["task_prompt"] = prompt
    return detail


def _resolve_run_workspace_file(row, rel: str) -> Path:
    if row["task_id"] is None or row["user_id"] is None:
        raise HTTPException(status_code=404, detail="workspace 不存在")
    rel_n = _normalize_rel(rel)
    try:
        root = run_workspace_path(row["user_id"], row["task_id"], row["id"])
        dest = resolve_run_file(
            root,
            rel_n,
            user_id=row["user_id"],
            task_id=row["task_id"],
            run_id=row["id"],
            require_identity=True,
        )
    except RunWorkspacePathError as exc:
        raise HTTPException(status_code=400, detail="路径越界") from exc
    except RunWorkspaceError as exc:
        raise HTTPException(status_code=400, detail="非法路径") from exc
    return dest


def _automation_run_file(*, run_id: int, user_id: int | None, path: str):
    row = _get_run_row(run_id=run_id, user_id=user_id)
    dest = _resolve_run_workspace_file(row, path)
    if not dest.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    ext = dest.suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise HTTPException(status_code=415, detail="不支持的文件类型")
    size = dest.stat().st_size
    if size > MAX_FILE_BYTES:
        raise HTTPException(status_code=400, detail="文件超过 256KB 上限")
    data = dest.read_bytes()
    if b"\x00" in data:
        raise HTTPException(status_code=415, detail="不支持二进制文件")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=415, detail="不支持二进制文件") from exc
    rel = dest.relative_to(
        run_workspace_path(row["user_id"], row["task_id"], row["id"])
    ).as_posix()
    return {"path": rel, "content": content, "size": size, "binary": False}


def _automation_run_log(*, run_id: int, user_id: int | None):
    user_where = " AND user_id = ?" if user_id is not None else ""
    args: list[Any] = [run_id]
    if user_id is not None:
        args.append(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, task_id, user_id, error, warning, status, outcome_status, "
            "report_quality_score, report_quality_band "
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
        "outcome_status": row["outcome_status"] or (
            "success" if row["status"] == "success" else None
        ),
        "report_quality_score": row["report_quality_score"],
        "report_quality_band": row["report_quality_band"],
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
    date: str = Query(default="today"),
    task_type: str | None = Query(default=None, alias="type"),
    _admin: dict = Depends(get_admin_user),
):
    return _listed_automation_runs(
        user_id=None,
        status="failed",
        limit=limit,
        date=date,
        task_type=task_type,
    )


@router.get("/automation-runs/success")
def get_admin_success_automation_runs(
    limit: int = Query(default=50, ge=1, le=200),
    date: str = Query(default="today"),
    task_type: str | None = Query(default=None, alias="type"),
    _admin: dict = Depends(get_admin_user),
):
    return _listed_automation_runs(
        user_id=None,
        status="success",
        limit=limit,
        date=date,
        task_type=task_type,
    )


@router.get("/automation-runs/{run_id}/log")
def get_admin_automation_run_log(
    run_id: int,
    _admin: dict = Depends(get_admin_user),
):
    return _automation_run_log(run_id=run_id, user_id=None)


@router.get("/automation-runs/{run_id}/detail")
def get_admin_automation_run_detail(
    run_id: int,
    _admin: dict = Depends(get_admin_user),
):
    return _automation_run_detail(run_id=run_id, user_id=None)


@router.get("/automation-runs/{run_id}/file")
def get_admin_automation_run_file(
    run_id: int,
    path: str = Query(""),
    _admin: dict = Depends(get_admin_user),
):
    return _automation_run_file(run_id=run_id, user_id=None, path=path)


@member_router.get("/stats")
def get_member_automation_stats(
    task_type: str | None = Query(default=None, alias="type"),
    date: str = Query(default="today"),
    user: dict = Depends(get_current_user),
):
    return _automation_stats(
        user_id=int(user["id"]),
        task_type=task_type,
        date=date,
    )


@member_router.get("/runs/failed")
def get_member_failed_automation_runs(
    limit: int = Query(default=50, ge=1, le=200),
    date: str = Query(default="today"),
    task_type: str | None = Query(default=None, alias="type"),
    user: dict = Depends(get_current_user),
):
    return _listed_automation_runs(
        user_id=int(user["id"]),
        status="failed",
        limit=limit,
        date=date,
        task_type=task_type,
    )


@member_router.get("/runs/success")
def get_member_success_automation_runs(
    limit: int = Query(default=50, ge=1, le=200),
    date: str = Query(default="today"),
    task_type: str | None = Query(default=None, alias="type"),
    user: dict = Depends(get_current_user),
):
    return _listed_automation_runs(
        user_id=int(user["id"]),
        status="success",
        limit=limit,
        date=date,
        task_type=task_type,
    )


@member_router.get("/runs/{run_id}/log")
def get_member_automation_run_log(
    run_id: int,
    user: dict = Depends(get_current_user),
):
    return _automation_run_log(run_id=run_id, user_id=int(user["id"]))


@member_router.get("/runs/{run_id}/detail")
def get_member_automation_run_detail(
    run_id: int,
    user: dict = Depends(get_current_user),
):
    return _automation_run_detail(run_id=run_id, user_id=int(user["id"]))


@member_router.get("/runs/{run_id}/file")
def get_member_automation_run_file(
    run_id: int,
    path: str = Query(""),
    user: dict = Depends(get_current_user),
):
    return _automation_run_file(run_id=run_id, user_id=int(user["id"]), path=path)
