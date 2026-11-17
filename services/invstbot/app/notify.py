# -*- coding: utf-8 -*-
"""消息通道：配置 CRUD + 适配器投递 + outbox（JWT 当前用户）。

密钥入库原文、回传脱敏（authCode / appSecret / bot_token / secret / clientSecret 永不回传）。
后续升级应用层加密。qq 走官方机器人 HTTP API（凭据占位，单测 mock）。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import smtplib
import sqlite3
import subprocess
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Protocol, runtime_checkable

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field, StrictBool

from . import config
from .auth import get_current_user
from .db import get_conn, table_columns
from .secret_store import decrypt_config_secrets, encrypt_config_secrets
from .time_semantics import format_utc_storage

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/channels", tags=["channels"])

Platform = Literal["wechat", "feishu", "dingtalk", "email", "qq", "telegram"]
VALID_PLATFORMS = frozenset({"wechat", "feishu", "dingtalk", "email", "qq", "telegram"})
PLATFORM_PRIORITY = tuple(
    dict.fromkeys(
        (
            *(
                item
                for item in config.NOTIFY_CHANNEL_PRIORITY
                if item in VALID_PLATFORMS
            ),
            *config.NOTIFY_CHANNEL_PRIORITY_DEFAULT,
        )
    )
)
NOTIFY_CHANNEL_KEYWORDS = ("推送渠道", "通知渠道", "推送到")
NOTIFY_CHANNEL_ALIASES = {
    "微信": "wechat",
    "wechat": "wechat",
    "ilink": "wechat",
    "飞书": "feishu",
    "feishu": "feishu",
    "钉钉": "dingtalk",
    "dingtalk": "dingtalk",
    "丁丁": "dingtalk",
    "邮件": "email",
    "邮箱": "email",
    "email": "email",
    "mail": "email",
    "smtp": "email",
    "qq": "qq",
    "telegram": "telegram",
    "电报": "telegram",
}
MAX_DELIVERIES = 20
_OUTBOX_WORKER_LOCK = threading.Lock()
PLACEHOLDER_HINT = "该平台适配器尚未实现，后续版本支持"
ILINK_SESSION_EXPIRED = -14
CONTEXT_TTL_SEC = 30 * 60
WECHAT_EXPIRED_HINT = "微信 30 分钟激活窗口已过期，请先给机器人发一条消息后再试"
WECHAT_NO_TOKEN_HINT = (
    "微信 bot_token 未配置（MYFUND_WECHAT_BOT_TOKEN 或 data/wechat-credentials.json）"
)
ILINK_CHANNEL_VERSION = "1.0.0"
QQ_TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
QQ_API_BASE = "https://api.sgroup.qq.com"
QQ_TOKEN_TTL_SEC = 2 * 60 * 60
QQ_NO_GROUP_HINT = "未配置 QQ 接收目标（群 openid 或用户 openid），请扫码连接或手动填写"
QQ_NO_CRED_HINT = "缺少 appId / clientSecret（通道配置或 MYFUND_QQ_APP_ID / MYFUND_QQ_CLIENT_SECRET）"
QQ_CONNECT_HOST = "https://q.qq.com"
QQ_CONNECT_QR_TMPL = (
    "https://q.qq.com/qqbot/openclaw/connect.html?task_id={task_id}&source={source}&_wv=2"
)
QQ_CONNECT_SOURCE = "myfund"
QQ_CONNECT_STATUS_MAP = {0: "wait", 1: "wait", 2: "confirmed", 3: "expired"}
TELEGRAM_API_BASE = "https://api.telegram.org"
TELEGRAM_MAX_TEXT = 4096
TELEGRAM_NO_TOKEN_HINT = "缺少 Bot Token"
TELEGRAM_NO_CHAT_HINT = "未识别会话（chat id），请先连接 Telegram"
FEISHU_ACCOUNTS_URL = "https://accounts.feishu.cn"
FEISHU_LARK_ACCOUNTS_URL = "https://accounts.larksuite.com"
FEISHU_REGISTRATION_PATH = "/oauth/v1/app/registration"
FEISHU_CONNECT_POLL_DEFAULT_SEC = 5
FEISHU_AUTHORIZE_URL = "https://open.feishu.cn/open-apis/authen/v1/authorize"
FEISHU_OAUTH_TOKEN_URL = "https://open.feishu.cn/open-apis/authen/v2/oauth/token"
FEISHU_APP_TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/app_access_token/internal"
FEISHU_IM_MESSAGE_URL = "https://open.feishu.cn/open-apis/im/v1/messages"
FEISHU_OAUTH_SCOPE = "contact:user.base:readonly"
FEISHU_TOKEN_TTL_SEC = 2 * 60 * 60
FEISHU_WEBHOOK_NO_BIND = "webhook 模式无需扫码绑定"
FEISHU_OAUTH_NEED_APP = "请先配置 appId/appSecret 并切换扫码绑定模式"
FEISHU_OAUTH_UNBOUND = "未绑定飞书用户，请先扫码授权"
_QR_NODE_SCRIPT = (
    "import QRCode from 'qrcode';"
    "const t = process.env.MYFUND_QR_TEXT || '';"
    "process.stdout.write(await QRCode.toDataURL(t));"
)


def _notification_delivery_policy() -> Dict[str, Any]:
    """Read the cached automation-config snapshot, with legacy-safe fallback."""

    from .automation_config import (
        get_automation_config,
        notification_config_defaults,
        validate_notification_config,
    )

    defaults = notification_config_defaults()
    try:
        configured = get_automation_config().notify
        return validate_notification_config(configured)
    except Exception:  # noqa: BLE001 - notifications must survive config outages
        logger.warning(
            "automation notification config unavailable; using safe defaults",
            exc_info=True,
        )
        return defaults

# ---------------------------------------------------------------------------
# Domain
# ---------------------------------------------------------------------------


@dataclass
class Message:
    title: str
    body: str = ""
    link: str = ""

    def text(self) -> str:
        parts = [p for p in (self.body, self.link) if p]
        return "\n".join(parts) if parts else self.title


@dataclass
class SendResult:
    ok: bool
    error: Optional[str] = None
    detail: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Channel:
    id: int
    user_id: int
    platform: str
    enabled: bool
    config: Dict[str, Any]
    is_default: bool = False


@dataclass
class Binding:
    id: Optional[int]
    channel_id: int
    platform: str
    platform_user_id: str
    display_name: str


@runtime_checkable
class ChannelAdapter(Protocol):
    def send(
        self, channel: Channel, binding: Optional[Binding], message: Message
    ) -> SendResult: ...


def feishu_webhook_sign(timestamp: str, secret: str) -> str:
    """飞书自定义机器人加签：HMAC-SHA256(key=timestamp\\nsecret)，空消息，Base64。"""
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def public_base_url() -> str:
    return (
        os.getenv("MYFUND_PUBLIC_BASE_URL")
        or os.getenv("APP_BASE_URL")
        or getattr(config, "APP_BASE_URL", "")
        or "http://127.0.0.1:8010"
    ).rstrip("/")


def _app_secret() -> str:
    return (
        os.getenv("APP_SECRET")
        or os.getenv("MYFUND_APP_SECRET")
        or getattr(config, "APP_SECRET", "")
        or getattr(config, "JWT_SECRET", "")
        or "myfund-dev-secret-change-me"
    )


def feishu_oauth_state(channel_id: int, secret: Optional[str] = None, *, surface: str = "") -> str:
    """Sign the channel id and optional mybot completion surface together."""
    key = (secret if secret is not None else _app_secret()).encode("utf-8")
    payload = f"{int(channel_id)}.mybot" if surface == "mybot" else str(int(channel_id))
    digest = hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{digest}"


def parse_feishu_oauth_state(state: str, secret: Optional[str] = None) -> Optional[int]:
    raw = str(state or "").strip()
    if "." not in raw:
        return None
    cid_s, _sig = raw.split(".", 1)
    if not cid_s.isdigit():
        return None
    surface = "mybot" if raw.split(".")[1] == "mybot" else ""
    expected = feishu_oauth_state(int(cid_s), secret, surface=surface)
    if not hmac.compare_digest(raw, expected):
        return None
    return int(cid_s)


def feishu_callback_redirect(base_url: str) -> str:
    return f"{base_url.rstrip('/')}/api/channels/feishu/callback"


def feishu_authorize_url(channel: Channel, base_url: str, *, surface: str = "") -> str:
    """纯函数：飞书自建应用 OAuth 授权 URL（state 含 channel_id + HMAC）。"""
    cfg = channel.config or {}
    app_id = str(cfg.get("appId") or cfg.get("app_id") or "").strip()
    redirect = feishu_callback_redirect(base_url)
    params = {
        "app_id": app_id,
        "redirect_uri": redirect,
        "scope": FEISHU_OAUTH_SCOPE,
        "state": feishu_oauth_state(channel.id, surface=surface),
    }
    return f"{FEISHU_AUTHORIZE_URL}?{urllib.parse.urlencode(params)}"


def _feishu_credentials(cfg: Dict[str, Any]) -> tuple[str, str]:
    data = cfg or {}
    app_id = str(data.get("appId") or data.get("app_id") or "").strip()
    secret = str(data.get("appSecret") or data.get("app_secret") or "").strip()
    return app_id, secret


def _feishu_mode(cfg: Dict[str, Any]) -> str:
    return str((cfg or {}).get("mode") or "webhook").strip() or "webhook"


def dingtalk_webhook_sign(timestamp: str, secret: str) -> str:
    """钉钉自定义机器人加签：HMAC-SHA256(key=secret, msg=timestamp\\nsecret) → Base64 → urlencode。"""
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(
        secret.encode("utf-8"),
        string_to_sign.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()
    return urllib.parse.quote_plus(base64.b64encode(digest).decode("utf-8"))


def _webhook_url(config: Dict[str, Any]) -> str:
    cfg = config or {}
    return str(cfg.get("webhook") or cfg.get("webhookUrl") or cfg.get("webhook_url") or "").strip()


def _normalize_webhook_config(config: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(config or {})
    url = _webhook_url(out)
    if url:
        out["webhook"] = url
    if not out.get("mode"):
        out["mode"] = "webhook"
    return out


def _notify_private_targets_allowed() -> bool:
    """内网部署（自建 SMTP 中继 / 内网 webhook 网关）显式放行；默认只允许公网目标。"""
    return os.getenv("MYFUND_NOTIFY_ALLOW_PRIVATE_TARGETS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def webhook_target_error(url: str) -> Optional[str]:
    """通知 webhook 只能是指向公网主机的 http(s) URL；通过返回 None。

    飞书/钉钉机器人地址都在公网；用户填的 URL 由服务器代为 POST，
    不校验就是一条可打到 fin-data(127.0.0.1) / 云元数据的 SSRF。
    """
    raw = (url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return "webhook 必须是 http(s) URL"
    if parsed.username or parsed.password:
        return "webhook 不能内嵌用户名口令"
    if _notify_private_targets_allowed():
        return None
    if _host_is_private_target(parsed.hostname, parsed.port):
        return "webhook 不能指向内网/本机地址"
    return None


def smtp_target_error(host: str, port: Optional[int] = None) -> Optional[str]:
    """SMTP 主机同样只允许公网；内网中继请设 MYFUND_NOTIFY_ALLOW_PRIVATE_TARGETS=1。"""
    name = (host or "").strip()
    if not name:
        return "缺少 smtpHost"
    if _notify_private_targets_allowed():
        return None
    if _host_is_private_target(name, port):
        return "smtpHost 不能指向内网/本机地址"
    return None


def _webhook_client(timeout: float) -> httpx.Client:
    """用户填写的 webhook：连接时按校验过的公网 IP 建立，挡住保存后的 DNS rebinding。"""

    if _notify_private_targets_allowed():
        return httpx.Client(timeout=timeout)
    from . import net_guard

    return httpx.Client(timeout=timeout, transport=net_guard.pinned_sync_transport())


def _host_is_private_target(host: str, port: Optional[int]) -> bool:
    """解析不了的主机不在这里拦（避免 DNS 抖动阻塞保存），交给真正发送时报错；
    发送前会再校验一次，解析到内网即拒绝。"""
    from .agent_tools_web import public_host_error

    error = public_host_error(host, port)
    return bool(error) and error != "无法解析主机"


def _ilink_base_url() -> str:
    return (
        os.getenv("MYFUND_ILINK_BASE_URL")
        or getattr(config, "MYFUND_ILINK_BASE_URL", "")
        or "https://ilinkai.weixin.qq.com"
    ).rstrip("/")


def _wechat_poll_enabled() -> bool:
    explicit = os.getenv("MYFUND_WECHAT_POLL_ENABLED")
    if explicit is not None and explicit.strip() != "":
        return explicit.strip().lower() in ("1", "true", "yes", "on")
    sched = os.getenv("MYFUND_SCHEDULER_ENABLED")
    if sched is not None and sched.strip().lower() in ("0", "false", "no", "off"):
        return False
    return True


def _read_wechat_token_file(path: Path) -> Optional[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    token = str(data.get("bot_token") or "").strip()
    return token or None


def resolve_wechat_bot_token() -> Optional[str]:
    """环境变量 > data/wechat-credentials.json > 旧 ~/.agim 路径（不强依赖）。"""
    env = (
        os.getenv("MYFUND_WECHAT_BOT_TOKEN")
        or getattr(config, "MYFUND_WECHAT_BOT_TOKEN", "")
        or ""
    ).strip()
    if env:
        return env
    override = (os.getenv("MYFUND_WECHAT_CREDENTIALS_PATH") or "").strip()
    if override:
        token = _read_wechat_token_file(Path(override))
        if token:
            return token
    data_path = Path(getattr(config, "SERVICE_DIR", Path("."))) / "data" / "wechat-credentials.json"
    token = _read_wechat_token_file(data_path)
    if token:
        return token
    legacy = Path.home() / ".agim" / "wechat-credentials.json"
    return _read_wechat_token_file(legacy)


def wechat_credentials_path() -> Path:
    """myfund 自己的凭据落盘路径（env 覆盖 > SERVICE_DIR/data/）。"""
    override = (os.getenv("MYFUND_WECHAT_CREDENTIALS_PATH") or "").strip()
    if override:
        return Path(override)
    return Path(getattr(config, "SERVICE_DIR", Path("."))) / "data" / "wechat-credentials.json"


def save_wechat_bot_credentials(
    bot_token: str, account_id: str = "", base_url: str = ""
) -> Optional[Path]:
    """把 iLink 扫码确认返回的 bot 凭据写入 myfund 自己的凭据文件。

    绑定二维码就是 iLink 的登录二维码：扫码确认时一并刷新 bot_token，
    通道掉线后用户重新扫码即可自愈，无需改环境变量或复用外部凭据。
    """
    token = (bot_token or "").strip()
    if not token:
        return None
    payload: Dict[str, Any] = {
        "bot_token": token,
        "savedAt": datetime.now().isoformat(timespec="seconds"),
    }
    if account_id:
        payload["accountId"] = account_id
    if base_url:
        payload["baseUrl"] = base_url
    path = wechat_credentials_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)
    except Exception:
        logger.warning("wechat credentials save failed", exc_info=True)
        return None
    return path


def _ilink_auth_headers(token: str) -> Dict[str, str]:
    uin = int.from_bytes(os.urandom(4), "big")
    return {
        "Content-Type": "application/json",
        "AuthorizationType": "ilink_bot_token",
        "Authorization": f"Bearer {token}",
        "X-WECHAT-UIN": base64.b64encode(str(uin).encode("utf-8")).decode("utf-8"),
    }


def _is_expired(result: SendResult) -> bool:
    return bool(result.detail.get("status") == "expired")


def _result_status(result: SendResult) -> str:
    if result.ok:
        return "sent"
    if _is_expired(result):
        return "expired"
    return "failed"


def _smtp_error_code(exc: BaseException) -> Optional[int]:
    code = getattr(exc, "smtp_code", None)
    try:
        return int(code) if code is not None else None
    except (TypeError, ValueError):
        return None


def _smtp_error_text(exc: BaseException) -> str:
    """Map SMTP/socket failures to readable Chinese; unmapped keep original."""
    raw = (str(exc) or "").strip() or exc.__class__.__name__
    code = _smtp_error_code(exc)
    if isinstance(exc, smtplib.SMTPAuthenticationError) or code in (432, 454, 530, 534, 535):
        return "认证失败，请检查授权码"
    if isinstance(exc, smtplib.SMTPRecipientsRefused) or (
        isinstance(exc, smtplib.SMTPResponseException)
        and not isinstance(exc, smtplib.SMTPSenderRefused)
        and code in (511, 550, 551, 553)
    ):
        return "收件人无效"
    if isinstance(
        exc,
        (
            smtplib.SMTPConnectError,
            smtplib.SMTPServerDisconnected,
            TimeoutError,
            ConnectionError,
            BrokenPipeError,
        ),
    ) or code in (421,):
        return "SMTP 连接失败，请检查地址/端口/SSL 设置"
    if isinstance(exc, OSError):
        return "SMTP 连接失败，请检查地址/端口/SSL 设置"
    return raw


class EmailAdapter:
    def send(
        self, channel: Channel, binding: Optional[Binding], message: Message
    ) -> SendResult:
        cfg = channel.config or {}
        to_addr = (binding.platform_user_id if binding else "") or ""
        if not to_addr:
            recips = _email_recipients(cfg)
            to_addr = recips[0] if recips else ""
        if not to_addr:
            return SendResult(ok=False, error="无收件人")
        host = str(cfg.get("smtpHost") or "").strip()
        if not host:
            return SendResult(ok=False, error="缺少 smtpHost")
        from_addr = str(cfg.get("fromAddr") or "").strip()
        if not from_addr:
            return SendResult(ok=False, error="缺少 fromAddr")
        use_ssl = bool(cfg.get("useSSL", True))
        try:
            port = int(cfg.get("smtpPort") or (465 if use_ssl else 587))
        except (TypeError, ValueError):
            return SendResult(ok=False, error="smtpPort 非法")
        target_error = smtp_target_error(host, port)
        if target_error:
            return SendResult(ok=False, error=target_error)
        auth_code = str(cfg.get("authCode") or "")
        msg = MIMEText(message.text(), "plain", "utf-8")
        msg["Subject"] = message.title or f"{config.BRAND_NAME} 通知"
        msg["From"] = from_addr
        msg["To"] = to_addr
        try:
            smtp: smtplib.SMTP
            if use_ssl:
                smtp = smtplib.SMTP_SSL(host, port, timeout=15)
            else:
                smtp = smtplib.SMTP(host, port, timeout=15)
                smtp.starttls()
            try:
                if auth_code:
                    smtp.login(from_addr, auth_code)
                smtp.sendmail(from_addr, [to_addr], msg.as_string())
            finally:
                try:
                    smtp.quit()
                except Exception:
                    pass
            return SendResult(ok=True, detail={"recipient": to_addr})
        except Exception as exc:
            return SendResult(ok=False, error=_smtp_error_text(exc))


class FeishuWebhookAdapter:
    """飞书：webhook 自定义机器人 + 自建应用 OAuth（open_id 发消息）。"""

    def __init__(self) -> None:
        self._app_access_token: Optional[str] = None
        self._token_app_id: str = ""
        self._token_expires_at: float = 0.0

    def invalidate_token(self) -> None:
        self._app_access_token = None
        self._token_app_id = ""
        self._token_expires_at = 0.0

    def _token_fresh(self, app_id: str) -> bool:
        return bool(
            self._app_access_token
            and self._token_app_id == app_id
            and time.time() < self._token_expires_at
        )

    def _store_token(self, app_id: str, token: str, expires_in: Any) -> None:
        try:
            ttl = int(expires_in)
        except (TypeError, ValueError):
            ttl = FEISHU_TOKEN_TTL_SEC
        if ttl <= 0:
            ttl = FEISHU_TOKEN_TTL_SEC
        ttl = min(ttl, FEISHU_TOKEN_TTL_SEC)
        self._app_access_token = token
        self._token_app_id = app_id
        self._token_expires_at = time.time() + max(ttl - 60, 1)

    def fetch_app_access_token(self, app_id: str, app_secret: str) -> str:
        payload = {"app_id": app_id, "app_secret": app_secret}
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(FEISHU_APP_TOKEN_URL, json=payload)
        try:
            body = resp.json()
        except Exception:
            body = {}
        if resp.status_code >= 400:
            raise RuntimeError(f"feishu token HTTP {resp.status_code}")
        data = body.get("data") if isinstance(body.get("data"), dict) else body
        token = str(
            (data or {}).get("app_access_token")
            or (body or {}).get("app_access_token")
            or ""
        ).strip()
        if not token:
            raise RuntimeError(str((body or {}).get("msg") or "feishu 无 app_access_token"))
        expire = (data or {}).get("expire") or (body or {}).get("expire") or FEISHU_TOKEN_TTL_SEC
        self._store_token(app_id, token, expire)
        return token

    def ensure_app_access_token(self, app_id: str, app_secret: str, force: bool = False) -> str:
        if not force and self._token_fresh(app_id):
            return str(self._app_access_token)
        return self.fetch_app_access_token(app_id, app_secret)

    def _post_im_text(self, token: str, open_id: str, text: str) -> httpx.Response:
        payload = {
            "receive_id": open_id,
            "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False),
        }
        headers = {"Authorization": f"Bearer {token}"}
        with httpx.Client(timeout=10.0) as client:
            return client.post(
                FEISHU_IM_MESSAGE_URL,
                params={"receive_id_type": "open_id"},
                json=payload,
                headers=headers,
            )

    def _send_oauth(
        self, channel: Channel, binding: Optional[Binding], message: Message
    ) -> SendResult:
        cfg = channel.config or {}
        app_id, app_secret = _feishu_credentials(cfg)
        if not app_id or not app_secret:
            return SendResult(ok=False, error=FEISHU_OAUTH_NEED_APP)
        open_id = str(binding.platform_user_id if binding else "").strip()
        if not open_id:
            return SendResult(ok=False, error=FEISHU_OAUTH_UNBOUND)
        text = message.text() or message.title
        try:
            token = self.ensure_app_access_token(app_id, app_secret)
            resp = self._post_im_text(token, open_id, text)
            if resp.status_code == 401:
                self.invalidate_token()
                token = self.ensure_app_access_token(app_id, app_secret, force=True)
                resp = self._post_im_text(token, open_id, text)
            try:
                body = resp.json()
            except Exception:
                body = {"text": (resp.text or "")[:200]}
            if resp.status_code >= 400:
                err = ""
                if isinstance(body, dict):
                    err = str(body.get("msg") or body.get("message") or "")
                return SendResult(
                    ok=False,
                    error=err or f"feishu HTTP {resp.status_code}",
                    detail={"status_code": resp.status_code},
                )
            code = body.get("code") if isinstance(body, dict) else None
            if code not in (None, 0):
                return SendResult(
                    ok=False,
                    error=str(body.get("msg") or body.get("message") or f"feishu code={code}"),
                    detail={"code": code},
                )
            return SendResult(ok=True, detail={"status_code": resp.status_code})
        except Exception as exc:
            return SendResult(ok=False, error=str(exc) or exc.__class__.__name__)

    def send(
        self, channel: Channel, binding: Optional[Binding], message: Message
    ) -> SendResult:
        cfg = channel.config or {}
        if _feishu_mode(cfg) == "app_oauth":
            return self._send_oauth(channel, binding, message)
        webhook = _webhook_url(cfg)
        if not webhook:
            return SendResult(ok=False, error="缺少 webhook")
        target_error = webhook_target_error(webhook)
        if target_error:
            return SendResult(ok=False, error=target_error)
        payload: Dict[str, Any] = {
            "msg_type": "text",
            "content": {"text": message.text() or message.title},
        }
        secret = str(cfg.get("secret") or "")
        if secret:
            ts = str(int(time.time()))
            payload["timestamp"] = ts
            payload["sign"] = feishu_webhook_sign(ts, secret)
        try:
            with _webhook_client(10.0) as client:
                resp = client.post(webhook, json=payload)
            body: Any
            try:
                body = resp.json()
            except Exception:
                body = {"text": (resp.text or "")[:200]}
            if resp.status_code >= 400:
                return SendResult(
                    ok=False,
                    error=f"webhook HTTP {resp.status_code}",
                    detail={"status_code": resp.status_code},
                )
            code = body.get("code") if isinstance(body, dict) else None
            if code not in (None, 0):
                return SendResult(
                    ok=False,
                    error=str(body.get("msg") or f"feishu code={code}"),
                    detail={"code": code},
                )
            return SendResult(ok=True, detail={"status_code": resp.status_code})
        except Exception as exc:
            return SendResult(ok=False, error=str(exc) or exc.__class__.__name__)


FeishuAdapter = FeishuWebhookAdapter


class DingtalkWebhookAdapter:
    def send(
        self, channel: Channel, binding: Optional[Binding], message: Message
    ) -> SendResult:
        cfg = channel.config or {}
        webhook = _webhook_url(cfg)
        if not webhook:
            return SendResult(ok=False, error="缺少 webhook")
        target_error = webhook_target_error(webhook)
        if target_error:
            return SendResult(ok=False, error=target_error)
        secret = str(cfg.get("secret") or "")
        url = webhook
        if secret:
            ts = str(int(time.time() * 1000))
            sign = dingtalk_webhook_sign(ts, secret)
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}timestamp={ts}&sign={sign}"
        payload: Dict[str, Any] = {
            "msgtype": "text",
            "text": {"content": message.text() or message.title},
        }
        try:
            with _webhook_client(10.0) as client:
                resp = client.post(url, json=payload)
            try:
                body = resp.json()
            except Exception:
                body = {"text": (resp.text or "")[:200]}
            if resp.status_code >= 400:
                return SendResult(
                    ok=False,
                    error=f"webhook HTTP {resp.status_code}",
                    detail={"status_code": resp.status_code},
                )
            errcode = body.get("errcode") if isinstance(body, dict) else None
            if errcode not in (None, 0):
                return SendResult(
                    ok=False,
                    error=str(body.get("errmsg") or f"dingtalk errcode={errcode}"),
                    detail={"errcode": errcode},
                )
            return SendResult(ok=True, detail={"status_code": resp.status_code})
        except Exception as exc:
            return SendResult(ok=False, error=str(exc) or exc.__class__.__name__)


def _telegram_html_escape(text: str) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _telegram_split_text(text: str, limit: int = TELEGRAM_MAX_TEXT) -> List[str]:
    """按行切段，每段不超过 Telegram 文本上限；超长单行再硬切。"""
    raw = str(text or "")
    if len(raw) <= limit:
        return [raw]
    chunks: List[str] = []
    current = ""

    def _flush_line(line: str) -> None:
        nonlocal current
        if len(line) <= limit:
            current = line
            return
        for start in range(0, len(line), limit):
            piece = line[start : start + limit]
            if start + limit < len(line):
                chunks.append(piece)
            else:
                current = piece

    for line in raw.split("\n"):
        if not current:
            _flush_line(line)
            continue
        if len(current) + 1 + len(line) <= limit:
            current = f"{current}\n{line}"
            continue
        chunks.append(current)
        current = ""
        _flush_line(line)
    if current:
        chunks.append(current)
    return chunks or [""]


def _telegram_bot_token(cfg: Dict[str, Any]) -> str:
    data = cfg or {}
    return str(
        data.get("botToken")
        or data.get("bot_token")
        or os.getenv("MYFUND_TELEGRAM_BOT_TOKEN")
        or ""
    ).strip()


def _telegram_chat_id(cfg: Dict[str, Any], binding: Optional[Binding] = None) -> str:
    data = cfg or {}
    chat = str(data.get("chatId") or data.get("chat_id") or "").strip()
    if chat:
        return chat
    if binding and str(binding.platform_user_id or "").strip():
        return str(binding.platform_user_id).strip()
    return str(os.getenv("MYFUND_TELEGRAM_CHAT_ID") or "").strip()


def _telegram_human_error(status_code: int, body: Any) -> str:
    desc = ""
    err_code = status_code
    if isinstance(body, dict):
        desc = str(body.get("description") or body.get("error") or "")
        raw_code = body.get("error_code")
        if raw_code is not None:
            try:
                err_code = int(raw_code)
            except (TypeError, ValueError):
                err_code = status_code
    if err_code == 401 or status_code == 401:
        return "Bot Token 无效"
    if err_code == 403 or status_code == 403:
        return "机器人被拉黑或用户未开始会话"
    if (err_code == 400 or status_code == 400) and "chat not found" in desc.lower():
        return "会话不存在，请重新连接"
    if err_code == 409 or status_code == 409:
        return "机器人已设置 webhook，无法通过 getUpdates 读取"
    return desc or f"telegram HTTP {status_code}"


class TelegramAdapter:
    def send(
        self, channel: Channel, binding: Optional[Binding], message: Message
    ) -> SendResult:
        try:
            cfg = channel.config or {}
            token = _telegram_bot_token(cfg)
            if not token:
                return SendResult(ok=False, error=TELEGRAM_NO_TOKEN_HINT)
            chat_id = _telegram_chat_id(cfg, binding)
            if not chat_id:
                return SendResult(ok=False, error=TELEGRAM_NO_CHAT_HINT)
            text = _telegram_html_escape(message.text() or message.title)
            chunks = _telegram_split_text(text)
            last_status = 0
            last_message_id: Any = None
            with httpx.Client(timeout=10.0) as client:
                for chunk in chunks:
                    resp = client.post(
                        f"{TELEGRAM_API_BASE}/bot{token}/sendMessage",
                        json={
                            "chat_id": chat_id,
                            "text": chunk,
                            "parse_mode": "HTML",
                            "disable_web_page_preview": True,
                        },
                    )
                    last_status = resp.status_code
                    try:
                        body = resp.json()
                    except Exception:
                        body = {"text": (resp.text or "")[:200]}
                    failed = resp.status_code >= 400 or (
                        isinstance(body, dict) and body.get("ok") is False
                    )
                    if failed:
                        return SendResult(
                            ok=False,
                            error=_telegram_human_error(resp.status_code, body),
                            detail={"status_code": resp.status_code},
                        )
                    if isinstance(body, dict):
                        result = body.get("result") or {}
                        if isinstance(result, dict):
                            last_message_id = result.get("message_id")
            return SendResult(
                ok=True,
                detail={"status_code": last_status, "message_id": last_message_id},
            )
        except Exception as exc:
            return SendResult(ok=False, error=str(exc) or exc.__class__.__name__)


def _telegram_latest_chat(updates: Any) -> Optional[tuple[int, Dict[str, Any]]]:
    best_uid: Optional[int] = None
    best_chat: Optional[Dict[str, Any]] = None
    if not isinstance(updates, list):
        return None
    for upd in updates:
        if not isinstance(upd, dict):
            continue
        msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post")
        if not isinstance(msg, dict):
            continue
        chat = msg.get("chat")
        if not isinstance(chat, dict) or chat.get("id") is None:
            continue
        try:
            uid = int(upd.get("update_id"))
        except (TypeError, ValueError):
            uid = -1
        if best_uid is None or uid >= best_uid:
            best_uid = uid
            best_chat = chat
    if best_uid is None or best_chat is None:
        return None
    return best_uid, best_chat


def _qq_user_openid(cfg: Dict[str, Any]) -> str:
    data = cfg or {}
    return str(
        data.get("userOpenId")
        or data.get("user_openid")
        or os.getenv("MYFUND_QQ_USER_OPENID")
        or getattr(config, "MYFUND_QQ_USER_OPENID", "")
        or ""
    ).strip()


def _qq_connect_create_task() -> Dict[str, str]:
    """创建 QQ 官方扫码连接任务，返回 task_id 与本地随机 key（用于解密回传的密钥）。"""
    key = base64.b64encode(os.urandom(32)).decode("ascii")
    with httpx.Client(timeout=10.0) as client:
        resp = client.post(f"{QQ_CONNECT_HOST}/lite/create_bind_task", json={"key": key})
    if resp.status_code >= 400:
        raise RuntimeError(f"create_bind_task HTTP {resp.status_code}")
    body = resp.json() if resp.content else {}
    if not isinstance(body, dict) or body.get("retcode") != 0:
        raise RuntimeError(str((body or {}).get("msg") or "create_bind_task failed"))
    task_id = str(((body.get("data") or {}).get("task_id")) or "").strip()
    if not task_id:
        raise RuntimeError("create_bind_task: missing task_id")
    return {"task_id": task_id, "key": key}


def _qq_connect_poll(task_id: str) -> Dict[str, Any]:
    with httpx.Client(timeout=10.0) as client:
        resp = client.post(
            f"{QQ_CONNECT_HOST}/lite/poll_bind_result", json={"task_id": task_id}
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"poll_bind_result HTTP {resp.status_code}")
    body = resp.json() if resp.content else {}
    if not isinstance(body, dict) or body.get("retcode") != 0:
        raise RuntimeError(str((body or {}).get("msg") or "poll_bind_result failed"))
    data = body.get("data") or {}
    return {
        "status": int(data.get("status") or 0),
        "bot_appid": str(data.get("bot_appid") or ""),
        "bot_encrypt_secret": str(data.get("bot_encrypt_secret") or ""),
        "user_openid": str(data.get("user_openid") or ""),
    }


def _qq_connect_decrypt_secret(encrypted: str, key: str) -> str:
    """AES-256-GCM 解密：blob = base64(前 12B nonce + ciphertext + 后 16B tag)，key = 本地随机 key。"""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # 延迟导入，缺依赖时仅扫码功能不可用

    key_bytes = base64.b64decode(key)
    blob = base64.b64decode(encrypted)
    nonce, tag, ciphertext = blob[:12], blob[-16:], blob[12:-16]
    plain = AESGCM(key_bytes).decrypt(nonce, ciphertext + tag, None)
    return plain.decode("utf-8")


def _qq_connect_qr_url(task_id: str) -> str:
    return QQ_CONNECT_QR_TMPL.format(
        task_id=urllib.parse.quote(task_id, safe=""), source=QQ_CONNECT_SOURCE
    )


def _qq_group_openid(cfg: Dict[str, Any], binding: Optional[Binding] = None) -> str:
    if binding and str(binding.platform_user_id or "").strip():
        return str(binding.platform_user_id).strip()
    data = cfg or {}
    return str(
        data.get("groupOpenId")
        or data.get("group_openid")
        or os.getenv("MYFUND_QQ_GROUP_OPENID")
        or getattr(config, "MYFUND_QQ_GROUP_OPENID", "")
        or ""
    ).strip()


def _qq_credentials(cfg: Dict[str, Any]) -> tuple[str, str]:
    data = cfg or {}
    app_id = str(
        data.get("appId")
        or data.get("app_id")
        or os.getenv("MYFUND_QQ_APP_ID")
        or getattr(config, "MYFUND_QQ_APP_ID", "")
        or ""
    ).strip()
    secret = str(
        data.get("clientSecret")
        or data.get("client_secret")
        or os.getenv("MYFUND_QQ_CLIENT_SECRET")
        or getattr(config, "MYFUND_QQ_CLIENT_SECRET", "")
        or ""
    ).strip()
    return app_id, secret


class QqOfficialAdapter:
    """QQ 官方机器人：getAppAccessToken + 群文本消息。凭据可走通道 config 或环境变量。"""

    def __init__(self) -> None:
        self._access_token: Optional[str] = None
        self._token_app_id: str = ""
        self._token_expires_at: float = 0.0

    def invalidate_token(self) -> None:
        self._access_token = None
        self._token_app_id = ""
        self._token_expires_at = 0.0

    def _token_fresh(self, app_id: str) -> bool:
        return bool(
            self._access_token
            and self._token_app_id == app_id
            and time.time() < self._token_expires_at
        )

    def _store_token(self, app_id: str, token: str, expires_in: Any) -> None:
        try:
            ttl = int(expires_in)
        except (TypeError, ValueError):
            ttl = QQ_TOKEN_TTL_SEC
        if ttl <= 0:
            ttl = QQ_TOKEN_TTL_SEC
        ttl = min(ttl, QQ_TOKEN_TTL_SEC)
        self._access_token = token
        self._token_app_id = app_id
        self._token_expires_at = time.time() + max(ttl - 60, 1)

    def fetch_access_token(self, app_id: str, client_secret: str) -> str:
        payload = {"appId": app_id, "clientSecret": client_secret}
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(QQ_TOKEN_URL, json=payload)
        try:
            body = resp.json()
        except Exception:
            body = {}
        if resp.status_code >= 400:
            raise RuntimeError(f"qq token HTTP {resp.status_code}")
        token = str((body or {}).get("access_token") or "").strip()
        if not token:
            raise RuntimeError(str((body or {}).get("message") or "qq token 无 access_token"))
        self._store_token(app_id, token, (body or {}).get("expires_in") or QQ_TOKEN_TTL_SEC)
        return token

    def ensure_access_token(self, app_id: str, client_secret: str, force: bool = False) -> str:
        if not force and self._token_fresh(app_id):
            return str(self._access_token)
        return self.fetch_access_token(app_id, client_secret)

    def _auth_headers(self, app_id: str, token: str) -> Dict[str, str]:
        return {
            "Authorization": f"QQBot {token}",
            "X-Union-Appid": app_id,
        }

    def _post_group_message(
        self, app_id: str, token: str, group_openid: str, text: str
    ) -> httpx.Response:
        return self._post_target_message(app_id, token, f"group:{group_openid}", text)

    def _post_target_message(
        self, app_id: str, token: str, target: str, text: str
    ) -> httpx.Response:
        """target = "group:<openid>" 或 "user:<openid>"（扫码连接默认给扫码人发单聊）。"""
        kind, _, openid = target.partition(":")
        path = "groups" if kind == "group" else "users"
        url = f"{QQ_API_BASE}/v2/{path}/{openid}/messages"
        payload = {"msg_type": 0, "content": text}
        with httpx.Client(timeout=10.0) as client:
            return client.post(url, json=payload, headers=self._auth_headers(app_id, token))

    def send(
        self, channel: Channel, binding: Optional[Binding], message: Message
    ) -> SendResult:
        cfg = channel.config or {}
        app_id, secret = _qq_credentials(cfg)
        if not app_id or not secret:
            return SendResult(ok=False, error=QQ_NO_CRED_HINT)
        group_openid = _qq_group_openid(cfg, binding)
        target = f"group:{group_openid}" if group_openid else ""
        if not target:
            user_openid = _qq_user_openid(cfg)
            target = f"user:{user_openid}" if user_openid else ""
        if not target:
            return SendResult(ok=False, error=QQ_NO_GROUP_HINT)
        text = message.text() or message.title
        try:
            token = self.ensure_access_token(app_id, secret)
            resp = self._post_target_message(app_id, token, target, text)
            if resp.status_code == 401:
                self.invalidate_token()
                token = self.ensure_access_token(app_id, secret, force=True)
                resp = self._post_target_message(app_id, token, target, text)
            try:
                body = resp.json()
            except Exception:
                body = {"text": (resp.text or "")[:200]}
            if resp.status_code >= 400:
                err = ""
                if isinstance(body, dict):
                    err = str(body.get("message") or body.get("msg") or "")
                return SendResult(
                    ok=False,
                    error=err or f"qq HTTP {resp.status_code}",
                    detail={"status_code": resp.status_code},
                )
            code = body.get("code") if isinstance(body, dict) else None
            if code not in (None, 0):
                return SendResult(
                    ok=False,
                    error=str(body.get("message") or body.get("msg") or f"qq code={code}"),
                    detail={"code": code},
                )
            return SendResult(ok=True, detail={"status_code": resp.status_code})
        except Exception as exc:
            return SendResult(ok=False, error=str(exc) or exc.__class__.__name__)


def _resolve_qrcode_node_lib() -> Optional[Path]:
    hints: List[str] = []
    raw = (os.getenv("MYFUND_QRCODE_NODE_PATH") or "").strip()
    if raw:
        hints.append(raw)
    for hint in hints:
        path = Path(hint)
        if (path / "qrcode" / "package.json").exists():
            return path
        nested = path / "node_modules"
        if (nested / "qrcode" / "package.json").exists():
            return nested
    return None


def _render_qr_via_python(qr_url: str) -> Optional[str]:
    try:
        import qrcode  # type: ignore
    except Exception:
        return None
    try:
        img = qrcode.make(qr_url)
        buf = BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}" if b64 else None
    except Exception:
        return None


def _node_qr_cmd(exe: str) -> List[str]:
    name = Path(exe).name.lower()
    if name in ("bun", "bun.exe"):
        return [exe, "-e", _QR_NODE_SCRIPT]
    return [exe, "--input-type=module", "-e", _QR_NODE_SCRIPT]


def _render_qr_via_node(qr_url: str) -> Optional[str]:
    lib = _resolve_qrcode_node_lib()
    if lib is None:
        return None
    env = dict(os.environ)
    env["MYFUND_QR_TEXT"] = qr_url
    env["NODE_PATH"] = str(lib)
    cwd = str(lib.parent)
    seen: set[str] = set()
    candidates = [
        (os.getenv("MYFUND_NODE") or "").strip(),
        "bun",
        "node",
    ]
    for exe in candidates:
        if not exe or exe in seen:
            continue
        seen.add(exe)
        try:
            proc = subprocess.run(
                _node_qr_cmd(exe),
                env=env,
                cwd=cwd,
                capture_output=True,
                timeout=8,
                text=True,
            )
        except Exception:
            continue
        out = (proc.stdout or "").strip()
        if proc.returncode == 0 and out.startswith("data:image"):
            return out
    return None


def render_qr_data_url(qr_url: Optional[str]) -> Optional[str]:
    """把绑定链接渲成 data URL。无 python/node qrcode 时返回 None，不抛错。"""
    text = str(qr_url or "").strip()
    if not text:
        return None
    try:
        return _render_qr_via_python(text) or _render_qr_via_node(text)
    except Exception:
        return None


class WechatIlinkAdapter:
    """iLink 微信 Bot：全局 bot_token + 用户扫码绑定 ilink_user_id + 30 分钟 context。"""

    def __init__(self) -> None:
        self._context: Dict[str, Dict[str, Any]] = {}
        self._running = False
        self._task: Optional[asyncio.Task[Any]] = None
        self._cursor = ""

    @property
    def base_url(self) -> str:
        return _ilink_base_url()

    def set_context(
        self,
        user_id: str,
        token: str,
        expires_at: Optional[float] = None,
    ) -> None:
        now = time.time()
        self._context[str(user_id)] = {
            "token": token,
            "expires_at": float(expires_at) if expires_at is not None else now + CONTEXT_TTL_SEC,
        }

    def get_context(self, user_id: str) -> Optional[str]:
        row = self._context.get(str(user_id))
        if not row:
            return None
        if time.time() >= float(row.get("expires_at") or 0):
            self._context.pop(str(user_id), None)
            return None
        return str(row.get("token") or "") or None

    def clear_context(self, user_id: Optional[str] = None) -> None:
        if user_id is None:
            self._context.clear()
            return
        self._context.pop(str(user_id), None)

    def ingest_updates(self, payload: Dict[str, Any]) -> None:
        for msg in payload.get("msgs") or []:
            if not isinstance(msg, dict):
                continue
            uid = str(msg.get("from_user_id") or "").strip()
            tok = str(msg.get("context_token") or "").strip()
            if uid and tok:
                self.set_context(uid, tok)

    def start_bind(self) -> Dict[str, str]:
        url = f"{self.base_url}/ilink/bot/get_bot_qrcode"
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(url, params={"bot_type": "3"})
            resp.raise_for_status()
            body = resp.json()
        qr_url = str(
            body.get("qrcode_img_content") or body.get("qrUrl") or body.get("qr_url") or ""
        ).strip()
        session = str(body.get("qrcode") or body.get("session") or "").strip()
        if not qr_url or not session:
            raise RuntimeError("iLink 未返回二维码")
        return {"qr_url": qr_url, "session": session}

    def poll_bind(self, session: str) -> Dict[str, Any]:
        url = f"{self.base_url}/ilink/bot/get_qrcode_status"
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                url,
                params={"qrcode": session},
                headers={"iLink-App-ClientVersion": "1"},
            )
            resp.raise_for_status()
            body = resp.json()
        status = str(body.get("status") or "wait")
        out: Dict[str, Any] = {"status": status}
        if status == "confirmed":
            uid = str(body.get("ilink_user_id") or "").strip()
            out["ilink_user_id"] = uid
            out["display_name"] = str(body.get("display_name") or uid)
            # iLink 登录二维码确认时同时返回 bot 级凭据；带出来由调用方落盘，
            # 使「扫码绑定」同时完成 bot 连接刷新（掉线后重扫即可自愈）。
            bot_token = str(body.get("bot_token") or "").strip()
            if bot_token:
                out["bot_token"] = bot_token
                out["ilink_bot_id"] = str(body.get("ilink_bot_id") or "").strip()
                out["baseurl"] = str(body.get("baseurl") or "").strip()
        return out

    def send(
        self, channel: Channel, binding: Optional[Binding], message: Message
    ) -> SendResult:
        cfg = channel.config or {}
        user_id = (
            (binding.platform_user_id if binding else "")
            or str(cfg.get("ilink_user_id") or "")
        ).strip()
        if not user_id:
            return SendResult(
                ok=False,
                error="未绑定微信用户，请先扫码绑定",
                detail={"status": "expired"},
            )
        context_token = self.get_context(user_id)
        if not context_token:
            return SendResult(
                ok=False,
                error=WECHAT_EXPIRED_HINT,
                detail={"status": "expired"},
            )
        bot_token = resolve_wechat_bot_token()
        if not bot_token:
            return SendResult(ok=False, error=WECHAT_NO_TOKEN_HINT)
        payload = {
            "msg": {
                "from_user_id": "",
                "to_user_id": user_id,
                "client_id": f"myfund:{int(time.time() * 1000)}",
                "message_type": 2,
                "message_state": 2,
                "context_token": context_token,
                "item_list": [
                    {
                        "type": 1,
                        "text_item": {
                            "text": (message.text() or message.title).replace("\n", "\r\n")
                        },
                    }
                ],
            },
            "base_info": {"channel_version": ILINK_CHANNEL_VERSION},
        }
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(
                    f"{self.base_url}/ilink/bot/sendmessage",
                    json=payload,
                    headers=_ilink_auth_headers(bot_token),
                )
            try:
                body = resp.json()
            except Exception:
                body = {}
            if resp.status_code >= 400:
                return SendResult(
                    ok=False,
                    error=f"ilink HTTP {resp.status_code}",
                    detail={"status_code": resp.status_code},
                )
            ret = body.get("ret") if isinstance(body, dict) else None
            if ret == ILINK_SESSION_EXPIRED:
                self.clear_context(user_id)
                return SendResult(
                    ok=False,
                    error="SESSION_EXPIRED",
                    detail={"status": "expired", "ret": ret},
                )
            if ret not in (None, 0):
                return SendResult(
                    ok=False,
                    error=str(body.get("errmsg") or f"ilink ret={ret}"),
                    detail={"ret": ret},
                )
            return SendResult(ok=True, detail={"ret": ret})
        except Exception as exc:
            return SendResult(ok=False, error=str(exc) or exc.__class__.__name__)

    def start(self) -> None:
        if self._task is not None or self._running:
            return
        if not _wechat_poll_enabled():
            return
        if not resolve_wechat_bot_token():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._running = True
        self._task = loop.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._running = False
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _poll_loop(self) -> None:
        last_hb = 0.0
        while self._running:
            try:
                token = resolve_wechat_bot_token()
                if token:
                    body = await self._async_get_updates(token)
                    ret = body.get("ret") if isinstance(body, dict) else None
                    if ret == ILINK_SESSION_EXPIRED:
                        self._cursor = ""
                    elif ret in (None, 0):
                        self.ingest_updates(body)
                        buf = body.get("get_updates_buf")
                        if buf is not None:
                            self._cursor = str(buf)
                    now = time.time()
                    if now - last_hb >= 60:
                        last_hb = now
                        await self._async_ping(token)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("wechat ilink poll failed")
            await asyncio.sleep(5)

    async def _async_get_updates(self, token: str) -> Dict[str, Any]:
        payload = {
            "get_updates_buf": self._cursor,
            "base_info": {"channel_version": ILINK_CHANNEL_VERSION},
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{self.base_url}/ilink/bot/getupdates",
                json=payload,
                headers=_ilink_auth_headers(token),
            )
            resp.raise_for_status()
            data = resp.json()
        return data if isinstance(data, dict) else {}

    async def _async_ping(self, token: str) -> None:
        uid = next(iter(self._context), "")
        if not uid:
            return
        payload = {
            "ilink_user_id": uid,
            "base_info": {"channel_version": ILINK_CHANNEL_VERSION},
        }
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(
                    f"{self.base_url}/ilink/bot/getconfig",
                    json=payload,
                    headers=_ilink_auth_headers(token),
                )
        except Exception:
            return


class AdapterRegistry:
    def __init__(self) -> None:
        self._adapters: Dict[str, ChannelAdapter] = {
            "email": EmailAdapter(),
            "feishu": FeishuWebhookAdapter(),
            "dingtalk": DingtalkWebhookAdapter(),
            "wechat": WechatIlinkAdapter(),
            "qq": QqOfficialAdapter(),
            "telegram": TelegramAdapter(),
        }

    def get(self, platform: str) -> Optional[ChannelAdapter]:
        return self._adapters.get(platform)

    def set(self, platform: str, adapter: Optional[ChannelAdapter]) -> None:
        if adapter is None:
            self._adapters.pop(platform, None)
        else:
            self._adapters[platform] = adapter


ADAPTER_REGISTRY = AdapterRegistry()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_config(raw: Any) -> Dict[str, Any]:
    """库里的 config JSON → 运行期明文 dict（密钥字段透明解密）。"""
    if isinstance(raw, dict):
        return decrypt_config_secrets(raw)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return decrypt_config_secrets(data) if isinstance(data, dict) else {}


def _dump_channel_config(config: Dict[str, Any]) -> str:
    """运行期明文 dict → 落库 JSON；密钥字段按 MYFUND_KEY_ENC_KEY 加密（未配置则明文）。"""
    return json.dumps(encrypt_config_secrets(config), ensure_ascii=False)


def _email_recipients(config: Dict[str, Any]) -> List[str]:
    recips = config.get("recipients") or []
    if not isinstance(recips, list):
        return []
    out: List[str] = []
    seen: set[str] = set()
    for item in recips:
        addr = str(item or "").strip()
        key = addr.lower()
        if addr and key not in seen:
            seen.add(key)
            out.append(addr)
    return out


def _validate_config(platform: str, config: Dict[str, Any]) -> None:
    if platform == "email":
        recips = _email_recipients(config)
        if not recips:
            raise HTTPException(status_code=422, detail="email 通道需要 recipients")
        if not str(config.get("smtpHost") or "").strip():
            raise HTTPException(status_code=422, detail="email 通道需要 smtpHost")
        if not str(config.get("fromAddr") or "").strip():
            raise HTTPException(status_code=422, detail="email 通道需要 fromAddr")
        port = config.get("smtpPort")
        if port is not None:
            try:
                port = int(port)
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail="smtpPort 非法") from None
        smtp_error = smtp_target_error(str(config.get("smtpHost") or ""), port)
        if smtp_error:
            raise HTTPException(status_code=422, detail=smtp_error)
    elif platform == "feishu":
        app_id_probe, app_secret_probe = _feishu_credentials(config)
        if not _webhook_url(config) and not app_id_probe and not app_secret_probe:
            # 允许空配置占位：前端「扫码连接」先建渠道、扫完再回填应用凭据。
            return
        mode = _feishu_mode(config)
        if mode == "app_oauth":
            app_id, app_secret = _feishu_credentials(config)
            if not app_id or not app_secret:
                raise HTTPException(
                    status_code=422, detail="feishu 扫码绑定模式需要 appId/appSecret"
                )
        elif mode != "webhook":
            raise HTTPException(
                status_code=422, detail="feishu 仅支持 mode=webhook 或 mode=app_oauth"
            )
        elif not _webhook_url(config):
            raise HTTPException(
                status_code=422, detail="feishu webhook 通道需要 webhook"
            )
        else:
            webhook_error = webhook_target_error(_webhook_url(config))
            if webhook_error:
                raise HTTPException(status_code=422, detail=webhook_error)
    elif platform == "dingtalk":
        mode = config.get("mode") or "webhook"
        if mode != "webhook":
            raise HTTPException(
                status_code=422, detail="dingtalk 本批仅支持 mode=webhook"
            )
        if not _webhook_url(config):
            raise HTTPException(
                status_code=422, detail="dingtalk webhook 通道需要 webhook"
            )
        webhook_error = webhook_target_error(_webhook_url(config))
        if webhook_error:
            raise HTTPException(status_code=422, detail=webhook_error)
    elif platform == "qq":
        app_id, secret = _qq_credentials(config)
        group = _qq_group_openid(config)
        user = _qq_user_openid(config)
        if not any((app_id, secret, group, user)):
            # 允许空配置占位：前端「扫码连接」先建渠道、扫完再回填凭据。
            return
        if not app_id:
            raise HTTPException(
                status_code=422, detail="qq 通道需要 appId（或环境变量 MYFUND_QQ_APP_ID）"
            )
        if not secret:
            raise HTTPException(
                status_code=422,
                detail="qq 通道需要 clientSecret（或环境变量 MYFUND_QQ_CLIENT_SECRET）",
            )
        if not group and not user:
            raise HTTPException(
                status_code=422,
                detail="qq 通道需要群 openid 或用户 openid（可扫码连接自动获取）",
            )
    elif platform == "telegram":
        # 连接分两步：先建渠道再填 token / 识别 chat，不拦截空配置。
        return


def config_meta(platform: str, config: Dict[str, Any]) -> Dict[str, Any]:
    """仅公开非密字段；密钥只暴露有无。"""
    if platform == "email":
        return {
            "recipient_count": len(_email_recipients(config)),
            "has_auth_code": bool(config.get("authCode")),
            "has_webhook": False,
            "smtp_host": config.get("smtpHost"),
            "smtp_port": config.get("smtpPort"),
            "use_ssl": config.get("useSSL"),
            "from_addr": config.get("fromAddr"),
        }
    if platform == "feishu":
        app_id, app_secret = _feishu_credentials(config)
        return {
            "mode": _feishu_mode(config),
            "has_webhook": bool(_webhook_url(config)),
            "has_secret": bool(config.get("secret")),
            "has_app_id": bool(app_id),
            "has_app_secret": bool(app_secret),
            "app_id": app_id,
            "recipient_count": 0,
        }
    if platform == "dingtalk":
        return {
            "mode": config.get("mode") or "webhook",
            "has_webhook": bool(_webhook_url(config)),
            "has_secret": bool(config.get("secret")),
            "recipient_count": 0,
        }
    if platform == "wechat":
        return {
            "supported": True,
            "bound": bool(config.get("ilink_user_id")),
            "has_qr_session": bool(config.get("qr_session")),
            "recipient_count": 0,
            "has_webhook": False,
        }
    if platform == "qq":
        group = _qq_group_openid(config)
        user = _qq_user_openid(config)
        return {
            "supported": True,
            "app_id": str(config.get("appId") or config.get("app_id") or ""),
            "has_client_secret": bool(config.get("clientSecret") or config.get("client_secret")),
            "group_openid": group,
            "has_group_openid": bool(group),
            "user_openid": user,
            "has_user_openid": bool(user),
            "connect_pending": bool(config.get("qq_connect_task_id")),
            "recipient_count": 1 if (group or user) else 0,
            "has_webhook": False,
        }
    if platform == "telegram":
        token = _telegram_bot_token(config)
        chat_id = str(config.get("chatId") or config.get("chat_id") or "")
        return {
            "supported": True,
            "bot_username": config.get("botUsername", ""),
            "has_bot_token": bool(token),
            "chat_id": chat_id,
            "has_chat_id": bool(chat_id),
            "recipient_count": 1 if chat_id else 0,
            "has_webhook": False,
        }
    return {
        "recipient_count": 0,
        "has_webhook": bool(_webhook_url(config)),
        "supported": False,
    }


def _row_channel(row: sqlite3.Row) -> Channel:
    keys = row.keys() if hasattr(row, "keys") else []
    return Channel(
        id=int(row["id"]),
        user_id=int(row["user_id"]),
        platform=row["platform"],
        enabled=bool(row["enabled"]),
        config=_parse_config(row["config"]),
        is_default=bool(row["is_default"]) if "is_default" in keys else False,
    )


def _row_binding(row: sqlite3.Row) -> Binding:
    return Binding(
        id=int(row["id"]),
        channel_id=int(row["channel_id"]),
        platform=row["platform"],
        platform_user_id=row["platform_user_id"],
        display_name=row["display_name"] or "",
    )


def _public_channel(channel: Channel, bindings: List[Binding]) -> Dict[str, Any]:
    return {
        "id": channel.id,
        "platform": channel.platform,
        "channel_type": channel.platform,
        "enabled": channel.enabled,
        "is_default": bool(channel.is_default),
        "bindings": [
            {
                "id": b.id,
                "platform_user_id": b.platform_user_id,
                "display_name": b.display_name,
            }
            for b in bindings
        ],
        "config_meta": config_meta(channel.platform, channel.config),
    }


def _load_channel(conn: sqlite3.Connection, channel_id: int, user_id: int) -> Channel:
    row = conn.execute(
        "SELECT * FROM notification_channel WHERE id = ? AND user_id = ?",
        (channel_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="通道不存在")
    return _row_channel(row)


def _load_bindings(conn: sqlite3.Connection, channel_id: int) -> List[Binding]:
    rows = conn.execute(
        "SELECT * FROM notification_binding WHERE channel_id = ? ORDER BY id",
        (channel_id,),
    ).fetchall()
    return [_row_binding(r) for r in rows]


def _sync_email_bindings(
    conn: sqlite3.Connection, channel_id: int, recipients: List[str]
) -> None:
    wanted = {addr.lower(): addr for addr in recipients}
    existing = conn.execute(
        "SELECT id, platform_user_id FROM notification_binding WHERE channel_id = ?",
        (channel_id,),
    ).fetchall()
    have = {str(r["platform_user_id"]).lower(): int(r["id"]) for r in existing}
    for key, addr in wanted.items():
        if key not in have:
            conn.execute(
                "INSERT INTO notification_binding "
                "(channel_id, platform, platform_user_id, display_name) "
                "VALUES (?, 'email', ?, ?)",
                (channel_id, addr, addr),
            )
    for key, bid in have.items():
        if key not in wanted:
            conn.execute("DELETE FROM notification_binding WHERE id = ?", (bid,))


def _sync_qq_binding(conn: sqlite3.Connection, channel_id: int, group_openid: str) -> None:
    group_openid = (group_openid or "").strip()
    existing = conn.execute(
        "SELECT id FROM notification_binding WHERE channel_id = ? ORDER BY id",
        (channel_id,),
    ).fetchall()
    if not group_openid:
        for row in existing:
            conn.execute("DELETE FROM notification_binding WHERE id = ?", (int(row["id"]),))
        return
    if existing:
        first_id = int(existing[0]["id"])
        conn.execute(
            "UPDATE notification_binding SET platform = 'qq', "
            "platform_user_id = ?, display_name = ? WHERE id = ?",
            (group_openid, group_openid, first_id),
        )
        for row in existing[1:]:
            conn.execute("DELETE FROM notification_binding WHERE id = ?", (int(row["id"]),))
        return
    conn.execute(
        "INSERT INTO notification_binding "
        "(channel_id, platform, platform_user_id, display_name) "
        "VALUES (?, 'qq', ?, ?)",
        (channel_id, group_openid, group_openid),
    )


def _alias_to_platform(token: str) -> Optional[str]:
    raw = (token or "").strip()
    if not raw:
        return None
    mapped = NOTIFY_CHANNEL_ALIASES.get(raw) or NOTIFY_CHANNEL_ALIASES.get(raw.lower())
    if mapped:
        return mapped
    if raw.lower() in VALID_PLATFORMS:
        return raw.lower()
    return None


def extract_notify_channel(prompt: Optional[str]) -> Optional[str]:
    """从 prompt 解析「推送渠道/通知渠道/推送到」后的渠道名。无关键词或无效值返回 None。"""
    text = "" if prompt is None else str(prompt)
    if not text:
        return None
    aliases = tuple(
        sorted(NOTIFY_CHANNEL_ALIASES.items(), key=lambda kv: len(kv[0]), reverse=True)
    )
    for kw in NOTIFY_CHANNEL_KEYWORDS:
        pos = text.find(kw)
        if pos < 0:
            continue
        rest = text[pos + len(kw) :].lstrip(" \t\r\n：:=，,、.-")
        if not rest:
            return None
        rest_lower = rest.lower()
        for alias, platform in aliases:
            if alias.isascii():
                if rest_lower.startswith(alias.lower()):
                    return platform
            elif rest.startswith(alias):
                return platform
        return None
    return None


def pick_notify_channel(
    explicit: Optional[str], prompt: Optional[str]
) -> Optional[str]:
    """表单 notify_channel 非空优先；否则从 prompt 解析。"""
    text = "" if explicit is None else str(explicit).strip()
    if text:
        return text
    return extract_notify_channel(prompt)


def coerce_notify_channel(value: Any) -> str:
    """合法平台或别名 → canonical；非法 raise HTTPException 400。"""
    text = "" if value is None else str(value).strip()
    if text.lower() in {"mybot", "bot"} or text in {"当前bot", "这个bot"}:
        return "mybot"
    mapped = _alias_to_platform(text)
    if mapped:
        return mapped
    raise HTTPException(
        status_code=400,
        detail=(
            f"非法通知渠道: {text or '(空)'}，"
            "可选 wechat / feishu / dingtalk / email / qq / telegram / mybot"
        ),
    )


def resolve_channel(
    user_id: int,
    task_notify_channel: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> tuple:
    """决策链：任务指定 → 默认渠道 → 优先级首个 enabled → no_channel。

    返回 (channel_id | None, reason)。
    """

    def _run(c: sqlite3.Connection):
        rows = c.execute(
            "SELECT * FROM notification_channel WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        channels = [_row_channel(r) for r in rows]
        enabled = [ch for ch in channels if ch.enabled]
        if not enabled:
            return None, "no_channel"
        raw_wanted = (task_notify_channel or "").strip()
        if raw_wanted:
            wanted = _alias_to_platform(raw_wanted)
            if not wanted:
                return None, "task_channel_missing"
            for ch in enabled:
                if ch.platform == wanted:
                    return ch.id, "task"
            return None, "task_channel_missing"
        for ch in enabled:
            if ch.is_default:
                return ch.id, "default"
        by_plat = {ch.platform: ch for ch in enabled}
        for plat in PLATFORM_PRIORITY:
            if plat in by_plat:
                return by_plat[plat].id, "priority"
        return enabled[0].id, "priority"

    if conn is not None:
        return _run(conn)
    with get_conn() as owned:
        return _run(owned)


def _channel_targets(
    conn: sqlite3.Connection, channel: Channel
) -> List[Optional[Binding]]:
    bindings = _load_bindings(conn, channel.id)
    if channel.platform == "email":
        return list(bindings) or [None]
    if channel.platform in ("feishu", "dingtalk", "wechat", "qq", "telegram"):
        return [bindings[0] if bindings else None]
    return list(bindings) or [None]


def _ordered_fallback_channels(
    channels: List[Channel], primary_id: Optional[int]
) -> List[Channel]:
    """指定主渠道 → 默认 → 优先级，去重且仅 enabled。"""
    enabled = [c for c in channels if c.enabled]
    seen: set = set()
    ordered: List[Channel] = []

    def _add(ch: Optional[Channel]) -> None:
        if ch is None or ch.id in seen:
            return
        seen.add(ch.id)
        ordered.append(ch)

    by_id = {c.id: c for c in enabled}
    if primary_id is not None:
        _add(by_id.get(primary_id))
    for c in enabled:
        if c.is_default:
            _add(c)
    by_plat = {c.platform: c for c in enabled}
    for plat in PLATFORM_PRIORITY:
        _add(by_plat.get(plat))
    for c in enabled:
        _add(c)
    return ordered


def _message_from_payload(payload: Dict[str, Any]) -> Message:
    return Message(
        title=str(payload.get("title") or f"{config.BRAND_NAME} 通知"),
        body=str(payload.get("body") or ""),
        link=str(payload.get("link") or ""),
    )


def _commit_conn(conn) -> None:
    commit = getattr(conn, "commit", None)
    if callable(commit):
        commit()


def _claim_outbox_delivery(conn, outbox_id: int) -> bool:
    """Commit ``delivering`` before the adapter runs, so a crash cannot retry it."""
    cur = conn.execute(
        "UPDATE notification_outbox SET status = 'delivering' "
        "WHERE id = ? AND status = 'pending'",
        (int(outbox_id),),
    )
    claimed = int(getattr(cur, "rowcount", 0) or 0) > 0
    _commit_conn(conn)
    return claimed


def settle_interrupted_deliveries() -> int:
    """Startup: a row left in ``delivering`` may already have reached the channel."""
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE notification_outbox SET status = 'outcome_unknown', "
                "last_error = ? WHERE status = 'delivering'",
                ("投递结果未知：进程在发送途中退出",),
            )
            settled = max(0, int(getattr(cur, "rowcount", 0) or 0))
        if settled:
            logger.warning(
                "notification deliveries left in-flight marked outcome_unknown count=%s",
                settled,
            )
        return settled
    except Exception:
        logger.warning("settle interrupted notification deliveries skipped", exc_info=True)
        return 0


def _insert_outbox(
    conn: sqlite3.Connection,
    user_id: int,
    channel_id: int,
    binding_id: Optional[int],
    kind: str,
    payload: Dict[str, Any],
    *,
    max_attempts: int,
    backoff_seconds: float,
    idempotency_key: str,
    automation_run_id: Optional[int] = None,
) -> tuple[int, bool]:
    existing = conn.execute(
        "SELECT id FROM notification_outbox WHERE idempotency_key = ?",
        (idempotency_key,),
    ).fetchone()
    if existing is not None:
        return int(existing["id"]), False
    fields = [
        "user_id",
        "channel_id",
        "binding_id",
        "kind",
        "payload",
        "status",
        "attempt_count",
        "next_attempt_at",
        "max_attempts",
        "backoff_seconds",
        "idempotency_key",
    ]
    params: list[Any] = [
        user_id,
        channel_id,
        binding_id,
        kind,
        json.dumps(payload, ensure_ascii=False),
        "pending",
        0,
        None,
        max(1, min(10, int(max_attempts))),
        max(0.0, min(3600.0, float(backoff_seconds))),
        idempotency_key,
    ]
    if (
        automation_run_id is not None
        and "automation_run_id" in table_columns(conn, "notification_outbox")
    ):
        fields.append("automation_run_id")
        params.append(int(automation_run_id))
    placeholders = ", ".join("?" for _ in fields)
    cur = conn.execute(
        f"INSERT INTO notification_outbox ({', '.join(fields)}) VALUES ({placeholders})",
        params,
    )
    return int(cur.lastrowid), True


def _utc_text(value: datetime | None = None) -> str:
    return format_utc_storage(value)


def _mark_outbox(
    conn: sqlite3.Connection,
    outbox_id: int,
    result: SendResult,
    *,
    now: datetime | None = None,
) -> str:
    row = conn.execute(
        "SELECT attempt_count, max_attempts, backoff_seconds "
        "FROM notification_outbox WHERE id = ?",
        (outbox_id,),
    ).fetchone()
    if row is None:
        return "failed"
    attempt = int(row["attempt_count"] or 0) + 1
    max_attempts = max(1, int(row["max_attempts"] or 1))
    result_status = _result_status(result)
    if result_status == "sent":
        conn.execute(
            "UPDATE notification_outbox SET status = 'sent', attempt_count = ?, "
            "next_attempt_at = NULL, last_error = NULL, sent_at = ? WHERE id = ?",
            (attempt, _utc_text(now), outbox_id),
        )
        return "sent"
    error = (result.error or "发送失败")[:500]
    if result_status == "expired":
        conn.execute(
            "UPDATE notification_outbox SET status = 'expired', attempt_count = ?, "
            "next_attempt_at = NULL, last_error = ?, sent_at = NULL WHERE id = ?",
            (attempt, error, outbox_id),
        )
        return "expired"
    if attempt < max_attempts:
        base = max(0.0, float(row["backoff_seconds"] or 0.0))
        delay = base * (2 ** max(0, attempt - 1))
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        next_attempt = current.astimezone(timezone.utc) + timedelta(seconds=delay)
        conn.execute(
            "UPDATE notification_outbox SET status = 'pending', attempt_count = ?, "
            "next_attempt_at = ?, last_error = ?, sent_at = NULL WHERE id = ?",
            (attempt, _utc_text(next_attempt), error, outbox_id),
        )
        return "pending"
    conn.execute(
        "UPDATE notification_outbox SET status = 'failed', attempt_count = ?, "
        "next_attempt_at = NULL, last_error = ?, sent_at = NULL WHERE id = ?",
        (attempt, error, outbox_id),
    )
    return "failed"


def _deliver_one(
    conn: sqlite3.Connection,
    outbox_id: int,
    channel: Channel,
    binding: Optional[Binding],
    message: Message,
) -> tuple[SendResult, str]:
    if not _claim_outbox_delivery(conn, outbox_id):
        existing = conn.execute(
            "SELECT status, last_error FROM notification_outbox WHERE id = ?",
            (outbox_id,),
        ).fetchone()
        status = str(existing["status"] or "failed") if existing else "failed"
        return (
            SendResult(
                ok=status == "sent",
                error=(existing["last_error"] if existing and status != "sent" else None),
                detail={"idempotent": True},
            ),
            status,
        )
    adapter = ADAPTER_REGISTRY.get(channel.platform)
    if adapter is None:
        result = SendResult(ok=False, error=PLACEHOLDER_HINT)
    else:
        try:
            result = adapter.send(channel, binding, message)
        except Exception as exc:  # noqa: BLE001 - adapter bugs are explicit send failures
            logger.warning(
                "notification adapter raised outbox_id=%s: %s", outbox_id, exc
            )
            result = SendResult(ok=False, error=str(exc)[:500])
    status = _mark_outbox(conn, outbox_id, result)
    _commit_conn(conn)
    return result, status


def _delivery_idempotency_key(
    base_key: str,
    channel_id: int,
    binding_id: int | None,
) -> str:
    raw = f"{base_key}:{int(channel_id)}:{binding_id or 0}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _record_delivery(
    conn: sqlite3.Connection,
    user_id: int,
    channel: Channel,
    binding: Optional[Binding],
    kind: str,
    payload: Dict[str, Any],
    message: Message,
    sent: List[Dict[str, Any]],
    *,
    idempotency_base: str,
    max_attempts: int,
    backoff_seconds: float,
    automation_run_id: Optional[int] = None,
) -> SendResult:
    binding_id = binding.id if binding else None
    idempotency_key = _delivery_idempotency_key(
        idempotency_base,
        channel.id,
        binding_id,
    )
    oid, created = _insert_outbox(
        conn,
        user_id,
        channel.id,
        binding_id,
        kind,
        payload,
        max_attempts=max_attempts,
        backoff_seconds=backoff_seconds,
        idempotency_key=idempotency_key,
        automation_run_id=automation_run_id,
    )
    if created:
        result, status = _deliver_one(conn, oid, channel, binding, message)
    else:
        existing = conn.execute(
            "SELECT status, last_error FROM notification_outbox WHERE id = ?",
            (oid,),
        ).fetchone()
        status = str(existing["status"] or "failed") if existing else "failed"
        result = SendResult(
            ok=status == "sent",
            error=(existing["last_error"] if existing and status != "sent" else None),
            detail={"idempotent": True},
        )
    item: Dict[str, Any] = {
        "outbox_id": oid,
        "channel_id": channel.id,
        "platform": channel.platform,
        "ok": result.ok,
        "status": status,
        "error": result.error,
        "idempotent": bool((result.detail or {}).get("idempotent")),
    }
    if binding is not None:
        item["recipient"] = binding.platform_user_id
    sent.append(item)
    return result


def _deliver_channel(
    conn: sqlite3.Connection,
    user_id: int,
    channel: Channel,
    kind: str,
    payload: Dict[str, Any],
    message: Message,
    sent: List[Dict[str, Any]],
    *,
    idempotency_base: str,
    max_attempts: int,
    backoff_seconds: float,
    automation_run_id: Optional[int] = None,
) -> tuple:
    """投递一个通道全部 binding。返回 (any_ok, wechat_expired)。"""
    any_ok = False
    wechat_expired = False
    for binding in _channel_targets(conn, channel):
        if len(sent) >= MAX_DELIVERIES:
            break
        result = _record_delivery(
            conn,
            user_id,
            channel,
            binding,
            kind,
            payload,
            message,
            sent,
            idempotency_base=idempotency_base,
            max_attempts=max_attempts,
            backoff_seconds=backoff_seconds,
            automation_run_id=automation_run_id,
        )
        if result.ok:
            any_ok = True
        if channel.platform == "wechat" and _is_expired(result):
            wechat_expired = True
    return any_ok, wechat_expired


def send_notification(
    user_id: int,
    kind: str,
    payload: Dict[str, Any],
    channel_id: Optional[int] = None,
    ignore_enabled: bool = False,
    task_notify_channel: Optional[str] = None,
    allow_cross_channel_fallback: Optional[bool] = None,
    max_attempts: Optional[int] = None,
    backoff_seconds: Optional[float] = None,
    idempotency_key: Optional[str] = None,
    automation_run_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Resolve one channel and enqueue/deliver; cross-platform fallback is opt-in.

    channel_id 指定时（测试通道）只打该通道，不走决策链。
    """
    message = _message_from_payload(payload)
    sent: List[Dict[str, Any]] = []
    reason = ""
    targeted = channel_id is not None
    notify_policy = _notification_delivery_policy()
    fallback_enabled = (
        bool(notify_policy["cross_channel_fallback"])
        if allow_cross_channel_fallback is None
        else bool(allow_cross_channel_fallback)
    )
    attempts = (
        max_attempts
        if max_attempts is not None
        else int(notify_policy["max_attempts"])
    )
    backoff = (
        backoff_seconds
        if backoff_seconds is not None
        else float(notify_policy["backoff_seconds"])
    )
    idempotency_base = str(idempotency_key or uuid.uuid4().hex)
    with get_conn() as conn:
        if targeted:
            row = conn.execute(
                "SELECT * FROM notification_channel WHERE id = ? AND user_id = ?",
                (channel_id, user_id),
            ).fetchone()
            channels = [_row_channel(row)] if row else []
            if not ignore_enabled:
                channels = [c for c in channels if c.enabled]
            for channel in channels:
                _deliver_channel(
                    conn,
                    user_id,
                    channel,
                    kind,
                    payload,
                    message,
                    sent,
                    idempotency_base=idempotency_base,
                    max_attempts=attempts,
                    backoff_seconds=backoff,
                    automation_run_id=automation_run_id,
                )
        else:
            rows = conn.execute(
                "SELECT * FROM notification_channel WHERE user_id = ?",
                (user_id,),
            ).fetchall()
            all_channels = [_row_channel(r) for r in rows]
            primary_id, reason = resolve_channel(
                user_id, task_notify_channel, conn
            )
            if primary_id is None:
                return {"ok": False, "sent": [], "reason": reason}
            skip_wechat = False
            if fallback_enabled:
                candidates = _ordered_fallback_channels(all_channels, primary_id)
            else:
                candidates = [
                    channel for channel in all_channels if channel.id == primary_id
                ]
            for channel in candidates:
                if skip_wechat and channel.platform == "wechat":
                    continue
                any_ok, wechat_expired = _deliver_channel(
                    conn,
                    user_id,
                    channel,
                    kind,
                    payload,
                    message,
                    sent,
                    idempotency_base=idempotency_base,
                    max_attempts=attempts,
                    backoff_seconds=backoff,
                    automation_run_id=automation_run_id,
                )
                if wechat_expired:
                    skip_wechat = True
                if any_ok:
                    break
            if sent and not any(x["ok"] for x in sent):
                errors = [str(x.get("error") or "") for x in sent if x.get("error")]
                summary = " | ".join(e for e in errors if e)[:500]
                if summary:
                    conn.execute(
                        "UPDATE notification_outbox SET last_error = ? WHERE id = ?",
                        (summary, sent[-1]["outbox_id"]),
                    )
                    sent[-1]["error"] = summary
                reason = (
                    "retry_scheduled"
                    if any(item.get("status") == "pending" for item in sent)
                    else "all_failed"
                )
    if targeted:
        ok = bool(sent) and all(x["ok"] for x in sent)
    else:
        ok = bool(sent) and any(x["ok"] for x in sent)
    out: Dict[str, Any] = {"ok": ok, "sent": sent}
    if reason:
        out["reason"] = reason
    if not ok:
        first_err = next((x.get("error") for x in sent if x.get("error")), None)
        if first_err:
            out["error"] = first_err
    return out


