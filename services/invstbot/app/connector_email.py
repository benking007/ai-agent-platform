# -*- coding: utf-8 -*-
"""六张独立邮箱卡：邮箱地址 + 授权码 / 应用专用密码。

每张卡固定一个服务商，可以同时连接。企业邮不接入。
主机、端口和「163 走 POP3」来自 timecyber/email-mcp（MIT）：
https://github.com/timecyber/email-mcp
配置说明：https://github.com/timecyber/email-mcp/blob/main/CONFIG_GUIDE.md

这里是 Python 门面，不启动 ``npx mcp-email``。myfund API 没有 stdio MCP 宿主，
也不在请求路径里拉 Node 包。授权码只在连接时写入 secret_store。
工具参数不接收密码。``create_draft`` 只做 IMAP APPEND，不调用 SMTP 发信。
"""
from __future__ import annotations

import imaplib
import logging
import poplib
import re
import smtplib
import ssl
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import formatdate, parsedate_to_datetime
from typing import Any, Iterator

from .connector_oauth import ConnectorError

logger = logging.getLogger(__name__)

AUTH_REJECTED = (
    "授权码被拒绝。请确认已开启 IMAP/SMTP（或 POP3），"
    "并且粘贴的是授权码或应用专用密码，不是登录密码。"
)
NETWORK_FAILED = "邮箱服务器暂时连不上，请稍后再试。"
NO_TLS = "邮件服务器没有提供加密，已拒绝提交授权码。"
DRAFT_MISSING = "没有找到草稿箱。草稿没有保存，也没有发信。"

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24}$")
_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9+/=_.\-@#$%]{7,127}$")
_UID_RE = re.compile(r"^[0-9]{1,20}$")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_TIMEOUT = 20.0
_BODY_CAP = 4000
_FETCH_CAP = 1_000_000


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int
    # 上游 secure 标记。587 实际走 STARTTLS，见 smtp_security。
    secure: bool


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    domains: tuple[str, ...]
    smtp: Endpoint
    imap: Endpoint
    pop3: Endpoint
    use_pop3: bool

    @property
    def read_protocol(self) -> str:
        return "pop3" if self.use_pop3 else "imap"

    @property
    def read_endpoint(self) -> Endpoint:
        return self.pop3 if self.use_pop3 else self.imap


# 与 email-mcp EMAIL_CONFIGS 对齐，只保留个人邮箱。foxmail.com 走 QQ 服务器。
# 腾讯企业邮、网易企业邮、阿里云邮箱和阿里云企业邮不接入。
PROVIDER_LIST: tuple[Provider, ...] = (
    Provider(
        "qq",
        "QQ 邮箱",
        ("qq.com", "foxmail.com"),
        Endpoint("smtp.qq.com", 587, False),
        Endpoint("imap.qq.com", 993, True),
        Endpoint("pop.qq.com", 995, True),
        False,
    ),
    Provider(
        "163",
        "网易邮箱（163 / 126 / yeah）",
        ("163.com", "126.com", "yeah.net"),
        Endpoint("smtp.163.com", 465, True),
        Endpoint("imap.163.com", 993, True),
        Endpoint("pop.163.com", 995, True),
        True,
    ),
    Provider(
        "gmail",
        "Gmail",
        ("gmail.com", "googlemail.com"),
        # 上游写成 secure=true 且端口 587。nodemailer 会把它当隐式 TLS。
        # Google 应用专用密码文档是 587 + STARTTLS，这里按 STARTTLS 连。
        Endpoint("smtp.gmail.com", 587, True),
        Endpoint("imap.gmail.com", 993, True),
        Endpoint("pop.gmail.com", 995, True),
        False,
    ),
    Provider(
        "outlook",
        "Outlook / Hotmail",
        ("outlook.com", "hotmail.com", "live.com", "msn.com"),
        Endpoint("smtp-mail.outlook.com", 587, False),
        Endpoint("outlook.office365.com", 993, True),
        Endpoint("outlook.office365.com", 995, True),
        False,
    ),
    Provider(
        "sina",
        "新浪邮箱",
        ("sina.com", "sina.cn"),
        Endpoint("smtp.sina.com", 587, False),
        Endpoint("imap.sina.com", 993, True),
        Endpoint("pop.sina.com", 995, True),
        False,
    ),
    Provider(
        "sohu",
        "搜狐邮箱",
        ("sohu.com",),
        # 上游是 25 且 secure=false。这里仍登记这个端口，但登录前必须升到 STARTTLS。
        Endpoint("smtp.sohu.com", 25, False),
        Endpoint("imap.sohu.com", 993, True),
        Endpoint("pop.sohu.com", 995, True),
        False,
    ),
)

