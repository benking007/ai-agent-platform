#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
金十数据 MCP 客户端（标准协议版）

接入方式：直接走 MCP over Streamable HTTP（JSON-RPC 2.0），不再依赖外部
mcporter CLI。流程：
    initialize → notifications/initialized → tools/list / tools/call

- 端点由 JIN10_MCP_ENDPOINT 环境变量配置（默认 https://mcp.jin10.com/mcp）
- Bearer token 由 JIN10_MCP_TOKEN 环境变量配置；未配置时所有调用会抛出
  RuntimeError 并被上层降级成空列表

约定：
- 结果优先读 result.structuredContent（整 { data: ... } 结构）
- 回退：result.content[0].text 若为 JSON 再解析
- 列表分页字段统一 data.items / data.next_cursor / data.has_more
- 请求参数用 cursor（不要传 offset）
- isError=true 视为业务错误，JSON-RPC error 视为协议错误

为了兼容旧的 sources.py 调用，保留了 jin10_handlers() 工厂函数，但内部
改为使用 data.items 而非 data.list。
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

try:
    import requests
    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# MCP 客户端
# ---------------------------------------------------------------------------

DEFAULT_ENDPOINT = "https://mcp.jin10.com/mcp"
DEFAULT_PROTOCOL_VERSION = "2025-11-25"


class Jin10MCPError(RuntimeError):
    """金十 MCP 调用失败（业务错误或协议错误）。"""