def process_notification_outbox(
    *,
    limit: int = 50,
    now: datetime | None = None,
) -> Dict[str, int]:
    """Retry due rows on their original channel/binding; never cross-deliver."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    summary = {"processed": 0, "sent": 0, "pending": 0, "failed": 0, "expired": 0}
    if not _OUTBOX_WORKER_LOCK.acquire(blocking=False):
        return summary
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT * FROM notification_outbox "
                "WHERE status = 'pending' AND attempt_count < max_attempts "
                "AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
                "ORDER BY COALESCE(next_attempt_at, created_at), id LIMIT ?",
                (_utc_text(current), max(1, min(500, int(limit)))),
            ).fetchall()
            for row in rows:
                channel_row = conn.execute(
                    "SELECT * FROM notification_channel "
                    "WHERE id = ? AND user_id = ? AND enabled = 1",
                    (row["channel_id"], row["user_id"]),
                ).fetchone()
                binding_row = None
                if channel_row is not None and row["binding_id"] is not None:
                    binding_row = conn.execute(
                        "SELECT * FROM notification_binding "
                        "WHERE id = ? AND channel_id = ?",
                        (row["binding_id"], row["channel_id"]),
                    ).fetchone()
                if channel_row is None or (
                    row["binding_id"] is not None and binding_row is None
                ):
                    status = "failed"
                    conn.execute(
                        "UPDATE notification_outbox SET status = 'failed', "
                        "next_attempt_at = NULL, last_error = ? WHERE id = ?",
                        ("通知渠道或绑定已不存在", row["id"]),
                    )
                else:
                    try:
                        payload = json.loads(row["payload"] or "{}")
                    except (TypeError, ValueError):
                        payload = {}
                    result, status = _deliver_one(
                        conn,
                        int(row["id"]),
                        _row_channel(channel_row),
                        _row_binding(binding_row) if binding_row is not None else None,
                        _message_from_payload(payload),
                    )
                    del result
                summary["processed"] += 1
                if status in summary:
                    summary[status] += 1
        return summary
    finally:
        _OUTBOX_WORKER_LOCK.release()


async def notification_retry_loop() -> None:
    """Small in-process outbox worker; adapter work stays off the event loop."""
    while True:
        try:
            await asyncio.to_thread(process_notification_outbox)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one worker tick must not stop retries
            logger.warning("notification retry tick failed", exc_info=True)
        policy = _notification_delivery_policy()
        await asyncio.sleep(float(policy["retry_poll_interval_sec"]))


# ---------------------------------------------------------------------------
# API models
# ---------------------------------------------------------------------------


class ChannelCreate(BaseModel):
    platform: Platform
    config: Dict[str, Any] = Field(default_factory=dict)
    enabled: Optional[StrictBool] = True


class ChannelPatch(BaseModel):
    enabled: Optional[StrictBool] = None
    config: Optional[Dict[str, Any]] = None
    is_default: Optional[StrictBool] = None


class UnbindBody(BaseModel):
    binding_id: int


class TelegramConnectStart(BaseModel):
    bot_token: Optional[str] = None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("")
def list_channels(user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM notification_channel WHERE user_id = ? ORDER BY id",
            (user["id"],),
        ).fetchall()
        out = []
        for row in rows:
            channel = _row_channel(row)
            out.append(_public_channel(channel, _load_bindings(conn, channel.id)))
    return out


@router.post("", status_code=201)
def create_channel(body: ChannelCreate, user: dict = Depends(get_current_user)):
    config = dict(body.config or {})
    if body.platform in ("feishu", "dingtalk"):
        config = _normalize_webhook_config(config)
    _validate_config(body.platform, config)
    enabled = 1 if (body.enabled is None or body.enabled) else 0
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO notification_channel (user_id, platform, enabled, config) "
                "VALUES (?, ?, ?, ?)",
                (
                    user["id"],
                    body.platform,
                    enabled,
                    _dump_channel_config(config),
                ),
            )
            channel_id = int(cur.lastrowid)
            if body.platform == "email":
                _sync_email_bindings(conn, channel_id, _email_recipients(config))
            elif body.platform == "qq":
                _sync_qq_binding(conn, channel_id, _qq_group_openid(config))
            channel = _load_channel(conn, channel_id, user["id"])
            return _public_channel(channel, _load_bindings(conn, channel_id))
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="该平台通道已存在") from None


@router.patch("/{channel_id}")
def patch_channel(
    channel_id: int, body: ChannelPatch, user: dict = Depends(get_current_user)
):
    patch = body.model_dump(exclude_unset=True)
    if not patch:
        raise HTTPException(status_code=400, detail="未提供任何更新字段")
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
        sets: List[str] = ["updated_at = datetime('now')"]
        args: List[Any] = []
        if "enabled" in patch and patch["enabled"] is not None:
            sets.append("enabled = ?")
            args.append(1 if patch["enabled"] else 0)
        if "is_default" in patch and patch["is_default"] is not None:
            if patch["is_default"]:
                conn.execute(
                    "UPDATE notification_channel SET is_default = 0 WHERE user_id = ?",
                    (user["id"],),
                )
                sets.append("is_default = ?")
                args.append(1)
            else:
                sets.append("is_default = ?")
                args.append(0)
        if "config" in patch and patch["config"] is not None:
            config = dict(patch["config"] or {})
            if channel.platform in ("feishu", "dingtalk"):
                config = _normalize_webhook_config(config)
            _validate_config(channel.platform, config)
            sets.append("config = ?")
            args.append(_dump_channel_config(config))
            if channel.platform == "email":
                _sync_email_bindings(conn, channel.id, _email_recipients(config))
            elif channel.platform == "qq":
                _sync_qq_binding(conn, channel.id, _qq_group_openid(config))
        args.append(channel.id)
        conn.execute(
            f"UPDATE notification_channel SET {', '.join(sets)} WHERE id = ?",
            args,
        )
        channel = _load_channel(conn, channel_id, user["id"])
        return _public_channel(channel, _load_bindings(conn, channel.id))


@router.post("/{channel_id}/test")
def test_channel(channel_id: int, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
    adapter = ADAPTER_REGISTRY.get(channel.platform)
    if adapter is None:
        payload = {
            "title": f"{config.BRAND_NAME} 通道测试",
            "body": "这是一条测试消息",
            "link": "",
        }
        result = send_notification(
            user["id"],
            "test",
            payload,
            channel_id=channel.id,
            ignore_enabled=True,
            max_attempts=1,
        )
        raise HTTPException(
            status_code=501,
            detail={"message": PLACEHOLDER_HINT, **result},
        )
    payload = {
        "title": f"{config.BRAND_NAME} 通道测试",
        "body": "这是一条测试消息",
        "link": "",
    }
    return send_notification(
        user["id"],
        "test",
        payload,
        channel_id=channel.id,
        ignore_enabled=True,
        max_attempts=1,
    )


def _upsert_feishu_binding(
    conn: sqlite3.Connection,
    channel_id: int,
    platform_user_id: str,
    display_name: str,
) -> None:
    existing = conn.execute(
        "SELECT id FROM notification_binding WHERE channel_id = ? ORDER BY id",
        (channel_id,),
    ).fetchall()
    if existing:
        first_id = int(existing[0]["id"])
        conn.execute(
            "UPDATE notification_binding SET platform = 'feishu', "
            "platform_user_id = ?, display_name = ? WHERE id = ?",
            (platform_user_id, display_name, first_id),
        )
        for row in existing[1:]:
            conn.execute("DELETE FROM notification_binding WHERE id = ?", (int(row["id"]),))
        return
    conn.execute(
        "INSERT INTO notification_binding "
        "(channel_id, platform, platform_user_id, display_name) "
        "VALUES (?, 'feishu', ?, ?)",
        (channel_id, platform_user_id, display_name),
    )


def _load_channel_by_id(conn: sqlite3.Connection, channel_id: int) -> Optional[Channel]:
    row = conn.execute(
        "SELECT * FROM notification_channel WHERE id = ?",
        (channel_id,),
    ).fetchone()
    return _row_channel(row) if row is not None else None


def _feishu_settings_redirect(status: str, err: Optional[str] = None) -> RedirectResponse:
    base = public_base_url()
    qs = f"feishu={status}"
    if err:
        qs = f"{qs}&err={urllib.parse.quote(str(err)[:32])}"
    return RedirectResponse(url=f"{base}/settings/notifications?{qs}", status_code=302)


def _feishu_mybot_completion(status: str) -> HTMLResponse:
    if status == "bound":
        title = "连接成功 · Connected"
        message = "请返回 InvstBot，连接窗口会自动更新。Return to InvstBot to continue."
    else:
        title = "连接未完成 · Connection incomplete"
        message = "请返回 InvstBot 重试连接。Return to InvstBot and try again."
    # Fixed copy only: do not reflect OAuth codes, state or provider errors.
    return HTMLResponse(f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>
body {{ margin:0; background:#f7f7f8; color:#202124; font-family:system-ui;
  display:grid; place-items:center; min-height:100vh; }}
main {{ max-width:440px; margin:24px; padding:32px; border-radius:24px;
  background:white; box-shadow:0 12px 48px #0001; }}
h1 {{ font-size:24px; }} p {{ line-height:1.8; }}
</style></head><body><main><h1>{title}</h1><p>{message}</p></main></body></html>""")


