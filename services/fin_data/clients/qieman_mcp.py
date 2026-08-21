#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""qieman_mcp — 盈米 MCP（stargate.yingmi.com）JSON-RPC 客户端封装。

将盈米基金/策略分析 MCP（约 69 个工具：SearchFunds、GetFundDiagnosis、
GetFundsBackTest、MonteCarloSimulate、AnalyzePortfolioRisk 等）暴露为
fin-data 的 HTTP 端点（见 routes/qieman_routes.py）。

关键事实（实测验证，2026-08）：
1. 服务器是**无状态** MCP：不需要 mcp-session-id，每次直接 POST 一个
   JSON-RPC 请求即可（initialize / tools/list / tools/call 都接受）。
2. 服务器响应慢（1–2s）且偶发重置连接（fetch failed）。因此本客户端：
   - 复用 httpx.Client 连接池（keep-alive）
   - 对网络异常 / 5xx 重试 2 次（指数退避 0.5s / 1.5s）
   - tools 列表带 TTL 缓存（默认 5 分钟）
3. 协议版本：服务器接受任意 protocolVersion，按 2025-03-26 协商即可。

环境变量：
    QIEMAN_MCP_URL       默认 https://stargate.yingmi.com/mcp/v2
    QIEMAN_API_KEY       必填，x-api-key 请求头
    QIEMAN_TIMEOUT_SEC   单次请求超时，默认 20
    QIEMAN_RETRY         失败重试次数，默认 2
    QIEMAN_TOOLS_TTL_SEC tools 列表缓存 TTL，默认 300
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any

import httpx

log = logging.getLogger("fin-data.qieman")

MCP_URL = os.environ.get("QIEMAN_MCP_URL", "https://stargate.yingmi.com/mcp/v2")
API_KEY = os.environ.get("QIEMAN_API_KEY", "")
TIMEOUT_SEC = float(os.environ.get("QIEMAN_TIMEOUT_SEC", "20"))
RETRY = int(os.environ.get("QIEMAN_RETRY", "2"))
TOOLS_TTL_SEC = float(os.environ.get("QIEMAN_TOOLS_TTL_SEC", "300"))

_PROTOCOL_VERSION = "2025-03-26"

_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


class QiemanMCPError(Exception):
    """qieman MCP 调用失败（网络 / JSON-RPC 错误 / 工具返回 isError）。"""


class QiemanMCPClient:
    """无状态 MCP JSON-RPC 客户端，线程安全（缓存锁 + httpx 连接池）。"""

    def __init__(self) -> None:
        self._http = httpx.Client(
            base_url=MCP_URL,
            headers=_HEADERS,
            timeout=TIMEOUT_SEC,
            follow_redirects=True,
        )
        self._lock = threading.Lock()
        self._tools_cache: list[dict[str, Any]] | None = None
        self._tools_fetched_at = 0.0

    # ── 底层 JSON-RPC ──
    def _post(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if not API_KEY:
            raise QiemanMCPError("QIEMAN_API_KEY not configured")
        body = {
            "jsonrpc": "2.0",
            "id": int(time.time() * 1000) % 10_000_000,
            "method": method,
            "params": params,
        }
        headers = {"x-api-key": API_KEY}
        last_err: Exception | None = None
        for attempt in range(RETRY + 1):
            if attempt > 0:
                time.sleep(0.5 * (2 ** (attempt - 1)))
            try:
                resp = self._http.post(MCP_URL, json=body, headers=headers)
            except Exception as exc:  # noqa: BLE001 — 网络层异常统一重试
                last_err = exc
                log.warning("[qieman] %s attempt %d network error: %s", method, attempt + 1, exc)
                continue
            if resp.status_code >= 500 and attempt < RETRY:
                last_err = QiemanMCPError(f"http {resp.status_code}")
                log.warning("[qieman] %s attempt %d http %s", method, attempt + 1, resp.status_code)
                continue
            if resp.status_code >= 400:
                raise QiemanMCPError(f"http {resp.status_code}: {resp.text[:200]}")
            try:
                payload = resp.json()
            except json.JSONDecodeError as exc:
                raise QiemanMCPError(f"invalid json response: {resp.text[:200]}") from exc
            if "error" in payload:
                err = payload["error"]
                raise QiemanMCPError(f"jsonrpc error: {err}")
            return payload.get("result") or {}
        raise QiemanMCPError(f"request failed after {RETRY + 1} attempts: {last_err}")

    # ── 工具列表（带 TTL 缓存）──
    def list_tools(self, force: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            if (
                not force
                and self._tools_cache is not None
                and time.time() - self._tools_fetched_at < TOOLS_TTL_SEC
            ):
                return self._tools_cache
        result = self._post("tools/list", {})
        tools = result.get("tools") or []
        with self._lock:
            self._tools_cache = tools
            self._tools_fetched_at = time.time()
        return tools

    def get_tool(self, name: str) -> dict[str, Any] | None:
        for t in self.list_tools():
            if t.get("name") == name:
                return t
        return None

    # ── 调用工具 ──
    def call_tool(self, name: str, args: dict[str, Any]) -> Any:
        if self.get_tool(name) is None:
            raise QiemanMCPError(f"unknown tool: {name}")
        result = self._post("tools/call", {"name": name, "arguments": args or {}})
        if result.get("isError"):
            texts = _extract_text(result.get("content") or [])
            raise QiemanMCPError(f"tool {name} returned error: {texts}")
        return _parse_content(result.get("content") or [])

    def health(self) -> dict[str, Any]:
        t0 = time.time()
        tools = self.list_tools()
        return {
            "ok": True,
            "tools_count": len(tools),
            "latency_ms": int((time.time() - t0) * 1000),
            "url": MCP_URL,
        }


def _extract_text(content: list[dict[str, Any]]) -> str:
    parts = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            parts.append(str(item.get("text", "")))
    return "\n".join(parts)


def _parse_content(content: list[dict[str, Any]]) -> Any:
    """text 内容尝试解析为 JSON；解析失败时返回原始文本。"""
    text = _extract_text(content)
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


# 模块级单例（fastapi 进程内复用连接池与缓存）
_client: QiemanMCPClient | None = None


def get_client() -> QiemanMCPClient:
    global _client
    if _client is None:
        _client = QiemanMCPClient()
    return _client