PROVIDERS: dict[str, Provider] = {item.id: item for item in PROVIDER_LIST}
ALLOWED_HOSTS = frozenset(
    host
    for item in PROVIDER_LIST
    for host in (item.smtp.host, item.imap.host, item.pop3.host)
)

_GUIDE = "https://github.com/timecyber/email-mcp/blob/main/CONFIG_GUIDE.md"
_GMAIL_APP = "https://support.google.com/accounts/answer/185833"
_GUIDE_LINKS = ({"label": "如何获取授权码", "url": _GUIDE},)
_GMAIL_LINKS = (
    {"label": "如何获取授权码", "url": _GUIDE},
    {"label": "Gmail 应用专用密码", "url": _GMAIL_APP},
)


@dataclass(frozen=True)
class Mailbox:
    slug: str
    provider_id: str
    name: str
    summary: str
    hint: str
    placeholder: str
    sort_order: int
    help_links: tuple[dict[str, str], ...]


# 市场主入口。slug 不能带连字符，工具名是 mcp_{slug}__。
MAILBOXES: tuple[Mailbox, ...] = (
    Mailbox(
        "qqmail",
        "qq",
        "QQ 邮箱",
        "用 QQ 或 Foxmail 地址和授权码连接。只读和保存草稿，不会发信。",
        "填写 QQ 邮箱或 foxmail.com 地址，以及授权码（不是 QQ 密码）。"
        "设置 → 账户 → 开启 IMAP/SMTP 后生成授权码。",
        "name@qq.com",
        43,
        _GUIDE_LINKS,
    ),
    Mailbox(
        "netease",
        "163",
        "网易邮箱（163 / 126 / yeah）",
        "用 163、126 或 yeah.net 地址和授权码连接。按 POP3 收信，不能保存草稿，也不会发信。",
        "填写 163.com、126.com 或 yeah.net 地址，以及授权码（不是登录密码）。"
        "设置 → POP3/SMTP/IMAP → 开启服务并获取授权码。",
        "name@163.com",
        44,
        _GUIDE_LINKS,
    ),
    Mailbox(
        "gmailbox",
        "gmail",
        "Gmail",
        "用 Gmail 地址和应用专用密码连接。只读和保存草稿，不会发信。",
        "填写 Gmail 地址和应用专用密码（不是登录密码）。"
        "Google 账号 → 安全性 → 两步验证 → 应用专用密码。",
        "name@gmail.com",
        45,
        _GMAIL_LINKS,
    ),
    Mailbox(
        "outlook",
        "outlook",
        "Outlook / Hotmail",
        "用 Outlook、Hotmail、Live 或 MSN 地址和应用专用密码连接。只读和保存草稿，不会发信。",
        "填写 Outlook、Hotmail、Live 或 MSN 地址，以及应用专用密码（不是登录密码）。",
        "name@outlook.com",
        46,
        _GUIDE_LINKS,
    ),
    Mailbox(
        "sinamail",
        "sina",
        "新浪邮箱",
        "用 sina.com 或 sina.cn 地址和授权码连接。只读和保存草稿，不会发信。",
        "填写新浪邮箱地址和授权码（不是登录密码）。",
        "name@sina.com",
        47,
        _GUIDE_LINKS,
    ),
    Mailbox(
        "sohumail",
        "sohu",
        "搜狐邮箱",
        "用 sohu.com 地址和授权码连接。只读和保存草稿，不会发信。",
        "填写搜狐邮箱地址和授权码（不是登录密码）。",
        "name@sohu.com",
        48,
        _GUIDE_LINKS,
    ),
)
MAILBOX_BY_SLUG: dict[str, Mailbox] = {item.slug: item for item in MAILBOXES}
MAILBOX_SLUGS = frozenset(MAILBOX_BY_SLUG)
# 旧的聚合卡不再出现在市场里。已经连上的凭证仍可调用，直到用户改连六张卡。
LEGACY_EMAIL_SLUG = "email"