def _unwrap_feishu_token_body(body: Any) -> Dict[str, Any]:
    if not isinstance(body, dict):
        return {}
    data = body.get("data")
    if isinstance(data, dict):
        merged = dict(body)
        merged.update(data)
        return merged
    return body


def exchange_feishu_user_token(
    code: str, app_id: str, app_secret: str, redirect_uri: str
) -> Dict[str, str]:
    payload = {
        "grant_type": "authorization_code",
        "code": code,
        "app_id": app_id,
        "app_secret": app_secret,
        "redirect_uri": redirect_uri,
    }
    with httpx.Client(timeout=10.0) as client:
        resp = client.post(FEISHU_OAUTH_TOKEN_URL, json=payload)
    try:
        body = resp.json()
    except Exception:
        body = {}
    if resp.status_code >= 400:
        raise RuntimeError("token")
    data = _unwrap_feishu_token_body(body)
    if data.get("code") not in (None, 0):
        raise RuntimeError("token")
    open_id = str(data.get("open_id") or "").strip()
    if not open_id:
        raise RuntimeError("user")
    name = str(data.get("name") or open_id).strip()
    return {"open_id": open_id, "name": name}


def _feishu_connect_post(base_url: str, body: Dict[str, str]) -> Dict[str, Any]:
    """飞书应用注册（device-code flow）：form-urlencoded POST；HTTP 400 也带业务状态，需解析 body。"""
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            f"{base_url}{FEISHU_REGISTRATION_PATH}",
            content=urllib.parse.urlencode(body),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    try:
        data = resp.json()
    except Exception:
        return {"error": "invalid_response", "error_description": (resp.text or "")[:120]}
    return data if isinstance(data, dict) else {"error": "invalid_response"}


