#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qieman API 路由：/api/v1/qieman/* — 盈米 MCP 工具代理端点。

设计（通用端点，一个端点覆盖全部工具）：
    GET  /api/v1/qieman/tools                  工具清单（含参数 schema）
    GET  /api/v1/qieman/tools/{tool_name}      单个工具 schema
    POST /api/v1/qieman/tools/{tool_name}      调用工具（body 传参数）
    GET  /api/v1/qieman/health                 连通性检查

调用示例：
    POST /api/v1/qieman/tools/SearchFunds
    {"keyword": "沪深300", "size": 5}

错误约定：qieman 不可达 / JSON-RPC 错误 → 502 qieman_call_failed；
未知工具 → 404 tool_not_found；参数由 qieman 侧校验，错误透传。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from clients.qieman_mcp import QiemanMCPError, get_client
from core._error_utils import safe_error

router = APIRouter(prefix="/api/v1/qieman", tags=["qieman"])


@router.get("/tools")
def api_qieman_tools():
    """列出所有可用工具（名称 + 描述 + 参数 schema）。"""
    try:
        tools = get_client().list_tools()
    except QiemanMCPError as exc:
        return safe_error("qieman_call_failed", exc, status=502)
    return {
        "success": True,
        "source": "qieman-mcp",
        "count": len(tools),
        "tools": tools,
    }


@router.get("/tools/{tool_name}")
def api_qieman_tool_schema(tool_name: str):
    """单个工具的 schema。"""
    try:
        tool = get_client().get_tool(tool_name)
    except QiemanMCPError as exc:
        return safe_error("qieman_call_failed", exc, status=502)
    if tool is None:
        return JSONResponse(status_code=404, content={
            "error": "tool_not_found",
            "tool_name": tool_name,
        })
    return {"success": True, "source": "qieman-mcp", "tool": tool}


@router.post("/tools/{tool_name}")
async def api_qieman_call_tool(tool_name: str, request: Request):
    """调用工具。请求体为工具参数对象（平铺字段）。"""
    try:
        args: dict[str, Any] = await request.json()
    except Exception:  # noqa: BLE001 — 非 JSON body 按空参数处理
        args = {}
    if not isinstance(args, dict):
        return safe_error("invalid_args", "request body must be a JSON object", status=400)
    try:
        data = get_client().call_tool(tool_name, args)
    except QiemanMCPError as exc:
        if "unknown tool" in str(exc):
            return JSONResponse(status_code=404, content={
                "error": "tool_not_found",
                "tool_name": tool_name,
            })
        return safe_error("qieman_call_failed", exc, status=502)
    return {"success": True, "source": "qieman-mcp", "tool": tool_name, "data": data}


@router.get("/health")
def api_qieman_health():
    """连通性检查：会真实拉取一次工具列表（带缓存）。"""
    try:
        info = get_client().health()
    except QiemanMCPError as exc:
        return safe_error("qieman_unreachable", exc, status=502)
    return {"success": True, **info}