# 模型能看见的名字。发信不在里面：市场里的 Gmail 规则是草稿可留、不会发信。
EXPOSED_TOOLS = frozenset(
    {
        "get_recent_emails",
        "get_email_content",
        "test_email_connection",
        "list_supported_providers",
        "create_draft",
    }
)

_transport: Any = None


def set_mail_transport(transport: Any) -> None:
    """测试注入。生产路径保持 None，走标准库 SMTP/IMAP/POP3。"""

    global _transport
    _transport = transport


def get_transport() -> Any:
    return _transport if _transport is not None else _STDLIB


def is_mailbox_slug(slug: str) -> bool:
    return slug in MAILBOX_SLUGS or slug == LEGACY_EMAIL_SLUG


def catalog_entries() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for box in MAILBOXES:
        provider = PROVIDERS[box.provider_id]
        rows.append(
            {
                "slug": box.slug,
                "name": box.name,
                "summary": box.summary,
                "category": "办公协作",
                "transport": "facade",
                "auth": "authcode",
                "endpoint_url": "",
                "availability": "available",
                "sort_order": box.sort_order,
                "docs_url": _GMAIL_APP if provider.id == "gmail" else _GUIDE,
                "auth_url": "",
                "credential_form": "email_authcode",
                "email_placeholder": box.placeholder,
                "help_links": box.help_links,
                "credential_hint": box.hint,
            }
        )
    return rows


def smtp_security(endpoint: Endpoint) -> str:
    """465 隐式 TLS。587 以及明文端口一律 STARTTLS，登录前不发授权码。"""

    if endpoint.port == 465:
        return "ssl"
    return "starttls"


def build_credential(email: str, auth_code: str, provider: str, *, bound: bool = False) -> dict[str, str]:
    address = _clean_email(email)
    code = _clean_code(auth_code)
    chosen = resolve_provider(address, provider)
    if bound:
        domain = address.split("@", 1)[1].lower()
        if domain not in chosen.domains:
            names = "、".join(chosen.domains)
            raise ConnectorError(
                f"「{chosen.label}」只接受 {names}。请换到对应的邮箱卡片。",
                status_code=400,
            )
    return {
        "mode": "email_authcode",
        "email": address,
        "auth_code": code,
        "provider": chosen.id,
    }


def credential_from_any(cred: dict[str, Any] | str) -> dict[str, str]:
    data: Any = cred
    if isinstance(cred, str):
        data = _load_json(cred)
    elif isinstance(cred, dict) and cred.get("mode") != "email_authcode":
        blob = str(cred.get("api_key") or cred.get("access_token") or "")
        data = _load_json(blob) if blob.strip().startswith("{") else None
    if not isinstance(data, dict) or data.get("mode") != "email_authcode":
        raise ConnectorError("邮箱凭证无效，请在连接应用里重新连接。", status_code=400)
    address = _clean_email(str(data.get("email") or ""))
    code = _clean_code(str(data.get("auth_code") or ""))
    chosen = resolve_provider(address, str(data.get("provider") or ""))
    return {
        "mode": "email_authcode",
        "email": address,
        "auth_code": code,
        "provider": chosen.id,
    }


def secret_values(cred: dict[str, Any]) -> list[str]:
    code = str(cred.get("auth_code") or "")
    return [code] if len(code) >= 8 else []


