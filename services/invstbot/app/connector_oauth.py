# -*- coding: utf-8 -*-
"""连接器 OAuth：MCP 授权服务器发现、动态客户端注册、PKCE。

Google、钉钉、Notion 和 PandaData 都走远程 HTTP MCP。客户端向资源的
``/.well-known/oauth-protected-resource`` 发现授权服务器，再按
RFC 8414 读元数据。对方公布 ``registration_endpoint`` 时做动态注册，
不读取平台的 ``DINGTALK_OAUTH_*`` 或 ``GOOGLE_CONNECTOR_*``。
PandaData 只做动态注册，不配置平台 client secret。

一次勾选多个 Google 应用时，仍按资源逐个授权：Gmail、Drive、Sheets
各是独立的受保护资源，令牌不能跨资源复用。没有
``registration_endpoint`` 时直接拒绝，不回退平台 OAuth 应用。

Notion 仍可用 ``NOTION_OAUTH_CLIENT_ID`` 跳过注册。钉钉也可以不走
登录，改粘贴 MCP 市场上带 ``?key=`` 的个人 Streamable HTTP 地址。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import config
from .connector_mcp import McpCallError, default_transport
from .db import get_conn
from .secret_store import decrypt_secret, encrypt_secret

DINGTALK_SLUGS = frozenset({"dingtalk", "dingdoc", "dingtable"})
GOOGLE_SLUGS = frozenset({"google", "gsheets", "gmail"})
# 安装弹窗和串联授权都用这个顺序，避免客户端打乱后第一次跳到不同资源。
GOOGLE_INSTALL_ORDER = ("gmail", "google", "gsheets")
NOTION_SLUGS = frozenset({"notion"})
PANDADATA_SLUGS = frozenset({"pandadata"})
OAUTH_SLUGS = DINGTALK_SLUGS | GOOGLE_SLUGS | NOTION_SLUGS | PANDADATA_SLUGS
MCP_OAUTH_SLUGS = OAUTH_SLUGS
STATE_TTL_SEC = 600
_CODE_RE_MAX = 1024

NOTION_AUTHORIZE = "https://mcp.notion.com/authorize"
NOTION_TOKEN = "https://mcp.notion.com/token"
NOTION_REGISTER = "https://mcp.notion.com/register"
NOTION_RESOURCE = "https://mcp.notion.com/mcp"
GDRIVE_MCP = "https://drivemcp.googleapis.com/mcp/v1"
GSHEETS_MCP = "https://sheetsmcp.googleapis.com/mcp/v1"
GMAIL_MCP = "https://gmailmcp.googleapis.com/mcp/v1"
DINGTALK_MCP = "https://mcp-gw.dingtalk.com/oauth/server/calendar"
DINGDOC_MCP = "https://mcp-gw.dingtalk.com/oauth/server/doc"
DINGTABLE_MCP = "https://mcp-gw.dingtalk.com/oauth/server/aitable"
PANDADATA_MCP = "https://pandadatamcp.pandaaiquant.com/mcp"

DING_MCP_HOSTS = frozenset({"mcp-gw.dingtalk.com"})
_OAUTH_HOSTS = frozenset(
    {
        "accounts.google.com",
        "oauth2.googleapis.com",
        "mcp.notion.com",
        "mcp-gw.dingtalk.com",
        "mcp-gw2.dingtalk.com",
        "gmailmcp.googleapis.com",
        "drivemcp.googleapis.com",
        "sheetsmcp.googleapis.com",
        "calendarmcp.googleapis.com",
        "pandadatamcp.pandaaiquant.com",
    }
)
_RESOURCE_META_RE = re.compile(r'resource_metadata="([^"]+)"')

_transport = None


@dataclass(frozen=True)
class _Profile:
    resource: str
    scopes: tuple[str, ...] = ()
    static_scope: str = ""
    authorize: str = ""
    token: str = ""
    register: str = ""
    env_id: str = ""
    env_secret: str = ""
    offline: bool = False


@dataclass(frozen=True)
class _Meta:
    authorize: str
    token: str
    register: str
    resource: str
    scope: str
    token_auth_methods: tuple[str, ...] = ()


_PROFILES: dict[str, _Profile] = {
    "notion": _Profile(
        resource=NOTION_RESOURCE,
        static_scope="default",
        authorize=NOTION_AUTHORIZE,
        token=NOTION_TOKEN,
        register=NOTION_REGISTER,
        env_id="NOTION_OAUTH_CLIENT_ID",
        env_secret="NOTION_OAUTH_CLIENT_SECRET",
    ),
    "google": _Profile(
        resource=GDRIVE_MCP,
        scopes=("https://www.googleapis.com/auth/drive.readonly",),
        offline=True,
    ),
    "gsheets": _Profile(
        resource=GSHEETS_MCP,
        scopes=(
            "https://www.googleapis.com/auth/drive.readonly",
            "https://www.googleapis.com/auth/spreadsheets.readonly",
        ),
        offline=True,
    ),
    "gmail": _Profile(
        resource=GMAIL_MCP,
        scopes=(
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
        ),
        offline=True,
    ),
    "dingtalk": _Profile(resource=DINGTALK_MCP, scopes=("user",)),
    "dingdoc": _Profile(resource=DINGDOC_MCP, scopes=("user",)),
    "dingtable": _Profile(resource=DINGTABLE_MCP, scopes=("user",)),
    "pandadata": _Profile(
        resource=PANDADATA_MCP,
        scopes=("pandadata:read",),
    ),
}


class ConnectorError(Exception):
    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def set_oauth_transport(transport) -> None:
    global _transport
    _transport = transport


def reset_oauth_runtime() -> None:
    global _transport
    _transport = None


def public_base(request=None) -> str:
    """浏览器能打开的源。回调地址要和动态注册时登记的一致。"""

    for key in ("CONNECTOR_PUBLIC_BASE_URL", "MYFUND_PUBLIC_BASE_URL", "APP_BASE_URL"):
        value = os.getenv(key, "").strip()
        if value:
            return value.rstrip("/")
    if request is not None:
        return str(request.base_url).rstrip("/")
    return "http://127.0.0.1:8010"


def redirect_uri(base_url: str) -> str:
    return f"{base_url.rstrip('/')}/api/connectors/oauth/callback"


def parse_credential(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and data.get("v") == 1:
            return data
    return {"api_key": raw, "access_token": raw}


def mcp_url_key(url: str) -> str:
    for key, value in parse_qsl(urlsplit(url or "").query, keep_blank_values=True):
        if key.lower() == "key" and value:
            return value
    return ""


def _json_secret_fields(raw: str) -> list[str]:
    """从凭证 JSON 里抽出授权码。没有 ``v`` 的邮箱凭证也要能脱敏。"""

    text = (raw or "").strip()
    if not text.startswith("{"):
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []
    found: list[str] = []
    for key in ("access_token", "refresh_token", "api_key", "auth_code", "password", "email_password"):
        value = data.get(key)
        if isinstance(value, str) and len(value) >= 8 and value not in found:
            found.append(value)
    return found


def credential_secrets(raw: str) -> list[str]:
    found: list[str] = []
    if raw and len(raw) >= 8:
        found.append(raw)
    cred = parse_credential(raw)
    for key in ("access_token", "refresh_token", "api_key", "auth_code", "password", "email_password"):
        value = str(cred.get(key) or "")
        if len(value) >= 8 and value not in found:
            found.append(value)
    found.extend(item for item in _json_secret_fields(raw) if item not in found)
    pasted = mcp_url_key(str(cred.get("mcp_url") or ""))
    if len(pasted) >= 8 and pasted not in found:
        found.append(pasted)
    return found


def parse_dingtalk_mcp_url(raw: str) -> str:
    """钉钉 MCP 市场复制出来的 Streamable HTTP 地址，必须自带 ``key``。"""

    text = (raw or "").strip()
    if not text or len(text) > 1000:
        raise ConnectorError("请粘贴钉钉 MCP 市场给出的个人 MCP 地址。", status_code=400)
    parts = urlsplit(text)
    host = (parts.hostname or "").lower()
    if (
        parts.scheme != "https"
        or not host
        or parts.username
        or parts.password
        or host not in DING_MCP_HOSTS
    ):
        raise ConnectorError(
            "请到 mcp.dingtalk.com 复制 Streamable HTTP 地址（mcp-gw.dingtalk.com/server/...?key=）。",
            status_code=400,
        )
    if not (parts.path or "").startswith("/server/"):
        raise ConnectorError(
            "请粘贴个人 MCP 地址，路径以 /server/ 开头，并包含 ?key=。",
            status_code=400,
        )
    key = mcp_url_key(text)
    if len(key) < 8 or any(ch.isspace() or ch in "\"'<>" for ch in key):
        raise ConnectorError(
            "请从钉钉 MCP 市场复制完整地址，需要包含 ?key=。",
            status_code=400,
        )
    return urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))


def legacy_oauth_mode(slug: str, cred: dict[str, Any]) -> bool:
    """旧的平台应用或 Google REST 回退凭证，不能再当 MCP 连接用。"""

    if slug not in MCP_OAUTH_SLUGS or cred.get("v") != 1:
        return False
    return str(cred.get("mode") or "") not in {"mcp", "mcp_url"}


def normalize_google_install(apps: Any) -> list[str]:
    """只保留目录里真实存在的 Google MCP。通讯录、日历不在其中。"""

    if not isinstance(apps, list) or not apps:
        raise ConnectorError("请至少选择一个 Google 应用。", status_code=400)
    if len(apps) > 8:
        raise ConnectorError(
            "只能一起安装已经接入的 Gmail、Google Drive 和 Google Sheets。",
            status_code=400,
        )
    chosen: list[str] = []
    for raw in apps:
        if not isinstance(raw, str):
            raise ConnectorError("请求格式不正确", status_code=400)
        slug = raw.strip().lower()
        if slug not in GOOGLE_SLUGS:
            raise ConnectorError(
                "只能一起安装已经接入的 Gmail、Google Drive 和 Google Sheets。",
                status_code=400,
            )
        if slug not in chosen:
            chosen.append(slug)
    ordered = [slug for slug in GOOGLE_INSTALL_ORDER if slug in chosen]
    ordered.extend(slug for slug in chosen if slug not in ordered)
    if not ordered:
        raise ConnectorError("请至少选择一个 Google 应用。", status_code=400)
    return ordered


def trusted_authorize_url(url: str) -> bool:
    return _https_host_ok(url)


def _validate_pending(slug: str, pending: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    if not pending:
        return ()
    if slug not in GOOGLE_SLUGS:
        raise ConnectorError("这个应用不能和其他服务一起授权。", status_code=400)
    out: list[str] = []
    for item in pending:
        clean = str(item or "").strip().lower()
        if clean not in GOOGLE_SLUGS or clean == slug or clean in out:
            raise ConnectorError(
                "只能一起安装已经接入的 Gmail、Google Drive 和 Google Sheets。",
                status_code=400,
            )
        out.append(clean)
    return tuple(out)


def _pending_from_state(data: dict[str, Any], slug: str) -> tuple[str, ...]:
    raw = data.get("q", [])
    if raw in (None, []):
        return ()
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
    if slug not in GOOGLE_SLUGS or len(raw) != len(set(raw)) or slug in raw:
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
    if any(item not in GOOGLE_SLUGS for item in raw):
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
    return tuple(raw)


def build_authorize_url(
    user_id: int,
    slug: str,
    base_url: str,
    *,
    pending: tuple[str, ...] = (),
) -> str:
    if slug not in OAUTH_SLUGS:
        raise ConnectorError("这个应用不能授权", status_code=404)
    profile = _PROFILES[slug]
    back = redirect_uri(base_url)
    meta = _resolve_meta(slug, profile)
    client_id, _secret = _oauth_client(slug, back, meta)
    verifier = secrets.token_urlsafe(48)[:120]
    challenge = _pkce_challenge(verifier)
    queue = _validate_pending(slug, pending)
    state = issue_state(int(user_id), slug, pkce=verifier, pending=queue)
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": back,
        "scope": meta.scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "consent",
        "resource": meta.resource,
    }
    if profile.offline:
        query["access_type"] = "offline"
    return f"{meta.authorize}?{urlencode(query)}"


def issue_state(
    user_id: int,
    slug: str,
    *,
    pkce: str = "",
    pending: tuple[str, ...] = (),
) -> str:
    _ensure_schema()
    nonce = secrets.token_hex(16)
    exp = int(time.time()) + STATE_TTL_SEC
    payload: dict[str, Any] = {"n": nonce, "u": int(user_id), "s": slug, "e": exp}
    if pending:
        payload["q"] = list(pending)
    body = json.dumps(payload, separators=(",", ":"))
    blob = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    signed = f"{blob}.{_sign(blob)}"
    expires_at = datetime.fromtimestamp(exp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM connector_oauth_state WHERE expires_at < ?",
            (_now(),),
        )
        conn.execute(
            """
            INSERT INTO connector_oauth_state
                (nonce, user_id, slug, expires_at, consumed, pkce_verifier)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            (nonce, int(user_id), slug, expires_at, (pkce or "")[:160]),
        )
    return signed


