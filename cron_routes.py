#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
定时任务管理 API：任务 CRUD、手动执行、日志查询。调度器在 query_api 启动时加载。

安全：对所有写操作（以及查看执行日志）统一加了管理密码校验。
密码通过环境变量 FIN_DATA_ADMIN_PASSWORD 配置；未配置时服务端一律拒绝，
避免"默认放开"的风险。客户端请求头 X-Admin-Password 携带密码。
"""

import hmac
import os
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query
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


ADMIN_PASSWORD_ENV = "FIN_DATA_ADMIN_PASSWORD"


def require_admin_password(
    x_admin_password: Optional[str] = Header(
        default=None,
        alias="X-Admin-Password",
        description="管理密码，对应环境变量 FIN_DATA_ADMIN_PASSWORD",
    ),
) -> bool:
    """
    管理密码校验：用于所有定时任务的写操作与日志查看。

    - 环境变量 FIN_DATA_ADMIN_PASSWORD 未配置 → 503，避免"默认放开"。
    - 请求头 X-Admin-Password 缺失或为空 → 401。
    - 对比使用 hmac.compare_digest，防止时序攻击。
    """
    expected = os.getenv(ADMIN_PASSWORD_ENV) or ""
    if not expected:
        raise HTTPException(
            status_code=503,
            detail=(
                "服务端未配置管理密码（请在环境变量 "
                f"{ADMIN_PASSWORD_ENV} 中设置，服务重启后生效）"
            ),
        )
    provided = x_admin_password or ""
    if not hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8")):
        raise HTTPException(status_code=401, detail="管理密码错误")
    return True


class TaskCreate(BaseModel):
    source_id: str
    cron_expr: str
    label: Optional[str] = ""
    enabled: bool = True


class TaskUpdate(BaseModel):
    cron_expr: Optional[str] = None
    enabled: Optional[bool] = None
    label: Optional[str] = None


@router.get("/tasks", dependencies=[Depends(require_admin_password)])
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


@router.post("/tasks", dependencies=[Depends(require_admin_password)])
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


@router.get("/tasks/{task_id:int}", dependencies=[Depends(require_admin_password)])
def api_get_task(task_id: int):
    task = get_task(task_id)
    if not task:
        return JSONResponse(status_code=404, content={"error": "任务不存在"})
    return task


@router.patch("/tasks/{task_id:int}", dependencies=[Depends(require_admin_password)])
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


@router.delete("/tasks/{task_id:int}", dependencies=[Depends(require_admin_password)])
def api_delete_task(task_id: int):
    ok = delete_task(task_id)
    if not ok:
        return JSONResponse(status_code=404, content={"error": "任务不存在"})
    reload_jobs()
    return {"ok": True}


@router.post("/tasks/{task_id:int}/run", dependencies=[Depends(require_admin_password)])
def api_run_task_now(task_id: int):
    task = get_task(task_id)
    if not task:
        return JSONResponse(status_code=404, content={"error": "任务不存在"})
    log_id = run_task_now(task_id)
    return {"task_id": task_id, "log_id": log_id, "message": "已提交执行"}


@router.get("/tasks/{task_id:int}/logs", dependencies=[Depends(require_admin_password)])
def api_task_logs(
    task_id: int,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    status: str | None = Query(None),
):
    logs = list_logs(task_id=task_id, limit=limit, offset=offset, status=status)
    return {"task_id": task_id, "logs": logs}


@router.get("/logs", dependencies=[Depends(require_admin_password)])
def api_logs_list(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    task_id: int | None = Query(None),
    status: str | None = Query(None),
):
    logs = list_logs(task_id=task_id, limit=limit, offset=offset, status=status)
    return {"logs": logs}


@router.get("/logs/{log_id:int}", dependencies=[Depends(require_admin_password)])
def api_get_log(log_id: int):
    log = get_log(log_id)
    if not log:
        return JSONResponse(status_code=404, content={"error": "日志不存在"})
    return log