def _feishu_connect_begin() -> Dict[str, Any]:
    """扫码创建飞书应用：返回 device_code / 二维码 URL / user_code。"""
    res = _feishu_connect_post(
        FEISHU_ACCOUNTS_URL,
        {
            "action": "begin",
            "archetype": "PersonalAgent",
            "auth_method": "client_secret",
            "request_user_info": "open_id",
        },
    )
    device_code = str(res.get("device_code") or "").strip()
    qr_url = str(
        res.get("verification_uri_complete") or res.get("verification_uri") or ""
    ).strip()
    if not device_code or not qr_url:
        raise RuntimeError(str(res.get("error") or "飞书应用注册失败（缺少 device_code）"))
    parsed = urllib.parse.urlparse(qr_url)
    query = urllib.parse.parse_qs(parsed.query)
    query["from"] = ["oc_onboard"]
    query["tp"] = ["ob_cli_app"]
    qr_url = parsed._replace(
        query=urllib.parse.urlencode({k: v[0] for k, v in query.items()})
    ).geturl()
    return {
        "device_code": device_code,
        "qr_url": qr_url,
        "user_code": str(res.get("user_code") or ""),
        "interval": int(res.get("interval") or FEISHU_CONNECT_POLL_DEFAULT_SEC),
    }


def _feishu_connect_poll(device_code: str, domain: str = "feishu") -> Dict[str, Any]:
    base = FEISHU_LARK_ACCOUNTS_URL if domain == "lark" else FEISHU_ACCOUNTS_URL
    res = _feishu_connect_post(
        base, {"action": "poll", "device_code": device_code, "tp": "ob_cli_app"}
    )
    user_info = res.get("user_info") or {}
    if str(user_info.get("tenant_brand") or "") == "lark" and domain != "lark":
        return {"status": "switch_domain", "domain": "lark"}
    if res.get("client_id") and res.get("client_secret"):
        return {
            "status": "success",
            "app_id": str(res.get("client_id") or ""),
            "app_secret": str(res.get("client_secret") or ""),
            "open_id": str(user_info.get("open_id") or ""),
            "domain": domain,
        }
    error = str(res.get("error") or "")
    if error in ("", "authorization_pending"):
        return {"status": "wait"}
    if error == "slow_down":
        return {"status": "slow_down"}
    if error == "access_denied":
        return {"status": "denied"}
    if error == "expired_token":
        return {"status": "expired"}
    return {
        "status": "error",
        "message": f"{error}: {res.get('error_description') or ''}".strip()[:160],
    }