def consume_state(state: str) -> tuple[int, str, str, tuple[str, ...]]:
    _ensure_schema()
    blob, sig = _split_state(state)
    expected = _sign(blob)
    if not hmac.compare_digest(expected, sig):
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
    try:
        padded = blob + "=" * (-len(blob) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except Exception as exc:  # noqa: BLE001
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400) from exc
    if not isinstance(data, dict):
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
    try:
        user_id = int(data.get("u"))
        exp = int(data.get("e"))
    except (TypeError, ValueError) as exc:
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400) from exc
    slug = str(data.get("s") or "")
    nonce = str(data.get("n") or "")
    if exp < int(time.time()) or slug not in OAUTH_SLUGS or not nonce:
        raise ConnectorError("授权已过期，请重新发起连接。", status_code=400)
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT user_id, slug, consumed, pkce_verifier FROM connector_oauth_state
            WHERE nonce = ?
            """,
            (nonce,),
        ).fetchone()
        if row is None:
            raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
        record = _as_dict(row)
        if (
            int(record.get("user_id") or 0) != user_id
            or str(record.get("slug") or "") != slug
            or _flag(record.get("consumed"))
        ):
            raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
        conn.execute(
            "UPDATE connector_oauth_state SET consumed = 1 WHERE nonce = ?",
            (nonce,),
        )
    return user_id, slug, str(record.get("pkce_verifier") or ""), _pending_from_state(data, slug)


def exchange_code(slug: str, code: str, base_url: str, *, pkce: str = "") -> dict[str, Any]:
    clean = _validate_code(code)
    if slug not in _PROFILES:
        raise ConnectorError("这个应用不能授权", status_code=404)
    verifier = (pkce or "").strip()
    if len(verifier) < 16:
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
    profile = _PROFILES[slug]
    back = redirect_uri(base_url)
    meta = _resolve_meta(slug, profile)
    client_id, client_secret = _oauth_client(slug, back, meta)
    form = {
        "grant_type": "authorization_code",
        "code": clean,
        "client_id": client_id,
        "redirect_uri": back,
        "code_verifier": verifier,
        "resource": meta.resource,
    }
    secrets_out = [clean, verifier]
    if client_secret:
        form["client_secret"] = client_secret
        secrets_out.append(client_secret)
    status, data, _text = http_request("POST", meta.token, form=form, secrets=secrets_out)
    token = str((data or {}).get("access_token") or (data or {}).get("accessToken") or "")
    if status != 200 or len(token) < 8:
        raise ConnectorError(f"{_product_name(slug)}授权没有完成，请重新连接。", status_code=502)
    refresh = str((data or {}).get("refresh_token") or (data or {}).get("refreshToken") or "")
    expire = int((data or {}).get("expires_in") or (data or {}).get("expireIn") or 3600)
    return {
        "v": 1,
        "access_token": token,
        "refresh_token": refresh,
        "expires_at": int(time.time()) + max(120, expire),
        "client_id": client_id,
        "token_endpoint": meta.token,
        "resource": meta.resource,
        "corp_id": "",
        "union_id": "",
        "mode": "mcp",
    }


def refresh_if_needed(user_id: int, slug: str, cred: dict[str, Any]) -> dict[str, Any]:
    if cred.get("v") != 1:
        return cred
    if cred.get("mode") == "mcp_url":
        return cred
    if legacy_oauth_mode(slug, cred):
        raise McpCallError("这是旧的平台应用授权，已经停用。请在连接应用里重新登录授权。")
    expires = float(cred.get("expires_at") or 0)
    if cred.get("access_token") and expires > time.time() + 60:
        return cred
    refresh = str(cred.get("refresh_token") or "")
    if not refresh:
        raise McpCallError("授权已过期，请在连接应用里重新授权。")
    try:
        fresh = _refresh_mcp(slug, cred)
    except ConnectorError as exc:
        raise McpCallError(str(exc)) from None
    _save_credential(int(user_id), slug, fresh)
    return fresh


def dingtalk_app_token() -> str:
    """保留函数名，避免旧调用再去读企业内部应用凭证。"""

    raise ConnectorError(
        "钉钉已改为 MCP 登录授权或个人地址，不再使用企业内部应用。",
        status_code=400,
    )


def http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict | None = None,
    form: dict | None = None,
    raw_body: bytes | None = None,
    content_type: str | None = None,
    secrets: list[str] | tuple[str, ...] = (),
    timeout: float = 20.0,
    text_limit: int = 8000,
) -> tuple[int, dict | None, str]:
    status, _headers, data, text = http_exchange(
        method,
        url,
        headers=headers,
        json_body=json_body,
        form=form,
        raw_body=raw_body,
        content_type=content_type,
        secrets=secrets,
        timeout=timeout,
        text_limit=text_limit,
    )
    return status, data, text


def http_exchange(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict | None = None,
    form: dict | None = None,
    raw_body: bytes | None = None,
    content_type: str | None = None,
    secrets: list[str] | tuple[str, ...] = (),
    timeout: float = 20.0,
    text_limit: int = 8000,
) -> tuple[int, dict[str, str], dict | None, str]:
    payload = None
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    if raw_body is not None:
        payload = raw_body
        if content_type:
            hdrs["Content-Type"] = content_type
    elif form is not None:
        payload = urlencode(form).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    elif json_body is not None:
        payload = json.dumps(json_body, ensure_ascii=False).encode()
        hdrs["Content-Type"] = "application/json"
    transport = _transport or default_transport
    try:
        status, resp_headers, raw = transport(method, url, hdrs, payload, timeout)
    except McpCallError as exc:
        raise ConnectorError(str(exc), status_code=502) from None
    except Exception:  # noqa: BLE001
        raise ConnectorError("连接服务暂时不可用，请稍后再试。", status_code=502) from None
    text = raw.decode("utf-8", errors="replace") if raw else ""
    for secret in secrets:
        if secret and len(secret) >= 8:
            text = text.replace(secret, "***")
    data = None
    if text.strip():
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            data = parsed
    safe_headers = {str(key): str(value) for key, value in (resp_headers or {}).items()}
    return int(status), safe_headers, data, text[:text_limit]


def denied_message(error: str) -> str:
    code = (error or "").strip().lower()
    if code in {"access_denied", "consent_required"}:
        return "已拒绝授权，没有建立连接。"
    return "授权没有完成，请重新连接。"


def _refresh_mcp(slug: str, cred: dict[str, Any]) -> dict[str, Any]:
    refresh = str(cred.get("refresh_token") or "")
    client_id = str(cred.get("client_id") or "").strip()
    if slug in NOTION_SLUGS and not client_id:
        client_id = os.getenv("NOTION_OAUTH_CLIENT_ID", "").strip()
    token_endpoint = str(cred.get("token_endpoint") or "")
    if slug in NOTION_SLUGS and not token_endpoint:
        token_endpoint = NOTION_TOKEN
    resource = str(cred.get("resource") or "")
    if slug in NOTION_SLUGS and not resource:
        resource = NOTION_RESOURCE
    if not client_id or not refresh or not token_endpoint:
        raise ConnectorError("授权已过期，请在连接应用里重新授权。", status_code=401)
    if not _https_host_ok(token_endpoint, extra=_resource_hosts(resource)):
        raise ConnectorError("授权已过期，请在连接应用里重新授权。", status_code=401)
    client_secret = _stored_client_secret(slug, client_id)
    if slug in NOTION_SLUGS and not client_secret:
        client_secret = os.getenv("NOTION_OAUTH_CLIENT_SECRET", "").strip()
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": client_id,
    }
    secrets_out = [refresh]
    if resource:
        form["resource"] = resource
    if client_secret:
        form["client_secret"] = client_secret
        secrets_out.append(client_secret)
    status, data, _text = http_request("POST", token_endpoint, form=form, secrets=secrets_out)
    token = str((data or {}).get("access_token") or (data or {}).get("accessToken") or "")
    if status != 200 or len(token) < 8:
        raise ConnectorError("授权已过期，请在连接应用里重新授权。", status_code=401)
    expire = int((data or {}).get("expires_in") or (data or {}).get("expireIn") or 3600)
    updated = dict(cred)
    updated["access_token"] = token
    updated["refresh_token"] = str(
        (data or {}).get("refresh_token") or (data or {}).get("refreshToken") or refresh
    )
    updated["expires_at"] = int(time.time()) + max(120, expire)
    updated["client_id"] = client_id
    updated["token_endpoint"] = token_endpoint
    updated["resource"] = resource
    updated["mode"] = "mcp"
    return updated


def _save_credential(user_id: int, slug: str, cred: dict[str, Any]) -> None:
    sealed = encrypt_secret(json.dumps(cred, ensure_ascii=False, separators=(",", ":")))
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE user_connection
            SET credential_enc = ?, updated_at = ?
            WHERE user_id = ? AND slug = ?
            """,
            (sealed, _now(), int(user_id), slug),
        )


