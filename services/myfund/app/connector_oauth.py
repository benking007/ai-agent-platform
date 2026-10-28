# -*- coding: utf-8 -*-
"""连接器 OAuth：state/CSRF、换票、刷新。密钥只进密文库，不进 URL 以外的日志。

钉钉用组织授权页（``openid corpid``）换用户 token：
https://open.dingtalk.com/document/development/obtain-identity-credentials
https://open.dingtalk.com/document/development/obtain-user-token

Google Drive / Sheets 用公开 OAuth，再访问官方远程 MCP。
client id / secret 只读环境变量，不写进仓库。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from .connector_mcp import McpCallError, default_transport
from .db import get_conn
from .secret_store import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)

DINGTALK_SLUGS = frozenset({"dingtalk", "dingdoc", "dingtable"})
GOOGLE_SLUGS = frozenset({"google", "gsheets", "gmail"})
NOTION_SLUGS = frozenset({"notion"})
OAUTH_SLUGS = DINGTALK_SLUGS | GOOGLE_SLUGS | NOTION_SLUGS
STATE_TTL_SEC = 600
_CODE_RE_MAX = 1024

DINGTALK_AUTHORIZE = "https://login.dingtalk.com/oauth2/auth"
DINGTALK_USER_TOKEN = "https://api.dingtalk.com/v1.0/oauth2/userAccessToken"
DINGTALK_APP_TOKEN = "https://api.dingtalk.com/v1.0/oauth2/accessToken"
GOOGLE_AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
NOTION_AUTHORIZE = "https://mcp.notion.com/authorize"
NOTION_TOKEN = "https://mcp.notion.com/token"
NOTION_REGISTER = "https://mcp.notion.com/register"
NOTION_RESOURCE = "https://mcp.notion.com/mcp"

GOOGLE_SCOPES = {
    "google": "https://www.googleapis.com/auth/drive.readonly",
    "gsheets": " ".join(
        (
            "https://www.googleapis.com/auth/drive.readonly",
            "https://www.googleapis.com/auth/spreadsheets",
        )
    ),
    "gmail": " ".join(
        (
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
        )
    ),
}

_LOCK = threading.Lock()
_transport = None
_app_token = {"token": "", "exp": 0.0}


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
    with _LOCK:
        _app_token["token"] = ""
        _app_token["exp"] = 0.0


def public_base(request=None) -> str:
    """浏览器能打开的源。回调地址要和开放平台登记的一致。"""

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


def credential_secrets(raw: str) -> list[str]:
    found: list[str] = []
    if raw and len(raw) >= 8:
        found.append(raw)
    cred = parse_credential(raw)
    for key in ("access_token", "refresh_token", "api_key"):
        value = str(cred.get(key) or "")
        if len(value) >= 8 and value not in found:
            found.append(value)
    return found


def build_authorize_url(user_id: int, slug: str, base_url: str) -> str:
    if slug not in OAUTH_SLUGS:
        raise ConnectorError("这个应用不能授权", status_code=404)
    if slug in NOTION_SLUGS:
        return _notion_authorize_url(int(user_id), base_url)
    client_id, _secret = _require_client(slug)
    state = issue_state(int(user_id), slug)
    back = redirect_uri(base_url)
    if slug in DINGTALK_SLUGS:
        query = urlencode(
            {
                "redirect_uri": back,
                "response_type": "code",
                "client_id": client_id,
                "scope": "openid corpid",
                "state": state,
                "prompt": "consent",
            }
        )
        return f"{DINGTALK_AUTHORIZE}?{query}"
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": back,
            "response_type": "code",
            "scope": GOOGLE_SCOPES[slug],
            "state": state,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
        }
    )
    return f"{GOOGLE_AUTHORIZE}?{query}"


def issue_state(user_id: int, slug: str, *, pkce: str = "") -> str:
    _ensure_schema()
    nonce = secrets.token_hex(16)
    exp = int(time.time()) + STATE_TTL_SEC
    body = json.dumps(
        {"n": nonce, "u": int(user_id), "s": slug, "e": exp},
        separators=(",", ":"),
    )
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


def consume_state(state: str) -> tuple[int, str, str]:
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
    return user_id, slug, str(record.get("pkce_verifier") or "")


def exchange_code(slug: str, code: str, base_url: str, *, pkce: str = "") -> dict[str, Any]:
    clean = _validate_code(code)
    if slug in NOTION_SLUGS:
        return _exchange_notion(clean, base_url, pkce)
    client_id, client_secret = _require_client(slug)
    if slug in DINGTALK_SLUGS:
        status, data, _text = http_request(
            "POST",
            DINGTALK_USER_TOKEN,
            json_body={
                "clientId": client_id,
                "clientSecret": client_secret,
                "code": clean,
                "grantType": "authorization_code",
            },
            secrets=[client_secret, clean],
        )
        token = str((data or {}).get("accessToken") or "")
        refresh = str((data or {}).get("refreshToken") or "")
        if status != 200 or len(token) < 8:
            raise ConnectorError("钉钉授权没有完成，请重新连接。", status_code=502)
        expire = int((data or {}).get("expireIn") or 7200)
        return {
            "v": 1,
            "access_token": token,
            "refresh_token": refresh,
            "expires_at": int(time.time()) + max(120, expire),
            "corp_id": str((data or {}).get("corpId") or ""),
            "union_id": "",
            "mode": "facade",
        }
    status, data, _text = http_request(
        "POST",
        GOOGLE_TOKEN,
        form={
            "code": clean,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri(base_url),
            "grant_type": "authorization_code",
        },
        secrets=[client_secret, clean],
    )
    token = str((data or {}).get("access_token") or "")
    if status != 200 or len(token) < 8:
        raise ConnectorError("Google 授权没有完成，请重新连接。", status_code=502)
    expire = int((data or {}).get("expires_in") or 3600)
    return {
        "v": 1,
        "access_token": token,
        "refresh_token": str((data or {}).get("refresh_token") or ""),
        "expires_at": int(time.time()) + max(120, expire),
        "corp_id": "",
        "union_id": "",
        "mode": "",
    }


def refresh_if_needed(user_id: int, slug: str, cred: dict[str, Any]) -> dict[str, Any]:
    if cred.get("v") != 1:
        return cred
    expires = float(cred.get("expires_at") or 0)
    if cred.get("access_token") and expires > time.time() + 60:
        return cred
    refresh = str(cred.get("refresh_token") or "")
    if not refresh:
        raise McpCallError("授权已过期，请在连接应用里重新授权。")
    try:
        fresh = _refresh(slug, cred)
    except ConnectorError as exc:
        raise McpCallError(str(exc)) from None
    _save_credential(int(user_id), slug, fresh)
    return fresh


def dingtalk_app_token() -> str:
    """企业内部应用 accessToken。文档、待办、AI 表格用它，再带上授权用户的 unionId。"""

    with _LOCK:
        if _app_token["token"] and _app_token["exp"] > time.time() + 30:
            return str(_app_token["token"])
    client_id, client_secret = _require_client("dingtalk")
    status, data, _text = http_request(
        "POST",
        DINGTALK_APP_TOKEN,
        json_body={"appKey": client_id, "appSecret": client_secret},
        secrets=[client_secret],
    )
    token = str((data or {}).get("accessToken") or "")
    if status != 200 or len(token) < 8:
        raise ConnectorError(
            "钉钉应用凭证没有换到访问令牌，请核对 AppKey 和 AppSecret。",
            status_code=502,
        )
    expire = int((data or {}).get("expireIn") or 7200)
    with _LOCK:
        _app_token["token"] = token
        _app_token["exp"] = time.time() + max(60, expire - 60)
    return token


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
        status, _resp_headers, raw = transport(method, url, hdrs, payload, timeout)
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
    return int(status), data, text[:text_limit]


def denied_message(error: str) -> str:
    code = (error or "").strip().lower()
    if code in {"access_denied", "consent_required"}:
        return "已拒绝授权，没有建立连接。"
    return "授权没有完成，请重新连接。"


def _refresh(slug: str, cred: dict[str, Any]) -> dict[str, Any]:
    if slug in NOTION_SLUGS:
        return _refresh_notion(cred)
    client_id, client_secret = _require_client(slug)
    refresh = str(cred.get("refresh_token") or "")
    if slug in DINGTALK_SLUGS:
        status, data, _text = http_request(
            "POST",
            DINGTALK_USER_TOKEN,
            json_body={
                "clientId": client_id,
                "clientSecret": client_secret,
                "refreshToken": refresh,
                "grantType": "refresh_token",
            },
            secrets=[client_secret, refresh],
        )
        token = str((data or {}).get("accessToken") or "")
        if status != 200 or len(token) < 8:
            raise ConnectorError("授权已过期，请在连接应用里重新授权。", status_code=401)
        expire = int((data or {}).get("expireIn") or 7200)
        nxt = str((data or {}).get("refreshToken") or refresh)
    else:
        status, data, _text = http_request(
            "POST",
            GOOGLE_TOKEN,
            form={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh,
                "grant_type": "refresh_token",
            },
            secrets=[client_secret, refresh],
        )
        token = str((data or {}).get("access_token") or "")
        if status != 200 or len(token) < 8:
            raise ConnectorError("授权已过期，请在连接应用里重新授权。", status_code=401)
        expire = int((data or {}).get("expires_in") or 3600)
        nxt = str((data or {}).get("refresh_token") or refresh)
    updated = dict(cred)
    updated["access_token"] = token
    updated["refresh_token"] = nxt
    updated["expires_at"] = int(time.time()) + max(120, expire)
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


def _notion_authorize_url(user_id: int, base_url: str) -> str:
    back = redirect_uri(base_url)
    client_id, _secret = _notion_client(back)
    verifier = secrets.token_urlsafe(48)[:120]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = issue_state(int(user_id), "notion", pkce=verifier)
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": back,
            "scope": "default",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "consent",
            "resource": NOTION_RESOURCE,
        }
    )
    return f"{NOTION_AUTHORIZE}?{query}"


def _exchange_notion(code: str, base_url: str, pkce: str) -> dict[str, Any]:
    verifier = (pkce or "").strip()
    if len(verifier) < 16:
        raise ConnectorError("授权校验失败，请重新发起连接。", status_code=400)
    back = redirect_uri(base_url)
    client_id, client_secret = _notion_client(back)
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": back,
        "code_verifier": verifier,
        "resource": NOTION_RESOURCE,
    }
    secrets_out = [code, verifier]
    if client_secret:
        form["client_secret"] = client_secret
        secrets_out.append(client_secret)
    status, data, _text = http_request(
        "POST",
        NOTION_TOKEN,
        form=form,
        secrets=secrets_out,
    )
    token = str((data or {}).get("access_token") or "")
    if status != 200 or len(token) < 8:
        raise ConnectorError("Notion 授权没有完成，请重新连接。", status_code=502)
    expire = int((data or {}).get("expires_in") or 3600)
    return {
        "v": 1,
        "access_token": token,
        "refresh_token": str((data or {}).get("refresh_token") or ""),
        "expires_at": int(time.time()) + max(120, expire),
        "client_id": client_id,
        "corp_id": "",
        "union_id": "",
        "mode": "mcp",
    }


def _refresh_notion(cred: dict[str, Any]) -> dict[str, Any]:
    refresh = str(cred.get("refresh_token") or "")
    client_id = str(cred.get("client_id") or os.getenv("NOTION_OAUTH_CLIENT_ID", "")).strip()
    client_secret = os.getenv("NOTION_OAUTH_CLIENT_SECRET", "").strip()
    if not client_id or not refresh:
        raise ConnectorError("授权已过期，请在连接应用里重新授权。", status_code=401)
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": client_id,
        "resource": NOTION_RESOURCE,
    }
    secrets_out = [refresh]
    if client_secret:
        form["client_secret"] = client_secret
        secrets_out.append(client_secret)
    status, data, _text = http_request("POST", NOTION_TOKEN, form=form, secrets=secrets_out)
    token = str((data or {}).get("access_token") or "")
    if status != 200 or len(token) < 8:
        raise ConnectorError("授权已过期，请在连接应用里重新授权。", status_code=401)
    expire = int((data or {}).get("expires_in") or 3600)
    updated = dict(cred)
    updated["access_token"] = token
    updated["refresh_token"] = str((data or {}).get("refresh_token") or refresh)
    updated["expires_at"] = int(time.time()) + max(120, expire)
    updated["client_id"] = client_id
    return updated


def _notion_client(redirect: str) -> tuple[str, str]:
    """优先用环境变量里的 client。没有就向 Notion 动态注册一次并缓存。"""

    env_id = os.getenv("NOTION_OAUTH_CLIENT_ID", "").strip()
    env_secret = os.getenv("NOTION_OAUTH_CLIENT_SECRET", "").strip()
    if env_id:
        return env_id, env_secret
    _ensure_schema()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT client_id, client_secret_enc, redirect_uri FROM connector_oauth_client WHERE slug = ?",
            ("notion",),
        ).fetchone()
    if row is not None:
        record = _as_dict(row)
        if str(record.get("redirect_uri") or "") == redirect and str(record.get("client_id") or ""):
            sealed = str(record.get("client_secret_enc") or "")
            secret = decrypt_secret(sealed) if sealed.startswith("enc:") else ""
            return str(record["client_id"]), secret
    status, data, _text = http_request(
        "POST",
        NOTION_REGISTER,
        json_body={
            "client_name": "麦复连接",
            "redirect_uris": [redirect],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
    )
    client_id = str((data or {}).get("client_id") or "").strip()
    if status not in {200, 201} or not client_id:
        raise ConnectorError(
            "暂时无法向 Notion 注册连接应用。请稍后再试，或设置 NOTION_OAUTH_CLIENT_ID。",
            status_code=503,
        )
    client_secret = str((data or {}).get("client_secret") or "")
    sealed = encrypt_secret(client_secret) if client_secret else ""
    now = _now()
    with get_conn() as conn:
        found = conn.execute(
            "SELECT slug FROM connector_oauth_client WHERE slug = ?",
            ("notion",),
        ).fetchone()
        if found is None:
            conn.execute(
                """
                INSERT INTO connector_oauth_client
                    (slug, client_id, client_secret_enc, redirect_uri, created_at)
                VALUES ('notion', ?, ?, ?, ?)
                """,
                (client_id, sealed, redirect, now),
            )
        else:
            conn.execute(
                """
                UPDATE connector_oauth_client
                SET client_id = ?, client_secret_enc = ?, redirect_uri = ?, created_at = ?
                WHERE slug = 'notion'
                """,
                (client_id, sealed, redirect, now),
            )
    return client_id, client_secret


def _require_client(slug: str) -> tuple[str, str]:
    if slug in DINGTALK_SLUGS:
        client_id = os.getenv("DINGTALK_OAUTH_CLIENT_ID", "").strip()
        client_secret = os.getenv("DINGTALK_OAUTH_CLIENT_SECRET", "").strip()
        if not client_id or not client_secret:
            raise ConnectorError(
                "尚未配置钉钉应用。请设置 DINGTALK_OAUTH_CLIENT_ID 和 DINGTALK_OAUTH_CLIENT_SECRET。",
                status_code=503,
            )
        return client_id, client_secret
    client_id = os.getenv("GOOGLE_CONNECTOR_CLIENT_ID", "").strip()
    client_secret = os.getenv("GOOGLE_CONNECTOR_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise ConnectorError(
            "尚未配置 Google 连接。请设置 GOOGLE_CONNECTOR_CLIENT_ID 和 GOOGLE_CONNECTOR_CLIENT_SECRET。",
            status_code=503,
        )
    return client_id, client_secret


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