def resolve_provider(email: str, provider: str) -> Provider:
    manual = (provider or "").strip().lower()
    if manual in {"", "auto"}:
        domain = email.split("@", 1)[1].lower()
        for item in PROVIDER_LIST:
            if domain in item.domains:
                return item
        raise ConnectorError(
            "这个地址对不上已接入的邮箱。请使用 QQ、网易、Gmail、Outlook、新浪或搜狐对应的卡片。",
            status_code=400,
        )
    found = PROVIDERS.get(manual)
    if found is None:
        raise ConnectorError("这个邮箱服务商已经不再接入。", status_code=400)
    return found


def probe(cred: dict[str, str]) -> None:
    """连接时登录 SMTP 和收信服务器。失败不落库。"""

    provider = PROVIDERS[cred["provider"]]
    transport = get_transport()
    _call_login(
        lambda: transport.smtp_login(
            host=provider.smtp.host,
            port=provider.smtp.port,
            mode=smtp_security(provider.smtp),
            user=cred["email"],
            password=cred["auth_code"],
        ),
        provider.id,
    )
    read = provider.read_endpoint
    _call_login(
        lambda: transport.receive_login(
            protocol=provider.read_protocol,
            host=read.host,
            port=read.port,
            user=cred["email"],
            password=cred["auth_code"],
        ),
        provider.id,
    )


def tool_defs() -> list[dict]:
    note = "只读或保存草稿，不会发信。"
    return [
        _tool(
            "list_supported_providers",
            f"列出可连接的邮箱服务商和服务器。{note}",
            {},
            [],
        ),
        _tool(
            "test_email_connection",
            f"用已保存的授权码测试发信和收信登录。不会发出邮件。{note}",
            {},
            [],
        ),
        _tool(
            "get_recent_emails",
            f"列出最近邮件的发件人、主题和 uid。{note}",
            {
                "limit": {"type": "integer", "description": "最多 20，默认 10"},
                "days": {"type": "integer", "description": "最近几天，默认 3，最多 14"},
            },
            [],
        ),
        _tool(
            "get_email_content",
            f"按 uid 读取一封邮件的正文。{note}",
            {"uid": {"type": "string", "description": "来自 get_recent_emails"}},
            ["uid"],
        ),
        _tool(
            "create_draft",
            "把纯文本保存到草稿箱。不会发信，也不能加附件。",
            {
                "to": {"type": "string", "description": "收件人，多个用逗号分隔，最多 5 个"},
                "subject": {"type": "string"},
                "text": {"type": "string"},
                "cc": {"type": "string", "description": "抄送，可空"},
            },
            ["to", "subject", "text"],
        ),
    ]


def invoke(name: str, arguments: dict | None, cred: dict[str, Any]) -> str:
    if name not in EXPOSED_TOOLS:
        raise ConnectorError("这个工具不能调用。", status_code=400)
    stored = credential_from_any(cred)
    args = arguments if isinstance(arguments, dict) else {}
    try:
        if name == "list_supported_providers":
            return _describe_providers(stored["provider"])
        if name == "test_email_connection":
            probe(stored)
            provider = PROVIDERS[stored["provider"]]
            read = provider.read_endpoint
            return (
                f"连接正常。发信 {provider.smtp.host}:{provider.smtp.port}，"
                f"收信 {read.host}:{read.port}（{provider.read_protocol.upper()}）。不会发信。"
            )
        if name == "get_recent_emails":
            return _recent(stored, args)
        if name == "get_email_content":
            return _content(stored, args)
        if name == "create_draft":
            return _draft(stored, args)
    except ConnectorError:
        raise
    except Exception:
        logger.warning("email tool failed tool=%s provider=%s", name, stored.get("provider"))
        raise ConnectorError("读取邮件失败，请稍后再试。", status_code=502) from None
    raise ConnectorError("这个工具不能调用。", status_code=400)


def summarize_message(raw: bytes, uid: str) -> dict[str, str]:
    from email import message_from_bytes

    blob = raw[:_FETCH_CAP]
    msg = message_from_bytes(blob)
    body = _body_text(msg)[:_BODY_CAP]
    if len(raw) > _FETCH_CAP:
        body = f"{body}\n\n（正文已截断）"
    return {
        "uid": uid,
        "from": _header_text(msg.get("From")),
        "to": _header_text(msg.get("To")),
        "subject": _header_text(msg.get("Subject")) or "（无主题）",
        "date": _header_text(msg.get("Date")),
        "body": body or "（没有可显示的正文）",
    }


