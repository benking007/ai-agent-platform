#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""/api/v1/jobs — Phase 3 任务引擎管理 API。"""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from routes.param_desc import DESC_LIMIT
from routes.cron_routes import require_admin_password

from jobs.job_manager import (
    cancel_job,
    create_job,
    current_step_name,
    get_job,
    list_jobs,
    list_logs,
    list_steps,
    pause_job,
    resume_job,
    retry_job,
)
from jobs.job_worker import wake_worker, worker_status
from jobs.registry import list_registered

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])
_WRITE_AUTH = [Depends(require_admin_password)]

class JobCreate(BaseModel):
    type: str = Field(..., description="full_build/incremental/backfill/refresh 或命名别名")
    scope: Optional[str] = Field(None, description="如 daily_kline / snapshot / quality")
    params: dict[str, Any] = Field(default_factory=dict)
    max_retry: int = 3
    priority: int = 0
    depends_on: Optional[list[int]] = None
    cron_expr: Optional[str] = None

def _err(status: int, msg: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": msg})

def _with_steps(job: dict) -> dict:
    job = dict(job)
    job["steps"] = list_steps(int(job["id"]))
    job["current_step"] = current_step_name(int(job["id"]))
    return job

@router.get("/meta")
def jobs_meta():
    return {"handlers": list_registered(), "worker": worker_status()}

@router.post("", dependencies=_WRITE_AUTH)
def jobs_create(body: JobCreate):
    try:
        job = create_job(
            body.type,
            body.scope,
            body.params,
            max_retry=body.max_retry,
            priority=body.priority,
            depends_on=body.depends_on,
            cron_expr=body.cron_expr,
        )
    except ValueError as ex:
        return _err(400, str(ex))
    wake_worker()
    return job

@router.get("")
def jobs_list(
    status: Optional[str] = Query(None),
    type: Optional[str] = Query(None, alias="type"),
    scope: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    return list_jobs(
        status=status,
        job_type=type,
        scope=scope,
        page=page,
        page_size=page_size,
    )

@router.get("/{job_id:int}")
def jobs_detail(job_id: int):
    job = get_job(job_id)
    if not job:
        return _err(404, "任务不存在")
    return _with_steps(job)

@router.get("/{job_id:int}/progress")
def jobs_progress(job_id: int):
    job = get_job(job_id)
    if not job:
        return _err(404, "任务不存在")
    return {
        "id": job["id"],
        "status": job["status"],
        "progress": job.get("progress"),
        "done": job.get("done"),
        "total": job.get("total"),
        "error": job.get("error"),
        "last_cursor": job.get("last_cursor"),
        "heartbeat_at": job.get("heartbeat_at"),
        "current_step": current_step_name(job_id),
    }

@router.get("/{job_id:int}/logs")
def jobs_logs(
    job_id: int,
    limit: int = Query(100, ge=1, le=500, description=DESC_LIMIT),
    offset: int = Query(0, ge=0),
):
    if not get_job(job_id):
        return _err(404, "任务不存在")
    return {"job_id": job_id, "logs": list_logs(job_id, limit=limit, offset=offset)}

@router.post("/{job_id:int}/pause", dependencies=_WRITE_AUTH)
def jobs_pause(job_id: int):
    try:
        return pause_job(job_id)
    except KeyError:
        return _err(404, "任务不存在")
    except ValueError as ex:
        return _err(409, str(ex))

@router.post("/{job_id:int}/resume", dependencies=_WRITE_AUTH)
def jobs_resume(job_id: int):
    try:
        job = resume_job(job_id)
        wake_worker()
        return job
    except KeyError:
        return _err(404, "任务不存在")
    except ValueError as ex:
        return _err(409, str(ex))

@router.post("/{job_id:int}/retry", dependencies=_WRITE_AUTH)
def jobs_retry(job_id: int):
    try:
        job = retry_job(job_id)
        wake_worker()
        return job
    except KeyError:
        return _err(404, "任务不存在")
    except ValueError as ex:
        return _err(409, str(ex))

@router.post("/{job_id:int}/cancel", dependencies=_WRITE_AUTH)
def jobs_cancel(job_id: int):
    try:
        return cancel_job(job_id)
    except KeyError:
        return _err(404, "任务不存在")
    except ValueError as ex:
        return _err(409, str(ex))
