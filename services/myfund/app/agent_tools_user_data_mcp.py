# -*- coding: utf-8 -*-
"""用户自选数据 MCP 桥（stdio JSON-RPC，失败不影响其它工具）。"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import subprocess
import sys
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import config
from .agent_tool_helpers import (
    _mcp_schema_for_llm,
    _mcp_tool_text,
    _shutdown_stdio_proc,
)
from .agent_tool_registry import TOOL_REGISTRY, _reg

logger = logging.getLogger(f"{__package__}.agent_tools")
USER_DATA_MCP_PREFIX = ""  # 保持 MCP 原名 watchlist_*；需要隔离时可改成 "user_"

_USER_DATA_MCP_HANDSHAKE_TIMEOUT_SEC = 5.0
_USER_DATA_MCP_CALL_TIMEOUT_SEC = 30.0
_USER_DATA_MCP_SPAWN_TIMEOUT_SEC = 5.0
_USER_DATA_MCP_REGISTER_TIMEOUT_SEC = 18.0
_USER_DATA_MCP_SHUTDOWN_CANCEL_TIMEOUT_SEC = 0.5
_USER_DATA_MCP_SHUTDOWN_LOCK_TIMEOUT_SEC = 0.5
_USER_DATA_MCP_SHUTDOWN_TIMEOUT_SEC = 5.0

_USER_DATA_MCP_STATE_LOCK = threading.Lock()
_USER_DATA_MCP_LOCK = asyncio.Lock()
_USER_DATA_MCP_RPC_LOCK = asyncio.Lock()
_user_data_mcp_owner_loop: asyncio.AbstractEventLoop | None = None
_user_data_mcp_proc: asyncio.subprocess.Process | None = None
_user_data_mcp_reader: asyncio.Task | None = None
_user_data_mcp_stderr: asyncio.Task | None = None
_user_data_mcp_pending: dict[int, asyncio.Future] = {}
_user_data_mcp_next_id = 0
_user_data_mcp_names: list[str] = []
_user_data_mcp_registry_entries: dict[str, Any] = {}
_user_data_mcp_ready = False
_user_data_mcp_scheduled = False
_user_data_mcp_task: asyncio.Task | None = None
_user_data_mcp_shutdown_requested = False
_USER_DATA_MCP_RETRY = object()


def _user_data_mcp_loop_running(
    loop: asyncio.AbstractEventLoop | None,
) -> bool:
    return bool(loop is not None and not loop.is_closed() and loop.is_running())


def _user_data_mcp_remove_registry_tools() -> None:
    """只移除本桥仍拥有的动态注册项，不误删后来替换的同名工具。"""

    for name in _user_data_mcp_names:
        registered = _user_data_mcp_registry_entries.get(name)
        if registered is None or TOOL_REGISTRY.get(name) is registered:
            TOOL_REGISTRY.pop(name, None)
    _user_data_mcp_names.clear()
    _user_data_mcp_registry_entries.clear()


def _user_data_mcp_detach_locked(
    next_owner: asyncio.AbstractEventLoop | None,
) -> tuple[asyncio.subprocess.Process | None, tuple[asyncio.Task, ...]]:
    """在状态锁内丢弃旧 loop 的对象，并为新 owner 建立全新锁。"""

    global _USER_DATA_MCP_LOCK, _USER_DATA_MCP_RPC_LOCK
    global _user_data_mcp_owner_loop, _user_data_mcp_proc
    global _user_data_mcp_reader, _user_data_mcp_stderr
    global _user_data_mcp_next_id, _user_data_mcp_ready
    global _user_data_mcp_scheduled, _user_data_mcp_task
    global _user_data_mcp_shutdown_requested

    proc = _user_data_mcp_proc
    tasks = tuple(
        task
        for task in (
            _user_data_mcp_reader,
            _user_data_mcp_stderr,
            _user_data_mcp_task,
        )
        if task is not None
    )
    _user_data_mcp_owner_loop = next_owner
    _user_data_mcp_proc = None
    _user_data_mcp_reader = None
    _user_data_mcp_stderr = None
    _user_data_mcp_pending.clear()
    _user_data_mcp_next_id = 0
    _user_data_mcp_ready = False
    _user_data_mcp_scheduled = False
    _user_data_mcp_task = None
    _user_data_mcp_shutdown_requested = False
    _user_data_mcp_remove_registry_tools()
    # asyncio primitives must never be carried from a dead owner to a new loop.
    _USER_DATA_MCP_LOCK = asyncio.Lock()
    _USER_DATA_MCP_RPC_LOCK = asyncio.Lock()
    return proc, tasks


def _user_data_mcp_stop_detached_proc(
    proc: asyncio.subprocess.Process | None,
) -> None:
    """同步回收已失去 owner loop 的子进程。"""

    if proc is None:
        return
    raw_proc = getattr(getattr(proc, "_transport", None), "_proc", None)
    try:
        if proc.returncode is None:
            proc.terminate()
    except ProcessLookupError:
        pass
    except Exception:
        logger.debug("stale user-data MCP terminate failed", exc_info=True)
    if raw_proc is not None:
        try:
            raw_proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                raw_proc.kill()
                raw_proc.wait(timeout=3)
            except Exception:
                logger.debug("stale user-data MCP kill failed", exc_info=True)
        except Exception:
            logger.debug("stale user-data MCP wait failed", exc_info=True)
    transport = getattr(proc, "_transport", None)
    if transport is not None:
        try:
            transport.close()
        except Exception:
            logger.debug("stale user-data MCP transport close failed", exc_info=True)


async def _user_data_mcp_dispose_detached(
    detached: tuple[
        asyncio.subprocess.Process | None,
        tuple[asyncio.Task, ...],
    ],
) -> None:
    proc, tasks = detached
    current = asyncio.current_task()
    for task in tasks:
        if task is current or task.done():
            continue
        try:
            task.cancel()
        except RuntimeError:
            # A task owned by a closed loop cannot be awaited or safely reused.
            logger.debug("stale user-data MCP task loop already closed")
    await asyncio.to_thread(_user_data_mcp_stop_detached_proc, proc)


def _user_data_mcp_claim(
    current: asyncio.AbstractEventLoop,
) -> tuple[
    asyncio.AbstractEventLoop,
    tuple[asyncio.subprocess.Process | None, tuple[asyncio.Task, ...]] | None,
]:
    """返回可执行 I/O 的 owner；旧 owner 停止时由当前 loop 接管。"""

    with _USER_DATA_MCP_STATE_LOCK:
        owner = _user_data_mcp_owner_loop
        if owner is current or _user_data_mcp_loop_running(owner):
            assert owner is not None
            return owner, None
        return current, _user_data_mcp_detach_locked(current)


async def _user_data_mcp_on_owner(
    owner: asyncio.AbstractEventLoop,
    factory: Callable[[], Awaitable[Any]],
    *,
    timeout_sec: float,
) -> Any:
    """把协程安全投递到仍运行的 owner loop。"""

    coroutine = factory()
    try:
        submitted = asyncio.run_coroutine_threadsafe(coroutine, owner)
    except RuntimeError:
        coroutine.close()
        return _USER_DATA_MCP_RETRY
    wrapped = asyncio.wrap_future(submitted)
    deadline = asyncio.get_running_loop().time() + max(0.01, timeout_sec)
    try:
        while not wrapped.done():
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                submitted.cancel()
                raise asyncio.TimeoutError
            await asyncio.wait((wrapped,), timeout=min(0.05, remaining))
            if (
                not _user_data_mcp_loop_running(owner)
                or _user_data_mcp_owner_loop is not owner
            ):
                submitted.cancel()
                return _USER_DATA_MCP_RETRY
        return await wrapped
    except asyncio.CancelledError:
        current = asyncio.current_task()
        submitted.cancel()
        if current is not None and current.cancelling():
            raise
        return _USER_DATA_MCP_RETRY
    except concurrent.futures.CancelledError:
        return _USER_DATA_MCP_RETRY


def _user_data_mcp_python() -> str:
    venv_py = config.SERVICE_DIR / ".venv" / "bin" / "python"
    if venv_py.is_file():
        return str(venv_py)
    return sys.executable


def _user_data_mcp_script() -> Path:
    return config.SERVICE_DIR / "scripts" / "user_data_mcp.py"


def _user_data_mcp_env(db_path: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    if db_path:
        env["MYFUND_USERDATA_DB"] = db_path
        # 显式 sqlite 文件（单测隔离）时强制走 sqlite 只读 URI，避免继承 mysql
        env["DB_ENGINE"] = "sqlite"
    elif not (env.get("MYFUND_USERDATA_DB") or "").strip():
        env["MYFUND_USERDATA_DB"] = str(config.DB_PATH)
    return env


def _schedule_user_data_mcp() -> None:
    """保留非阻塞兼容入口；MCP 启动必须由显式 await 的注册路径完成。

    仅凭 ``get_running_loop`` 无法判断 loop 是 uvicorn 主 loop 还是即将
    结束的 ``asyncio.run`` 临时 loop。这里 fire-and-forget spawn 会在
    subprocess transport 初始化中途被 loop shutdown 取消，因此不再启动
    无 owner 的后台任务。lifespan 和 run_agent 都会显式 await 注册。
    """

    global _user_data_mcp_scheduled, _user_data_mcp_task
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    with _USER_DATA_MCP_STATE_LOCK:
        scheduled = _user_data_mcp_task
        if scheduled is None or scheduled.done():
            _user_data_mcp_task = None
            _user_data_mcp_scheduled = False


async def _user_data_mcp_read_loop(proc: asyncio.subprocess.Process) -> None:
    global _user_data_mcp_ready

    owner = asyncio.get_running_loop()
    assert proc.stdout is not None
    try:
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            if (
                _user_data_mcp_owner_loop is not owner
                or _user_data_mcp_proc is not proc
            ):
                break
            try:
                msg = json.loads(line.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if not isinstance(msg, dict) or "id" not in msg:
                continue
            try:
                msg_id = int(msg["id"])
            except (TypeError, ValueError):
                continue
            fut = _user_data_mcp_pending.pop(msg_id, None)
            if fut is None or fut.done():
                continue
            if "error" in msg:
                fut.set_result({"error": msg.get("error")})
            else:
                fut.set_result(msg.get("result"))
    except asyncio.CancelledError:
        if (
            _user_data_mcp_owner_loop is owner
            and _user_data_mcp_proc is proc
        ):
            # asyncio.run 会在关 loop 前取消 reader；此时仍可在 owner 上
            # 完整关闭 transport/process，避免把半死资源留给下一个 loop。
            await _shutdown_user_data_mcp_resources(owner)
        raise
    except Exception:
        logger.debug("user-data MCP reader stopped", exc_info=True)
    finally:
        if (
            _user_data_mcp_owner_loop is owner
            and _user_data_mcp_proc is proc
        ):
            _user_data_mcp_ready = False
            for fut in list(_user_data_mcp_pending.values()):
                if not fut.done():
                    fut.set_result(
                        {"error": {"message": "用户自选数据通道已关闭"}}
                    )
            _user_data_mcp_pending.clear()


async def _user_data_mcp_drain_stderr(proc: asyncio.subprocess.Process) -> None:
    if proc.stderr is None:
        return
    try:
        while True:
            line = await proc.stderr.readline()
            if not line:
                break
            logger.debug(
                "user-data-mcp: %s",
                line.decode("utf-8", errors="replace").rstrip(),
            )
    except Exception:
        return


def _user_data_mcp_timeout_error(method: str, timeout_sec: float) -> dict:
    return {
        "error": {
            "code": "mcp_rpc_timeout",
            "message": f"用户自选数据调用超时: {method}",
            "method": method,
            "timeout_sec": timeout_sec,
        }
    }


async def _user_data_mcp_rpc_on_owner(
    owner: asyncio.AbstractEventLoop,
    method: str,
    params: dict | None = None,
) -> Any:
    global _user_data_mcp_next_id

    timeout_sec = (
        _USER_DATA_MCP_HANDSHAKE_TIMEOUT_SEC
        if method in {"initialize", "tools/list"}
        else _USER_DATA_MCP_CALL_TIMEOUT_SEC
    )
    timeout_sec = max(0.01, float(timeout_sec))
    timeout_error = _user_data_mcp_timeout_error(method, timeout_sec)
    if (
        asyncio.get_running_loop() is not owner
        or _user_data_mcp_owner_loop is not owner
    ):
        return _USER_DATA_MCP_RETRY
    proc = _user_data_mcp_proc
    if proc is None or proc.stdin is None or proc.returncode is not None:
        return {"error": {"message": "用户自选数据暂不可用（MCP 未就绪）"}}
    msg_id: int | None = None
    fut: asyncio.Future | None = None
    try:
        async with asyncio.timeout(timeout_sec):
            async with _USER_DATA_MCP_RPC_LOCK:
                if (
                    _user_data_mcp_owner_loop is not owner
                    or _user_data_mcp_proc is not proc
                    or proc.returncode is not None
                ):
                    return {
                        "error": {
                            "message": "用户自选数据暂不可用（MCP 未就绪）"
                        }
                    }
                loop = asyncio.get_running_loop()
                fut = loop.create_future()
                _user_data_mcp_next_id += 1
                msg_id = _user_data_mcp_next_id
                _user_data_mcp_pending[msg_id] = fut
                payload = {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "method": method,
                    "params": params or {},
                }
                proc.stdin.write(
                    (json.dumps(payload, ensure_ascii=False) + "\n").encode(
                        "utf-8"
                    )
                )
                await proc.stdin.drain()
                return await fut
    except asyncio.TimeoutError:
        return timeout_error
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        return {"error": {"message": f"用户自选数据调用失败: {exc}"}}
    finally:
        if msg_id is not None:
            _user_data_mcp_pending.pop(msg_id, None)
        if fut is not None and not fut.done():
            fut.cancel()


async def _user_data_mcp_rpc(
    method: str,
    params: dict | None = None,
) -> Any:
    """在 owner loop 执行 RPC；跨 loop 调用只等待线程安全的代理 Future。"""

    unavailable = {"error": {"message": "用户自选数据暂不可用（MCP 未就绪）"}}
    timeout_sec = (
        _USER_DATA_MCP_HANDSHAKE_TIMEOUT_SEC
        if method in {"initialize", "tools/list"}
        else _USER_DATA_MCP_CALL_TIMEOUT_SEC
    )
    timeout_sec = max(0.01, float(timeout_sec))
    for _attempt in range(3):
        current = asyncio.get_running_loop()
        detached = None
        with _USER_DATA_MCP_STATE_LOCK:
            owner = _user_data_mcp_owner_loop
            if owner is not None and not _user_data_mcp_loop_running(owner):
                detached = _user_data_mcp_detach_locked(None)
                owner = None
        if detached is not None:
            await _user_data_mcp_dispose_detached(detached)
        if owner is None:
            return unavailable
        if owner is current:
            result = await _user_data_mcp_rpc_on_owner(owner, method, params)
        else:
            try:
                result = await _user_data_mcp_on_owner(
                    owner,
                    lambda: _user_data_mcp_rpc_on_owner(owner, method, params),
                    timeout_sec=timeout_sec + 0.5,
                )
            except asyncio.TimeoutError:
                return _user_data_mcp_timeout_error(method, timeout_sec)
        if result is not _USER_DATA_MCP_RETRY:
            return result
    return unavailable


def _make_user_data_handler(mcp_name: str) -> Callable[[dict], Awaitable[str]]:
    async def _handler(args: dict) -> str:
        ready = await register_user_data_mcp()
        if not ready:
            return json.dumps(
                {"error": "用户自选数据暂不可用（MCP 未就绪），请稍后重试。"},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        payload = {
            k: v
            for k, v in (args or {}).items()
            if k and not str(k).startswith("_")
        }
        # 只认会话注入的 _user_id；无上下文则拒绝，不回退模型传入的 user_id。
        injected = (args or {}).get("_user_id")
        if injected in (None, ""):
            return json.dumps(
                {"error": "缺少用户上下文"},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        payload["user_id"] = injected
        result = await _user_data_mcp_rpc(
            "tools/call",
            {"name": mcp_name, "arguments": payload},
        )
        return _mcp_tool_text(result)

    return _handler


async def _shutdown_user_data_mcp_resources(
    owner: asyncio.AbstractEventLoop,
) -> None:
    """仅在 owner loop 内释放实际 asyncio/stdio 资源。"""

    global _user_data_mcp_proc, _user_data_mcp_reader, _user_data_mcp_stderr
    global _user_data_mcp_ready, _user_data_mcp_next_id

    if _user_data_mcp_owner_loop is not owner:
        return
    if asyncio.get_running_loop() is not owner:
        raise RuntimeError("user-data MCP resources must close on their owner loop")
    proc = _user_data_mcp_proc
    reader = _user_data_mcp_reader
    stderr = _user_data_mcp_stderr
    _user_data_mcp_proc = None
    _user_data_mcp_reader = None
    _user_data_mcp_stderr = None
    _user_data_mcp_ready = False
    _user_data_mcp_next_id = 0
    _user_data_mcp_remove_registry_tools()
    for fut in list(_user_data_mcp_pending.values()):
        if not fut.done():
            fut.set_result({"error": {"message": "用户自选数据通道已关闭"}})
    _user_data_mcp_pending.clear()
    current = asyncio.current_task()
    for task in (reader, stderr):
        if task is not None and task is not current and not task.done():
            task.cancel()
            done, _pending = await asyncio.wait(
                (task,),
                timeout=_USER_DATA_MCP_SHUTDOWN_CANCEL_TIMEOUT_SEC,
            )
            if not done:
                logger.warning("user-data MCP I/O task cancellation timed out")
            else:
                try:
                    task.result()
                except (asyncio.CancelledError, Exception):
                    pass
    await _shutdown_stdio_proc(proc)


async def _shutdown_user_data_mcp_on_owner(
    owner: asyncio.AbstractEventLoop,
) -> Any:
    global _user_data_mcp_owner_loop, _user_data_mcp_task
    global _user_data_mcp_scheduled, _user_data_mcp_shutdown_requested

    if (
        asyncio.get_running_loop() is not owner
        or _user_data_mcp_owner_loop is not owner
    ):
        return _USER_DATA_MCP_RETRY
    lock = _USER_DATA_MCP_LOCK
    acquired = False
    try:
        try:
            await asyncio.wait_for(
                lock.acquire(),
                timeout=_USER_DATA_MCP_SHUTDOWN_LOCK_TIMEOUT_SEC,
            )
            acquired = True
        except asyncio.TimeoutError:
            logger.warning(
                "user-data MCP shutdown preempting stuck registration"
            )
        if _user_data_mcp_owner_loop is not owner:
            return _USER_DATA_MCP_RETRY
        await _shutdown_user_data_mcp_resources(owner)
        with _USER_DATA_MCP_STATE_LOCK:
            if _user_data_mcp_owner_loop is owner:
                _user_data_mcp_owner_loop = None
                _user_data_mcp_task = None
                _user_data_mcp_scheduled = False
                _user_data_mcp_shutdown_requested = False
        return True
    finally:
        if acquired:
            lock.release()


async def _user_data_mcp_cancel_scheduled_task() -> None:
    global _user_data_mcp_shutdown_requested

    current = asyncio.current_task()
    with _USER_DATA_MCP_STATE_LOCK:
        task = _user_data_mcp_task
        if _user_data_mcp_owner_loop is not None:
            _user_data_mcp_shutdown_requested = True
    if task is None or task is current or task.done():
        return
    task_loop = task.get_loop()
    if task_loop is asyncio.get_running_loop():
        task.cancel()
        try:
            await asyncio.wait_for(
                asyncio.shield(task),
                timeout=_USER_DATA_MCP_SHUTDOWN_CANCEL_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            logger.warning("user-data MCP register cancellation timed out")
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
    elif _user_data_mcp_loop_running(task_loop):
        try:
            task_loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:
            logger.debug("scheduled user-data MCP task loop already closed")


async def shutdown_user_data_mcp() -> None:
    """关闭 stdio 子进程；跨 loop 时在实际 owner 上完成清理。"""

    await _user_data_mcp_cancel_scheduled_task()
    for _attempt in range(3):
        current = asyncio.get_running_loop()
        detached = None
        with _USER_DATA_MCP_STATE_LOCK:
            owner = _user_data_mcp_owner_loop
            if owner is None or not _user_data_mcp_loop_running(owner):
                detached = _user_data_mcp_detach_locked(None)
                owner = None
        if detached is not None:
            await _user_data_mcp_dispose_detached(detached)
            return
        assert owner is not None
        if owner is current:
            result = await _shutdown_user_data_mcp_on_owner(owner)
        else:
            try:
                result = await _user_data_mcp_on_owner(
                    owner,
                    lambda: _shutdown_user_data_mcp_on_owner(owner),
                    timeout_sec=_USER_DATA_MCP_SHUTDOWN_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError:
                logger.warning("user-data MCP cross-loop shutdown timed out")
                return
        if result is not _USER_DATA_MCP_RETRY:
            return


async def _shutdown_user_data_mcp_if_owned() -> bool:
    """只清理当前 loop 自己创建的桥；临时 loop 不得关闭主 loop MCP。"""

    current = asyncio.get_running_loop()
    with _USER_DATA_MCP_STATE_LOCK:
        if _user_data_mcp_owner_loop is not current:
            return False
    await _user_data_mcp_cancel_scheduled_task()
    result = await _shutdown_user_data_mcp_on_owner(current)
    return result is True


def _user_data_mcp_healthy_on_owner(
    owner: asyncio.AbstractEventLoop,
) -> bool:
    proc = _user_data_mcp_proc
    reader = _user_data_mcp_reader
    return bool(
        _user_data_mcp_owner_loop is owner
        and _user_data_mcp_ready
        and proc is not None
        and proc.returncode is None
        and reader is not None
        and not reader.done()
        and _user_data_mcp_names
        and all(
            TOOL_REGISTRY.get(name)
            is _user_data_mcp_registry_entries.get(name)
            for name in _user_data_mcp_names
        )
    )


async def _register_user_data_mcp_on_owner(
    owner: asyncio.AbstractEventLoop,
    *,
    db_path: str | None = None,
) -> Any:
    """在 owner loop 拉起并注册 MCP。"""

    global _user_data_mcp_proc, _user_data_mcp_reader, _user_data_mcp_stderr
    global _user_data_mcp_ready
    global _user_data_mcp_scheduled, _user_data_mcp_task
    if (
        asyncio.get_running_loop() is not owner
        or _user_data_mcp_owner_loop is not owner
    ):
        return _USER_DATA_MCP_RETRY
    lock = _USER_DATA_MCP_LOCK
    try:
        await asyncio.wait_for(
            lock.acquire(),
            timeout=_USER_DATA_MCP_REGISTER_TIMEOUT_SEC,
        )
    except asyncio.TimeoutError:
        logger.warning("user-data MCP register lock timed out")
        return False
    registration_task = asyncio.current_task()
    with _USER_DATA_MCP_STATE_LOCK:
        if _user_data_mcp_owner_loop is not owner:
            lock.release()
            return _USER_DATA_MCP_RETRY
        if _user_data_mcp_shutdown_requested:
            lock.release()
            return False
        _user_data_mcp_task = registration_task
        _user_data_mcp_scheduled = True
    try:
        if _user_data_mcp_owner_loop is not owner:
            return _USER_DATA_MCP_RETRY
        try:
            if _user_data_mcp_healthy_on_owner(owner):
                return True
            await _shutdown_user_data_mcp_resources(owner)

            script = _user_data_mcp_script()
            if not script.is_file():
                logger.warning("user-data MCP script missing: %s", script)
                return False
            spawned = await asyncio.wait_for(
                asyncio.create_subprocess_exec(
                    _user_data_mcp_python(),
                    str(script),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(config.SERVICE_DIR),
                    env=_user_data_mcp_env(db_path),
                ),
                timeout=_USER_DATA_MCP_SPAWN_TIMEOUT_SEC,
            )
            if _user_data_mcp_owner_loop is not owner:
                await _shutdown_stdio_proc(spawned)
                return _USER_DATA_MCP_RETRY
            if _user_data_mcp_shutdown_requested:
                await _shutdown_stdio_proc(spawned)
                return False
            _user_data_mcp_proc = spawned
            _user_data_mcp_reader = asyncio.create_task(
                _user_data_mcp_read_loop(spawned)
            )
            _user_data_mcp_stderr = asyncio.create_task(
                _user_data_mcp_drain_stderr(spawned)
            )
            init = await _user_data_mcp_rpc_on_owner(
                owner,
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "myfund-agent", "version": "0.1"},
                },
            )
            if not isinstance(init, dict) or init.get("error"):
                logger.warning("user-data MCP initialize failed: %s", init)
                await _shutdown_user_data_mcp_resources(owner)
                return False
            if _user_data_mcp_shutdown_requested:
                await _shutdown_user_data_mcp_resources(owner)
                return False
            listed = await _user_data_mcp_rpc_on_owner(owner, "tools/list", {})
            tools = listed.get("tools") if isinstance(listed, dict) else None
            if not isinstance(tools, list) or not tools:
                logger.warning("user-data MCP tools/list empty: %s", listed)
                await _shutdown_user_data_mcp_resources(owner)
                return False
            for tool in tools:
                if not isinstance(tool, dict):
                    continue
                raw_name = str(tool.get("name") or "").strip()
                if not raw_name:
                    continue
                name = f"{USER_DATA_MCP_PREFIX}{raw_name}"
                desc = str(tool.get("description") or "").strip()
                if raw_name.startswith("myfunds_"):
                    if "用户持仓数据" not in desc:
                        desc = f"用户持仓数据：{desc}" if desc else "用户持仓数据"
                elif "用户自选数据" not in desc:
                    desc = f"用户自选数据：{desc}" if desc else "用户自选数据"
                _reg(
                    name,
                    desc,
                    _mcp_schema_for_llm(tool.get("inputSchema")),
                    _make_user_data_handler(raw_name),
                    "📌",
                    credential_scope="user",
                )
                if name not in _user_data_mcp_names:
                    _user_data_mcp_names.append(name)
                _user_data_mcp_registry_entries[name] = TOOL_REGISTRY[name]
            _user_data_mcp_ready = bool(_user_data_mcp_names)
            if not _user_data_mcp_ready:
                await _shutdown_user_data_mcp_resources(owner)
            return _user_data_mcp_ready
        except asyncio.CancelledError:
            await _shutdown_user_data_mcp_resources(owner)
            if _user_data_mcp_shutdown_requested:
                return False
            raise
        except Exception:
            logger.exception("user-data MCP register failed")
            await _shutdown_user_data_mcp_resources(owner)
            return False
    finally:
        with _USER_DATA_MCP_STATE_LOCK:
            if _user_data_mcp_task is registration_task:
                _user_data_mcp_task = None
                _user_data_mcp_scheduled = False
        lock.release()


async def register_user_data_mcp(*, db_path: str | None = None) -> bool:
    """注册 MCP；健康 owner 可跨 event loop 安全复用。"""

    for _attempt in range(3):
        current = asyncio.get_running_loop()
        owner, detached = _user_data_mcp_claim(current)
        if detached is not None:
            await _user_data_mcp_dispose_detached(detached)
        if owner is current:
            result = await _register_user_data_mcp_on_owner(
                owner,
                db_path=db_path,
            )
        else:
            try:
                result = await _user_data_mcp_on_owner(
                    owner,
                    lambda: _register_user_data_mcp_on_owner(
                        owner,
                        db_path=db_path,
                    ),
                    timeout_sec=_USER_DATA_MCP_REGISTER_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError:
                logger.warning("user-data MCP cross-loop register timed out")
                return False
        if result is not _USER_DATA_MCP_RETRY:
            return bool(result)
    logger.warning("user-data MCP owner loop changed repeatedly during register")
    return False