def _resolve_meta(slug: str, profile: _Profile) -> _Meta:
    if profile.authorize and profile.token and profile.register:
        return _Meta(
            authorize=profile.authorize,
            token=profile.token,
            register=profile.register,
            resource=profile.resource,
            scope=_choose_scope(profile, ()),
        )
    prm = _protected_resource(profile.resource)
    servers = prm.get("authorization_servers")
    if not isinstance(servers, list) or not servers:
        raise ConnectorError("暂时无法发现这个服务的登录入口，请稍后再试。", status_code=503)
    issuer = str(servers[0] or "").strip()
    as_meta = _authorization_server(issuer, extra=_resource_hosts(profile.resource))
    authorize = str(as_meta.get("authorization_endpoint") or "").strip()
    token = str(as_meta.get("token_endpoint") or "").strip()
    register = str(as_meta.get("registration_endpoint") or "").strip()
    extra = _resource_hosts(profile.resource)
    if not authorize or not token or not _https_host_ok(authorize, extra=extra) or not _https_host_ok(token, extra=extra):
        raise ConnectorError("登录入口不在受信任的地址上，请稍后再试。", status_code=503)
    if register and not _https_host_ok(register, extra=extra):
        register = ""
    resource = str(prm.get("resource") or profile.resource).strip() or profile.resource
    if not _https_host_ok(resource, extra=extra):
        resource = profile.resource
    supported = prm.get("scopes_supported")
    if not isinstance(supported, list):
        supported = as_meta.get("scopes_supported")
    scopes = tuple(str(item) for item in supported) if isinstance(supported, list) else ()
    raw_methods = as_meta.get("token_endpoint_auth_methods_supported")
    methods = (
        tuple(str(item) for item in raw_methods if str(item).strip())
        if isinstance(raw_methods, list)
        else ()
    )
    return _Meta(
        authorize=authorize,
        token=token,
        register=register,
        resource=resource,
        scope=_choose_scope(profile, scopes),
        token_auth_methods=methods,
    )


