# -*- coding: utf-8 -*-
"""Streamable HTTP MCP client.

Tushare 官方地址以 2026-10-28 的文档为准
（https://tushare.pro/document/1?doc_id=463 ）::

    https://api.tushare.pro/mcp/token=<用户 token>

Token 只出现在出站 URL 上。本模块抛出的错误和 ``repr`` 都不含 URL 或 token。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

PROTOCOL_VERSION = "2025-03-26"
MCP_TIMEOUT_SEC = 20.0

Transport = Callable[
    [str, str, dict[str, str], bytes | None, float],
    tuple[int, dict[str, str], bytes],
]


class McpCallError(Exception):
    """已脱敏的 MCP 调用失败。"""


def official_mcp_url(endpoint: str, token: str) -> str:
    """把目录里的基址收成官方 path token 形式。"""

    base = (endpoint or "").strip().rstrip("/")
    if not base:
        raise McpCallError("连接器没有 HTTP 地址")
    marker = "/token="
    if marker in base:
        return base
    return f"{base}/token={token}"


def parse_mcp_body(content_type: str, raw: bytes) -> dict[str, Any] | None:
    """解析 JSON 或 SSE ``data:`` 帧。空 body 表示通知已接受。"""

    if not raw or not raw.strip():
        return None
    text = raw.decode("utf-8", errors="replace").strip()
    kind = (content_type or "").lower()
    if "text/event-stream" in kind or text.startswith("data:") or text.startswith("event:"):
        chunks: list[str] = []
        for line in text.splitlines():
            if line.startswith("data:"):
                chunks.append(line[5:].strip())
        blob = "\n".join(chunk for chunk in chunks if chunk).strip()
        if not blob or blob == "[DONE]":
            return None
        text = blob
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise McpCallError("MCP 响应不是 JSON") from None
    if not isinstance(parsed, dict):
        raise McpCallError("MCP 响应格式不正确")
    return parsed


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def default_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, dict[str, str], bytes]:
    """出站 HTTP。不跟随重定向，避免把带 token 的 URL 送到别的主机。"""

    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with opener.open(request, timeout=timeout) as response:
            payload = response.read()
            return response.status, dict(response.headers.items()), payload
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read()
        except Exception:  # noqa: BLE001
            payload = b""
        return int(exc.code), dict(exc.headers.items()) if exc.headers else {}, payload
    except Exception as exc:  # noqa: BLE001
        raise McpCallError("MCP 网络请求失败") from None


def _header(headers: dict[str, str] | None, name: str) -> str:
    wanted = name.lower()
    for key, value in (headers or {}).items():
        if str(key).lower() == wanted:
            return str(value or "")
    return ""


class McpHttpSession:
    """一个用户的一条 HTTP MCP 会话。不要把实例打进日志。"""

    def __init__(
        self,
        endpoint: str,
        token: str,
        *,
        transport: Transport | None = None,
        timeout: float = MCP_TIMEOUT_SEC,
    ) -> None:
        self.session_id: str | None = None
        self.tools: list[dict[str, Any]] = []
        self._token = token
        self._url = official_mcp_url(endpoint, token)
        self._transport = transport or default_transport
        self._timeout = timeout
        self._next_id = 0

    def __repr__(self) -> str:
        return f"McpHttpSession(session_id={self.session_id!r}, tools={len(self.tools)})"

    def _safe(self, text: str) -> str:
        cleaned = text or ""
        if self._token:
            cleaned = cleaned.replace(self._token, "***")
        if self._url:
            cleaned = cleaned.replace(self._url, "https://mcp.invalid/token=***")
        return cleaned[:300]

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _post(self, payload: dict[str, Any] | None) -> dict[str, Any] | None:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        try:
            status, headers, raw = self._transport(
                "POST",
                self._url,
                self._headers(),
                body,
                self._timeout,
            )
        except McpCallError:
            raise
        except Exception:  # noqa: BLE001
            raise McpCallError("MCP 网络请求失败") from None
        session_id = _header(headers, "Mcp-Session-Id")
        if session_id:
            self.session_id = session_id
        if status >= 400:
            detail = ""
            try:
                parsed = parse_mcp_body(_header(headers, "Content-Type"), raw)
            except McpCallError:
                parsed = None
            if isinstance(parsed, dict):
                error = parsed.get("error")
                if isinstance(error, dict):
                    detail = str(error.get("message") or "")
            if not detail and raw:
                detail = raw.decode("utf-8", errors="replace")[:180]
            raise McpCallError(self._safe(detail or f"MCP HTTP {status}"))
        try:
            return parse_mcp_body(_header(headers, "Content-Type"), raw)
        except McpCallError as exc:
            raise McpCallError(self._safe(str(exc))) from None

    def _rpc(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._next_id += 1
        parsed = self._post(
            {
                "jsonrpc": "2.0",
                "id": self._next_id,
                "method": method,
                "params": params,
            }
        )
        if not isinstance(parsed, dict):
            raise McpCallError("MCP 响应为空")
        error = parsed.get("error")
        if isinstance(error, dict):
            raise McpCallError(self._safe(str(error.get("message") or "MCP 调用失败")))
        result = parsed.get("result")
        if not isinstance(result, dict):
            raise McpCallError("MCP 响应缺少 result")
        return result

    def _notify(self, method: str) -> None:
        self._post({"jsonrpc": "2.0", "method": method})

    def connect(self) -> list[dict[str, Any]]:
        self._rpc(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "myfund-connector", "version": "p0"},
            },
        )
        self._notify("notifications/initialized")
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(5):
            params: dict[str, Any] = {}
            if cursor:
                params["cursor"] = cursor
            result = self._rpc("tools/list", params)
            batch = result.get("tools") or []
            if isinstance(batch, list):
                tools.extend(item for item in batch if isinstance(item, dict))
            nxt = result.get("nextCursor")
            cursor = str(nxt) if nxt else None
            if not cursor:
                break
        self.tools = tools
        return tools

    def call_tool(self, name: str, arguments: dict[str, Any]) -> str:
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            raise McpCallError(self._safe(_content_text(result) or "MCP 工具返回错误"))
        return self._safe(_content_text(result))

    def close(self) -> None:
        if not self.session_id:
            return
        try:
            self._transport("DELETE", self._url, self._headers(), None, 5.0)
        except Exception:
            pass
        self.session_id = None


def _content_text(result: dict[str, Any]) -> str:
    content = result.get("content")
    parts: list[str] = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in {None, "text"}:
                parts.append(str(item.get("text") or ""))
    text = "\n".join(part for part in parts if part).strip()
    if text:
        return text
    return json.dumps(result, ensure_ascii=False)[:4000]