def _feishu_bind_start(channel: Channel, *, surface: str = "") -> Dict[str, Any]:
    mode = _feishu_mode(channel.config)
    if mode == "webhook":
        raise HTTPException(status_code=400, detail=FEISHU_WEBHOOK_NO_BIND)
    if mode != "app_oauth":
        raise HTTPException(status_code=400, detail="该平台不支持扫码绑定")
    app_id, app_secret = _feishu_credentials(channel.config)
    if not app_id or not app_secret:
        raise HTTPException(status_code=409, detail=FEISHU_OAUTH_NEED_APP)
    base = public_base_url()
    authorize_url = feishu_authorize_url(channel, base, surface=surface)
    out: Dict[str, Any] = {
        "authorize_url": authorize_url,
        "redirect_uri": feishu_callback_redirect(base),
    }
    qr_data_url = render_qr_data_url(authorize_url)
    if qr_data_url:
        out["qr_data_url"] = qr_data_url
    return out


def _upsert_wechat_binding(
    conn: sqlite3.Connection,
    channel_id: int,
    platform_user_id: str,
    display_name: str,
) -> None:
    existing = conn.execute(
        "SELECT id FROM notification_binding WHERE channel_id = ? ORDER BY id",
        (channel_id,),
    ).fetchall()
    if existing:
        first_id = int(existing[0]["id"])
        conn.execute(
            "UPDATE notification_binding SET platform = 'wechat', "
            "platform_user_id = ?, display_name = ? WHERE id = ?",
            (platform_user_id, display_name, first_id),
        )
        for row in existing[1:]:
            conn.execute("DELETE FROM notification_binding WHERE id = ?", (int(row["id"]),))
        return
    conn.execute(
        "INSERT INTO notification_binding "
        "(channel_id, platform, platform_user_id, display_name) "
        "VALUES (?, 'wechat', ?, ?)",
        (channel_id, platform_user_id, display_name),
    )