def draft_bytes(sender: str, to: list[str], subject: str, text: str, cc: list[str]) -> bytes:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=False)
    message.set_content(text)
    return message.as_bytes()


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "name": name,
        "description": description,
        "local": True,
        "inputSchema": {"type": "object", "properties": properties, "required": required},
    }


def _describe_providers(provider_id: str) -> str:
    item = PROVIDERS[provider_id]
    read = item.read_endpoint
    draft = "不能把草稿写入服务器，也不会发信。" if item.use_pop3 else "草稿只写入服务器，不会发信。"
    domains = "、".join(item.domains)
    return (
        f"{item.label}（{item.id}）只连接 {domains}。"
        f"SMTP {item.smtp.host}:{item.smtp.port}，"
        f"{item.read_protocol.upper()} {read.host}:{read.port}。{draft}"
        "其它邮箱请连接各自的卡片。"
        f"说明：{_GUIDE}"
    )


def _recent(cred: dict[str, str], args: dict) -> str:
    provider = PROVIDERS[cred["provider"]]
    read = provider.read_endpoint
    limit = _bounded(args.get("limit"), 10, 20)
    days = _bounded(args.get("days"), 3, 14)
    rows = get_transport().list_messages(
        protocol=provider.read_protocol,
        host=read.host,
        port=read.port,
        user=cred["email"],
        password=cred["auth_code"],
        limit=limit,
        days=days,
    )
    if not rows:
        return "最近没有邮件。"
    lines = ["最近邮件："]
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        uid = str(row.get("uid") or "")
        if not _UID_RE.fullmatch(uid):
            continue
        lines.append(
            f"- uid={uid} | {_clip(row.get('date'))} | {_clip(row.get('from'))} | {_clip(row.get('subject')) or '（无主题）'}"
        )
    if len(lines) == 1:
        return "最近没有邮件。"
    lines.append("用 get_email_content 加 uid 查看正文。不会发信。")
    return "\n".join(lines)


def _content(cred: dict[str, str], args: dict) -> str:
    uid = str(args.get("uid") or "").strip()
    if not _UID_RE.fullmatch(uid):
        raise ConnectorError("uid 不正确。请从最近邮件列表里复制。", status_code=400)
    provider = PROVIDERS[cred["provider"]]
    read = provider.read_endpoint
    raw = get_transport().read_message(
        protocol=provider.read_protocol,
        host=read.host,
        port=read.port,
        user=cred["email"],
        password=cred["auth_code"],
        uid=uid,
    )
    if isinstance(raw, dict):
        item = raw
    else:
        item = summarize_message(bytes(raw or b""), uid)
    return "\n".join(
        [
            f"uid: {uid}",
            f"发件人: {_clip(item.get('from'), 200)}",
            f"收件人: {_clip(item.get('to'), 200)}",
            f"时间: {_clip(item.get('date'), 80)}",
            f"主题: {_clip(item.get('subject'), 200) or '（无主题）'}",
            "",
            _clip(item.get("body"), _BODY_CAP) or "（没有可显示的正文）",
        ]
    )


def _draft(cred: dict[str, str], args: dict) -> str:
    provider = PROVIDERS[cred["provider"]]
    if provider.use_pop3:
        raise ConnectorError(
            "这个邮箱按 POP3 收信，不能把草稿写入服务器，也不会改走发信。",
            status_code=400,
        )
    to = _addresses(args.get("to"), required=True)
    cc = _addresses(args.get("cc"), required=False)
    subject = _one_line(args.get("subject"), 200, "主题")
    text = str(args.get("text") or "").replace("\r", "").strip()
    if not text:
        raise ConnectorError("请填写正文。", status_code=400)
    text = text[:8000]
    raw = draft_bytes(cred["email"], to, subject, text, cc)
    box = get_transport().save_draft(
        host=provider.imap.host,
        port=provider.imap.port,
        user=cred["email"],
        password=cred["auth_code"],
        raw=raw,
    )
    folder = _one_line(box, 80, "草稿箱")
    return f"草稿已保存在「{folder}」，没有发信。"