def _protected_resource(resource: str) -> dict[str, Any]:
    extra = _resource_hosts(resource)
    for url in _prm_urls(resource):
        if not _https_host_ok(url, extra=extra):
            continue
        found = _json_doc(url)
        if isinstance(found, dict) and found.get("authorization_servers"):
            return found
    status, headers, _data, _text = http_exchange("GET", resource)
    if status == 401:
        match = _RESOURCE_META_RE.search(_header(headers, "WWW-Authenticate"))
        if match and _https_host_ok(match.group(1), extra=extra):
            found = _json_doc(match.group(1))
            if isinstance(found, dict) and found.get("authorization_servers"):
                return found
    raise ConnectorError("暂时无法发现这个服务的登录入口，请稍后再试。", status_code=503)


def _authorization_server(issuer: str, *, extra: set[str]) -> dict[str, Any]:
    for url in _as_metadata_urls(issuer):
        if not _https_host_ok(url, extra=extra):
            continue
        found = _json_doc(url)
        if isinstance(found, dict) and found.get("authorization_endpoint") and found.get("token_endpoint"):
            return found
    raise ConnectorError("暂时无法发现这个服务的登录入口，请稍后再试。", status_code=503)


def _json_doc(url: str) -> dict[str, Any] | None:
    try:
        status, data, _text = http_request("GET", url)
    except ConnectorError:
        return None
    if status != 200 or not isinstance(data, dict):
        return None
    return data