@router.get("/feishu/callback")
def feishu_oauth_callback(code: Optional[str] = None, state: Optional[str] = None):
    """飞书 OAuth 回调：无 JWT，凭 HMAC state 定位 channel 并写 binding。"""
    channel_id = parse_feishu_oauth_state(str(state or ""))
    if channel_id is None:
        raise HTTPException(status_code=403, detail="invalid state")

    def finish(status: str, err: Optional[str] = None):
        if str(state).split(".")[1] != "mybot":
            return _feishu_settings_redirect(status, err)
        return _feishu_mybot_completion(status)

    if not str(code or "").strip():
        return finish("failed", "code")
    with get_conn() as conn:
        channel = _load_channel_by_id(conn, channel_id)
        if channel is None or channel.platform != "feishu":
            return finish("failed", "channel")
        if _feishu_mode(channel.config) != "app_oauth":
            return finish("failed", "mode")
        app_id, app_secret = _feishu_credentials(channel.config)
        if not app_id or not app_secret:
            return finish("failed", "app")
        redirect_uri = feishu_callback_redirect(public_base_url())
        try:
            info = exchange_feishu_user_token(
                str(code).strip(), app_id, app_secret, redirect_uri
            )
        except RuntimeError as exc:
            return finish("failed", str(exc) or "token")
        except Exception:
            return finish("failed", "token")
        open_id = info["open_id"]
        name = info["name"]
        _upsert_feishu_binding(conn, channel.id, open_id, name)
    return finish("bound")


