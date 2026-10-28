# -*- coding: utf-8 -*-
"""用户级连接器市场：目录、凭证、工具面合并。

fin-data 优先（硬门禁，不只靠提示词）：

1. Tushare 工具名归一化后若落在 A 股行情 / 日线 / 每日指标或基金净值、
   基金基础资料、基金日线，就从模型工具面删掉。这些域的权威是内置
   ``quote_a_realtime`` / ``kline_a_daily`` / ``stock_daily_basic`` /
   ``fund_nav`` / ``myfunds_quotes``。
2. 留下来的远程工具一律加前缀 ``mcp_{slug}__``，不能覆盖同名内置 handler。
3. 若前缀名仍然和本轮已有工具重名，保留内置那条。
4. 只有 mybot 本地回合和 ExpertCall（``surface`` 为 ``mybot_local`` /
   ``expert``）会并上该用户已启用的 MCP 工具，并追加
   :data:`FINDATA_PRIORITY_NOTE`。其它角色看不到这些工具。

会话按 ``(user_id, slug)`` 隔离。Token 经 :mod:`app.secret_store` 落库，
不进工具缓存、接口响应或日志。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from datetime import datetime, timezone
from typing import Any

from . import connector_mcp
from .connector_mcp import McpCallError, McpHttpSession
from .connector_schema import MYSQL_CONNECTOR_DDL, SQLITE_CONNECTOR_DDL
from .db import _is_mysql_conn, get_conn, table_columns
from .secret_store import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)

TURN_SURFACES = frozenset({"mybot_local", "expert"})
MAX_EXPOSED_TOOLS = 64
_SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{16,128}$")
_EXPOSED_RE = re.compile(r"^mcp_([a-z][a-z0-9]{0,20})__([A-Za-z][A-Za-z0-9_]{0,40})$")
_REMOTE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")
_SLUG_NAME_RE = re.compile(r"^[a-z][a-z0-9]{0,20}$")
_TOKEN_QUERY_RE = re.compile(r"(?i)(token=)[^&\s\"']+")
_BEARER_RE = re.compile(r"(?i)(authorization:\s*bearer\s+)\S+")
_STRIP_PREFIXES = ("tushare_", "query_", "get_", "ts_")
_DROP_ARG_KEYS = frozenset({"token", "api_key", "authorization", "secret", "password"})

# 与内置 fin-data / iFund 重叠、必须从 Tushare 工具面拿掉的名字（归一化后）。
_A_SHARE_FUND_BASICS = frozenset(
    {
        "daily",  # kline_a_daily
        "pro_bar",  # kline_a_daily
        "stk_mins",  # quote_a_realtime / 分钟线，避免和实时行情双答
        "rt_k",
        "rt_min",
        "rt_min_daily",
        "realtime_quote",
        "quotes",
        "daily_basic",  # stock_daily_basic
        "fund_basic",  # fund_nav / myfunds_quotes
        "fund_nav",
        "fund_daily",
    }
)

# 缺口优先暴露。其余非重叠工具按名字补齐，总数不超过 MAX_EXPOSED_TOOLS。
GAP_PREFERRED = (
    "income",
    "balancesheet",
    "cashflow",
    "fina_indicator",
    "forecast",
    "express",
    "dividend",
    "top10_holders",
    "top10_floatholders",
    "margin",
    "margin_detail",
    "moneyflow",
    "moneyflow_hsgt",
    "block_trade",
    "stk_holdertrade",
    "share_float",
    "repurchase",
    "index_daily",
    "index_weight",
    "fund_portfolio",
    "fund_manager",
    "fut_daily",
    "fx_daily",
    "shibor",
    "hk_daily",
    "us_daily",
    "trade_cal",
)

FINDATA_PRIORITY_NOTE = (
    "外部 MCP 是缺口补充。A股实时行情、日线、每日指标（市盈率、市净率、市值）"
    "和基金净值、基金基础资料、基金日线以内置 fin-data / iFund 工具为准。"
    "这些范围内不要调用 Tushare，也不要两边各答一遍。"
    "Tushare 只用于内置工具没有覆盖的财务、股东、融资融券、资金流、期货等缺口。"
)

# 官方 HTTP MCP 基址，token 由用户连接时再拼到 path 上。
TUSHARE_ENDPOINT = "https://api.tushare.pro/mcp/"

CATALOG_SEED: tuple[dict[str, Any], ...] = (
    {
        "slug": "tushare",
        "name": "Tushare",
        "summary": "官方 HTTP MCP。A股行情、日线和基金净值仍走内置数据，这里只补缺口。",
        "category": "投研数据",
        "transport": "http",
        "auth": "token",
        "endpoint_url": TUSHARE_ENDPOINT,
        "availability": "available",
        "sort_order": 10,
        "docs_url": "https://tushare.pro/document/1?doc_id=463",
        "auth_url": "",
        "credential_hint": "打开 tushare.pro，进入个人中心 → MCP Server，复制 MCP key。",
    },
    {
        "slug": "dingtalk",
        "name": "钉钉",
        "summary": "日历与文档。OAuth 放到后续版本。",
        "category": "办公协同",
        "transport": "oauth",
        "auth": "oauth",
        "endpoint_url": "",
        "availability": "stub",
        "sort_order": 20,
        "docs_url": "",
        "auth_url": "",
        "credential_hint": "授权页面即将支持。",
    },
    {
        "slug": "google",
        "name": "Google",
        "summary": "日历与云端文档。双连接放到后续版本。",
        "category": "办公协同",
        "transport": "oauth",
        "auth": "oauth",
        "endpoint_url": "",
        "availability": "stub",
        "sort_order": 30,
        "docs_url": "",
        "auth_url": "",
        "credential_hint": "授权页面即将支持。",
    },
    {
        "slug": "docling",
        "name": "Docling",
        "summary": "文档解析托管服务。放到后续版本。",
        "category": "文档解析",
        "transport": "http",
        "auth": "token",
        "endpoint_url": "",
        "availability": "stub",
        "sort_order": 40,
        "docs_url": "",
        "auth_url": "",
        "credential_hint": "文档解析连接放到后续版本。",
    },
)

_CREDENTIAL_CODES = frozenset({"missing_token", "invalid_token"})
# tools/list 不校验 key。用一天交易日历探测，只有凭证类失败才拒绝入库。
_TUSHARE_PROBE = ("trade_cal", {"exchange": "SSE", "start_date": "20260105", "end_date": "20260105"})

_SESSION_LOCK = threading.Lock()
_SESSIONS: dict[tuple[int, str], McpHttpSession] = {}
_transport_override: connector_mcp.Transport | None = None


class ConnectorError(Exception):
    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def set_mcp_transport(transport: connector_mcp.Transport | None) -> None:
    """测试注入出站传输。生产路径保持 None。"""

    global _transport_override
    _transport_override = transport


def reset_connector_runtime() -> None:
    global _transport_override
    _transport_override = None
    with _SESSION_LOCK:
        sessions = list(_SESSIONS.values())
        _SESSIONS.clear()
    for session in sessions:
        try:
            session.close()
        except Exception:
            logger.debug("connector session close skipped", exc_info=False)


def redact_text(value: Any, secrets: list[str] | tuple[str, ...] = ()) -> str:
    """去掉 token、``token=`` 和 Bearer。"""

    text = "" if value is None else str(value)
    for secret in secrets:
        if secret and len(secret) >= 8:
            text = text.replace(secret, "***")
    text = _TOKEN_QUERY_RE.sub(r"\1***", text)
    text = _BEARER_RE.sub(r"\1***", text)
    return text


def redact_trace_value(value: Any, context: dict | None) -> Any:
    """工具轨迹里的参数和输出再过一遍脱敏。"""

    secrets = _secrets_for_context(context)
    return _redact_value(value, secrets)


def normalize_remote_tool_name(name: str) -> str:
    text = (name or "").strip().lower()
    changed = True
    while changed:
        changed = False
        for prefix in _STRIP_PREFIXES:
            if text.startswith(prefix) and len(text) > len(prefix):
                text = text[len(prefix) :]
                changed = True
    return text


def tushare_overlaps_builtin(name: str) -> bool:
    """True 表示这条 Tushare 工具会和 fin-data / iFund 抢同一类答案。"""

    norm = normalize_remote_tool_name(name)
    if norm in _A_SHARE_FUND_BASICS:
        return True
    if norm.startswith("fund_nav"):
        return True
    if norm.startswith("rt_min") or norm.startswith("rt_k"):
        return True
    return False


def exposed_tool_name(slug: str, remote: str) -> str | None:
    if not _SLUG_NAME_RE.fullmatch(slug or ""):
        return None
    if not _REMOTE_NAME_RE.fullmatch(remote or ""):
        return None
    name = f"mcp_{slug}__{remote}"
    if len(name) > 64:
        return None
    return name


def parse_exposed_name(name: str) -> tuple[str, str] | None:
    match = _EXPOSED_RE.fullmatch(name or "")
    if not match:
        return None
    return match.group(1), match.group(2)


def augment_system_prompt(prompt: str, *, added: bool) -> str:
    base = prompt or ""
    if not added or FINDATA_PRIORITY_NOTE in base:
        return base
    if not base.strip():
        return FINDATA_PRIORITY_NOTE
    return f"{base}\n\n{FINDATA_PRIORITY_NOTE}"


def apply_turn_tools(
    tools: list[dict] | None,
    *,
    context: dict | None,
    system_prompt: str,
) -> tuple[list[dict], str]:
    """mybot / ExpertCall 工具面 = 内置 ∪ 该用户 MCP，重叠项丢掉。"""

    surface = ""
    user_id = None
    if isinstance(context, dict):
        surface = str(context.get("surface") or "")
        user_id = context.get("user_id")
    merged, added = merge_user_mcp_tools(tools, user_id=user_id, surface=surface)
    return merged, augment_system_prompt(system_prompt, added=added)


def merge_user_mcp_tools(
    tools: list[dict] | None,
    *,
    user_id: Any,
    surface: str,
) -> tuple[list[dict], bool]:
    builtin = [item for item in (tools or []) if isinstance(item, dict)]
    if surface not in TURN_SURFACES:
        return builtin, False
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return builtin, False
    try:
        extras = exposed_payload_for_user(uid)
    except Exception:
        logger.warning("connector tool merge skipped user_id=%s", uid)
        return builtin, False
    seen = {
        str((item.get("function") or {}).get("name") or "")
        for item in builtin
        if isinstance(item.get("function"), dict)
    }
    merged = list(builtin)
    added = False
    for item in extras:
        name = str((item.get("function") or {}).get("name") or "")
        if not name or name in seen:
            continue
        merged.append(item)
        seen.add(name)
        added = True
    return merged, added


def exposed_payload_for_user(user_id: int) -> list[dict]:
    payload: list[dict] = []
    seen: set[str] = set()
    for row in _connection_rows(int(user_id)):
        if not _row_enabled(row) or str(row.get("status") or "") != "connected":
            continue
        slug = str(row.get("slug") or "")
        for item in select_exposed_tools(slug, _load_tools(row.get("tools_json"))):
            name = str(item["function"]["name"])
            if name in seen:
                continue
            seen.add(name)
            payload.append(item)
    return payload


def select_exposed_tools(slug: str, remote_tools: list[dict]) -> list[dict]:
    ranked: list[tuple[int, str, str, dict]] = []
    for tool in remote_tools:
        if not isinstance(tool, dict):
            continue
        remote = str(tool.get("name") or "").strip()
        if slug == "tushare" and tushare_overlaps_builtin(remote):
            continue
        exposed = exposed_tool_name(slug, remote)
        if not exposed:
            continue
        norm = normalize_remote_tool_name(remote)
        try:
            pref = GAP_PREFERRED.index(norm)
        except ValueError:
            pref = len(GAP_PREFERRED)
        ranked.append((pref, exposed, remote, tool))
    ranked.sort(key=lambda item: (item[0], item[1]))
    out: list[dict] = []
    for _pref, exposed, remote, tool in ranked[:MAX_EXPOSED_TOOLS]:
        description = redact_text(tool.get("description") or remote)[:500]
        if slug == "tushare":
            description = (
                f"{description} 缺口数据：A股行情、日线、估值和基金净值"
                "请用内置 fin-data / iFund，不要用本工具重复查询。"
            )
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict):
            schema = tool.get("input_schema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            schema = {"type": "object", "properties": {}}
        out.append(
            {
                "type": "function",
                "function": {
                    "name": exposed,
                    "description": description[:900],
                    "parameters": schema,
                },
            }
        )
    return out


def ensure_connector_schema(conn=None) -> None:
    def apply(owned) -> None:
        script = MYSQL_CONNECTOR_DDL if _is_mysql_conn(owned) else SQLITE_CONNECTOR_DDL
        for statement in _sql_statements(script):
            owned.execute(statement)
        if not table_columns(owned, "connector_catalog"):
            return
        _seed_catalog(owned)

    if conn is not None:
        apply(conn)
        return
    with get_conn() as owned:
        apply(owned)


def list_catalog(user_id: int) -> list[dict[str, Any]]:
    with get_conn() as conn:
        ensure_connector_schema(conn)
        rows = conn.execute(
            """
            SELECT c.slug, c.name, c.summary, c.category, c.transport, c.auth,
                   c.availability, c.sort_order,
                   u.status AS conn_status, u.enabled AS conn_enabled,
                   u.tools_json AS tools_json
            FROM connector_catalog c
            LEFT JOIN user_connection u
              ON u.slug = c.slug AND u.user_id = ?
            ORDER BY c.sort_order, c.slug
            """,
            (int(user_id),),
        ).fetchall()
    return [_public_catalog_row(_as_dict(row)) for row in rows]


def list_connections(user_id: int) -> dict[str, Any]:
    items = [item for item in list_catalog(user_id) if item.get("status")]
    return {
        "connected_count": _connected_count(items),
        "items": items,
    }


def connect_user(user_id: int, slug: str, token: str) -> dict[str, Any]:
    uid = int(user_id)
    spec = _require_connectable(slug)
    secret = _validate_token(token)
    session = McpHttpSession(
        str(spec["endpoint_url"]),
        secret,
        transport=_transport_override,
    )
    try:
        raw_tools = session.connect()
        _probe_credential(session, spec)
    except McpCallError as exc:
        reason = redact_text(str(exc), [secret])
        logger.warning(
            "connector connect failed user_id=%s slug=%s code=%s reason=%s",
            uid,
            spec["slug"],
            exc.code or "upstream",
            reason,
        )
        _discard_session(session)
        status = 400 if exc.code in _CREDENTIAL_CODES else 502
        raise ConnectorError(str(exc), status_code=status) from None
    except Exception as exc:  # noqa: BLE001 - 失败文案必须脱敏，且不能带 traceback
        reason = redact_text(str(exc), [secret])
        logger.warning(
            "connector connect failed user_id=%s slug=%s reason=%s",
            uid,
            spec["slug"],
            reason,
        )
        _discard_session(session)
        raise ConnectorError("连接服务暂时不可用，请稍后再试。", status_code=502) from None
    stored = sanitize_tool_defs(raw_tools, [secret])
    now = _now()
    sealed = encrypt_secret(secret)
    with get_conn() as conn:
        ensure_connector_schema(conn)
        _upsert_connection(
            conn,
            user_id=uid,
            slug=str(spec["slug"]),
            credential_enc=sealed,
            session_id=str(session.session_id or ""),
            tools_json=json.dumps(stored, ensure_ascii=False),
            now=now,
        )
    _remember_session(uid, str(spec["slug"]), session)
    logger.info(
        "connector connected user_id=%s slug=%s tools=%s",
        uid,
        spec["slug"],
        len(stored),
    )
    return _connection_payload(uid, str(spec["slug"]))


def disconnect_user(user_id: int, slug: str) -> dict[str, Any]:
    uid = int(user_id)
    clean = _validate_slug(slug)
    _forget_session(uid, clean)
    with get_conn() as conn:
        ensure_connector_schema(conn)
        found = conn.execute(
            "SELECT id FROM user_connection WHERE user_id = ? AND slug = ?",
            (uid, clean),
        ).fetchone()
        if found is None:
            raise ConnectorError("没有这条连接", status_code=404)
        conn.execute(
            "DELETE FROM user_connection WHERE user_id = ? AND slug = ?",
            (uid, clean),
        )
    logger.info("connector disconnected user_id=%s slug=%s", uid, clean)
    catalog = list_catalog(uid)
    return {"ok": True, "slug": clean, "connected_count": _connected_count(catalog)}


async def invoke_connector_tool(
    name: str,
    arguments: dict | None,
    context: dict | None,
) -> str | None:
    parsed = parse_exposed_name(name)
    if parsed is None:
        return None
    slug, remote = parsed
    try:
        uid = int((context or {}).get("user_id"))
    except (TypeError, ValueError):
        return f"未知工具: {name}"
    allowed = {
        str((item.get("function") or {}).get("name") or "")
        for item in exposed_payload_for_user(uid)
    }
    if name not in allowed:
        return f"未知工具: {name}"
    clean_args = _public_args(arguments)
    secrets = _secrets_for_user(uid, slug)

    def _call() -> str:
        session = _session_for(uid, slug)
        return session.call_tool(remote, clean_args)

    try:
        text = await asyncio.to_thread(_call)
    except Exception as exc:  # noqa: BLE001
        return f"工具执行失败: {redact_text(str(exc), secrets)}"
    return redact_text(text, secrets)[:8000]


def sanitize_tool_defs(tools: list[dict], secrets: list[str]) -> list[dict]:
    """落库的 tools/list 缓存：只有名字、说明和 schema，没有凭证。"""

    out: list[dict] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        remote = str(tool.get("name") or "").strip()
        if not remote:
            continue
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        schema = _redact_value(schema, secrets)
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        out.append(
            {
                "name": remote[:80],
                "description": redact_text(tool.get("description") or "", secrets)[:2000],
                "inputSchema": schema,
            }
        )
    return out


def _connection_payload(user_id: int, slug: str) -> dict[str, Any]:
    catalog = list_catalog(user_id)
    item = next((row for row in catalog if row["slug"] == slug), None)
    if item is None:
        raise ConnectorError("没有这个应用", status_code=404)
    item = dict(item)
    item["connected_count"] = _connected_count(catalog)
    return item


def _public_catalog_row(row: dict[str, Any]) -> dict[str, Any]:
    status = str(row.get("conn_status") or "")
    enabled = _flag(row.get("conn_enabled"))
    connected = status == "connected" and enabled
    meta = _seed_by_slug(str(row.get("slug") or ""))
    tools = select_exposed_tools(
        str(row.get("slug") or ""),
        _load_tools(row.get("tools_json")) if connected else [],
    )
    return {
        "slug": row.get("slug"),
        "name": row.get("name"),
        "summary": row.get("summary") or "",
        "category": row.get("category") or "",
        "transport": row.get("transport") or "",
        "auth": row.get("auth") or "",
        "availability": row.get("availability") or "stub",
        "connected": connected,
        "status": status or None,
        "enabled": enabled if status else False,
        "tool_count": len(tools) if connected else 0,
        "docs_url": str(meta.get("docs_url") or ""),
        "auth_url": str(meta.get("auth_url") or ""),
        "credential_hint": str(meta.get("credential_hint") or ""),
    }


def _require_connectable(slug: str) -> dict[str, Any]:
    clean = _validate_slug(slug)
    with get_conn() as conn:
        ensure_connector_schema(conn)
        row = conn.execute(
            """
            SELECT slug, name, transport, auth, endpoint_url, availability
            FROM connector_catalog WHERE slug = ?
            """,
            (clean,),
        ).fetchone()
    if row is None:
        raise ConnectorError("没有这个应用", status_code=404)
    spec = _as_dict(row)
    if (
        spec.get("availability") != "available"
        or spec.get("transport") != "http"
        or spec.get("auth") not in {"token", "api_key"}
    ):
        raise ConnectorError("该应用还不能连接", status_code=400)
    if not str(spec.get("endpoint_url") or "").strip():
        raise ConnectorError("该应用还不能连接", status_code=400)
    return spec


def _validate_slug(slug: str) -> str:
    clean = (slug or "").strip().lower()
    if not _SLUG_RE.fullmatch(clean):
        raise ConnectorError("没有这个应用", status_code=404)
    return clean


def _validate_token(token: str) -> str:
    secret = (token or "").strip()
    if not secret:
        raise ConnectorError("请先粘贴 MCP key。", status_code=400)
    if not _TOKEN_RE.fullmatch(secret):
        raise ConnectorError(
            "MCP key 格式不正确。请到 tushare.pro 个人中心 → MCP Server 复制完整 key。",
            status_code=400,
        )
    return secret


def _probe_credential(session: McpHttpSession, spec: dict[str, Any]) -> None:
    if str(spec.get("slug") or "") != "tushare":
        return
    name, arguments = _TUSHARE_PROBE
    try:
        session.call_tool(name, dict(arguments))
    except McpCallError as exc:
        if exc.code in _CREDENTIAL_CODES:
            raise
        logger.info(
            "connector credential probe skipped slug=%s code=%s",
            spec.get("slug"),
            exc.code or "tool",
        )


def _discard_session(session: McpHttpSession) -> None:
    try:
        session.close()
    except Exception:
        pass


def _seed_by_slug(slug: str) -> dict[str, Any]:
    for item in CATALOG_SEED:
        if item["slug"] == slug:
            return item
    return {}


def _upsert_connection(
    conn,
    *,
    user_id: int,
    slug: str,
    credential_enc: str,
    session_id: str,
    tools_json: str,
    now: str,
) -> None:
    existing = conn.execute(
        "SELECT id FROM user_connection WHERE user_id = ? AND slug = ?",
        (user_id, slug),
    ).fetchone()
    if existing is None:
        conn.execute(
            """
            INSERT INTO user_connection (
                user_id, slug, enabled, status, credential_enc, session_id,
                tools_json, last_error, created_at, updated_at
            ) VALUES (?, ?, 1, 'connected', ?, ?, ?, '', ?, ?)
            """,
            (user_id, slug, credential_enc, session_id[:128], tools_json, now, now),
        )
        return
    conn.execute(
        """
        UPDATE user_connection
        SET enabled = 1, status = 'connected', credential_enc = ?, session_id = ?,
            tools_json = ?, last_error = '', updated_at = ?
        WHERE user_id = ? AND slug = ?
        """,
        (credential_enc, session_id[:128], tools_json, now, user_id, slug),
    )


def _connection_rows(user_id: int) -> list[dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT slug, status, enabled, tools_json
            FROM user_connection
            WHERE user_id = ?
            """,
            (int(user_id),),
        ).fetchall()
    return [_as_dict(row) for row in rows]