def _addresses(value: Any, *, required: bool) -> list[str]:
    if value is None or value == "":
        parts: list[str] = []
    elif isinstance(value, str):
        parts = [item for item in re.split(r"[,;，；\s]+", value.strip()) if item]
    elif isinstance(value, list):
        parts = [str(item).strip() for item in value if str(item).strip()]
    else:
        raise ConnectorError("收件人格式不正确。", status_code=400)
    found: list[str] = []
    for item in parts:
        if not _EMAIL_RE.fullmatch(item):
            raise ConnectorError("收件人邮箱格式不正确。", status_code=400)
        if item not in found:
            found.append(item)
    if required and not found:
        raise ConnectorError("请填写收件人。", status_code=400)
    if len(found) > 5:
        raise ConnectorError("收件人最多 5 个。", status_code=400)
    return found


def _one_line(value: Any, limit: int, label: str) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        raise ConnectorError(f"请填写{label}。", status_code=400)
    return text[:limit]


def _bounded(value: Any, default: int, cap: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, min(cap, number))


def _clip(value: Any, limit: int = 120) -> str:
    return str(value or "").replace("\r", " ").replace("\n", " ").strip()[:limit]


def _clean_email(value: str) -> str:
    text = (value or "").strip()
    if not _EMAIL_RE.fullmatch(text):
        raise ConnectorError("请填写正确的邮箱地址。", status_code=400)
    return text


def _clean_code(value: str) -> str:
    text = re.sub(r"\s+", "", value or "")
    if not text:
        raise ConnectorError("请填写授权码或应用专用密码，不要填登录密码。", status_code=400)
    if "://" in text or not _CODE_RE.fullmatch(text):
        raise ConnectorError(
            "授权码格式不正确。QQ / 163 一般是 16 位；Gmail 应用专用密码去掉空格后也是 16 位。",
            status_code=400,
        )
    return text


def _load_json(raw: str) -> Any:
    import json

    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _call_login(action, provider_id: str) -> None:
    try:
        action()
    except ConnectorError:
        raise
    except smtplib.SMTPAuthenticationError:
        raise ConnectorError(AUTH_REJECTED, status_code=400) from None
    except (imaplib.IMAP4.error, poplib.error_proto) as exc:
        if _looks_auth(exc):
            raise ConnectorError(AUTH_REJECTED, status_code=400) from None
        logger.warning("email login failed provider=%s", provider_id)
        raise ConnectorError(NETWORK_FAILED, status_code=502) from None
    except Exception:
        logger.warning("email login failed provider=%s", provider_id)
        raise ConnectorError(NETWORK_FAILED, status_code=502) from None


def _looks_auth(exc: BaseException) -> bool:
    compact = re.sub(r"\s+", "", str(exc).lower())
    return any(
        token in compact
        for token in (
            "authenticationfailed",
            "invalidcredentials",
            "loginfailed",
            "loginfail",
            "authorizationfailed",
            "authfailed",
            "535",
        )
    )


def _header_text(value: Any) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(str(value))))
    except Exception:
        return str(value)


def _body_text(msg) -> str:
    if msg.is_multipart():
        plain = _first_part(msg, "text/plain")
        if plain:
            return plain
        html = _first_part(msg, "text/html")
        return _strip_tags(html) if html else ""
    if msg.get_content_type() == "text/html":
        return _strip_tags(_part_text(msg))
    return _part_text(msg)


def _first_part(msg, content_type: str) -> str:
    for part in msg.walk():
        if part.get_content_type() == content_type and not part.get_filename():
            text = _part_text(part).strip()
            if text:
                return text
    return ""


def _part_text(part) -> str:
    payload = part.get_payload(decode=True) or b""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _strip_tags(html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"[ \t]+\n", "\n", text).strip()


def _check_host(host: str) -> None:
    if host not in ALLOWED_HOSTS:
        raise ConnectorError("邮箱服务器不在支持列表里。", status_code=400)


