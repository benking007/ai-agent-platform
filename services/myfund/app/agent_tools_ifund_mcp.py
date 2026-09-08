# -*- coding: utf-8 -*-
"""iFund MCP 桥（stdio JSON-RPC，失败不影响其它工具）。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import config
from .agent_tool_helpers import (
    _await_optional_task,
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

_IFUND_MCP_LOCK = asyncio.Lock()
_IFUND_MCP_RPC_LOCK = asyncio.Lock()
_ifund_mcp_proc: asyncio.subprocess.Process | None = None
_ifund_mcp_reader: asyncio.Task | None = None
_ifund_mcp_stderr: asyncio.Task | None = None
_ifund_mcp_pending: dict[int, asyncio.Future] = {}
_ifund_mcp_next_id = 0
_ifund_mcp_names: list[str] = []
_ifund_mcp_ready = False
_ifund_mcp_scheduled = False
_ifund_mcp_task: asyncio.Task | None = None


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
    """不阻塞：若已有事件循环则后台注册；import 期无循环则跳过。"""

    global _ifund_mcp_scheduled, _ifund_mcp_task
    if _ifund_mcp_ready or _ifund_mcp_scheduled:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _ifund_mcp_scheduled = True
    _ifund_mcp_task = loop.create_task(register_ifund_mcp())


async def _ifund_mcp_read_loop(proc: asyncio.subprocess.Process) -> None:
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
            fut = _ifund_mcp_pending.pop(msg_id, None)
            if fut is None or fut.done():
                continue
            if "error" in msg:
                fut.set_result({"error": msg.get("error")})
            else:
                fut.set_result(msg.get("result"))
    except Exception:
        logger.debug("ifund MCP reader stopped", exc_info=True)
    finally:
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


async def _ifund_mcp_rpc(
    method: str,
    params: dict | None = None,
) -> Any:
    global _ifund_mcp_next_id
    proc = _ifund_mcp_proc
    if proc is None or proc.stdin is None or proc.returncode is not None:
        return {"error": {"message": "iFund 数据暂不可用（MCP 未就绪）"}}
    async with _IFUND_MCP_RPC_LOCK:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        _ifund_mcp_next_id += 1
        msg_id = _ifund_mcp_next_id
        _ifund_mcp_pending[msg_id] = fut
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
            _ifund_mcp_pending.pop(msg_id, None)
            raise
        except Exception as exc:  # noqa: BLE001
            _ifund_mcp_pending.pop(msg_id, None)
            return {"error": {"message": f"iFund 数据调用失败: {exc}"}}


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


async def shutdown_ifund_mcp() -> None:
    """关闭 iFund stdio 子进程；测试可重复调用。失败静默。"""

    global _ifund_mcp_proc, _ifund_mcp_reader, _ifund_mcp_stderr
    global _ifund_mcp_ready, _ifund_mcp_scheduled, _ifund_mcp_next_id
    global _ifund_mcp_task
    sched = _ifund_mcp_task
    _ifund_mcp_task = None
    await _await_optional_task(sched)
    proc = _ifund_mcp_proc
    _ifund_mcp_proc = None
    _ifund_mcp_ready = False
    _ifund_mcp_scheduled = False
    _ifund_mcp_next_id = 0
    for name in _ifund_mcp_names:
        TOOL_REGISTRY.pop(name, None)
    _ifund_mcp_names.clear()
    for fut in list(_ifund_mcp_pending.values()):
        if not fut.done():
            fut.set_result({"error": {"message": "iFund 数据通道已关闭"}})
    _ifund_mcp_pending.clear()
    for task in (_ifund_mcp_reader, _ifund_mcp_stderr):
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
    _ifund_mcp_reader = None
    _ifund_mcp_stderr = None
    await _shutdown_stdio_proc(proc)


async def register_ifund_mcp() -> bool:
    """拉起 scripts/ifund_mcp.mjs，initialize → tools/list → 动态 _reg。

    工具名统一加 ifund_ 前缀，绝不覆盖已有工具。进程内只 spawn 一次；
    失败返回 False，绝不影响其它工具。
    """

    global _ifund_mcp_proc, _ifund_mcp_reader, _ifund_mcp_stderr
    global _ifund_mcp_ready
    try:
        async with _IFUND_MCP_LOCK:
            proc = _ifund_mcp_proc
            if (
                _ifund_mcp_ready
                and proc is not None
                and proc.returncode is None
                and _ifund_mcp_names
            ):
                return True
            if proc is not None:
                await shutdown_ifund_mcp()

            script = _ifund_mcp_script()
            if not script.is_file():
                logger.warning("ifund MCP script missing: %s", script)
                return False
            spawned = await asyncio.create_subprocess_exec(
                _ifund_mcp_node(),
                str(script),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(config.SERVICE_DIR),
                env=_ifund_mcp_env(),
            )
            _ifund_mcp_proc = spawned
            _ifund_mcp_reader = asyncio.create_task(_ifund_mcp_read_loop(spawned))
            _ifund_mcp_stderr = asyncio.create_task(
                _ifund_mcp_drain_stderr(spawned)
            )
            init = await _ifund_mcp_rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "myfund-agent", "version": "0.1"},
                },
            )
            if not isinstance(init, dict) or init.get("error"):
                logger.warning("ifund MCP initialize failed: %s", init)
                await shutdown_ifund_mcp()
                return False
            listed = await _ifund_mcp_rpc("tools/list", {})
            tools = listed.get("tools") if isinstance(listed, dict) else None
            if not isinstance(tools, list) or not tools:
                logger.warning("ifund MCP tools/list empty: %s", listed)
                await shutdown_ifund_mcp()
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
            _ifund_mcp_ready = bool(_ifund_mcp_names)
            return _ifund_mcp_ready
    except Exception:
        logger.exception("ifund MCP register failed")
        try:
            await shutdown_ifund_mcp()
        except Exception:
            pass
        return False