def _choose_scope(profile: _Profile, supported: tuple[str, ...] | list[str]) -> str:
    if profile.static_scope:
        return profile.static_scope
    advertised = {item for item in supported if item}
    chosen = [item for item in profile.scopes if not advertised or item in advertised]
    if not chosen:
        raise ConnectorError("这个服务没有公布可用的只读权限，请稍后再试。", status_code=503)
    return " ".join(chosen)


def _oauth_client(slug: str, redirect: str, meta: _Meta) -> tuple[str, str]:
    profile = _PROFILES[slug]
    if profile.env_id:
        env_id = os.getenv(profile.env_id, "").strip()
        env_secret = os.getenv(profile.env_secret, "").strip() if profile.env_secret else ""
        if env_id:
            return env_id, env_secret
    cached = _load_client(slug, redirect)
    if cached is not None:
        return cached
    if not meta.register:
        raise ConnectorError(_no_dcr_message(slug), status_code=503)
    client_id = ""
    client_secret = ""
    status = 0
    data: dict | None = None
    known_methods = ("none", "client_secret_post")
    advertised = [item for item in meta.token_auth_methods if item in known_methods]
    for auth_method in advertised or known_methods:
        status, data, _text = http_request(
            "POST",
            meta.register,
            json_body={
                "client_name": f"{config.BRAND_NAME} 连接",
                "redirect_uris": [redirect],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": auth_method,
            },
        )
        client_id = str((data or {}).get("client_id") or "").strip()
        if status in {200, 201} and client_id:
            client_secret = str((data or {}).get("client_secret") or "")
            break
    if status not in {200, 201} or not client_id:
        if slug in NOTION_SLUGS:
            raise ConnectorError(
                "暂时无法向 Notion 注册连接应用。请稍后再试，或设置 NOTION_OAUTH_CLIENT_ID。",
                status_code=503,
            )
        raise ConnectorError("暂时无法向对方注册登录应用。请稍后再试。", status_code=503)
    client_secret = str((data or {}).get("client_secret") or "")
    _store_client(slug, client_id, client_secret, redirect)
    return client_id, client_secret