def _since(days: int) -> str:
    moment = datetime.now(timezone.utc) - timedelta(days=max(0, days - 1))
    return f"{moment.day:02d}-{_MONTHS[moment.month - 1]}-{moment.year}"


def _within_days(value: str, days: int) -> bool:
    if not value:
        return True
    try:
        moment = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return True
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment >= datetime.now(timezone.utc) - timedelta(days=days)


class StdlibMail:
    """只连接服务商表里的主机。授权码不写日志。"""

    def smtp_login(self, *, host: str, port: int, mode: str, user: str, password: str) -> None:
        _check_host(host)
        context = ssl.create_default_context()
        client = None
        try:
            if mode == "ssl":
                client = smtplib.SMTP_SSL(host, port, timeout=_TIMEOUT, context=context)
                client.ehlo()
            else:
                client = smtplib.SMTP(host, port, timeout=_TIMEOUT)
                client.ehlo()
                if not client.has_extn("starttls"):
                    raise ConnectorError(NO_TLS, status_code=502)
                client.starttls(context=context)
                client.ehlo()
            client.login(user, password)
        finally:
            if client is not None:
                try:
                    client.quit()
                except Exception:
                    pass

    def receive_login(self, *, protocol: str, host: str, port: int, user: str, password: str) -> None:
        if protocol == "pop3":
            self._pop_login(host, port, user, password)
            return
        with self._imap(host, port, user, password) as client:
            client.select("INBOX", readonly=True)

    def list_messages(
        self,
        *,
        protocol: str,
        host: str,
        port: int,
        user: str,
        password: str,
        limit: int,
        days: int,
    ) -> list[dict[str, str]]:
        if protocol == "pop3":
            return self._pop_list(host, port, user, password, limit, days)
        return self._imap_list(host, port, user, password, limit, days)

    def read_message(
        self,
        *,
        protocol: str,
        host: str,
        port: int,
        user: str,
        password: str,
        uid: str,
    ) -> dict[str, str]:
        if protocol == "pop3":
            return self._pop_read(host, port, user, password, uid)
        with self._imap(host, port, user, password) as client:
            client.select("INBOX", readonly=True)
            typ, data = client.uid("FETCH", uid, "(BODY.PEEK[])")
            if typ != "OK":
                raise ConnectorError("没有这封邮件。", status_code=404)
            raw = _fetch_bytes(data)
            if raw is None:
                raise ConnectorError("没有这封邮件。", status_code=404)
            return summarize_message(raw, uid)

    def save_draft(self, *, host: str, port: int, user: str, password: str, raw: bytes) -> str:
        with self._imap(host, port, user, password) as client:
            for box in _draft_boxes(client):
                typ, _data = client.append(box, "\\Draft", None, raw)
                if typ == "OK":
                    return box
        raise ConnectorError(DRAFT_MISSING, status_code=502)

    @contextmanager
    def _imap(self, host: str, port: int, user: str, password: str) -> Iterator[imaplib.IMAP4_SSL]:
        _check_host(host)
        client = imaplib.IMAP4_SSL(
            host,
            port,
            ssl_context=ssl.create_default_context(),
            timeout=_TIMEOUT,
        )
        try:
            try:
                client.login(user, password)
            except imaplib.IMAP4.error as exc:
                if _looks_auth(exc):
                    raise ConnectorError(AUTH_REJECTED, status_code=400) from None
                raise ConnectorError(NETWORK_FAILED, status_code=502) from None
            yield client
        finally:
            try:
                client.logout()
            except Exception:
                pass

    def _pop_login(self, host: str, port: int, user: str, password: str) -> None:
        client = self._pop(host, port)
        try:
            self._pop_auth(client, user, password)
        finally:
            _pop_quit(client)

    def _pop_list(
        self, host: str, port: int, user: str, password: str, limit: int, days: int
    ) -> list[dict[str, str]]:
        client = self._pop(host, port)
        try:
            self._pop_auth(client, user, password)
            count, _size = client.stat()
            rows: list[dict[str, str]] = []
            for number in range(int(count), 0, -1):
                if len(rows) >= limit:
                    break
                raw = _pop_bytes(client.top(number, 0))
                item = summarize_message(raw, str(number))
                if _within_days(item["date"], days):
                    rows.append(item)
            rows.reverse()
            return rows
        finally:
            _pop_quit(client)

    def _pop_read(self, host: str, port: int, user: str, password: str, uid: str) -> dict[str, str]:
        client = self._pop(host, port)
        try:
            self._pop_auth(client, user, password)
            count, _size = client.stat()
            number = int(uid)
            if number < 1 or number > int(count):
                raise ConnectorError("没有这封邮件。", status_code=404)
            return summarize_message(_pop_bytes(client.retr(number)), uid)
        finally:
            _pop_quit(client)

    def _pop(self, host: str, port: int) -> poplib.POP3_SSL:
        _check_host(host)
        return poplib.POP3_SSL(host, port, timeout=_TIMEOUT, context=ssl.create_default_context())

    def _pop_auth(self, client: poplib.POP3_SSL, user: str, password: str) -> None:
        try:
            client.user(user)
            client.pass_(password)
        except poplib.error_proto as exc:
            if _looks_auth(exc):
                raise ConnectorError(AUTH_REJECTED, status_code=400) from None
            raise ConnectorError(NETWORK_FAILED, status_code=502) from None

    def _imap_list(
        self, host: str, port: int, user: str, password: str, limit: int, days: int
    ) -> list[dict[str, str]]:
        with self._imap(host, port, user, password) as client:
            client.select("INBOX", readonly=True)
            typ, data = client.uid("SEARCH", "SINCE", _since(days))
            if typ != "OK" or not data or not data[0]:
                return []
            uids = data[0].split()[-limit:]
            rows: list[dict[str, str]] = []
            for uid in uids:
                uid_s = uid.decode() if isinstance(uid, bytes) else str(uid)
                if not _UID_RE.fullmatch(uid_s):
                    continue
                typ, fetched = client.uid(
                    "FETCH",
                    uid_s,
                    "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])",
                )
                if typ != "OK":
                    continue
                raw = _fetch_bytes(fetched) or b""
                item = summarize_message(raw, uid_s)
                rows.append(item)
            return rows


