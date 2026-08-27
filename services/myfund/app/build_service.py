# -*- coding: utf-8 -*-
"""任务异步构建：prompt 生成 + 可选任务包规划。后台线程自建 SQLite 连接。"""
from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from typing import Any

from .db import get_conn

logger = logging.getLogger("myfund.build_service")

_lock = threading.Lock()
_started: set[int] = set()

PlannerFn = Callable[[dict], Any]


def _load_planner() -> tuple[PlannerFn, PlannerFn]:
    """lazy import：另一 lane 实现 build_planner；此处只调接口。"""
    from .build_planner import generate_prompt, plan_task_package

    return generate_prompt, plan_task_package


def _row_to_task(row) -> dict:
    data = dict(row)
    raw = data.get("symbols")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            parsed = []
        data["symbols"] = parsed if isinstance(parsed, list) else []
    elif raw is None:
        data["symbols"] = []
    return data


def _write_failed(task_id: int, error: str) -> None:
    msg = (error or "构建失败")[:500]
    with get_conn() as conn:
        conn.execute(
            "UPDATE automation_task SET status = 'failed', enabled = 0, "
            "rejected_reason = ? WHERE id = ? AND status = 'building'",
            (msg, int(task_id)),
        )


def _write_active(task_id: int, prompt: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE automation_task SET status = 'active', prompt = ?, "
            "rejected_reason = '' WHERE id = ? AND status = 'building'",
            (prompt, int(task_id)),
        )


def run_build(task_id: int) -> None:
    """同步构建一条 building 任务。失败写 failed；规划失败只记日志。"""
    tid = int(task_id)
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM automation_task WHERE id = ?", (tid,)
            ).fetchone()
        if row is None:
            return
        if row["status"] != "building":
            return
        task = _row_to_task(row)
        try:
            generate_prompt, plan_task_package = _load_planner()
        except Exception as exc:
            logger.exception("load planner failed task_id=%s", tid)
            _write_failed(tid, str(exc))
            return
        try:
            prompt = generate_prompt(task)
        except Exception as exc:
            logger.exception("generate_prompt failed task_id=%s", tid)
            _write_failed(tid, str(exc))
            return
        prompt = "" if prompt is None else str(prompt)
        if not prompt.strip():
            _write_failed(tid, "generate_prompt 返回空 prompt")
            return
        try:
            plan_task_package(task)
        except Exception:
            logger.exception(
                "plan_task_package failed task_id=%s (continue as active)", tid
            )
        _write_active(tid, prompt)
    except Exception as exc:
        logger.exception("run_build crashed task_id=%s", tid)
        try:
            _write_failed(tid, str(exc))
        except Exception:
            logger.exception("run_build could not persist failed task_id=%s", tid)


def submit_build(task_id: int) -> bool:
    """启动后台构建线程。同任务仅一次，重复调用返回 False。"""
    tid = int(task_id)
    with _lock:
        if tid in _started:
            return False
        _started.add(tid)
    threading.Thread(target=run_build, args=(tid,), daemon=True).start()
    return True