def _load_client(slug: str, redirect: str) -> tuple[str, str] | None:
    _ensure_schema()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT client_id, client_secret_enc, redirect_uri FROM connector_oauth_client WHERE slug = ?",
            (slug,),
        ).fetchone()
    if row is None:
        return None
    record = _as_dict(row)
    if str(record.get("redirect_uri") or "") != redirect or not str(record.get("client_id") or ""):
        return None
    return str(record["client_id"]), _decrypt_client_secret(str(record.get("client_secret_enc") or ""))


def _store_client(slug: str, client_id: str, client_secret: str, redirect: str) -> None:
    sealed = encrypt_secret(client_secret) if client_secret else ""
    now = _now()
    with get_conn() as conn:
        found = conn.execute(
            "SELECT slug FROM connector_oauth_client WHERE slug = ?",
            (slug,),
        ).fetchone()
        if found is None:
            conn.execute(
                """
                INSERT INTO connector_oauth_client
                    (slug, client_id, client_secret_enc, redirect_uri, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (slug, client_id, sealed, redirect, now),
            )
            return
        conn.execute(
            """
            UPDATE connector_oauth_client
            SET client_id = ?, client_secret_enc = ?, redirect_uri = ?, created_at = ?
            WHERE slug = ?
            """,
            (client_id, sealed, redirect, now, slug),
        )


def _stored_client_secret(slug: str, client_id: str) -> str:
    _ensure_schema()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT client_id, client_secret_enc FROM connector_oauth_client WHERE slug = ?",
            (slug,),
        ).fetchone()
    if row is None:
        return ""
    record = _as_dict(row)
    if str(record.get("client_id") or "") != client_id:
        return ""
    return _decrypt_client_secret(str(record.get("client_secret_enc") or ""))


def _decrypt_client_secret(sealed: str) -> str:
    if not sealed.startswith("enc:"):
        return ""
    try:
        return decrypt_secret(sealed)
    except Exception:
        return ""


def _no_dcr_message(slug: str) -> str:
    if slug in GOOGLE_SLUGS:
        return (
            "Google 的远程 MCP 还没有开放免申请登录（动态客户端注册）。"
            "不需要配置平台 OAuth 应用，请稍后再试。"
        )
    if slug in DINGTALK_SLUGS:
        return "钉钉 MCP 还没有开放免申请登录。可以改为粘贴个人 MCP 地址，或稍后再试。"
    return "这个服务还没有开放免申请登录。请稍后再试。"


def _product_name(slug: str) -> str:
    if slug in GOOGLE_SLUGS:
        return "Google "
    if slug in DINGTALK_SLUGS:
        return "钉钉"
    if slug in NOTION_SLUGS:
        return "Notion "
    if slug in PANDADATA_SLUGS:
        return "PandaData "
    return ""


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _prm_urls(resource: str) -> list[str]:
    parts = urlsplit(resource)
    path = parts.path or "/"
    if not path.startswith("/"):
        path = "/" + path
    origin = f"{parts.scheme}://{parts.netloc}"
    urls = [f"{origin}/.well-known/oauth-protected-resource{path}"]
    if path not in {"", "/"}:
        urls.append(f"{origin}/.well-known/oauth-protected-resource")
    return urls


def _as_metadata_urls(issuer: str) -> list[str]:
    parts = urlsplit((issuer or "").strip())
    if parts.scheme != "https" or not parts.netloc:
        return []
    path = parts.path or ""
    if path.endswith("/") and len(path) > 1:
        path = path[:-1]
    origin = f"{parts.scheme}://{parts.netloc}"
    urls: list[str] = []
    if path and path != "/":
        urls.append(f"{origin}/.well-known/oauth-authorization-server{path}")
    urls.append(f"{origin}/.well-known/oauth-authorization-server")
    return list(dict.fromkeys(urls))


def _resource_hosts(resource: str) -> set[str]:
    host = (urlsplit(resource or "").hostname or "").lower()
    return {host} if host else set()


def _https_host_ok(url: str, *, extra: set[str] | None = None) -> bool:
    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.username or parts.password:
        return False
    allowed = set(_OAUTH_HOSTS)
    if extra:
        allowed.update(item.lower() for item in extra if item)
    return host in allowed


def _header(headers: dict[str, str], name: str) -> str:
    wanted = name.lower()
    for key, value in headers.items():
        if str(key).lower() == wanted:
            return str(value or "")
    return ""


def _validate_code(code: str) -> str:
    clean = (code or "").strip()
    if not clean or len(clean) > _CODE_RE_MAX or any(ch.isspace() for ch in clean):
        raise ConnectorError("授权码无效，请重新连接。", status_code=400)
    if any(ch in clean for ch in "\"'<>"):
        raise ConnectorError("授权码无效，请重新连接。", status_code=400)
    return clean


def _split_state(state: str) -> tuple[str, str]:
    raw = (state or "").strip()
    if raw.count(".") != 1:
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
    blob, sig = raw.split(".", 1)
    if not blob or not sig:
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
    return blob, sig


def _sign(blob: str) -> str:
    key = _state_secret().encode("utf-8")
    return hmac.new(key, blob.encode("utf-8"), hashlib.sha256).hexdigest()


def _state_secret() -> str:
    return (
        os.getenv("APP_SECRET")
        or os.getenv("MYFUND_APP_SECRET")
        or os.getenv("JWT_SECRET")
        or "myfund-dev-secret-change-me"
    )


def _ensure_schema() -> None:
    from .connector_market import ensure_connector_schema

    ensure_connector_schema()


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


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
