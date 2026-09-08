# -*- coding: utf-8 -*-
"""iFund MCP 桥（stdio JSON-RPC，失败不影响其它工具）。"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import subprocess
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import config
from .agent_tool_helpers import (
    _mcp_schema_for_llm,
    _mcp_tool_text,
    _shutdown_stdio_proc,
    compact_json,
)
from .agent_tool_registry import TOOL_REGISTRY, _reg

logger = logging.getLogger(f"{__package__}.agent_tools")
IFUND_MCP_PREFIX = "ifund_"  # 避免与现有 fund_nav / fund_basic 等撞名
_IFUND_DESC_HINT = "本地 iFund 基金数据（免 Tushare 频控），基金查询优先用本组"
_IFUND_MUTATING_HINT = "非只读：会写入 fund_ai_analysis；自动化 executor/child 不可用"

_IFUND_MCP_HANDSHAKE_TIMEOUT_SEC = 5.0
_IFUND_MCP_CALL_TIMEOUT_SEC = 30.0
_IFUND_MCP_SPAWN_TIMEOUT_SEC = 5.0
_IFUND_MCP_REGISTER_TIMEOUT_SEC = 18.0
_IFUND_MCP_SHUTDOWN_CANCEL_TIMEOUT_SEC = 0.5
_IFUND_MCP_SHUTDOWN_LOCK_TIMEOUT_SEC = 0.5
_IFUND_MCP_SHUTDOWN_TIMEOUT_SEC = 5.0

_IFUND_MCP_STATE_LOCK = threading.Lock()
_IFUND_MCP_LOCK = asyncio.Lock()
_IFUND_MCP_RPC_LOCK = asyncio.Lock()
_ifund_mcp_owner_loop: asyncio.AbstractEventLoop | None = None
_ifund_mcp_proc: asyncio.subprocess.Process | None = None
_ifund_mcp_reader: asyncio.Task | None = None
_ifund_mcp_stderr: asyncio.Task | None = None
_ifund_mcp_pending: dict[int, asyncio.Future] = {}
_ifund_mcp_next_id = 0
_ifund_mcp_names: list[str] = []
_ifund_mcp_registry_entries: dict[str, Any] = {}
_ifund_mcp_ready = False
_ifund_mcp_scheduled = False
_ifund_mcp_task: asyncio.Task | None = None
_ifund_mcp_shutdown_requested = False
_IFUND_MCP_RETRY = object()


def _ifund_mcp_loop_running(
    loop: asyncio.AbstractEventLoop | None,
) -> bool:
    return bool(loop is not None and not loop.is_closed() and loop.is_running())


def _ifund_mcp_remove_registry_tools() -> None:
    """只移除本桥仍拥有的动态注册项，不误删后来替换的同名工具。"""

    for name in _ifund_mcp_names:
        registered = _ifund_mcp_registry_entries.get(name)
        if registered is None or TOOL_REGISTRY.get(name) is registered:
            TOOL_REGISTRY.pop(name, None)
    _ifund_mcp_names.clear()
    _ifund_mcp_registry_entries.clear()


def _ifund_mcp_detach_locked(
    next_owner: asyncio.AbstractEventLoop | None,
) -> tuple[asyncio.subprocess.Process | None, tuple[asyncio.Task, ...]]:
    """在状态锁内丢弃旧 loop 的对象，并为新 owner 建立全新锁。"""

    global _IFUND_MCP_LOCK, _IFUND_MCP_RPC_LOCK
    global _ifund_mcp_owner_loop, _ifund_mcp_proc
    global _ifund_mcp_reader, _ifund_mcp_stderr
    global _ifund_mcp_next_id, _ifund_mcp_ready
    global _ifund_mcp_scheduled, _ifund_mcp_task
    global _ifund_mcp_shutdown_requested

    proc = _ifund_mcp_proc
    tasks = tuple(
        task
        for task in (
            _ifund_mcp_reader,
            _ifund_mcp_stderr,
            _ifund_mcp_task,
        )
        if task is not None
    )
    _ifund_mcp_owner_loop = next_owner
    _ifund_mcp_proc = None
    _ifund_mcp_reader = None
    _ifund_mcp_stderr = None
    _ifund_mcp_pending.clear()
    _ifund_mcp_next_id = 0
    _ifund_mcp_ready = False
    _ifund_mcp_scheduled = False
    _ifund_mcp_task = None
    _ifund_mcp_shutdown_requested = False
    _ifund_mcp_remove_registry_tools()
    # asyncio primitives must never be carried from a dead owner to a new loop.
    _IFUND_MCP_LOCK = asyncio.Lock()
    _IFUND_MCP_RPC_LOCK = asyncio.Lock()
    return proc, tasks


def _ifund_mcp_stop_detached_proc(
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
        logger.debug("stale ifund MCP terminate failed", exc_info=True)
    if raw_proc is not None:
        try:
            raw_proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                raw_proc.kill()
                raw_proc.wait(timeout=3)
            except Exception:
                logger.debug("stale ifund MCP kill failed", exc_info=True)
        except Exception:
            logger.debug("stale ifund MCP wait failed", exc_info=True)
    transport = getattr(proc, "_transport", None)
    if transport is not None:
        try:
            transport.close()
        except Exception:
            logger.debug("stale ifund MCP transport close failed", exc_info=True)


async def _ifund_mcp_dispose_detached(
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
            logger.debug("stale ifund MCP task loop already closed")
    await asyncio.to_thread(_ifund_mcp_stop_detached_proc, proc)


def _ifund_mcp_claim(
    current: asyncio.AbstractEventLoop,
) -> tuple[
    asyncio.AbstractEventLoop,
    tuple[asyncio.subprocess.Process | None, tuple[asyncio.Task, ...]] | None,
]:
    """返回可执行 I/O 的 owner；旧 owner 停止时由当前 loop 接管。"""

    with _IFUND_MCP_STATE_LOCK:
        owner = _ifund_mcp_owner_loop
        if owner is current or _ifund_mcp_loop_running(owner):
            assert owner is not None
            return owner, None
        return current, _ifund_mcp_detach_locked(current)


async def _ifund_mcp_on_owner(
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
        return _IFUND_MCP_RETRY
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
                not _ifund_mcp_loop_running(owner)
                or _ifund_mcp_owner_loop is not owner
            ):
                submitted.cancel()
                return _IFUND_MCP_RETRY
        return await wrapped
    except asyncio.CancelledError:
        current = asyncio.current_task()
        submitted.cancel()
        if current is not None and current.cancelling():
            raise
        return _IFUND_MCP_RETRY
    except concurrent.futures.CancelledError:
        return _IFUND_MCP_RETRY


def _ifund_mcp_node() -> str:
    return "node"


def _ifund_mcp_script() -> Path:
    return config.SERVICE_DIR / "scripts" / "ifund_mcp.mjs"


def _ifund_mcp_env() -> dict[str, str]:
    env = os.environ.copy()
    if not (env.get("IFUND_BASE_URL") or "").strip():
        env["IFUND_BASE_URL"] = "http://127.0.0.1:8003"
    return env


def _ifund_registry_name(raw_name: str) -> str:
    """MCP 原名 → TOOL_REGISTRY 名。

    fund_* → ifund_*（避开现有 fund_nav）；已带 ifund_ 不再叠前缀；
    其余（如 trade_calendar）加 ifund_。
    """

    name = str(raw_name or "").strip()
    if not name:
        return ""
    if name.startswith(IFUND_MCP_PREFIX):
        return name
    if name.startswith("fund_"):
        return f"{IFUND_MCP_PREFIX}{name[len('fund_'):]}"
    return f"{IFUND_MCP_PREFIX}{name}"


def _ifund_normalize_args(args: dict | None) -> dict:
    """透传参数；兼容 Tushare 风格 ts_code / symbol → iFund 的 code。"""

    payload = {
        k: v
        for k, v in (args or {}).items()
        if k and not str(k).startswith("_")
    }
    if not str(payload.get("code") or "").strip():
        raw = str(payload.get("ts_code") or payload.get("symbol") or "").strip()
        if raw:
            payload["code"] = raw.split(".")[0]
    return payload


def _schedule_ifund_mcp() -> None:
    """保留非阻塞兼容入口；MCP 启动必须由显式 await 的注册路径完成。

    仅凭 ``get_running_loop`` 无法判断 loop 是 uvicorn 主 loop 还是即将
    结束的 ``asyncio.run`` 临时 loop。这里 fire-and-forget spawn 会在
    subprocess transport 初始化中途被 loop shutdown 取消，因此不再启动
    无 owner 的后台任务。lifespan 和 run_agent 都会显式 await 注册。
    """

    global _ifund_mcp_scheduled, _ifund_mcp_task
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    with _IFUND_MCP_STATE_LOCK:
        scheduled = _ifund_mcp_task
        if scheduled is None or scheduled.done():
            _ifund_mcp_task = None
            _ifund_mcp_scheduled = False


async def _ifund_mcp_read_loop(proc: asyncio.subprocess.Process) -> None:
    global _ifund_mcp_ready

    owner = asyncio.get_running_loop()
    assert proc.stdout is not None
    try:
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            if _ifund_mcp_owner_loop is not owner or _ifund_mcp_proc is not proc:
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
            fut = _ifund_mcp_pending.pop(msg_id, None)
            if fut is None or fut.done():
                continue
            if "error" in msg:
                fut.set_result({"error": msg.get("error")})
            else:
                fut.set_result(msg.get("result"))
    except asyncio.CancelledError:
        if _ifund_mcp_owner_loop is owner and _ifund_mcp_proc is proc:
            # asyncio.run 会在关 loop 前取消 reader；此时仍可在 owner 上
            # 完整关闭 transport/process，避免把半死资源留给下一个 loop。
            await _shutdown_ifund_mcp_resources(owner)
        raise
    except Exception:
        logger.debug("ifund MCP reader stopped", exc_info=True)
    finally:
        if _ifund_mcp_owner_loop is owner and _ifund_mcp_proc is proc:
            _ifund_mcp_ready = False
            for fut in list(_ifund_mcp_pending.values()):
                if not fut.done():
                    fut.set_result({"error": {"message": "iFund 数据通道已关闭"}})
            _ifund_mcp_pending.clear()


async def _ifund_mcp_drain_stderr(proc: asyncio.subprocess.Process) -> None:
    if proc.stderr is None:
        return
    try:
        while True:
            line = await proc.stderr.readline()
            if not line:
                break
            logger.debug(
                "ifund-mcp: %s",
                line.decode("utf-8", errors="replace").rstrip(),
            )
    except Exception:
        return


def _ifund_mcp_timeout_error(method: str, timeout_sec: float) -> dict:
    return {
        "error": {
            "code": "mcp_rpc_timeout",
            "message": f"iFund 数据调用超时: {method}",
            "method": method,
            "timeout_sec": timeout_sec,
        }
    }


async def _ifund_mcp_rpc_on_owner(
    owner: asyncio.AbstractEventLoop,
    method: str,
    params: dict | None = None,
) -> Any:
    global _ifund_mcp_next_id

    timeout_sec = (
        _IFUND_MCP_HANDSHAKE_TIMEOUT_SEC
        if method in {"initialize", "tools/list"}
        else _IFUND_MCP_CALL_TIMEOUT_SEC
    )
    timeout_sec = max(0.01, float(timeout_sec))
    timeout_error = _ifund_mcp_timeout_error(method, timeout_sec)
    if asyncio.get_running_loop() is not owner or _ifund_mcp_owner_loop is not owner:
        return _IFUND_MCP_RETRY
    proc = _ifund_mcp_proc
    if proc is None or proc.stdin is None or proc.returncode is not None:
        return {"error": {"message": "iFund 数据暂不可用（MCP 未就绪）"}}
    msg_id: int | None = None
    fut: asyncio.Future | None = None
    try:
        async with asyncio.timeout(timeout_sec):
            async with _IFUND_MCP_RPC_LOCK:
                if (
                    _ifund_mcp_owner_loop is not owner
                    or _ifund_mcp_proc is not proc
                    or proc.returncode is not None
                ):
                    return {
                        "error": {
                            "message": "iFund 数据暂不可用（MCP 未就绪）"
                        }
                    }
                loop = asyncio.get_running_loop()
                fut = loop.create_future()
                _ifund_mcp_next_id += 1
                msg_id = _ifund_mcp_next_id
                _ifund_mcp_pending[msg_id] = fut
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
        return {"error": {"message": f"iFund 数据调用失败: {exc}"}}
    finally:
        if msg_id is not None:
            _ifund_mcp_pending.pop(msg_id, None)
        if fut is not None and not fut.done():
            fut.cancel()


async def _ifund_mcp_rpc(
    method: str,
    params: dict | None = None,
) -> Any:
    """在 owner loop 执行 RPC；跨 loop 调用只等待线程安全的代理 Future。"""

    unavailable = {"error": {"message": "iFund 数据暂不可用（MCP 未就绪）"}}
    timeout_sec = (
        _IFUND_MCP_HANDSHAKE_TIMEOUT_SEC
        if method in {"initialize", "tools/list"}
        else _IFUND_MCP_CALL_TIMEOUT_SEC
    )
    timeout_sec = max(0.01, float(timeout_sec))
    for _attempt in range(3):
        current = asyncio.get_running_loop()
        detached = None
        with _IFUND_MCP_STATE_LOCK:
            owner = _ifund_mcp_owner_loop
            if owner is not None and not _ifund_mcp_loop_running(owner):
                detached = _ifund_mcp_detach_locked(None)
                owner = None
        if detached is not None:
            await _ifund_mcp_dispose_detached(detached)
        if owner is None:
            return unavailable
        if owner is current:
            result = await _ifund_mcp_rpc_on_owner(owner, method, params)
        else:
            try:
                result = await _ifund_mcp_on_owner(
                    owner,
                    lambda: _ifund_mcp_rpc_on_owner(owner, method, params),
                    timeout_sec=timeout_sec + 0.5,
                )
            except asyncio.TimeoutError:
                return _ifund_mcp_timeout_error(method, timeout_sec)
        if result is not _IFUND_MCP_RETRY:
            return result
    return unavailable


def _make_ifund_handler(mcp_name: str) -> Callable[[dict], Awaitable[str]]:
    async def _handler(args: dict) -> str:
        role = str(args.get("_agent_role") or "").strip().lower()
        if mcp_name == "fund_ai_analyze" and role in {
            "automation_child",
            "executor",
        }:
            return compact_json(
                {
                    "ok": False,
                    "error": "ifund_non_readonly_automation_denied",
                    "status": 403,
                    "message": _IFUND_MUTATING_HINT,
                }
            )
        ready = await register_ifund_mcp()
        if not ready:
            return json.dumps(
                {"error": "iFund 数据暂不可用（MCP 未就绪），请稍后重试。"},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        result = await _ifund_mcp_rpc(
            "tools/call",
            {"name": mcp_name, "arguments": _ifund_normalize_args(args)},
        )
        return _mcp_tool_text(result)

    return _handler


async def _shutdown_ifund_mcp_resources(
    owner: asyncio.AbstractEventLoop,
) -> None:
    """仅在 owner loop 内释放实际 asyncio/stdio 资源。"""

    global _ifund_mcp_proc, _ifund_mcp_reader, _ifund_mcp_stderr
    global _ifund_mcp_ready, _ifund_mcp_next_id

    if _ifund_mcp_owner_loop is not owner:
        return
    if asyncio.get_running_loop() is not owner:
        raise RuntimeError("ifund MCP resources must close on their owner loop")
    proc = _ifund_mcp_proc
    reader = _ifund_mcp_reader
    stderr = _ifund_mcp_stderr
    _ifund_mcp_proc = None
    _ifund_mcp_reader = None
    _ifund_mcp_stderr = None
    _ifund_mcp_ready = False
    _ifund_mcp_next_id = 0
    _ifund_mcp_remove_registry_tools()
    for fut in list(_ifund_mcp_pending.values()):
        if not fut.done():
            fut.set_result({"error": {"message": "iFund 数据通道已关闭"}})
    _ifund_mcp_pending.clear()
    current = asyncio.current_task()
    for task in (reader, stderr):
        if task is not None and task is not current and not task.done():
            task.cancel()
            done, _pending = await asyncio.wait(
                (task,),
                timeout=_IFUND_MCP_SHUTDOWN_CANCEL_TIMEOUT_SEC,
            )
            if not done:
                logger.warning("ifund MCP I/O task cancellation timed out")
            else:
                try:
                    task.result()
                except (asyncio.CancelledError, Exception):
                    pass
    await _shutdown_stdio_proc(proc)


async def _shutdown_ifund_mcp_on_owner(
    owner: asyncio.AbstractEventLoop,
) -> Any:
    global _ifund_mcp_owner_loop, _ifund_mcp_task
    global _ifund_mcp_scheduled, _ifund_mcp_shutdown_requested

    if asyncio.get_running_loop() is not owner or _ifund_mcp_owner_loop is not owner:
        return _IFUND_MCP_RETRY
    lock = _IFUND_MCP_LOCK
    acquired = False
    try:
        try:
            await asyncio.wait_for(
                lock.acquire(),
                timeout=_IFUND_MCP_SHUTDOWN_LOCK_TIMEOUT_SEC,
            )
            acquired = True
        except asyncio.TimeoutError:
            logger.warning("ifund MCP shutdown preempting stuck registration")
        if _ifund_mcp_owner_loop is not owner:
            return _IFUND_MCP_RETRY
        await _shutdown_ifund_mcp_resources(owner)
        with _IFUND_MCP_STATE_LOCK:
            if _ifund_mcp_owner_loop is owner:
                _ifund_mcp_owner_loop = None
                _ifund_mcp_task = None
                _ifund_mcp_scheduled = False
                _ifund_mcp_shutdown_requested = False
        return True
    finally:
        if acquired:
            lock.release()


async def _ifund_mcp_cancel_scheduled_task() -> None:
    global _ifund_mcp_shutdown_requested

    current = asyncio.current_task()
    with _IFUND_MCP_STATE_LOCK:
        task = _ifund_mcp_task
        if _ifund_mcp_owner_loop is not None:
            _ifund_mcp_shutdown_requested = True
    if task is None or task is current or task.done():
        return
    task_loop = task.get_loop()
    if task_loop is asyncio.get_running_loop():
        task.cancel()
        try:
            await asyncio.wait_for(
                asyncio.shield(task),
                timeout=_IFUND_MCP_SHUTDOWN_CANCEL_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            logger.warning("ifund MCP register cancellation timed out")
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
    elif _ifund_mcp_loop_running(task_loop):
        try:
            task_loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:
            logger.debug("scheduled ifund MCP task loop already closed")


async def shutdown_ifund_mcp() -> None:
    """关闭 iFund stdio 子进程；跨 loop 时在实际 owner 上完成清理。"""

    await _ifund_mcp_cancel_scheduled_task()
    for _attempt in range(3):
        current = asyncio.get_running_loop()
        detached = None
        with _IFUND_MCP_STATE_LOCK:
            owner = _ifund_mcp_owner_loop
            if owner is None or not _ifund_mcp_loop_running(owner):
                detached = _ifund_mcp_detach_locked(None)
                owner = None
        if detached is not None:
            await _ifund_mcp_dispose_detached(detached)
            return
        assert owner is not None
        if owner is current:
            result = await _shutdown_ifund_mcp_on_owner(owner)
        else:
            try:
                result = await _ifund_mcp_on_owner(
                    owner,
                    lambda: _shutdown_ifund_mcp_on_owner(owner),
                    timeout_sec=_IFUND_MCP_SHUTDOWN_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError:
                logger.warning("ifund MCP cross-loop shutdown timed out")
                return
        if result is not _IFUND_MCP_RETRY:
            return


async def _shutdown_ifund_mcp_if_owned() -> bool:
    """只清理当前 loop 自己创建的桥；临时 loop 不得关闭主 loop MCP。"""

    current = asyncio.get_running_loop()
    with _IFUND_MCP_STATE_LOCK:
        if _ifund_mcp_owner_loop is not current:
            return False
    await _ifund_mcp_cancel_scheduled_task()
    result = await _shutdown_ifund_mcp_on_owner(current)
    return result is True


def _ifund_mcp_healthy_on_owner(
    owner: asyncio.AbstractEventLoop,
) -> bool:
    proc = _ifund_mcp_proc
    reader = _ifund_mcp_reader
    return bool(
        _ifund_mcp_owner_loop is owner
        and _ifund_mcp_ready
        and proc is not None
        and proc.returncode is None
        and reader is not None
        and not reader.done()
        and _ifund_mcp_names
        and all(
            TOOL_REGISTRY.get(name) is _ifund_mcp_registry_entries.get(name)
            for name in _ifund_mcp_names
        )
    )


async def _register_ifund_mcp_on_owner(
    owner: asyncio.AbstractEventLoop,
) -> Any:
    """在 owner loop 拉起并注册 MCP。"""

    global _ifund_mcp_proc, _ifund_mcp_reader, _ifund_mcp_stderr
    global _ifund_mcp_ready
    global _ifund_mcp_scheduled, _ifund_mcp_task
    if asyncio.get_running_loop() is not owner or _ifund_mcp_owner_loop is not owner:
        return _IFUND_MCP_RETRY
    lock = _IFUND_MCP_LOCK
    try:
        await asyncio.wait_for(
            lock.acquire(),
            timeout=_IFUND_MCP_REGISTER_TIMEOUT_SEC,
        )
    except asyncio.TimeoutError:
        logger.warning("ifund MCP register lock timed out")
        return False
    registration_task = asyncio.current_task()
    with _IFUND_MCP_STATE_LOCK:
        if _ifund_mcp_owner_loop is not owner:
            lock.release()
            return _IFUND_MCP_RETRY
        if _ifund_mcp_shutdown_requested:
            lock.release()
            return False
        _ifund_mcp_task = registration_task
        _ifund_mcp_scheduled = True
    try:
        if _ifund_mcp_owner_loop is not owner:
            return _IFUND_MCP_RETRY
        try:
            if _ifund_mcp_healthy_on_owner(owner):
                return True
            await _shutdown_ifund_mcp_resources(owner)

            script = _ifund_mcp_script()
            if not script.is_file():
                logger.warning("ifund MCP script missing: %s", script)
                return False
            spawned = await asyncio.wait_for(
                asyncio.create_subprocess_exec(
                    _ifund_mcp_node(),
                    str(script),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(config.SERVICE_DIR),
                    env=_ifund_mcp_env(),
                ),
                timeout=_IFUND_MCP_SPAWN_TIMEOUT_SEC,
            )
            if _ifund_mcp_owner_loop is not owner:
                await _shutdown_stdio_proc(spawned)
                return _IFUND_MCP_RETRY
            if _ifund_mcp_shutdown_requested:
                await _shutdown_stdio_proc(spawned)
                return False
            _ifund_mcp_proc = spawned
            _ifund_mcp_reader = asyncio.create_task(_ifund_mcp_read_loop(spawned))
            _ifund_mcp_stderr = asyncio.create_task(
                _ifund_mcp_drain_stderr(spawned)
            )
            init = await _ifund_mcp_rpc_on_owner(
                owner,
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "myfund-agent", "version": "0.1"},
                },
            )
            if not isinstance(init, dict) or init.get("error"):
                logger.warning("ifund MCP initialize failed: %s", init)
                await _shutdown_ifund_mcp_resources(owner)
                return False
            if _ifund_mcp_shutdown_requested:
                await _shutdown_ifund_mcp_resources(owner)
                return False
            listed = await _ifund_mcp_rpc_on_owner(owner, "tools/list", {})
            tools = listed.get("tools") if isinstance(listed, dict) else None
            if not isinstance(tools, list) or not tools:
                logger.warning("ifund MCP tools/list empty: %s", listed)
                await _shutdown_ifund_mcp_resources(owner)
                return False
            for tool in tools:
                if not isinstance(tool, dict):
                    continue
                raw_name = str(tool.get("name") or "").strip()
                if not raw_name:
                    continue
                name = _ifund_registry_name(raw_name)
                if not name:
                    continue
                if name in TOOL_REGISTRY and name not in _ifund_mcp_names:
                    logger.warning(
                        "ifund MCP skip name conflict (keep existing): %s <- %s",
                        name,
                        raw_name,
                    )
                    continue
                desc = str(tool.get("description") or "").strip()
                if raw_name == "fund_ai_analyze" and _IFUND_MUTATING_HINT not in desc:
                    desc = (
                        f"{_IFUND_MUTATING_HINT}。{desc}"
                        if desc
                        else _IFUND_MUTATING_HINT
                    )
                elif _IFUND_DESC_HINT not in desc:
                    desc = f"{_IFUND_DESC_HINT}。{desc}" if desc else _IFUND_DESC_HINT
                _reg(
                    name,
                    desc,
                    _mcp_schema_for_llm(tool.get("inputSchema")),
                    _make_ifund_handler(raw_name),
                    "🏦",
                    access="write" if raw_name == "fund_ai_analyze" else "read",
                    external=True,
                    credential_scope="ifund",
                )
                if name not in _ifund_mcp_names:
                    _ifund_mcp_names.append(name)
                _ifund_mcp_registry_entries[name] = TOOL_REGISTRY[name]
            _ifund_mcp_ready = bool(_ifund_mcp_names)
            if not _ifund_mcp_ready:
                await _shutdown_ifund_mcp_resources(owner)
            return _ifund_mcp_ready
        except asyncio.CancelledError:
            await _shutdown_ifund_mcp_resources(owner)
            if _ifund_mcp_shutdown_requested:
                return False
            raise
        except Exception:
            logger.exception("ifund MCP register failed")
            await _shutdown_ifund_mcp_resources(owner)
            return False
    finally:
        with _IFUND_MCP_STATE_LOCK:
            if _ifund_mcp_task is registration_task:
                _ifund_mcp_task = None
                _ifund_mcp_scheduled = False
        lock.release()


async def register_ifund_mcp() -> bool:
    """注册 MCP；健康 owner 可跨 event loop 安全复用。"""

    for _attempt in range(3):
        current = asyncio.get_running_loop()
        owner, detached = _ifund_mcp_claim(current)
        if detached is not None:
            await _ifund_mcp_dispose_detached(detached)
        if owner is current:
            result = await _register_ifund_mcp_on_owner(owner)
        else:
            try:
                result = await _ifund_mcp_on_owner(
                    owner,
                    lambda: _register_ifund_mcp_on_owner(owner),
                    timeout_sec=_IFUND_MCP_REGISTER_TIMEOUT_SEC,
                )
            except asyncio.TimeoutError:
                logger.warning("ifund MCP cross-loop register timed out")
                return False
        if result is not _IFUND_MCP_RETRY:
            return bool(result)
    logger.warning("ifund MCP owner loop changed repeatedly during register")
    return False
