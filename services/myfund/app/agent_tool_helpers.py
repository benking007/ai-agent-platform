# -*- coding: utf-8 -*-
"""Agent 工具与 stdio MCP 桥共享的无状态 helpers。"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from .agent_tool_registry import _schema
from .facade_compat import resolve_facade_dependency

MAX_CHARS = 4000
_ORIGINAL_MAX_CHARS = MAX_CHARS
_logger = logging.getLogger(f"{__package__}.agent_tools")


def _agent_tools_max_chars() -> int:
    """Honor legacy patches of ``app.agent_tools.MAX_CHARS``."""

    return resolve_facade_dependency(
        f"{__package__}.agent_tools",
        "MAX_CHARS",
        MAX_CHARS,
        _ORIGINAL_MAX_CHARS,
    )


def _round_nums(obj: Any) -> Any:
    if isinstance(obj, bool) or obj is None:
        return obj
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            return None
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: _round_nums(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_round_nums(v) for v in obj]
    return obj


_ORIGINAL_ROUND_NUMS = _round_nums


def _trim_lists(obj: Any, max_rows: int) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(v, list) and len(v) > max_rows:
                out[k] = [_trim_lists(x, max_rows) for x in v[:max_rows]]
                out[f"_{k}_omitted"] = len(v) - max_rows
            else:
                out[k] = _trim_lists(v, max_rows)
        return out
    if isinstance(obj, list) and len(obj) > max_rows:
        return [_trim_lists(x, max_rows) for x in obj[:max_rows]]
    return obj


_ORIGINAL_TRIM_LISTS = _trim_lists


def compact_json(obj: Any, *, max_rows: int = 24) -> str:
    """压缩 JSON 文本：数值截断、列表封顶、总长 ≤ 4000。"""

    trim_lists = resolve_facade_dependency(
        f"{__package__}.agent_tools",
        "_trim_lists",
        _trim_lists,
        _ORIGINAL_TRIM_LISTS,
    )
    round_nums = resolve_facade_dependency(
        f"{__package__}.agent_tools",
        "_round_nums",
        _round_nums,
        _ORIGINAL_ROUND_NUMS,
    )
    payload = round_nums(trim_lists(obj, max_rows))
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    max_chars = _agent_tools_max_chars()
    if len(text) <= max_chars:
        return text
    note = f"…(已截断，原长{len(text)})"
    return text[: max_chars - len(note)] + note


async def _await_optional_task(task: asyncio.Task | None) -> None:
    """等待后台 register 结束；若当前协程就是该 task 则跳过，避免自等死锁。"""

    if task is None or task.done():
        return
    if task is asyncio.current_task():
        return
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=8)
    except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


async def _shutdown_stdio_proc(proc: asyncio.subprocess.Process | None) -> None:
    """terminate/kill 并 wait，避免 Event loop is closed 时残留子进程。"""

    if proc is None:
        return
    try:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
    except ProcessLookupError:
        pass
    except Exception:
        _logger.debug("MCP subprocess shutdown failed", exc_info=True)


def _mcp_schema_for_llm(input_schema: dict | None) -> dict:
    """对 LLM 隐藏 user_id（由会话 _user_id 注入，防止越权查询他人数据）。"""

    src = input_schema if isinstance(input_schema, dict) else {}
    props = dict(src.get("properties") or {})
    props.pop("user_id", None)
    required = [k for k in (src.get("required") or []) if k != "user_id"]
    return _schema(props, required or None)


def _mcp_tool_text(result: Any) -> str:
    if isinstance(result, dict):
        if "error" in result and "content" not in result:
            err = result.get("error")
            if isinstance(err, dict):
                return json.dumps(
                    {"error": err.get("message") or "MCP 调用失败"},
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            return json.dumps(
                {"error": str(err or "MCP 调用失败")},
                ensure_ascii=False,
                separators=(",", ":"),
            )
        content = result.get("content")
        if isinstance(content, list) and content:
            first = content[0]
            if isinstance(first, dict) and first.get("text") is not None:
                return str(first["text"])
        return compact_json(result, max_rows=40)
    return str(result or "")