class Jin10MCPClient:
    """精简的 MCP over HTTP 客户端，只实现 initialize + tools/call。"""

    def __init__(
        self,
        token: Optional[str] = None,
        endpoint: Optional[str] = None,
        protocol_version: str = DEFAULT_PROTOCOL_VERSION,
        timeout: int = 20,
    ) -> None:
        if not HAS_REQUESTS:
            raise Jin10MCPError("缺少 requests 依赖：pip install requests")
        self.endpoint = endpoint or os.environ.get("JIN10_MCP_ENDPOINT", DEFAULT_ENDPOINT)
        raw = (token or os.environ.get("JIN10_MCP_TOKEN", "")).strip()
        # 回退：如果环境里没有 token，尝试读项目根的 .env（为了 python -c /
        # python -m 之类的即席调试脚本也能用，不影响 uvicorn 已正常启动的场景）
        if not raw:
            _load_env_file(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
            raw = os.environ.get("JIN10_MCP_TOKEN", "").strip()
        # 先去掉外层包裹引号
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
            raw = raw[1:-1].strip()
        # 再去掉可能的 "Bearer " 前缀（用户可能把整串 Authorization 写进 .env）
        # 避免拼成 "Bearer Bearer sk-xxx" 被服务器判为 no bearer token
        if raw.lower().startswith("bearer "):
            raw = raw[7:].strip()
        self.token = raw
        self.protocol_version = protocol_version
        self.timeout = timeout

        self._session = requests.Session()
        self._session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "fin-data/1.0",
        })
        if self.token:
            self._session.headers["Authorization"] = f"Bearer {self.token}"

        self._request_id = 0
        self._initialized = False
        self._session_id: Optional[str] = None
        self._tool_names: Optional[List[str]] = None  # 懒加载的工具清单

    # ---------- 底层 JSON-RPC ----------

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def _post(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self.token:
            raise Jin10MCPError(
                "JIN10_MCP_TOKEN 未配置，无法访问 mcp.jin10.com；"
                "请在 .env 中设置该环境变量后重启服务"
            )
        headers: Dict[str, str] = {}
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        try:
            resp = self._session.post(
                self.endpoint, json=payload, headers=headers, timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise Jin10MCPError(f"MCP HTTP 请求失败: {e}") from e

        # 首次 initialize 后，服务器可能下发 Mcp-Session-Id 头
        sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
        if sid and not self._session_id:
            self._session_id = sid

        # 强制 UTF-8 解码 —— text/event-stream 没声明 charset 时 requests 默认 latin-1
        # 会把中文整段乱码，且 JSON 内部某些字节可能被误判为控制字符导致 json.loads 失败
        if resp.encoding and resp.encoding.lower() in ("iso-8859-1", "latin-1", "latin_1"):
            resp.encoding = "utf-8"
        elif not resp.encoding:
            resp.encoding = "utf-8"

        if resp.status_code == 202 and not (resp.text or "").strip():
            # notifications/initialized 通常 202 + 空 body
            return {}
        if resp.status_code >= 400:
            raise Jin10MCPError(f"MCP HTTP {resp.status_code}: {resp.text[:300]}")

        ctype = (resp.headers.get("content-type") or "").lower()
        body = resp.text or ""
        if "application/json" in ctype:
            try:
                return resp.json()
            except json.JSONDecodeError as e:
                raise Jin10MCPError(f"MCP 响应非 JSON: {e}; body={body[:200]}") from e
        if "text/event-stream" in ctype:
            # 从 SSE 里抽第一条 data: 事件
            return self._parse_sse_first(body)
        # 回退：尝试按 JSON 解析
        try:
            return json.loads(body) if body.strip() else {}
        except json.JSONDecodeError:
            raise Jin10MCPError(f"MCP 未知响应: ctype={ctype} body={body[:200]}")

    @staticmethod
    def _parse_sse_first(text: str) -> Dict[str, Any]:
        """
        从 Server-Sent Events 响应体抽取第一条消息的 JSON 内容。

        SSE 规范：事件之间以空行分隔；事件内 `data:` 行可跨多行，需要用 \n 拼接。
        见 https://html.spec.whatwg.org/multipage/server-sent-events.html
        """
        if not text:
            return {}

        # 按事件切分（空行）
        # 统一换行符，再按 \n\n 切割（兼容 \r\n）
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        for event_block in normalized.split("\n\n"):
            data_lines: List[str] = []
            for line in event_block.split("\n"):
                if line.startswith(":"):
                    continue  # SSE 注释行
                if line.startswith("data:"):
                    # 剥掉 "data:" 前缀，若紧跟一个空格也剥掉（SSE 约定）
                    chunk = line[5:]
                    if chunk.startswith(" "):
                        chunk = chunk[1:]
                    data_lines.append(chunk)
            if data_lines:
                data = "\n".join(data_lines).strip()
                if not data:
                    continue
                try:
                    return json.loads(data)
                except json.JSONDecodeError:
                    continue
        return {}

    # ---------- 协议握手 ----------

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        init_req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "fin-data", "version": "1.0"},
            },
        }
        resp = self._post(init_req)
        if "error" in resp:
            raise Jin10MCPError(f"initialize 失败: {resp['error']}")

        # 服务器已 accept，发 notifications/initialized（无 id 无返回）
        notify = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
            "params": {},
        }
        try:
            self._post(notify)
        except Jin10MCPError as e:
            logger.warning("notifications/initialized 失败（忽略）: %s", e)

        self._initialized = True

    def list_tools(self) -> List[Dict[str, Any]]:
        """拉取工具清单，仅缓存一次。"""
        self._ensure_initialized()
        req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/list",
            "params": {},
        }
        resp = self._post(req)
        if "error" in resp:
            raise Jin10MCPError(f"tools/list 失败: {resp['error']}")
        tools = (resp.get("result") or {}).get("tools") or []
        self._tool_names = [t.get("name") for t in tools if t.get("name")]
        return tools

    # ---------- 工具调用 ----------

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """
        调用一个 MCP 工具。返回规约中的 { data: ... } 结构（优先 structuredContent）。
        失败抛 Jin10MCPError。
        """
        self._ensure_initialized()
        req = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        }
        resp = self._post(req)
        if "error" in resp:
            raise Jin10MCPError(f"tools/call {name} 协议错误: {resp['error']}")
        result = resp.get("result") or {}

        if result.get("isError"):
            # 业务错误：从 content 文本里摘出错误信息
            text_bits: List[str] = []
            for c in result.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "text":
                    text_bits.append(str(c.get("text", "")))
            raise Jin10MCPError(
                f"tool {name} 业务错误: {' | '.join(text_bits) or '未提供详情'}"
            )

        # 优先 structuredContent
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        # 回退：content[0].text 解析 JSON
        for c in result.get("content") or []:
            if isinstance(c, dict) and c.get("type") == "text":
                text = c.get("text") or ""
                try:
                    parsed = json.loads(text)
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError:
                    continue
        return {"data": {}}

    # ---------- 金十业务封装 ----------

    def get_quote(self, code: str) -> Dict[str, Any]:
        return self.call_tool("get_quote", {"code": code}).get("data", {}) or {}

    def get_kline(self, code: str, time_: Optional[int] = None, count: Optional[int] = None) -> Dict[str, Any]:
        args: Dict[str, Any] = {"code": code}
        if time_ is not None:
            args["time"] = time_
        if count is not None:
            args["count"] = count
        return self.call_tool("get_kline", args).get("data", {}) or {}

    def list_flash(self, cursor: Optional[str] = None) -> Dict[str, Any]:
        args: Dict[str, Any] = {}
        if cursor:
            args["cursor"] = cursor
        return self.call_tool("list_flash", args).get("data", {}) or {}

    def search_flash(self, keyword: str) -> Dict[str, Any]:
        return self.call_tool("search_flash", {"keyword": keyword}).get("data", {}) or {}

    def list_news(self, cursor: Optional[str] = None) -> Dict[str, Any]:
        args: Dict[str, Any] = {}
        if cursor:
            args["cursor"] = cursor
        return self.call_tool("list_news", args).get("data", {}) or {}

    def search_news(self, keyword: str, cursor: Optional[str] = None) -> Dict[str, Any]:
        args: Dict[str, Any] = {"keyword": keyword}
        if cursor:
            args["cursor"] = cursor
        return self.call_tool("search_news", args).get("data", {}) or {}

    def get_news(self, news_id: Any) -> Dict[str, Any]:
        return self.call_tool("get_news", {"id": news_id}).get("data", {}) or {}

    def list_calendar(self) -> List[Dict[str, Any]]:
        out = self.call_tool("list_calendar", {}).get("data", [])
        if isinstance(out, list):
            return out
        # 有的实现把数组包在 items 里
        if isinstance(out, dict) and isinstance(out.get("items"), list):
            return out["items"]
        return []


