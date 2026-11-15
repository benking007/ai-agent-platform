# -*- coding: utf-8 -*-
"""统一监管不随请求等待的进程内协程。

所有 fire-and-forget 协程都保留强引用、统一记录未处理异常，并在服务停机时
先停止接收、再取消和收敛，避免任务在数据库/MCP/HTTP 客户端关闭后继续运行。
"""
from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Coroutine
from typing import Any

logger = logging.getLogger(__name__)

_TASKS: set[asyncio.Task[Any]] = set()
_TASKS_LOCK = threading.Lock()
_ACCEPTING = True


class BackgroundTaskRejected(RuntimeError):
    """服务已进入停机阶段，拒绝创建新的后台协程。"""


def set_background_tasks_accepting(accepting: bool) -> None:
    global _ACCEPTING
    _ACCEPTING = bool(accepting)


def _discard_and_report(task: asyncio.Task[Any]) -> None:
    with _TASKS_LOCK:
        _TASKS.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    if exc is not None:
        logger.error(
            "background task failed name=%s",
            task.get_name(),
            exc_info=(type(exc), exc, exc.__traceback__),
        )


def spawn_background_task(
    coro: Coroutine[Any, Any, Any], *, name: str
) -> asyncio.Task[Any]:
    """在当前 loop 启动并监管协程；停机阶段 fail-fast。"""
    from .service_role import current_role
    if current_role() == "api":
        coro.close()
        raise BackgroundTaskRejected("请求已交由后台处理")
    if not _ACCEPTING:
        coro.close()
        raise BackgroundTaskRejected("服务正在关闭，拒绝新的后台任务")
    # Durable jobs reload their owner from their own domain row. Do not leak a
    # short-lived HTTP command's trusted actor/lease into a separate job tree.
    from .service_role import _ACTOR
    actor_token=_ACTOR.set(None)
    try:
        task = asyncio.create_task(coro, name=name)
    finally:
        _ACTOR.reset(actor_token)
    with _TASKS_LOCK:
        _TASKS.add(task)
    task.add_done_callback(_discard_and_report)
    return task


def active_background_task_count() -> int:
    with _TASKS_LOCK:
        return sum(1 for task in _TASKS if not task.done())


async def drain_background_tasks(timeout: float = 5.0) -> dict[str, int]:
    """拒绝新任务、取消当前 loop 的存量任务，并等待其 finally 收敛。"""
    set_background_tasks_accepting(False)
    loop = asyncio.get_running_loop()
    current = asyncio.current_task()
    with _TASKS_LOCK:
        tasks = [
            task
            for task in _TASKS
            if task is not current and not task.done() and task.get_loop() is loop
        ]
    for task in tasks:
        if not task.cancelling():
            task.cancel()
    if not tasks:
        return {"requested": 0, "completed": 0, "timed_out": 0}
    done, pending = await asyncio.wait(tasks, timeout=max(0.0, float(timeout)))
    if pending:
        logger.warning("background task shutdown drain timed out count=%s", len(pending))
    return {
        "requested": len(tasks),
        "completed": len(done),
        "timed_out": len(pending),
    }
