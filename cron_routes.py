#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
定时任务管理 API：任务 CRUD、手动执行、日志查询。调度器在 query_api 启动时加载。
"""

from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from cron_store import (
    create_task,
    delete_task,
    get_log,
    get_task,
    list_logs,
    list_tasks,
    run_task_now,
    update_task,
)
from scheduler import reload_jobs

router = APIRouter(prefix="/api/v1/cron", tags=["cron"])


class TaskCreate(BaseModel):
    source_id: str
    cron_expr: str
    label: Optional[str] = ""
    enabled: bool = True


class TaskUpdate(BaseModel):
    cron_expr: Optional[str] = None
    enabled: Optional[bool] = None
    label: Optional[str] = None


@router.get("/tasks")
def api_list_tasks():
    """
    返回任务列表，并附带每个任务最近一次执行日志的简要状态，便于前端展示健康度。
    """
    tasks = list_tasks()
    # 为每个任务附加 last_status / last_started_at / last_finished_at（若存在日志）
    enriched: list[dict] = []
    for t in tasks:
        logs = list_logs(task_id=t["id"], limit=1, offset=0)
        if logs:
            last = logs[0]
            td = dict(t)
            td["last_status"] = last.get("status")
            td["last_started_at"] = last.get("started_at")
            td["last_finished_at"] = last.get("finished_at")
            enriched.append(td)
        else:
            enriched.append(t)
    return {"tasks": enriched}


@router.post("/tasks")
def api_create_task(body: TaskCreate):
    try:
        task = create_task(
            source_id=body.source_id,
            cron_expr=body.cron_expr,
            label=body.label or None,
            enabled=body.enabled,
        )
        reload_jobs()
        return task
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.get("/tasks/{task_id:int}")
def api_get_task(task_id: int):
    task = get_task(task_id)
    if not task:
        return JSONResponse(status_code=404, content={"error": "任务不存在"})
    return task


@router.patch("/tasks/{task_id:int}")
def api_update_task(task_id: int, body: TaskUpdate):
    task = update_task(
        task_id,
        cron_expr=body.cron_expr,
        enabled=body.enabled,
        label=body.label,
    )
    if not task:
        return JSONResponse(status_code=404, content={"error": "任务不存在"})
    reload_jobs()
    return task


@router.delete("/tasks/{task_id:int}")
def api_delete_task(task_id: int):
    ok = delete_task(task_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": "任务不存在"})
    reload_jobs()
    return {"ok": True}


@router.post("/tasks/{task_id:int}/run")
def api_run_task_now(task_id: int):
    task = get_task(task_id)
    if not task:
        return JSONResponse(status_code=404, content={"error": "任务不存在"})
    log_id = run_task_now(task_id)
    return {"task_id": task_id, "log_id": log_id, "message": "已提交执行"}


@router.get("/tasks/{task_id:int}/logs")
def api_task_logs(
    task_id: int,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: str | None = Query(None),
):
    logs = list_logs(task_id=task_id, limit=limit, offset=offset, status=status)
    return {"task_id": task_id, "logs": logs}


@router.get("/logs")
def api_logs_list(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    task_id: int | None = Query(None),
    status: str | None = Query(None),
):
    logs = list_logs(task_id=task_id, limit=limit, offset=offset, status=status)
    return {"logs": logs}


@router.get("/logs/{log_id:int}")
def api_get_log(log_id: int):
    log = get_log(log_id)
    if not log:
        return JSONResponse(status_code=404, content={"error": "日志不存在"})
    return log