# 单例（每进程共享一个握手状态）
_client_instance: Optional[Jin10MCPClient] = None


def get_jin10_client() -> Jin10MCPClient:
    global _client_instance
    if _client_instance is None:
        _client_instance = Jin10MCPClient()
    return _client_instance


# ---------------------------------------------------------------------------
# 适配 fin-data sources.py 的 handlers（保持向后兼容的接口签名）
# ---------------------------------------------------------------------------

def _safe(fn, default):
    """包一层：MCP 失败时打日志 + 返回默认值，避免整个请求 500。"""
    try:
        return fn()
    except Jin10MCPError as e:
        logger.warning("[jin10] %s", e)
        return default
    except Exception as e:  # noqa: BLE001
        logger.exception("[jin10] 未知异常: %s", e)
        return default


def _iter_flash_pages(
    client: Jin10MCPClient,
    max_pages: int = 10,
    sleep_between: float = 0.3,
):
    """按 cursor 迭代 list_flash，yield 每一页的 items。"""
    cursor: Optional[str] = None
    for _ in range(max_pages):
        data = client.list_flash(cursor=cursor)
        items = data.get("items") or []
        yield items
        if not data.get("has_more") or not data.get("next_cursor"):
            return
        cursor = data.get("next_cursor")
        if sleep_between:
            time.sleep(sleep_between)


