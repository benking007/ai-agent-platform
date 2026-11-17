# -*- coding: utf-8 -*-
"""子 Agent 并发注册表：跨线程/异步任务的协同取消。"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any

logger = logging.getLogger(f"{__package__}.agent_runtime")


class ChildExecutionRegistry:
    """Thread-safe registry for every child-owned task/thread.

    Threads are cooperatively stopped through their registered event; asyncio
    tasks are cancelled on their owning loop.  The parent orchestrator can keep
    one registry per run and call :meth:`cancel_all` during hard shutdown.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tasks: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Task]] = {}
        self._threads: dict[int, tuple[threading.Thread, Any]] = {}

    def register_task(self, task: asyncio.Task) -> asyncio.Task:
        with self._lock:
            self._tasks[id(task)] = (task.get_loop(), task)
        return task

    def unregister_task(self, task: asyncio.Task | None) -> None:
        if task is None:
            return
        with self._lock:
            self._tasks.pop(id(task), None)

    def register_thread(
        self,
        thread: threading.Thread,
        stop_event: Any = None,
    ) -> threading.Thread:
        with self._lock:
            self._threads[id(thread)] = (thread, stop_event)
        return thread

    def unregister_thread(self, thread: threading.Thread | None) -> None:
        if thread is None:
            return
        with self._lock:
            self._threads.pop(id(thread), None)

    def cancel_all(self, *, join_timeout: float = 0.0) -> dict[str, int]:
        with self._lock:
            tasks = list(self._tasks.values())
            threads = list(self._threads.values())
        for _thread, stop_event in threads:
            setter = getattr(stop_event, "set", None)
            if callable(setter):
                setter()
        for loop, task in tasks:
            if task.done():
                continue
            try:
                if loop.is_running():
                    loop.call_soon_threadsafe(task.cancel)
                else:
                    task.cancel()
            except Exception:
                logger.debug("cancel registered child task failed", exc_info=True)
        if join_timeout > 0:
            deadline = time.monotonic() + float(join_timeout)
            current = threading.current_thread()
            for thread, _stop_event in threads:
                if thread is current or not thread.is_alive():
                    continue
                thread.join(max(0.0, deadline - time.monotonic()))
        return self.snapshot()

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            tasks = [task for _loop, task in self._tasks.values() if not task.done()]
            threads = [thread for thread, _event in self._threads.values() if thread.is_alive()]
        return {"active_tasks": len(tasks), "active_threads": len(threads)}


def ensure_child_execution_registry(context: dict | None) -> ChildExecutionRegistry:
    if not isinstance(context, dict):
        return ChildExecutionRegistry()
    current = context.get("_child_execution_registry")
    if isinstance(current, ChildExecutionRegistry):
        return current
    registry = ChildExecutionRegistry()
    context["_child_execution_registry"] = registry
    return registry


def register_child_thread(
    context: dict,
    thread: threading.Thread,
    stop_event: Any = None,
) -> threading.Thread:
    """Register a child worker thread so parent hard-cancel can stop/join it."""
    return ensure_child_execution_registry(context).register_thread(thread, stop_event)


def cancel_registered_child_executions(
    context_or_registry: dict | ChildExecutionRegistry,
    *,
    join_timeout: float = 0.0,
) -> dict[str, int]:
    registry = (
        context_or_registry
        if isinstance(context_or_registry, ChildExecutionRegistry)
        else ensure_child_execution_registry(context_or_registry)
    )
    return registry.cancel_all(join_timeout=join_timeout)