@router.post("/{channel_id}/bind-start")
def bind_start(channel_id: int, surface: Literal["", "mybot"] = "", user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
        if channel.platform == "dingtalk":
            raise HTTPException(status_code=400, detail="钉钉 webhook 无需绑定")
        if channel.platform == "feishu":
            return _feishu_bind_start(channel, surface=surface)
        if channel.platform != "wechat":
            raise HTTPException(status_code=400, detail="该平台不支持扫码绑定")
        if not resolve_wechat_bot_token():
            raise HTTPException(status_code=409, detail=WECHAT_NO_TOKEN_HINT)
        adapter = ADAPTER_REGISTRY.get("wechat")
        if not isinstance(adapter, WechatIlinkAdapter):
            raise HTTPException(status_code=501, detail=PLACEHOLDER_HINT)
        try:
            data = adapter.start_bind()
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=str(exc) or "iLink 获取二维码失败"
            ) from exc
        cfg = dict(channel.config or {})
        cfg["qr_session"] = data["session"]
        cfg["qr_url"] = data["qr_url"]
        conn.execute(
            "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (_dump_channel_config(cfg), channel.id),
        )
    qr_data_url = render_qr_data_url(data["qr_url"])
    out: Dict[str, Any] = {"qr_url": data["qr_url"], "session": data["session"]}
    if qr_data_url:
        out["qr_data_url"] = qr_data_url
    return out