def _item_datetime(item: Dict[str, Any]) -> Optional[datetime]:
    ts = item.get("time") or item.get("pub_time")
    if not ts:
        return None
    try:
        s = str(ts).replace("Z", "+00:00")
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def jin10_handlers() -> Dict[str, Any]:
    """返回金十数据源的 handlers，兼容 sources.py / api_routes.py 的调用约定。"""
    client = get_jin10_client()

    def list_dates() -> List[str]:
        """金十 MCP 不支持按日期查询，这里返回最近 7 天（与老实现保持一致）。"""
        today = datetime.now().date()
        return [(today - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]

    def list_by_date(date: str) -> List[Dict[str, Any]]:
        def _run():
            target = datetime.strptime(date, "%Y-%m-%d").date()
            result: List[Dict[str, Any]] = []
            for items in _iter_flash_pages(client, max_pages=15):
                # items 已按时间倒序；早于目标日则可以提前停止
                stop = False
                for it in items:
                    dt = _item_datetime(it)
                    if dt is None:
                        continue
                    if dt.date() == target:
                        result.append(it)
                    elif dt.date() < target:
                        stop = True
                        break
                if stop or not items:
                    break
            return result
        return _safe(_run, [])

    def list_by_date_range(start: str, end: str) -> List[Dict[str, Any]]:
        def _run():
            start_dt = datetime.strptime(start, "%Y-%m-%d").date()
            end_dt = datetime.strptime(end, "%Y-%m-%d").date()
            result: List[Dict[str, Any]] = []
            for items in _iter_flash_pages(client, max_pages=30):
                stop = False
                for it in items:
                    dt = _item_datetime(it)
                    if dt is None:
                        continue
                    d = dt.date()
                    if start_dt <= d <= end_dt:
                        result.append(it)
                    elif d < start_dt:
                        stop = True
                        break
                if stop or not items:
                    break
            return result
        return _safe(_run, [])

    def list_premarket(date: str) -> List[Dict[str, Any]]:
        # 简化：返回当日 09:30 之前的快讯
        all_day = list_by_date(date)
        out: List[Dict[str, Any]] = []
        for it in all_day:
            dt = _item_datetime(it)
            if dt is None:
                continue
            if (dt.hour, dt.minute) < (9, 30):
                out.append(it)
        return out

    def search(keyword: str, limit: int = 100) -> List[Dict[str, Any]]:
        def _run():
            data = client.search_flash(keyword)
            items = data.get("items") or []
            return items[: max(1, int(limit))]
        return _safe(_run, [])

    def get_latest(limit: int = 20) -> List[Dict[str, Any]]:
        def _run():
            data = client.list_flash()
            items = data.get("items") or []
            return items[: max(1, int(limit))]
        return _safe(_run, [])

    def get_by_id(item_id: Any) -> Dict[str, Any]:
        def _run():
            return client.get_news(item_id)
        return _safe(_run, {"error": "金十 MCP 返回为空"})

    def count_by_date(date: str) -> int:
        return len(list_by_date(date))

    # 扩展接口：行情
    def get_quote_by_code(code: str) -> Dict[str, Any]:
        return _safe(lambda: client.get_quote(code), {"error": "金十 MCP 调用失败"})

    def get_multiple_quotes(codes: List[str]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for code in codes:
            out[code] = get_quote_by_code(code)
        return out

    return {
        # 标准接口
        "list_dates": list_dates,
        "list_by_date": list_by_date,
        "list_by_date_range": list_by_date_range,
        "list_by_date_or_range": lambda date=None, start=None, end=None: (
            list_by_date(date) if date else (
                list_by_date_range(start, end) if start and end else []
            )
        ),
        "list_premarket": list_premarket,
        "search": search,
        "get_latest": get_latest,
        "get_by_id": get_by_id,
        "count_by_date": count_by_date,

        # 扩展接口（行情）
        "get_quote": get_quote_by_code,
        "get_multiple_quotes": get_multiple_quotes,
    }


# ---------------------------------------------------------------------------
# CLI 自检（手动跑：python3 jin10_handler.py）
# ---------------------------------------------------------------------------

def _load_env_file(path: str) -> None:
    """手动解析 .env 文件（与 deploy.sh cmd_start 中的逻辑对齐，不经 shell）。

    仅在 CLI 自检场景下使用；正常 uvicorn 启动时 .env 已通过 deploy.sh 导出。
    不覆盖已有环境变量。
    """
    if not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                val = val.strip()
                if not key or not key[0].isalpha() and key[0] != "_":
                    continue
                # 去外层成对引号
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                    val = val[1:-1]
                os.environ.setdefault(key, val)
    except OSError:
        pass


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

    # CLI 自检：尝试从项目根的 .env 读取 JIN10_MCP_TOKEN（如未设置）
    _project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _load_env_file(os.path.join(_project_root, ".env"))

    client = get_jin10_client()
    print("endpoint =", client.endpoint)
    print("has_token =", bool(client.token))
    if not client.token:
        print(
            "[self-test] 未读取到 JIN10_MCP_TOKEN。请确认 .env 中有该 KEY，"
            "或在 shell 里先 `export JIN10_MCP_TOKEN=sk-...` 再运行本脚本。",
        )
        raise SystemExit(1)
    # 诊断打印：token 长度 + 首尾片段（遮罩中间），便于排查"Bearer Bearer"等拼接问题
    _t = client.token
    print("token_len =", len(_t))
    print("token_preview =", (_t[:6] + "..." + _t[-4:]) if len(_t) > 12 else "<too-short>")
    print("authorization_header =", client._session.headers.get("Authorization", "(缺)")[:24] + "...")
    print("-- initialize --")
    client._ensure_initialized()
    print("session_id =", client._session_id or "(未下发)")
    print("-- tools/list --")
    tools = client.list_tools()
    print("tool count:", len(tools))
    for t in tools[:10]:
        print(" -", t.get("name"))
    print("-- list_flash --")
    flash = client.list_flash()
    items = flash.get("items") or []
    print("flash page count:", len(items), "has_more:", flash.get("has_more"))
    if items:
        sample = items[0]
        print("sample keys:", list(sample.keys())[:10])