def _draft_boxes(client: imaplib.IMAP4_SSL) -> list[str]:
    found: list[str] = []
    try:
        typ, data = client.list()
    except imaplib.IMAP4.error:
        typ, data = "NO", []
    if typ == "OK":
        for line in data or []:
            if not isinstance(line, (bytes, bytearray)):
                continue
            name = _mailbox_name(bytes(line))
            if name and "draft" in name.lower() and name not in found:
                found.append(name)
    for extra in ("Drafts", "[Gmail]/Drafts"):
        if extra not in found:
            found.append(extra)
    return found


def _mailbox_name(line: bytes) -> str:
    text = line.decode("utf-8", "replace")
    quoted = re.findall(r'"([^"]*)"', text)
    if len(quoted) >= 2 and quoted[-1]:
        return quoted[-1]
    if len(quoted) == 1 and quoted[0] not in {"/", "."}:
        return quoted[0]
    tail = text.rsplit(" ", 1)[-1].strip().strip('"')
    return "" if tail in {"/", "."} else tail


def _fetch_bytes(data: Any) -> bytes | None:
    if not data:
        return None
    chunks: list[bytes] = []
    for item in data:
        if isinstance(item, tuple):
            for part in item:
                if isinstance(part, (bytes, bytearray)) and b"FETCH" not in part[:40]:
                    chunks.append(bytes(part))
        elif isinstance(item, (bytes, bytearray)) and len(item) > 40:
            chunks.append(bytes(item))
    if not chunks:
        return None
    return max(chunks, key=len)


def _pop_bytes(payload: Any) -> bytes:
    lines = payload[1] if isinstance(payload, tuple) and len(payload) >= 2 else []
    return b"\r\n".join(line if isinstance(line, bytes) else str(line).encode() for line in lines)


def _pop_quit(client: poplib.POP3_SSL) -> None:
    try:
        client.quit()
    except Exception:
        pass


_STDLIB = StdlibMail()
