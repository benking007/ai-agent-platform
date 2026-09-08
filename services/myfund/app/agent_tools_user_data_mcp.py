# -*- coding: utf-8 -*-
"""用户自选数据 MCP 桥（stdio JSON-RPC，失败不影响其它工具）。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import config
from .agent_tool_helpers import (
    _await_optional_task,
    _mcp_schema_for_llm,
    _mcp_tool_text,
    _shutdown_stdio_proc,
)
from .agent_tool_registry import TOOL_REGISTRY, _reg

logger = logging.getLogger(f"{__package__}.agent_tools")
USER_DATA_MCP_PREFIX = ""  # 保持 MCP 原名 watchlist_*；需要隔离时可改成 "user_"

_USER_DATA_MCP_LOCK = asyncio.Lock()
_USER_DATA_MCP_RPC_LOCK = asyncio.Lock()
_user_data_mcp_proc: asyncio.subprocess.Process | None = None
_user_data_mcp_reader: asyncio.Task | None = None
_user_data_mcp_stderr: asyncio.Task | None = None
_user_data_mcp_pending: dict[int, asyncio.Future] = {}
_user_data_mcp_next_id = 0
_user_data_mcp_names: list[str] = []
_user_data_mcp_ready = False
_user_data_mcp_scheduled = False
_user_data_mcp_task: asyncio.Task | None = None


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
    """不阻塞：若已有事件循环则后台注册；import 期无循环则跳过。"""

    global _user_data_mcp_scheduled, _user_data_mcp_task
    if _user_data_mcp_ready or _user_data_mcp_scheduled:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _user_data_mcp_scheduled = True
    _user_data_mcp_task = loop.create_task(register_user_data_mcp())


async def _user_data_mcp_read_loop(proc: asyncio.subprocess.Process) -> None:
    assert proc.stdout is not None
    try:
        while True:
            line = await proc.stdout.readline()
            if not line:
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
    except Exception:
        logger.debug("user-data MCP reader stopped", exc_info=True)
    finally:
        for fut in list(_user_data_mcp_pending.values()):
            if not fut.done():
                fut.set_result({"error": {"message": "用户自选数据通道已关闭"}})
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


async def _user_data_mcp_rpc(
    method: str,
    params: dict | None = None,
) -> Any:
    global _user_data_mcp_next_id
    proc = _user_data_mcp_proc
    if proc is None or proc.stdin is None or proc.returncode is not None:
        return {"error": {"message": "用户自选数据暂不可用（MCP 未就绪）"}}
    async with _USER_DATA_MCP_RPC_LOCK:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        _user_data_mcp_next_id += 1
        msg_id = _user_data_mcp_next_id
        _user_data_mcp_pending[msg_id] = fut
        payload = {
            "jsonrpc": "2.0",
            "id": msg_id,
            "method": method,
            "params": params or {},
        }
        try:
            proc.stdin.write(
                (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            )
            await proc.stdin.drain()
            return await fut
        except asyncio.CancelledError:
            _user_data_mcp_pending.pop(msg_id, None)
            raise
        except Exception as exc:  # noqa: BLE001
            _user_data_mcp_pending.pop(msg_id, None)
            return {"error": {"message": f"用户自选数据调用失败: {exc}"}}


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


async def shutdown_user_data_mcp() -> None:
    """关闭 stdio 子进程；测试可重复调用。失败静默。"""

    global _user_data_mcp_proc, _user_data_mcp_reader, _user_data_mcp_stderr
    global _user_data_mcp_ready, _user_data_mcp_scheduled, _user_data_mcp_next_id
    global _user_data_mcp_task
    sched = _user_data_mcp_task
    _user_data_mcp_task = None
    await _await_optional_task(sched)
    proc = _user_data_mcp_proc
    _user_data_mcp_proc = None
    _user_data_mcp_ready = False
    _user_data_mcp_scheduled = False
    _user_data_mcp_next_id = 0
    for name in _user_data_mcp_names:
        TOOL_REGISTRY.pop(name, None)
    _user_data_mcp_names.clear()
    for fut in list(_user_data_mcp_pending.values()):
        if not fut.done():
            fut.set_result({"error": {"message": "用户自选数据通道已关闭"}})
    _user_data_mcp_pending.clear()
    for task in (_user_data_mcp_reader, _user_data_mcp_stderr):
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
    _user_data_mcp_reader = None
    _user_data_mcp_stderr = None
    await _shutdown_stdio_proc(proc)


async def register_user_data_mcp(*, db_path: str | None = None) -> bool:
    """拉起 scripts/user_data_mcp.py，initialize → tools/list → 动态 _reg。

    进程内只 spawn 一次；失败返回 False，绝不影响其它工具。
    """

    global _user_data_mcp_proc, _user_data_mcp_reader, _user_data_mcp_stderr
    global _user_data_mcp_ready
    try:
        async with _USER_DATA_MCP_LOCK:
            proc = _user_data_mcp_proc
            if (
                _user_data_mcp_ready
                and proc is not None
                and proc.returncode is None
                and _user_data_mcp_names
            ):
                return True
            if proc is not None:
                await shutdown_user_data_mcp()

            script = _user_data_mcp_script()
            if not script.is_file():
                logger.warning("user-data MCP script missing: %s", script)
                return False
            spawned = await asyncio.create_subprocess_exec(
                _user_data_mcp_python(),
                str(script),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(config.SERVICE_DIR),
                env=_user_data_mcp_env(db_path),
            )
            _user_data_mcp_proc = spawned
            _user_data_mcp_reader = asyncio.create_task(
                _user_data_mcp_read_loop(spawned)
            )
            _user_data_mcp_stderr = asyncio.create_task(
                _user_data_mcp_drain_stderr(spawned)
            )
            init = await _user_data_mcp_rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "myfund-agent", "version": "0.1"},
                },
            )
            if not isinstance(init, dict) or init.get("error"):
                logger.warning("user-data MCP initialize failed: %s", init)
                await shutdown_user_data_mcp()
                return False
            listed = await _user_data_mcp_rpc("tools/list", {})
            tools = listed.get("tools") if isinstance(listed, dict) else None
            if not isinstance(tools, list) or not tools:
                logger.warning("user-data MCP tools/list empty: %s", listed)
                await shutdown_user_data_mcp()
                return False
            for tool in tools:
                if not isinstance(tool, dict):
                    continue
                raw_name = str(tool.get("name") or "").strip()
                if not raw_name:
                    continue
                name = f"{USER_DATA_MCP_PREFIX}{raw_name}"
                desc = str(tool.get("description") or "").strip()
                if "用户自选数据" not in desc:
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
            _user_data_mcp_ready = bool(_user_data_mcp_names)
            return _user_data_mcp_ready
    except Exception:
        logger.exception("user-data MCP register failed")
        try:
            await shutdown_user_data_mcp()
        except Exception:
            pass
        return False
