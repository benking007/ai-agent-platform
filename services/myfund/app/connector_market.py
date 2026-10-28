# -*- coding: utf-8 -*-
"""用户级连接器市场：目录、凭证、工具面合并。

fin-data 优先（硬门禁，不只靠提示词）：

1. Tushare、盈米和 PandaData 的工具名归一化后若落在 A 股行情 / 日线 /
   每日指标或基金净值、基金基础资料、基金日线，就从模型工具面删掉。
   这些域的权威是内置 ``quote_a_realtime`` / ``kline_a_daily`` /
   ``stock_daily_basic`` / ``fund_nav`` / ``myfunds_quotes``。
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

from . import connector_docling
from . import connector_email
from . import connector_facade as facade
from . import connector_fmp
from . import connector_mcp
from . import connector_oauth
from . import connector_policy as policy
from . import connector_workspace
from .connector_mcp import McpCallError, McpHttpSession
from .connector_oauth import (
    ConnectorError,
    DINGDOC_MCP,
    DINGTABLE_MCP,
    DINGTALK_MCP,
    DINGTALK_SLUGS,
    GMAIL_MCP,
    GDRIVE_MCP,
    GSHEETS_MCP,
    PANDADATA_MCP,
    legacy_oauth_mode,
    mcp_url_key,
    parse_dingtalk_mcp_url,
)
from .connector_schema import MYSQL_CONNECTOR_DDL, SQLITE_CONNECTOR_DDL
from .db import _is_mysql_conn, get_conn, table_columns
from .secret_store import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)

TURN_SURFACES = frozenset({"mybot_local", "expert"})
MAX_EXPOSED_TOOLS = 64
_SLUG_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9]{16,128}$")
_API_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{15,199}$")
_EXPOSED_RE = re.compile(r"^mcp_([a-z][a-z0-9]{0,20})__([A-Za-z][A-Za-z0-9_]{0,40})$")
_REMOTE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,40}$")
_SLUG_NAME_RE = re.compile(r"^[a-z][a-z0-9]{0,20}$")
_TOKEN_QUERY_RE = re.compile(r"(?i)((?:token|tavilyApiKey|apiKey|api_key|key)=)[^&\s\"']+")
_BEARER_RE = re.compile(r"(?i)((?:authorization:\s*bearer|x-api-key:)\s*)\S+")
_STRIP_PREFIXES = ("tushare_", "query_", "get_", "ts_")
_DROP_ARG_KEYS = frozenset(
    {
        "token",
        "api_key",
        "apikey",
        "x-api-key",
        "authorization",
        "secret",
        "password",
        "auth_code",
        "email_password",
    }
)
_FINDATA_OVERLAP_SLUGS = frozenset({"tushare", "yingmi", "pandadata"})
_OVERLAP_STEMS = frozenset(
    {
        "fundnav",
        "fundsdetail",
        "funddetail",
        "fundbasic",
        "funddaily",
        "stockdaily",
        "stockquote",
        "realtimequote",
    }
)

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
    "这些范围内不要调用 Tushare、盈米或 PandaData，也不要两边各答一遍。"
    "Tushare 只用于内置工具没有覆盖的财务、股东、融资融券、资金流、期货等缺口。"
    "盈米只补基金诊断、持仓穿透和投顾分析；PandaData 只补内置没有覆盖的数据。"
    "Tavily 只做公开网页检索，不要用它回答 A 股行情、日线、估值或基金净值。"
    "FMP 只补全球公司画像和财务报表，不要用它回答 A股行情、日线、估值或基金净值。"
    "邮箱连接只读和保存草稿，不会发信。日历以已连接的钉钉办公为准。"
)

# 官方 HTTP MCP 基址。Tushare 的 key 连接时再拼到查询参数，其它家不把 key 写进目录。
TUSHARE_ENDPOINT = "https://api.tushare.pro/mcp/"
TAVILY_ENDPOINT = "https://mcp.tavily.com/mcp/"
GDRIVE_ENDPOINT = GDRIVE_MCP
GSHEETS_ENDPOINT = GSHEETS_MCP
GITHUB_ENDPOINT = "https://api.githubcopilot.com/mcp/readonly"
NOTION_ENDPOINT = "https://mcp.notion.com/mcp"
FMP_ENDPOINT = "https://financialmodelingprep.com/stable/"
YINGMI_ENDPOINT = "https://stargate.yingmi.com/mcp/v2"
PANDADATA_ENDPOINT = PANDADATA_MCP
_GITHUB_TOKEN_RE = re.compile(r"^(?:ghp_|gho_|github_pat_)[A-Za-z0-9_]{16,220}$")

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
        "slug": "tavily",
        "name": "Tavily",
        "summary": "官方 HTTP MCP。检索公开网页并保留来源链接，不回答行情和基金净值。",
        "category": "信息检索",
        "transport": "http",
        "auth": "api_key",
        "endpoint_url": TAVILY_ENDPOINT,
        "availability": "available",
        "sort_order": 15,
        "docs_url": "https://docs.tavily.com/documentation/mcp",
        "auth_url": "",
        "credential_hint": "到 tavily.com 的账户页面复制 API key。",
    },
    {
        "slug": "fmp",
        "name": "FMP",
        "summary": "Financial Modeling Prep 稳定版接口。只补全球公司画像和财务报表，不提供行情。",
        "category": "投研数据",
        "transport": "facade",
        "auth": "api_key",
        "endpoint_url": FMP_ENDPOINT,
        "availability": "available",
        "sort_order": 16,
        "docs_url": "https://site.financialmodelingprep.com/developer/docs/quickstart",
        "auth_url": "",
        "credential_hint": "到 financialmodelingprep.com 的 Dashboard 复制 API key。key 只放在请求头里。",
    },
    {
        "slug": "yingmi",
        "name": "盈米基金",
        "summary": "盈米/且慢公募基金数据 MCP。用 API Key 连接。基金净值和基金详情仍走内置数据。",
        "category": "投研数据",
        "transport": "http",
        "auth": "api_key",
        "endpoint_url": YINGMI_ENDPOINT,
        "availability": "available",
        "sort_order": 17,
        "docs_url": "https://github.com/yingmi-dev/Qieman-MCP",
        "auth_url": "",
        "credential_hint": "打开盈米 AI 开放平台（ai.yingmi.com）个人中心，复制 MCP API Key。",
    },
    {
        "slug": "pandadata",
        "name": "PandaData",
        "summary": "PandaData 远程 MCP。登录授权后对话取数。A股行情、日线和基金净值仍走内置数据。",
        "category": "投研数据",
        "transport": "http",
        "auth": "oauth",
        "endpoint_url": PANDADATA_ENDPOINT,
        "availability": "available",
        "sort_order": 18,
        "docs_url": "https://www.pandaaiquant.com/docs/data",
        "auth_url": "",
        "credential_hint": "点「登录授权」，用你的 PandaAI 账号连接。不需要在这里粘贴密钥。",
    },
    {
        "slug": "dingtalk",
        "name": "钉钉办公",
        "summary": "登录授权连接你的钉钉日历。也可以粘贴 MCP 市场的个人地址。只读，不会发消息。",
        "category": "办公协作",
        "transport": "http",
        "auth": "oauth",
        "endpoint_url": DINGTALK_MCP,
        "availability": "available",
        "sort_order": 20,
        "docs_url": "https://mcp.dingtalk.com",
        "auth_url": "",
        "credential_hint": "点「登录授权」用你的钉钉账号连接日历。待办等其他服务请到 mcp.dingtalk.com 复制带 ?key= 的个人 MCP 地址再粘贴。不需要企业应用 AppKey。",
        "paste_url": True,
    },
    {
        "slug": "dingdoc",
        "name": "钉钉文档",
        "summary": "登录授权连接你的钉钉文档，或粘贴文档服务的个人 MCP 地址。只读。",
        "category": "办公协作",
        "transport": "http",
        "auth": "oauth",
        "endpoint_url": DINGDOC_MCP,
        "availability": "available",
        "sort_order": 21,
        "docs_url": "https://mcp.dingtalk.com",
        "auth_url": "",
        "credential_hint": "点「登录授权」，或在钉钉 MCP 市场复制文档服务的 Streamable HTTP 地址（含 ?key=）粘贴到这里。",
        "paste_url": True,
    },
    {
        "slug": "dingtable",
        "name": "钉钉 AI 表格",
        "summary": "登录授权连接你的钉钉 AI 表格，或粘贴个人 MCP 地址。只读。",
        "category": "办公协作",
        "transport": "http",
        "auth": "oauth",
        "endpoint_url": DINGTABLE_MCP,
        "availability": "available",
        "sort_order": 22,
        "docs_url": "https://mcp.dingtalk.com",
        "auth_url": "",
        "credential_hint": "点「登录授权」，或在钉钉 MCP 市场复制 AI 表格的 Streamable HTTP 地址（含 ?key=）粘贴到这里。",
        "paste_url": True,
    },
    {
        "slug": "google",
        "name": "Google Drive",
        "summary": "官方 Drive MCP。用你的 Google 账号登录后查找文件并读正文。不需要平台申请 OAuth 应用。",
        "category": "办公协作",
        "transport": "http",
        "auth": "oauth",
        "endpoint_url": GDRIVE_ENDPOINT,
        "availability": "available",
        "sort_order": 30,
        "docs_url": "https://developers.google.com/workspace/drive/api/guides/configure-mcp-server",
        "auth_url": "",
        "credential_hint": "点「登录授权」，用你自己的 Google 账号连接官方 Drive MCP。不需要平台配置 OAuth 应用。",
        "install_group": "google",
    },
    {
        "slug": "gsheets",
        "name": "Google Sheets",
        "summary": "官方 Sheets MCP。用你的 Google 账号登录后读取表格。不改表格，也不需要平台申请 OAuth 应用。",
        "category": "办公协作",
        "transport": "http",
        "auth": "oauth",
        "endpoint_url": GSHEETS_ENDPOINT,
        "availability": "available",
        "sort_order": 31,
        "docs_url": "https://developers.google.com/workspace/sheets/api/guides/configure-mcp-server",
        "auth_url": "",
        "credential_hint": "点「登录授权」，用你自己的 Google 账号连接官方 Sheets MCP。不需要平台配置 OAuth 应用。",
        "install_group": "google",
    },
    {
        "slug": "docling",
        "name": "Docling",
        "summary": "平台托管的 Docling Serve。解析 PDF、Word、Excel、PPT，并带来源定位。有警告就不算完整成功。",
        "category": "文档解析",
        "transport": "facade",
        "auth": "platform",
        "endpoint_url": "",
        "availability": "available",
        "sort_order": 40,
        "docs_url": "https://docling-project.github.io/docling/usage/api_server/rest_api/",
        "auth_url": "",
        "credential_hint": "不用粘贴密钥。平台需设置 DOCLING_SERVE_URL，指向已托管的 Docling Serve。",
    },
    {
        "slug": "files",
        "name": "用户文件",
        "summary": "读取当前账号上传的文本，并把结果写到输出区。不访问别人的文件。",
        "category": "文件",
        "transport": "facade",
        "auth": "platform",
        "endpoint_url": "",
        "availability": "available",
        "sort_order": 41,
        "docs_url": "",
        "auth_url": "",
        "credential_hint": "使用当前登录会话，不用粘贴密钥。",
    },
    {
        "slug": "ledger",
        "name": "持仓台账",
        "summary": "读取 CSV 或 Excel 台账，核对资产分布和合计。写回只允许名称包含「测试」的文件。",
        "category": "投研数据",
        "transport": "facade",
        "auth": "platform",
        "endpoint_url": "",
        "availability": "available",
        "sort_order": 42,
        "docs_url": "",
        "auth_url": "",
        "credential_hint": "使用当前登录会话。台账来自你上传的 CSV 或 Excel，不拉行情。",
    },
    {
        "slug": "email",
        "name": "邮箱",
        "summary": "用邮箱地址和授权码连接 QQ、163、Gmail、Outlook、腾讯企业邮和阿里云企业邮。只读和保存草稿，不会发信。",
        "category": "办公协作",
        "transport": "facade",
        "auth": "authcode",
        "endpoint_url": "",
        "availability": "available",
        "sort_order": 49,
        "docs_url": "https://github.com/timecyber/email-mcp/blob/main/CONFIG_GUIDE.md",
        "auth_url": "",
        "credential_form": "email_authcode",
        "providers": connector_email.provider_choices(),
        "help_links": (
            {
                "label": "如何获取授权码",
                "url": "https://github.com/timecyber/email-mcp/blob/main/CONFIG_GUIDE.md",
            },
            {
                "label": "Gmail 应用专用密码",
                "url": "https://support.google.com/accounts/answer/185833",
            },
        ),
        "credential_hint": (
            "填写邮箱地址和授权码（不是登录密码）。"
            "QQ：设置 → 账户 → 开启 IMAP/SMTP 后生成授权码。"
            "163/126：设置 → POP3/SMTP/IMAP → 开启服务并获取 16 位授权码。"
            "Gmail：Google 账号 → 安全性 → 两步验证 → 应用专用密码。"
            "企业邮箱请手动选择腾讯企业邮、阿里云企业邮或网易企业邮。"
        ),
    },
    {
        "slug": "gmail",
        "name": "Gmail",
        "summary": "官方登录授权暂不可用。个人 Gmail 请改用「邮箱」，填写地址和应用专用密码。不会发信。",
        "category": "办公协作",
        "transport": "http",
        "auth": "oauth",
        "endpoint_url": GMAIL_MCP,
        "availability": "stub",
        "sort_order": 50,
        "docs_url": "https://support.google.com/accounts/answer/185833",
        "auth_url": "",
        "credential_hint": (
            "登录授权目前不可用。请打开「邮箱」，地址填 Gmail，"
            "授权码填应用专用密码：Google 账号 → 安全性 → 两步验证 → 应用专用密码。"
        ),
        "install_group": "google",
    },
    {
        "slug": "notion",
        "name": "Notion",
        "summary": "官方远程 MCP。授权后只搜索和读取页面，不改页面。",
        "category": "办公协作",
        "transport": "http",
        "auth": "oauth",
        "endpoint_url": NOTION_ENDPOINT,
        "availability": "available",
        "sort_order": 55,
        "docs_url": "https://developers.notion.com/guides/mcp/get-started-with-mcp",
        "auth_url": "",
        "credential_hint": "点「登录授权」，用你的 Notion 账号连接。未设置 NOTION_OAUTH_CLIENT_ID 时会向 Notion 动态注册。",
    },
    {
        "slug": "github",
        "name": "GitHub",
        "summary": "官方远程只读 MCP。查看仓库和 issue，不会改仓库。",
        "category": "研发协作",
        "transport": "http",
        "auth": "token",
        "endpoint_url": GITHUB_ENDPOINT,
        "availability": "available",
        "sort_order": 56,
        "docs_url": "https://github.com/github/github-mcp-server/blob/main/docs/remote-server.md",
        "auth_url": "",
        "credential_hint": "粘贴 GitHub 个人访问令牌（ghp_ 或 github_pat_）。连接的是只读地址。",
    },
)

_CREDENTIAL_CODES = frozenset({"missing_token", "invalid_token"})
# tools/list 不校验 key。用一天交易日历探测，只有凭证类失败才拒绝入库。
_TUSHARE_PROBE = ("trade_cal", {"exchange": "SSE", "start_date": "20260105", "end_date": "20260105"})
_YINGMI_PROBE = ("GetCurrentTime", {})

_SESSION_LOCK = threading.Lock()
_SESSIONS: dict[tuple[int, str], McpHttpSession] = {}
_transport_override: connector_mcp.Transport | None = None


def set_mcp_transport(transport: connector_mcp.Transport | None) -> None:
    """测试注入出站传输。生产路径保持 None。"""

    global _transport_override
    _transport_override = transport
    connector_oauth.set_oauth_transport(transport)


def reset_connector_runtime() -> None:
    global _transport_override
    _transport_override = None
    connector_oauth.reset_oauth_runtime()
    connector_email.set_mail_transport(None)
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


def _overlap_stem(name: str) -> str:
    """把 camelCase / 连字符收成小写词干，便于认盈米的 BatchGetFundNavHistory。"""

    compact = re.sub(r"[^a-z0-9]", "", (name or "").lower())
    for prefix in ("batchget", "get", "query", "batch"):
        if compact.startswith(prefix) and len(compact) > len(prefix):
            return compact[len(prefix) :]
    return compact


def tushare_overlaps_builtin(name: str) -> bool:
    """True 表示这条远程工具会和 fin-data / iFund 抢同一类答案。

    Tushare、盈米和 PandaData 共用这份名单。盈米的净值历史和基金详情
    是 camelCase，归一化后对不上 ``fund_nav``，所以再看词干。
    """

    norm = normalize_remote_tool_name(name)
    if norm in _A_SHARE_FUND_BASICS:
        return True
    if norm.startswith("fund_nav"):
        return True
    if norm.startswith("rt_min") or norm.startswith("rt_k"):
        return True
    stem = _overlap_stem(name)
    if stem in _OVERLAP_STEMS or stem.startswith("fundnav"):
        return True
    return False


def tool_alias(name: str) -> str:
    """暴露名只保留字母数字和下划线，调用时再映射回上游原名。"""

    text = re.sub(r"[^A-Za-z0-9_]", "_", name or "")
    text = re.sub(r"_+", "_", text).strip("_")
    if not _REMOTE_NAME_RE.fullmatch(text):
        return ""
    return text


def exposed_tool_name(slug: str, remote: str) -> str | None:
    if not _SLUG_NAME_RE.fullmatch(slug or ""):
        return None
    alias = tool_alias(remote)
    if not alias:
        return None
    name = f"mcp_{slug}__{alias}"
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
        if slug in _FINDATA_OVERLAP_SLUGS and tushare_overlaps_builtin(remote):
            continue
        if not facade.google_tool_allowed(slug, remote, tool):
            continue
        if not policy.remote_allowed(slug, remote):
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
        elif slug == "tavily":
            description = (
                f"{description} 保留来源链接和时间。不要用于行情、日线、估值或基金净值。"
            )
        elif slug == "fmp":
            description = (
                f"{description} 只读全球财务。不要用于 A股行情、日线、估值或基金净值。"
            )
        elif slug in {"yingmi", "pandadata"}:
            description = (
                f"{description} 缺口数据：A股行情、日线、估值、基金净值和基金基础资料"
                "请用内置 fin-data / iFund，不要用本工具重复查询。"
            )
        elif slug == "github":
            description = f"{description} 只读。不要用它改仓库、开 issue 或合并。"
        elif slug == "notion":
            description = f"{description} 只读。不要用它修改页面。"
        elif slug in {"gmail", "email"}:
            description = f"{description} 只读或保存草稿，不会发信。"
        elif slug in {"dingtalk", "dingdoc", "dingtable"}:
            description = f"{description} 只读。不要用它发消息或改文档。"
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
        _ensure_pkce_column(owned)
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


def connect_user(
    user_id: int,
    slug: str,
    token: str,
    *,
    email: str = "",
    provider: str = "",
) -> dict[str, Any]:
    uid = int(user_id)
    clean = _validate_slug(slug)
    if clean in DINGTALK_SLUGS and (token or "").strip().lower().startswith("https://"):
        spec = _require_oauth_spec(clean)
        return _connect_pasted_ding(uid, spec, token)
    spec = _require_connectable(slug)
    if spec.get("auth") == "platform":
        return _connect_platform(uid, spec)
    if spec.get("transport") == "facade" and spec.get("auth") == "authcode":
        return _connect_email(uid, spec, token, email, provider)
    if spec.get("transport") == "facade":
        return _connect_fmp(uid, spec, token)
    secret = _validate_secret(spec, token)
    session = McpHttpSession(
        str(spec["endpoint_url"]),
        secret,
        transport=_transport_override,
        auth=_session_auth(str(spec["slug"])),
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
        if spec.get("slug") == "github" and exc.code in _CREDENTIAL_CODES:
            raise ConnectorError(
                "GitHub 拒绝了这个令牌。请确认它仍有效，并且具有读取仓库的权限。",
                status_code=400,
            ) from None
        if spec.get("slug") == "yingmi" and exc.code in _CREDENTIAL_CODES:
            raise ConnectorError(
                "盈米拒绝了这个 API Key。请到盈米 AI 开放平台个人中心复制完整 key。",
                status_code=400,
            ) from None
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
    if not stored:
        _discard_session(session)
        raise ConnectorError("没有发现可用工具。", status_code=502)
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


def _connect_platform(user_id: int, spec: dict[str, Any]) -> dict[str, Any]:
    slug = str(spec["slug"])
    if slug == "docling":
        connector_docling.probe()
        tools = connector_docling.tool_defs()
    elif slug == "files":
        tools = connector_workspace.file_tools()
    elif slug == "ledger":
        tools = connector_workspace.ledger_tools()
    else:
        raise ConnectorError("该应用还不能连接", status_code=400)
    return _finish_connect(user_id, slug, "platform", tools, "platform")


def _connect_email(
    user_id: int,
    spec: dict[str, Any],
    token: str,
    email: str,
    provider: str,
) -> dict[str, Any]:
    cred = connector_email.build_credential(email, token, provider)
    try:
        connector_email.probe(cred)
    except ConnectorError:
        raise
    except Exception:
        logger.warning(
            "email connect failed user_id=%s provider=%s",
            int(user_id),
            cred.get("provider") or "",
        )
        raise ConnectorError(connector_email.NETWORK_FAILED, status_code=502) from None
    secret = json.dumps(cred, ensure_ascii=False, separators=(",", ":"))
    return _finish_connect(
        int(user_id),
        str(spec["slug"]),
        secret,
        connector_email.tool_defs(),
        "facade",
        secrets=connector_email.secret_values(cred),
    )


def _connect_fmp(user_id: int, spec: dict[str, Any], token: str) -> dict[str, Any]:
    secret = _validate_secret(spec, token)
    connector_fmp.probe(secret)
    return _finish_connect(
        user_id,
        str(spec["slug"]),
        secret,
        connector_fmp.tool_defs(),
        "facade",
        secrets=[secret],
    )


def _finish_connect(
    user_id: int,
    slug: str,
    secret: str,
    tools: list[dict],
    session_id: str,
    secrets: list[str] | None = None,
) -> dict[str, Any]:
    stored = sanitize_tool_defs(tools, secrets or [])
    if not stored:
        raise ConnectorError("没有发现可用工具。", status_code=502)
    now = _now()
    sealed = encrypt_secret(secret)
    with get_conn() as conn:
        ensure_connector_schema(conn)
        _upsert_connection(
            conn,
            user_id=int(user_id),
            slug=slug,
            credential_enc=sealed,
            session_id=session_id,
            tools_json=json.dumps(stored, ensure_ascii=False),
            now=now,
        )
    logger.info("connector connected user_id=%s slug=%s tools=%s", user_id, slug, len(stored))
    return _connection_payload(int(user_id), slug)


def _ensure_pkce_column(conn) -> None:
    cols = table_columns(conn, "connector_oauth_state")
    if not cols or "pkce_verifier" in cols:
        return
    if _is_mysql_conn(conn):
        conn.execute(
            "ALTER TABLE connector_oauth_state "
            "ADD COLUMN pkce_verifier VARCHAR(160) NOT NULL DEFAULT ''"
        )
        return
    conn.execute(
        "ALTER TABLE connector_oauth_state ADD COLUMN pkce_verifier TEXT NOT NULL DEFAULT ''"
    )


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


def begin_oauth(user_id: int, slug: str, base_url: str) -> str:
    spec = _require_oauth_spec(slug)
    return connector_oauth.build_authorize_url(int(user_id), str(spec["slug"]), base_url)


def begin_google_install(user_id: int, apps: list[str], base_url: str) -> str:
    """勾选多个 Google 应用后，从第一个资源开始授权。

    每个官方 MCP 是独立受保护资源，回调里再跳到下一个资源。
    第一次发现授权服务器时如果没有动态注册入口，会原样返回
    「还没有开放免申请登录」，不会写成已连接。
    """

    selected = connector_oauth.normalize_google_install(apps)
    for slug in selected:
        _require_oauth_spec(slug)
    first, rest = selected[0], tuple(selected[1:])
    return connector_oauth.build_authorize_url(
        int(user_id),
        first,
        base_url,
        pending=rest,
    )


def complete_oauth(code: str, state: str, base_url: str) -> tuple[str, str]:
    """返回 (刚连上的 slug, 下一个授权地址)。没有后续时第二个为空。"""

    uid, slug, pkce, pending = connector_oauth.consume_state(state)
    spec = _require_oauth_spec(slug)
    cred = connector_oauth.exchange_code(slug, code, base_url, pkce=pkce)
    tools, cred, session = _establish_oauth(spec, cred)
    if not tools:
        if session is not None:
            _discard_session(session)
        raise ConnectorError("授权完成，但没有可用工具。", status_code=502)
    secrets = connector_oauth.credential_secrets(
        json.dumps(cred, ensure_ascii=False, separators=(",", ":"))
    )
    stored = sanitize_tool_defs(tools, secrets)
    sealed = encrypt_secret(json.dumps(cred, ensure_ascii=False, separators=(",", ":")))
    now = _now()
    with get_conn() as conn:
        ensure_connector_schema(conn)
        _upsert_connection(
            conn,
            user_id=int(uid),
            slug=slug,
            credential_enc=sealed,
            session_id=str(cred.get("mode") or "oauth")[:128],
            tools_json=json.dumps(stored, ensure_ascii=False),
            now=now,
        )
    if session is not None:
        _remember_session(int(uid), slug, session)
    logger.info(
        "connector oauth connected user_id=%s slug=%s tools=%s mode=%s",
        uid,
        slug,
        len(stored),
        cred.get("mode") or "",
    )
    return slug, _continue_google(int(uid), pending, base_url)


def _continue_google(user_id: int, pending: tuple[str, ...], base_url: str) -> str:
    if not pending:
        return ""
    nxt = pending[0]
    try:
        _require_oauth_spec(nxt)
        return connector_oauth.build_authorize_url(
            user_id,
            nxt,
            base_url,
            pending=pending[1:],
        )
    except ConnectorError as exc:
        raise ConnectorError(
            f"上一个 Google 应用已连接。继续安装时失败：{exc}",
            status_code=exc.status_code,
        ) from None


def _establish_oauth(spec: dict[str, Any], cred: dict[str, Any]):
    return _mcp_bearer_session(spec, cred)


def _connect_pasted_ding(user_id: int, spec: dict[str, Any], raw_url: str) -> dict[str, Any]:
    url = parse_dingtalk_mcp_url(raw_url)
    key = mcp_url_key(url)
    session = McpHttpSession(url, key, transport=_transport_override, auth="url")
    slug = str(spec["slug"])
    try:
        remote = session.connect()
    except McpCallError as exc:
        _discard_session(session)
        raise ConnectorError(str(exc), status_code=502) from None
    visible = _visible_remote_tools(slug, remote)
    if not visible:
        _discard_session(session)
        raise ConnectorError("这个地址没有可用的只读工具。", status_code=502)
    cred = {
        "v": 1,
        "mode": "mcp_url",
        "mcp_url": url,
        "access_token": "",
        "refresh_token": "",
        "expires_at": 0,
        "resource": url,
    }
    secrets = connector_oauth.credential_secrets(json.dumps(cred, ensure_ascii=False))
    stored = sanitize_tool_defs(visible, secrets)
    sealed = encrypt_secret(json.dumps(cred, ensure_ascii=False, separators=(",", ":")))
    now = _now()
    with get_conn() as conn:
        ensure_connector_schema(conn)
        _upsert_connection(
            conn,
            user_id=int(user_id),
            slug=slug,
            credential_enc=sealed,
            session_id="mcp_url",
            tools_json=json.dumps(stored, ensure_ascii=False),
            now=now,
        )
    _remember_session(int(user_id), slug, session)
    logger.info("connector mcp url connected user_id=%s slug=%s tools=%s", user_id, slug, len(stored))
    return _connection_payload(int(user_id), slug)


def _mcp_bearer_session(spec: dict[str, Any], cred: dict[str, Any]):
    slug = str(spec["slug"])
    endpoint = str(cred.get("resource") or spec.get("endpoint_url") or "")
    token = str(cred.get("access_token") or "")
    session = McpHttpSession(endpoint, token, transport=_transport_override, auth="bearer")
    try:
        remote = session.connect()
    except McpCallError as exc:
        _discard_session(session)
        if exc.code in _CREDENTIAL_CODES:
            raise ConnectorError("授权凭证被拒绝，请重新登录授权。", status_code=502) from None
        raise ConnectorError("远程 MCP 没有接受这次授权，请重新连接。", status_code=502) from None
    visible = _visible_remote_tools(slug, remote)
    if not visible:
        _discard_session(session)
        raise ConnectorError("授权完成，但没有可用的只读工具。", status_code=502)
    updated = dict(cred)
    updated["mode"] = "mcp"
    return visible, updated, session


def _visible_remote_tools(slug: str, remote: list[dict]) -> list[dict]:
    visible: list[dict] = []
    for item in remote:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not facade.google_tool_allowed(slug, name, item):
            continue
        if not policy.remote_allowed(slug, name):
            continue
        visible.append(item)
    return visible


async def invoke_connector_tool(
    name: str,
    arguments: dict | None,
    context: dict | None,
) -> str | None:
    parsed = parse_exposed_name(name)
    if parsed is None:
        return None
    slug, alias = parsed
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
    tool = _stored_tool(uid, slug, alias)
    if tool is None:
        return f"未知工具: {name}"
    clean_args = _public_args(arguments)
    secrets = _secrets_for_user(uid, slug)
    remote = str(tool.get("name") or alias)

    def _call() -> str:
        if slug in {"files", "ledger"}:
            return connector_workspace.invoke(slug, remote, clean_args, uid)
        if slug == "docling":
            return connector_docling.invoke(remote, clean_args, uid)
        if slug == "fmp":
            cred = _fresh_credential(uid, slug)
            return connector_fmp.invoke(remote, clean_args, cred)
        if slug == "email":
            cred = _fresh_credential(uid, slug)
            return connector_email.invoke(remote, clean_args, cred)
        if tool.get("local"):
            cred = _fresh_credential(uid, slug)
            return facade.invoke(slug, remote, clean_args, cred)
        if not policy.remote_allowed(slug, remote):
            raise ConnectorError("这个工具只允许只读调用。", status_code=400)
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
        item = {
            "name": remote[:80],
            "description": redact_text(tool.get("description") or "", secrets)[:2000],
            "inputSchema": schema,
        }
        if tool.get("local") is True:
            item["local"] = True
        out.append(item)
    return out


def _connection_payload(user_id: int, slug: str) -> dict[str, Any]:
    catalog = list_catalog(user_id)
    item = next((row for row in catalog if row["slug"] == slug), None)
    if item is None:
        raise ConnectorError("没有这个应用", status_code=404)
    item = dict(item)
    item["connected_count"] = _connected_count(catalog)
    return item


def _public_links(meta: dict[str, Any]) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    for item in meta.get("help_links") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "")
        label = str(item.get("label") or "").strip()
        if label and url.startswith("https://"):
            links.append({"label": label[:80], "url": url[:300]})
    return links


def _public_providers(meta: dict[str, Any]) -> list[dict[str, str]]:
    choices: list[dict[str, str]] = []
    for item in meta.get("providers") or []:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip()
        label = str(item.get("label") or "").strip()
        if pid and label:
            choices.append({"id": pid[:32], "label": label[:40]})
    return choices


def _public_catalog_row(row: dict[str, Any]) -> dict[str, Any]:
    status = str(row.get("conn_status") or "")
    enabled = _flag(row.get("conn_enabled"))
    connected = status == "connected" and enabled
    meta = _seed_by_slug(str(row.get("slug") or ""))
    tools = select_exposed_tools(
        str(row.get("slug") or ""),
        _load_tools(row.get("tools_json")) if connected else [],
    )
    payload = {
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
        "paste_url": bool(meta.get("paste_url")),
        "credential_form": str(meta.get("credential_form") or ""),
        "providers": _public_providers(meta),
        "help_links": _public_links(meta),
    }
    group = str(meta.get("install_group") or "")
    if group:
        payload["install_group"] = group
    return payload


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
    if spec.get("auth") == "oauth":
        if spec.get("slug") in DINGTALK_SLUGS:
            raise ConnectorError(
                "钉钉请使用登录授权，或粘贴 mcp-gw.dingtalk.com 的个人 MCP 地址。",
                status_code=400,
            )
        raise ConnectorError("这个应用要走登录授权，不能在这里粘贴密钥。", status_code=400)
    if spec.get("availability") != "available":
        raise ConnectorError("该应用还不能连接", status_code=400)
    if spec.get("auth") == "platform" and spec.get("transport") == "facade":
        return spec
    if spec.get("transport") == "facade" and spec.get("auth") in {"api_key", "authcode"}:
        return spec
    if spec.get("transport") != "http" or spec.get("auth") not in {"token", "api_key"}:
        raise ConnectorError("该应用还不能连接", status_code=400)
    if not str(spec.get("endpoint_url") or "").strip():
        raise ConnectorError("该应用还不能连接", status_code=400)
    return spec


def _validate_slug(slug: str) -> str:
    clean = (slug or "").strip().lower()
    if not _SLUG_RE.fullmatch(clean):
        raise ConnectorError("没有这个应用", status_code=404)
    return clean


def _require_oauth_spec(slug: str) -> dict[str, Any]:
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
    if spec.get("availability") != "available" or spec.get("auth") != "oauth":
        if clean == "gmail":
            raise ConnectorError(
                "Gmail 登录授权暂不可用。请改用「邮箱」，用邮箱地址和应用专用密码连接。",
                status_code=400,
            )
        raise ConnectorError("该应用还不能授权", status_code=400)
    if spec.get("transport") == "http" and not str(spec.get("endpoint_url") or "").strip():
        raise ConnectorError("该应用还不能授权", status_code=400)
    return spec


def _validate_secret(spec: dict[str, Any], token: str) -> str:
    secret = (token or "").strip()
    slug = str(spec.get("slug") or "")
    if slug == "github":
        if not secret:
            raise ConnectorError("请先粘贴个人访问令牌。", status_code=400)
        if not _GITHUB_TOKEN_RE.fullmatch(secret):
            raise ConnectorError(
                "个人访问令牌格式不正确。请在 GitHub 的 Settings → Developer settings → "
                "Personal access tokens 复制 ghp_ 或 github_pat_ 开头的令牌。",
                status_code=400,
            )
        return secret
    if slug == "fmp":
        if not secret:
            raise ConnectorError("请先粘贴 API key。", status_code=400)
        if not _API_KEY_RE.fullmatch(secret):
            raise ConnectorError(
                "API key 格式不正确。请到 financialmodelingprep.com 的 Dashboard 复制完整 key。",
                status_code=400,
            )
        return secret
    if slug == "yingmi":
        if not secret:
            raise ConnectorError("请先粘贴 API key。", status_code=400)
        if not _API_KEY_RE.fullmatch(secret):
            raise ConnectorError(
                "API key 格式不正确。请到盈米 AI 开放平台个人中心复制完整 MCP API Key。",
                status_code=400,
            )
        return secret
    if spec.get("auth") == "api_key":
        if not secret:
            raise ConnectorError("请先粘贴 API key。", status_code=400)
        if not _API_KEY_RE.fullmatch(secret):
            raise ConnectorError(
                "API key 格式不正确。请到 tavily.com 复制完整 key。",
                status_code=400,
            )
        return secret
    if not secret:
        raise ConnectorError("请先粘贴 MCP key。", status_code=400)
    if not _TOKEN_RE.fullmatch(secret):
        raise ConnectorError(
            "MCP key 格式不正确。请到 tushare.pro 个人中心 → MCP Server 复制完整 key。",
            status_code=400,
        )
    return secret


def _session_auth(slug: str) -> str:
    if slug == "yingmi":
        return "x-api-key"
    if slug == "github":
        return "bearer"
    spec = _seed_by_slug(slug)
    if spec.get("auth") in {"api_key", "oauth"}:
        return "bearer"
    return "query"


def _probe_credential(session: McpHttpSession, spec: dict[str, Any]) -> None:
    slug = str(spec.get("slug") or "")
    if slug == "tushare":
        name, arguments = _TUSHARE_PROBE
    elif slug == "yingmi":
        name, arguments = _YINGMI_PROBE
    else:
        return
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
    cred = _fresh_credential(user_id, slug)
    key = (int(user_id), slug)
    with _SESSION_LOCK:
        current = _SESSIONS.get(key)
    if current is not None:
        return current
    if str(cred.get("mode") or "") == "mcp_url":
        endpoint = str(cred.get("mcp_url") or "")
        secret = connector_oauth.mcp_url_key(endpoint)
        auth = "url"
    else:
        secret = str(cred.get("access_token") or cred.get("api_key") or "")
        endpoint = str(cred.get("resource") or "") or _endpoint_for(slug)
        auth = _session_auth(slug)
    session = McpHttpSession(
        endpoint,
        secret,
        transport=_transport_override,
        auth=auth,
    )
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
    return connector_oauth.credential_secrets(secret)


def _fresh_credential(user_id: int, slug: str) -> dict[str, Any]:
    raw = _load_secret(user_id, slug)
    cred = connector_oauth.parse_credential(raw)
    if cred.get("v") != 1:
        return cred
    if legacy_oauth_mode(slug, cred):
        raise McpCallError("这是旧的平台应用授权，已经停用。请在连接应用里重新登录授权。")
    before = str(cred.get("access_token") or "")
    updated = connector_oauth.refresh_if_needed(int(user_id), slug, cred)
    if str(updated.get("access_token") or "") != before:
        _forget_session(int(user_id), slug)
    return updated


def _stored_tool(user_id: int, slug: str, alias: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT tools_json FROM user_connection
            WHERE user_id = ? AND slug = ? AND status = 'connected' AND enabled = 1
            """,
            (int(user_id), slug),
        ).fetchone()
    if row is None:
        return None
    for tool in _load_tools(_as_dict(row).get("tools_json")):
        if tool_alias(str(tool.get("name") or "")) == alias:
            return tool
    return None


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
            conn.execute(
                """
                UPDATE connector_catalog
                SET name = ?, summary = ?, category = ?, transport = ?, auth = ?,
                    endpoint_url = ?, availability = ?, sort_order = ?
                WHERE slug = ?
                """,
                (
                    item["name"],
                    item["summary"],
                    item["category"],
                    item["transport"],
                    item["auth"],
                    item["endpoint_url"],
                    item["availability"],
                    int(item["sort_order"]),
                    item["slug"],
                ),
            )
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
