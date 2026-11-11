#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
定时任务管理 — 管理密码 helper + /api/v1/cron/* 路由工厂。

require_admin_password / ADMIN_PASSWORD_ENV：依赖与常量。paper_trade_routes
也 import require_admin_password，签名与位置不要改。

build_router()：按需挂载的 cron CRUD 路由。返回 (router, available: bool)。
- cron_store / scheduler 任一 import 失败 → 返回轻量 stub router（仅一个
  /api/v1/cron/tasks GET，回 _unavailable 标志），available=False。query_api
  据此在 startup hook 跳过 scheduler 启动、shutdown hook 跳过 scheduler 收尾。
- 全部 import 成功 → 返回完整 router（含只读的 /monitor），available=True。

历史背景：早期版本 cron_routes 也定义过 router + 装饰器，但因为 query_api
没调 include_router，是 ~110 行死代码——后来改成在 query_api 里 inline
注册到 app。这次重新引入 router 是干净的：build_router 显式被调、include_router
也显式调用，两边都能 grep 到。
"""

import hmac
import os
from typing import Optional, Tuple

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from routes.param_desc import DESC_LIMIT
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

    Note: 在 phase-1 token middleware 之上再多一层管理密码 —— 任何穿透
    token 鉴权（拥有 token 即可调任意 /api/）的客户端，对 cron 写仍需要
    第二个秘密。这是有意为之的纵深防御。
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

def _build_stub_router(err_msg: str) -> APIRouter:
    """cron_store/scheduler 不可用时挂的最小 router：只暴露列表端点，
    返回 _unavailable 标志，前端可据此 hide 入口或显示提示。无管理密码
    依赖——可用性探测不该被秘密挡住。"""
    stub = APIRouter(prefix="/api/v1/cron", tags=["cron"])

    @stub.get("/tasks")
    def _stub_list():
        return {"tasks": [], "_unavailable": True, "error": err_msg}

    return stub

def _is_integrity_error(exc: BaseException) -> bool:
    import sqlite3

    if isinstance(exc, sqlite3.IntegrityError):
        return True
    try:
        import pymysql
    except ImportError:
        return False
    return isinstance(exc, pymysql.err.IntegrityError)

def build_router() -> Tuple[APIRouter, bool]:
    """构造 /api/v1/cron/* router。返回 (router, available)。

    cron_store + scheduler 任一 import 失败时降级到 stub。
    """
    try:
        from cron.cron_store import (
            create_task,
            delete_task,
            get_log,
            get_task,
            list_logs,
            list_tasks,
            run_task_now,
            update_task,
        )
        from cron.monitor import build_monitor, task_logs
        from cron.scheduler import reschedule_task, unschedule_task, validate_cron_expr
    except Exception as e:
        return _build_stub_router(str(e)), False

    # pydantic 仅在成功路径需要——延迟到这里 import，让最小依赖部署
    # （只跑 fin-data 数据 API、不挂 cron）也能少一层错误风险。
    from pydantic import BaseModel
    from typing import Optional as _Opt

    class TaskCreate(BaseModel):
        source_id: str
        cron_expr: str
        label: _Opt[str] = ""
        enabled: bool = True

    class TaskUpdate(BaseModel):
        cron_expr: _Opt[str] = None
        enabled: _Opt[bool] = None
        label: _Opt[str] = None

    router = APIRouter(
        prefix="/api/v1/cron",
        tags=["cron"],
        dependencies=[Depends(require_admin_password)],
    )

    @router.get("/tasks")
    def _cron_list_tasks():
        return {"tasks": list_tasks()}

    @router.post("/tasks")
    def _cron_create_task(body: TaskCreate):
        try:
            validate_cron_expr(body.cron_expr)
            task = create_task(
                source_id=body.source_id,
                cron_expr=body.cron_expr,
                label=body.label or None,
                enabled=body.enabled,
            )
        except Exception as ex:
            return JSONResponse(status_code=400, content={"error": str(ex)})
        reschedule_task(task["id"])
        return task

    @router.get("/tasks/{task_id:int}")
    def _cron_get_task(task_id: int):
        task = get_task(task_id)
        if not task:
            return JSONResponse(status_code=404, content={"error": "任务不存在"})
        return task

    @router.patch("/tasks/{task_id:int}")
    def _cron_update_task(task_id: int, body: TaskUpdate):
        if body.cron_expr is not None:
            try:
                validate_cron_expr(body.cron_expr)
            except Exception as ex:
                return JSONResponse(status_code=400, content={"error": f"cron_expr 无效: {ex}"})
        task = update_task(
            task_id, cron_expr=body.cron_expr, enabled=body.enabled, label=body.label
        )
        if not task:
            return JSONResponse(status_code=404, content={"error": "任务不存在"})
        reschedule_task(task_id)
        return task

    @router.delete("/tasks/{task_id:int}")
    def _cron_delete_task(task_id: int):
        try:
            ok = delete_task(task_id)
        except Exception as ex:
            if _is_integrity_error(ex):
                return JSONResponse(
                    status_code=409, content={"error": "任务仍被其它记录引用，无法删除", "detail": str(ex)}
                )
            raise
        if not ok:
            return JSONResponse(status_code=404, content={"error": "任务不存在"})
        unschedule_task(task_id)
        return {"ok": True}

    @router.post("/tasks/{task_id:int}/run")
    def _cron_run_task(task_id: int):
        task = get_task(task_id)
        if not task:
            return JSONResponse(status_code=404, content={"error": "任务不存在"})
        log_id = run_task_now(task_id)
        return {"task_id": task_id, "log_id": log_id, "message": "已提交执行"}

    @router.get("/tasks/{task_id:int}/logs")
    def _cron_task_logs(
        task_id: int,
        limit: int = Query(50, ge=1, le=200, description=DESC_LIMIT),
        offset: int = Query(0, ge=0),
        status: str | None = Query(None),
    ):
        logs = list_logs(task_id=task_id, limit=limit, offset=offset, status=status)
        return {"task_id": task_id, "logs": logs}

    @router.get("/logs")
    def _cron_logs_list(
        limit: int = Query(50, ge=1, le=200, description=DESC_LIMIT),
        offset: int = Query(0, ge=0),
        task_id: int | None = Query(None),
        status: str | None = Query(None),
    ):
        return {
            "logs": list_logs(
                task_id=task_id, limit=limit, offset=offset, status=status
            )
        }

    @router.get("/logs/{log_id:int}")
    def _cron_get_log(log_id: int):
        log = get_log(log_id)
        if not log:
            return JSONResponse(status_code=404, content={"error": "日志不存在"})
        return log

    @router.get("/monitor")
    def _cron_monitor(
        days: int = Query(7, ge=1, le=30, description="失败次数统计最近几天"),
    ):
        return build_monitor(days=days)

    @router.get("/monitor/{task_id:int}/logs")
    def _cron_monitor_logs(
        task_id: int,
        limit: int = Query(30, ge=1, le=100, description=DESC_LIMIT),
    ):
        data = task_logs(task_id, limit=limit)
        if data is None:
            return JSONResponse(status_code=404, content={"error": "任务不存在"})
        return data

    return router, True
