# -*- coding: utf-8 -*-
"""Streamable HTTP MCP client.

Tushare 文档（https://tushare.pro/document/1?doc_id=463 ）写的是::

    https://api.tushare.pro/mcp/token=<用户 token>

2026-10-28 实测这条 path 会 401 ``{"error":"missing_token"}``。
服务端认查询参数，并且要保留尾斜杠，否则会 307 到明文 http::

    https://api.tushare.pro/mcp/?token=<用户 token>

``tools/list`` 不校验 key。无效 key 要到一次数据调用才返回
``tushare API 错误 [40101]``。Token 只出现在出站 URL 上。
本模块抛出的错误和 ``repr`` 都不含 URL 或 token。

盈米基金当前是同一套 Streamable HTTP：``https://stargate.yingmi.com/mcp/v2``，
鉴权头为 ``x-api-key``。官方文档已不再使用 ``/mcp/sse?apiKey=``。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .net_guard import BlockedDestination, pinned_opener

PROTOCOL_VERSION = "2025-03-26"
MCP_TIMEOUT_SEC = 20.0
MCP_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MISSING_TOKEN_MESSAGE = (
    "没有收到 MCP key。请到 tushare.pro 个人中心 → MCP Server 复制 key，粘贴后再连接。"
)
INVALID_TOKEN_MESSAGE = (
    "MCP key 无效。请确认复制的是个人中心「MCP Server」里的完整 key。"
)
UNAVAILABLE_MESSAGE = "连接服务暂时不可用，请稍后再试。"
_PATH_TOKEN_RE = re.compile(r"/token=[^/]*")

Transport = Callable[
    [str, str, dict[str, str], bytes | None, float],
    tuple[int, dict[str, str], bytes],
]


class McpCallError(Exception):
    """已脱敏的 MCP 调用失败。"""

    def __init__(self, message: str, *, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def describe_mcp_failure(detail: str) -> tuple[str, str]:
    """把上游原文收成凭证错误或可展示的短句，不回传 JSON 和 URL。"""

    text = (detail or "").strip()
    compact = re.sub(r"\s+", "", text).lower()
    raw_low = text.lower()
    if "missing_token" in raw_low or "missingtoken" in compact:
        return "missing_token", MISSING_TOKEN_MESSAGE
    if (
        "40101" in text
        or "token不对" in compact
        or "invalid_token" in raw_low
        or "invalidtoken" in compact
    ):
        return "invalid_token", INVALID_TOKEN_MESSAGE
    if not text or text[:1] in "{[" or "://" in text or "token=" in raw_low:
        return "upstream", UNAVAILABLE_MESSAGE
    return "tool", text[:180]


def embedded_mcp_url(endpoint: str) -> str:
    """个人 MCP 地址原样使用，保留 ``?key=``。不追加 token，也不发 Bearer。"""

    raw = (endpoint or "").strip()
    parts = urlsplit(raw)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise McpCallError("连接器没有 HTTP 地址")
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))


def bearer_mcp_url(endpoint: str) -> str:
    """Bearer MCP 的地址本身不带 key。查询里的 token / tavilyApiKey 会被去掉。"""

    raw = (endpoint or "").strip()
    if not raw:
        raise McpCallError("连接器没有 HTTP 地址")
    parts = urlsplit(raw)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise McpCallError("连接器没有 HTTP 地址")
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in {"token", "tavilyapikey", "apikey", "api_key"}
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode(query), ""))


def official_mcp_url(endpoint: str, token: str) -> str:
    """拼出上游实际接受的 ``?token=`` 地址。

    文档里的 ``/mcp/token=<key>`` 会被当成没带 token。没有尾斜杠的
    ``/mcp?token=`` 会 307 到 http，本客户端不跟随重定向。
    """

    raw = (endpoint or "").strip()
    secret = (token or "").strip()
    if not raw or not secret:
        raise McpCallError("连接器没有 HTTP 地址")
    parts = urlsplit(raw)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise McpCallError("连接器没有 HTTP 地址")
    path = _PATH_TOKEN_RE.sub("", parts.path or "/")
    if not path.endswith("/"):
        path += "/"
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() != "token"
    ]
    query.append(("token", secret))
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(query), ""))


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


def _read_capped(response) -> bytes:  # noqa: ANN001
    payload = response.read(MCP_MAX_RESPONSE_BYTES + 1)
    if len(payload) > MCP_MAX_RESPONSE_BYTES:
        raise McpCallError("MCP 响应过大", code="network")
    return payload


def default_transport(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, dict[str, str], bytes]:
    """出站 HTTP。只走 https、不跟随重定向、不读代理变量，连接按校验过的公网 IP 建立。"""

    opener = pinned_opener()
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with opener.open(request, timeout=timeout) as response:
            payload = _read_capped(response)
            return response.status, dict(response.headers.items()), payload
    except urllib.error.HTTPError as exc:
        try:
            payload = exc.read(64 * 1024)
        except Exception:  # noqa: BLE001
            payload = b""
        return int(exc.code), dict(exc.headers.items()) if exc.headers else {}, payload
    except McpCallError:
        raise
    except Exception as exc:  # noqa: BLE001
        code = "blocked" if isinstance(getattr(exc, "reason", exc), BlockedDestination) else "network"
        raise McpCallError("MCP 网络请求失败", code=code) from None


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
        auth: str = "query",
    ) -> None:
        self.session_id: str | None = None
        self.tools: list[dict[str, Any]] = []
        self._token = token
        if auth == "bearer":
            self._auth = "bearer"
        elif auth == "x-api-key":
            self._auth = "x-api-key"
        elif auth == "url":
            self._auth = "url"
        else:
            self._auth = "query"
        if self._auth in {"bearer", "x-api-key"}:
            self._url = bearer_mcp_url(endpoint)
        elif self._auth == "url":
            self._url = embedded_mcp_url(endpoint)
        else:
            self._url = official_mcp_url(endpoint, token)
        self._transport = transport or default_transport
        self._timeout = timeout
        self._next_id = 0

    def __repr__(self) -> str:
        return f"McpHttpSession(session_id={self.session_id!r}, tools={len(self.tools)})"

    def _redact(self, text: str) -> str:
        cleaned = text or ""
        if self._url:
            cleaned = cleaned.replace(self._url, "https://mcp.invalid/token=***")
        if self._token:
            cleaned = cleaned.replace(self._token, "***")
        return cleaned

    def _safe(self, text: str) -> str:
        """错误信息：脱敏并截短。"""

        return self._redact(text)[:300]

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL_VERSION,
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self._auth == "bearer" and self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        elif self._auth == "x-api-key" and self._token:
            headers["x-api-key"] = self._token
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
            raise McpCallError("MCP 网络请求失败", code="network") from None
        session_id = _header(headers, "Mcp-Session-Id")
        if session_id:
            self.session_id = session_id
        if status >= 400:
            parsed = _parsed_or_none(_header(headers, "Content-Type"), raw)
            code, message = describe_mcp_failure(_failure_detail(parsed, raw))
            if status in {401, 403} and code not in {"missing_token", "invalid_token"}:
                code = "invalid_token"
                message = "凭证被拒绝。请检查 key，或重新授权。"
            raise McpCallError(self._safe(message), code=code)
        try:
            return parse_mcp_body(_header(headers, "Content-Type"), raw)
        except McpCallError as exc:
            raise McpCallError(self._safe(str(exc)), code=exc.code) from None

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
            code, message = describe_mcp_failure(str(error.get("message") or "MCP 调用失败"))
            raise McpCallError(self._safe(message), code=code)
        if isinstance(error, str) and error.strip():
            code, message = describe_mcp_failure(error)
            raise McpCallError(self._safe(message), code=code)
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
            code, message = describe_mcp_failure(_content_text(result) or "MCP 工具返回错误")
            raise McpCallError(self._safe(message), code=code)
        return self._redact(_content_text(result))

    def close(self) -> None:
        if not self.session_id:
            return
        try:
            self._transport("DELETE", self._url, self._headers(), None, 5.0)
        except Exception:
            pass
        self.session_id = None


def _parsed_or_none(content_type: str, raw: bytes) -> dict[str, Any] | None:
    try:
        return parse_mcp_body(content_type, raw)
    except McpCallError:
        return None


def _failure_detail(parsed: dict[str, Any] | None, raw: bytes) -> str:
    if isinstance(parsed, dict):
        error = parsed.get("error")
        if isinstance(error, str) and error.strip():
            return error.strip()
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or ""
            if message:
                return str(message)
    if not raw:
        return ""
    return raw.decode("utf-8", errors="replace")[:180]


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