def _session_for(user_id: int, slug: str) -> McpHttpSession:
    key = (int(user_id), slug)
    with _SESSION_LOCK:
        current = _SESSIONS.get(key)
    if current is not None:
        return current
    secret = _load_secret(user_id, slug)
    endpoint = _endpoint_for(slug)
    session = McpHttpSession(endpoint, secret, transport=_transport_override)
    try:
        session.connect()
    except Exception as exc:  # noqa: BLE001
        raise McpCallError(redact_text(str(exc), [secret])) from None
    _remember_session(user_id, slug, session)
    return session


def _load_secret(user_id: int, slug: str) -> str:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT credential_enc FROM user_connection
            WHERE user_id = ? AND slug = ? AND status = 'connected' AND enabled = 1
            """,
            (int(user_id), slug),
        ).fetchone()
    if row is None:
        raise McpCallError("连接不可用")
    sealed = str(_as_dict(row).get("credential_enc") or "")
    try:
        secret = decrypt_secret(sealed)
    except Exception:
        raise McpCallError("连接凭证无法读取，请在连接应用里重新连接") from None
    if not secret:
        raise McpCallError("连接不可用")
    return secret


def _secrets_for_user(user_id: int, slug: str) -> list[str]:
    try:
        secret = _load_secret(user_id, slug)
    except Exception:
        return []
    return [secret] if secret else []


def _secrets_for_context(context: dict | None) -> list[str]:
    if not isinstance(context, dict):
        return []
    try:
        uid = int(context.get("user_id"))
    except (TypeError, ValueError):
        return []
    found: list[str] = []
    for row in _connection_rows(uid):
        if str(row.get("status") or "") != "connected":
            continue
        found.extend(_secrets_for_user(uid, str(row.get("slug") or "")))
    return found


def _endpoint_for(slug: str) -> str:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT endpoint_url, availability FROM connector_catalog WHERE slug = ?",
            (slug,),
        ).fetchone()
    if row is None:
        raise McpCallError("连接不可用")
    spec = _as_dict(row)
    endpoint = str(spec.get("endpoint_url") or "")
    if spec.get("availability") != "available" or not endpoint:
        raise McpCallError("连接不可用")
    return endpoint


def _remember_session(user_id: int, slug: str, session: McpHttpSession) -> None:
    key = (int(user_id), slug)
    with _SESSION_LOCK:
        previous = _SESSIONS.pop(key, None)
        _SESSIONS[key] = session
    if previous is not None and previous is not session:
        try:
            previous.close()
        except Exception:
            pass


def _forget_session(user_id: int, slug: str) -> None:
    key = (int(user_id), slug)
    with _SESSION_LOCK:
        previous = _SESSIONS.pop(key, None)
    if previous is not None:
        try:
            previous.close()
        except Exception:
            pass


def _seed_catalog(conn) -> None:
    for item in CATALOG_SEED:
        found = conn.execute(
            "SELECT slug FROM connector_catalog WHERE slug = ?",
            (item["slug"],),
        ).fetchone()
        if found is not None:
            continue
        conn.execute(
            """
            INSERT INTO connector_catalog (
                slug, name, summary, category, transport, auth,
                endpoint_url, availability, sort_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item["slug"],
                item["name"],
                item["summary"],
                item["category"],
                item["transport"],
                item["auth"],
                item["endpoint_url"],
                item["availability"],
                int(item["sort_order"]),
            ),
        )


def _public_args(arguments: dict | None) -> dict[str, Any]:
    source = arguments if isinstance(arguments, dict) else {}
    return {
        str(key): value
        for key, value in source.items()
        if not str(key).startswith("_") and str(key).lower() not in _DROP_ARG_KEYS
    }


def _load_tools(raw: Any) -> list[dict]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def _redact_value(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, list):
        return [_redact_value(item, secrets) for item in value]
    if isinstance(value, dict):
        return {str(key): _redact_value(item, secrets) for key, item in value.items()}
    return value


def _connected_count(items: list[dict]) -> int:
    return sum(1 for item in items if item.get("connected"))


def _row_enabled(row: dict) -> bool:
    return _flag(row.get("enabled"))


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value) not in {"0", "False", "false", ""}


def _as_dict(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    if isinstance(row, dict):
        return row
    try:
        return {key: row[key] for key in row.keys()}
    except Exception:
        return dict(row)


def _sql_statements(script: str) -> list[str]:
    return [part.strip() for part in script.split(";") if part.strip()]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