@router.get("/{channel_id}/bind-status")
def bind_status(channel_id: int, user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
        if channel.platform == "feishu":
            if _feishu_mode(channel.config) != "app_oauth":
                raise HTTPException(status_code=400, detail=FEISHU_WEBHOOK_NO_BIND)
            bindings = _load_bindings(conn, channel.id)
            if bindings:
                return {
                    "status": "bound",
                    "platform_user_id": bindings[0].platform_user_id,
                    "display_name": bindings[0].display_name,
                }
            return {"status": "ready"}
        if channel.platform != "wechat":
            raise HTTPException(status_code=400, detail="该平台不支持扫码绑定")
        session = str((channel.config or {}).get("qr_session") or "").strip()
        stored_qr = str((channel.config or {}).get("qr_url") or "").strip()
        if not session:
            bindings = _load_bindings(conn, channel.id)
            if bindings:
                return {
                    "status": "confirmed",
                    "display_name": bindings[0].display_name,
                    "platform_user_id": bindings[0].platform_user_id,
                }
            return {"status": "expired"}
        adapter = ADAPTER_REGISTRY.get("wechat")
        if not isinstance(adapter, WechatIlinkAdapter):
            raise HTTPException(status_code=501, detail=PLACEHOLDER_HINT)
        try:
            data = adapter.poll_bind(session)
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=str(exc) or "iLink 查询绑定状态失败"
            ) from exc
        status = str(data.get("status") or "wait")
        if status == "confirmed":
            uid = str(data.get("ilink_user_id") or "").strip()
            if not uid:
                raise HTTPException(status_code=502, detail="iLink 未返回 ilink_user_id")
            name = str(data.get("display_name") or uid)
            _upsert_wechat_binding(conn, channel.id, uid, name)
            # 同一张码同时是 iLink 登录码：把 bot 凭据落盘（best-effort）。
            token_saved = save_wechat_bot_credentials(
                str(data.get("bot_token") or ""),
                str(data.get("ilink_bot_id") or ""),
                str(data.get("baseurl") or ""),
            )
            cfg = dict(channel.config or {})
            cfg["ilink_user_id"] = uid
            cfg.pop("qr_session", None)
            cfg.pop("qr_url", None)
            conn.execute(
                "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
                "WHERE id = ?",
                (_dump_channel_config(cfg), channel.id),
            )
            return {
                "status": "confirmed",
                "display_name": name,
                "platform_user_id": uid,
                "bot_credentials_saved": bool(token_saved),
            }
        if status == "expired":
            cfg = dict(channel.config or {})
            cfg.pop("qr_session", None)
            cfg.pop("qr_url", None)
            conn.execute(
                "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
                "WHERE id = ?",
                (_dump_channel_config(cfg), channel.id),
            )
            return {"status": status}
        out: Dict[str, Any] = {"status": status}
        if stored_qr:
            out["qr_url"] = stored_qr
            qr_data_url = render_qr_data_url(stored_qr)
            if qr_data_url:
                out["qr_data_url"] = qr_data_url
        return out


@router.post("/{channel_id}/qq-connect/start")
def qq_connect_start(channel_id: int, user: dict = Depends(get_current_user)):
    """QQ 官方扫码连接：生成二维码（q.qq.com 绑定任务），扫码即得 AppID/AppSecret。"""
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
        if channel.platform != "qq":
            raise HTTPException(status_code=400, detail="该渠道不是 QQ")
        try:
            task = _qq_connect_create_task()
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=str(exc) or "创建 QQ 扫码任务失败"
            ) from exc
        cfg = dict(channel.config or {})
        cfg["qq_connect_task_id"] = task["task_id"]
        cfg["qq_connect_key"] = task["key"]
        conn.execute(
            "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (_dump_channel_config(cfg), channel.id),
        )
    qr_url = _qq_connect_qr_url(task["task_id"])
    out: Dict[str, Any] = {"task_id": task["task_id"], "qr_url": qr_url}
    qr_data_url = render_qr_data_url(qr_url)
    if qr_data_url:
        out["qr_data_url"] = qr_data_url
    return out


@router.get("/{channel_id}/qq-connect/status")
def qq_connect_status(channel_id: int, user: dict = Depends(get_current_user)):
    """轮询 QQ 扫码状态；确认后解密密钥并写入通道配置（同时拿到扫码人 user_openid）。"""
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
        if channel.platform != "qq":
            raise HTTPException(status_code=400, detail="该渠道不是 QQ")
        cfg = dict(channel.config or {})
        task_id = str(cfg.get("qq_connect_task_id") or "").strip()
        key = str(cfg.get("qq_connect_key") or "").strip()
        if not task_id or not key:
            raise HTTPException(status_code=409, detail="尚未开始扫码连接")
        try:
            result = _qq_connect_poll(task_id)
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=str(exc) or "查询 QQ 扫码状态失败"
            ) from exc
        status = QQ_CONNECT_STATUS_MAP.get(int(result.get("status") or 0), "wait")
        if status != "confirmed":
            if status == "expired":
                cfg.pop("qq_connect_task_id", None)
                cfg.pop("qq_connect_key", None)
                conn.execute(
                    "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
                    "WHERE id = ?",
                    (_dump_channel_config(cfg), channel.id),
                )
            return {"status": status}
        app_id = str(result.get("bot_appid") or "").strip()
        try:
            secret = _qq_connect_decrypt_secret(
                str(result.get("bot_encrypt_secret") or ""), key
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail="解析机器人密钥失败") from exc
        if not app_id or not secret:
            raise HTTPException(status_code=502, detail="扫码结果缺少机器人凭据")
        user_openid = str(result.get("user_openid") or "").strip()
        cfg["appId"] = app_id
        cfg["clientSecret"] = secret
        if user_openid:
            cfg["userOpenId"] = user_openid
        cfg.pop("qq_connect_task_id", None)
        cfg.pop("qq_connect_key", None)
        conn.execute(
            "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (_dump_channel_config(cfg), channel.id),
        )
        return {
            "status": "confirmed",
            "app_id": app_id,
            "user_openid": user_openid,
        }


@router.post("/{channel_id}/telegram-connect/start")
def telegram_connect_start(
    channel_id: int,
    body: Optional[TelegramConnectStart] = None,
    user: dict = Depends(get_current_user),
):
    """Telegram 连接：校验 Bot Token，返回 t.me deeplink 供用户点开机器人。"""
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
        if channel.platform != "telegram":
            raise HTTPException(status_code=400, detail="该渠道不是 Telegram")
        cfg = dict(channel.config or {})
        if body is not None and body.bot_token:
            cfg["botToken"] = str(body.bot_token).strip()
        token = _telegram_bot_token(cfg)
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(f"{TELEGRAM_API_BASE}/bot{token}/getMe")
            data = resp.json() if resp.content else {}
        except Exception as exc:
            raise HTTPException(
                status_code=400, detail="Bot Token 无效或网络不通"
            ) from exc
        if resp.status_code >= 400 or not (isinstance(data, dict) and data.get("ok")):
            raise HTTPException(status_code=400, detail="Bot Token 无效或网络不通")
        username = str(((data.get("result") or {}).get("username") or "")).strip()
        cfg["botToken"] = token
        cfg["botUsername"] = username
        conn.execute(
            "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (_dump_channel_config(cfg), channel.id),
        )
    return {
        "ok": True,
        "bot_username": username,
        "deeplink": f"https://t.me/{username}",
    }


@router.get("/{channel_id}/telegram-connect/status")
def telegram_connect_status(channel_id: int, user: dict = Depends(get_current_user)):
    """轮询 getUpdates，识别最新会话并写入 chatId。"""
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
        if channel.platform != "telegram":
            raise HTTPException(status_code=400, detail="该渠道不是 Telegram")
        cfg = dict(channel.config or {})
        token = _telegram_bot_token(cfg)
        if not token:
            raise HTTPException(status_code=409, detail="尚未配置 Bot Token")
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(
                    f"{TELEGRAM_API_BASE}/bot{token}/getUpdates",
                    params={"limit": 100},
                )
            body = resp.json() if resp.content else {}
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=str(exc) or "查询 Telegram 会话失败"
            ) from exc
        webhook_conflict = resp.status_code == 409 or (
            isinstance(body, dict) and int(body.get("error_code") or 0) == 409
        )
        if webhook_conflict:
            return {
                "status": "error",
                "message": "该机器人已设置 webhook，请先删除 webhook 或改用其他机器人",
            }
        found = _telegram_latest_chat(body.get("result") if isinstance(body, dict) else None)
        if found is None:
            return {"status": "wait"}
        update_id, chat = found
        chat_id = str(chat["id"])
        display_name = str(
            chat.get("title") or chat.get("username") or chat.get("first_name") or ""
        )
        cfg["chatId"] = chat_id
        cfg["chatTitle"] = display_name
        try:
            with httpx.Client(timeout=10.0) as client:
                client.get(
                    f"{TELEGRAM_API_BASE}/bot{token}/getUpdates",
                    params={"offset": update_id + 1},
                )
        except Exception:
            logger.warning("telegram getUpdates offset consume failed", exc_info=True)
        conn.execute(
            "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (_dump_channel_config(cfg), channel.id),
        )
        return {
            "status": "confirmed",
            "chat_id": chat_id,
            "display_name": display_name,
        }


@router.post("/{channel_id}/feishu-connect/start")
def feishu_connect_start(channel_id: int, user: dict = Depends(get_current_user)):
    """飞书扫码连接：官方 device-code 流程，扫码即创建应用并回填 AppID/AppSecret。"""
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
        if channel.platform != "feishu":
            raise HTTPException(status_code=400, detail="该渠道不是飞书")
        try:
            data = _feishu_connect_begin()
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=str(exc) or "飞书扫码初始化失败"
            ) from exc
        cfg = dict(channel.config or {})
        cfg["feishu_connect_device_code"] = data["device_code"]
        cfg["feishu_connect_domain"] = "feishu"
        cfg["feishu_connect_interval"] = data["interval"]
        cfg["feishu_connect_user_code"] = data["user_code"]
        cfg["feishu_connect_next_poll_at"] = 0
        conn.execute(
            "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (_dump_channel_config(cfg), channel.id),
        )
    qr_url = data["qr_url"]
    out: Dict[str, Any] = {
        "qr_url": qr_url,
        "user_code": data["user_code"],
        "interval": data["interval"],
    }
    qr_data_url = render_qr_data_url(qr_url)
    if qr_data_url:
        out["qr_data_url"] = qr_data_url
    return out


@router.get("/{channel_id}/feishu-connect/status")
def feishu_connect_status(channel_id: int, user: dict = Depends(get_current_user)):
    """轮询飞书扫码状态；确认后写入 appId/appSecret/mode=app_oauth 并绑定扫码人 open_id。"""
    with get_conn() as conn:
        channel = _load_channel(conn, channel_id, user["id"])
        if channel.platform != "feishu":
            raise HTTPException(status_code=400, detail="该渠道不是飞书")
        cfg = dict(channel.config or {})
        device_code = str(cfg.get("feishu_connect_device_code") or "").strip()
        domain = str(cfg.get("feishu_connect_domain") or "feishu")
        if not device_code:
            raise HTTPException(status_code=409, detail="尚未开始扫码连接")
        interval = int(cfg.get("feishu_connect_interval") or FEISHU_CONNECT_POLL_DEFAULT_SEC)
        now = time.time()
        next_at = float(cfg.get("feishu_connect_next_poll_at") or 0)
        if now < next_at:
            return {"status": "wait", "retry_in": round(next_at - now, 1)}
        try:
            result = _feishu_connect_poll(device_code, domain)
        except Exception as exc:
            raise HTTPException(
                status_code=502, detail=str(exc) or "查询飞书扫码状态失败"
            ) from exc
        status = str(result.get("status") or "wait")
        if status == "switch_domain":
            cfg["feishu_connect_domain"] = str(result.get("domain") or "lark")
            cfg["feishu_connect_next_poll_at"] = now + interval
            conn.execute(
                "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
                "WHERE id = ?",
                (_dump_channel_config(cfg), channel.id),
            )
            return {"status": "wait"}
        if status in ("denied", "expired", "error"):
            cfg.pop("feishu_connect_device_code", None)
            cfg.pop("feishu_connect_next_poll_at", None)
            conn.execute(
                "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
                "WHERE id = ?",
                (_dump_channel_config(cfg), channel.id),
            )
            return {
                "status": "expired" if status == "expired" else status,
                "message": str(result.get("message") or ""),
            }
        if status == "success":
            app_id = str(result.get("app_id") or "").strip()
            app_secret = str(result.get("app_secret") or "").strip()
            open_id = str(result.get("open_id") or "").strip()
            if not app_id or not app_secret:
                raise HTTPException(status_code=502, detail="扫码结果缺少应用凭据")
            cfg["appId"] = app_id
            cfg["appSecret"] = app_secret
            cfg["mode"] = "app_oauth"
            cfg["accountDomain"] = str(result.get("domain") or "feishu")
            for key in (
                "feishu_connect_device_code",
                "feishu_connect_domain",
                "feishu_connect_interval",
                "feishu_connect_user_code",
                "feishu_connect_next_poll_at",
            ):
                cfg.pop(key, None)
            conn.execute(
                "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
                "WHERE id = ?",
                (_dump_channel_config(cfg), channel.id),
            )
            if open_id:
                _upsert_feishu_binding(conn, channel.id, open_id, "飞书用户")
            return {"status": "confirmed", "app_id": app_id, "open_id": open_id}
        if status == "slow_down":
            interval += 5
        cfg["feishu_connect_interval"] = interval
        cfg["feishu_connect_next_poll_at"] = now + interval
        conn.execute(
            "UPDATE notification_channel SET config = ?, updated_at = datetime('now') "
            "WHERE id = ?",
            (_dump_channel_config(cfg), channel.id),
        )
        return {"status": "wait", "retry_in": interval}


@router.post("/{channel_id}/unbind")
def unbind_channel(
    channel_id: int, body: UnbindBody, user: dict = Depends(get_current_user)
):
    with get_conn() as conn:
        _load_channel(conn, channel_id, user["id"])
        row = conn.execute(
            "SELECT id FROM notification_binding WHERE id = ? AND channel_id = ?",
            (body.binding_id, channel_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="绑定不存在")
        conn.execute(
            "DELETE FROM notification_binding WHERE id = ?", (body.binding_id,)
        )
    return {"ok": True, "binding_id": body.binding_id}
