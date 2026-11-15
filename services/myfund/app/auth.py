# -*- coding: utf-8 -*-
"""用户与认证：注册 / 登录（JWT）/ Google OAuth（authorization code，未配置时 501）/ 当前用户。

- 密码哈希：hashlib.pbkdf2_hmac（sha256，加盐 260k 轮），不引重依赖
- JWT：pyjwt，HS256，过期 7 天
- Google OAuth：authorization code 模式，client_id/secret 从环境变量读取；
  未配置 GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET 时返回 501（第一期以用户名密码为主）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import mimetypes
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from datetime import time as datetime_time
from typing import Literal, Optional
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import jwt
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator

from . import config
from .db import get_conn
from .desktop_oauth import desktop_oauth_flows, FlowError
from .points import get_balance, get_user_point_summary, grant_signup
from .time_semantics import format_utc_storage
from .uploads import (
    AVATAR_MAX_BYTES,
    PUBLIC_AVATAR_URL,
    resolve_avatar_path,
    save_avatar_bytes,
)

router = APIRouter(prefix="/auth", tags=["auth"])
user_router = APIRouter(prefix="/user", tags=["user"])

_PBKDF2_ITERATIONS = 260_000  # 验收轮 A 修正：对齐 PRD 10.3「pbkdf2(sha256) ≥260000 迭代」
_DEFAULT_PREFERENCES = {"theme": "light", "language": "zh"}
_DEFAULT_TIMEZONE = "Asia/Shanghai"
_AVATAR_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_TRANSACTION_FIELDS = (
    "id",
    "delta",
    "type",
    "model_key",
    "tokens_input",
    "tokens_output",
    "points",
    "ref_id",
    "note",
    "created_at",
)

logger = logging.getLogger("myfund.auth")

_CAPTCHA_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # 去除易混淆 0/1/I/O
_CAPTCHA_LENGTH = 4
_CAPTCHA_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

# 内存验证码表（单进程即可）：图形码与邮箱码分开存，用后即焚。
_captcha_lock = threading.Lock()
_captcha_store: dict[str, dict] = {}  # captcha_id -> {code, expire}

_email_code_lock = threading.Lock()
_email_code_store: dict[str, dict] = {}  # email -> {code, purpose, expire}

_register_pending_lock = threading.Lock()
_register_pending_store: dict[str, dict] = {}  # email -> {password_hash, register_token, expire}

_email_rate_lock = threading.Lock()
_email_last_sent: dict[str, float] = {}  # email -> 上次发信 epoch（60s 限频）

# Google 建号用户没有密码：password_hash 存此标记（非 pbkdf2 格式，verify_password 必 False）。
# 邮箱验证码首次登录自动建户同样没有密码，沿用此标记。
_NO_PASSWORD_MARK = "!no-password!"
# 对齐 MySQL user.username VARCHAR(191)；邮箱注册在长度内仍直接用邮箱当用户名。
_USERNAME_MAX_LEN = 191

_google_bind_lock = threading.Lock()
_google_bind_store: dict[str, dict] = {}  # bind_token -> {email, google_sub, expire}

_oauth_state_lock = threading.Lock()
_oauth_state_store: dict[str, float | dict] = {}  # web: expire; desktop: {expire, flow_id}
_oauth_code_lock = threading.Lock()
_oauth_code_store: dict[str, dict] = {}  # one-time code -> {token, username, id, balance, expire}

_login_fail_lock = threading.Lock()
# key: email 或 "ip:<addr>" -> {count, locked_until, updated_at, accounts}
_login_failures: dict[str, dict] = {}
_LOGIN_FAIL_LIMIT = 8
_LOGIN_LOCK_SECONDS = 300
_LOGIN_FAILURE_WINDOW_SECONDS = 300
# IP 维度只在"同一 IP 打多个账号"时才锁：单账号重试已由邮箱维度覆盖，
# 共享出口（公司 NAT）里一个人输错密码不该连坐整个出口。
_LOGIN_IP_LOCK_MIN_ACCOUNTS = 3
_login_loopback_warned = False
_AUTH_EPHEMERAL_STORE_MAX_ITEMS = 10_000
_FILE_SIG_TTL = 300


# ---------------------------------------------------------------------------
# 密码哈希（hashlib.pbkdf2_hmac）
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), _PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters_s, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt), int(iters_s)
        )
        return secrets.compare_digest(dk.hex(), digest)
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# JWT
# ---------------------------------------------------------------------------

def _token_version_unavailable(exc: Exception) -> HTTPException:
    # 数据库抖动时 fail-closed：宁可让登录/改密报 503，也不能把版本当 0 或静默
    # 跳过吊销——否则改密后旧 token 会在故障窗口内继续有效。
    logger.warning("token_version 读写失败，按不可用处理: %s", exc)
    return HTTPException(status_code=503, detail="服务暂时不可用，请稍后重试")


def _read_token_version(user_id: int, conn=None) -> int:
    def _run(c):
        try:
            row = c.execute(
                "SELECT token_version FROM user WHERE id = ?", (int(user_id),)
            ).fetchone()
        except HTTPException:
            raise
        except Exception as exc:
            raise _token_version_unavailable(exc) from exc
        if row is None:
            return 0
        try:
            return int(row["token_version"] or 0)
        except (TypeError, ValueError, KeyError):
            return 0

    if conn is not None:
        return _run(conn)
    with get_conn() as owned:
        return _run(owned)


def _bump_token_version(user_id: int, conn=None) -> None:
    """改密/吊销时递增版本；失败必须抛出，让外层事务连同密码更新一起回滚。"""

    def _run(c):
        try:
            c.execute(
                "UPDATE user SET token_version = COALESCE(token_version, 0) + 1 "
                "WHERE id = ?",
                (int(user_id),),
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise _token_version_unavailable(exc) from exc

    if conn is not None:
        _run(conn)
        return
    with get_conn() as owned:
        _run(owned)


def create_token(user_id: int, username: str, token_version: Optional[int] = None) -> str:
    now = datetime.now(timezone.utc)
    ver = 0 if token_version is None else int(token_version)
    if token_version is None:
        ver = _read_token_version(user_id)
    payload = {
        "sub": str(user_id),
        "username": username,
        "tv": ver,
        "iat": now,
        "exp": now + timedelta(days=config.JWT_EXPIRE_DAYS),
    }
    return jwt.encode(payload, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM)


def _user_from_token(token: str) -> dict:
    """解析 JWT 并加载用户；Token 无效 / 过期 / 用户不存在按 401，禁用按 403。"""
    try:
        payload = jwt.decode(token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token 已过期")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Token 无效")
    try:
        user_id = int(payload.get("sub", "0"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Token 无效")
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, email, google_sub, display_name, avatar_type, "
            "avatar_text, avatar_color, avatar_url, preferences, role, enabled, created_at, "
            "password_hash, token_version FROM user WHERE id = ?",
            (user_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=401, detail="用户不存在")
    if not bool(row["enabled"]):
        raise HTTPException(status_code=403, detail="账号已禁用")
    claimed = payload.get("tv")
    current_ver = 0
    try:
        current_ver = int(row["token_version"] or 0)
    except (TypeError, ValueError, KeyError):
        current_ver = 0
    if claimed is None:
        if current_ver > 0:
            raise HTTPException(status_code=401, detail="Token 已失效")
    else:
        try:
            if int(claimed) != current_ver:
                raise HTTPException(status_code=401, detail="Token 已失效")
        except (TypeError, ValueError):
            raise HTTPException(status_code=401, detail="Token 无效")
    user = dict(row)
    user.pop("enabled", None)
    return user


def get_current_user(request: Request) -> dict:
    """JWT 依赖：从 Authorization: Bearer <token> 解析并加载用户。"""
    from .service_role import command_actor
    actor = command_actor()
    if actor is not None:
        return actor  # Only the private Control consumer sets this ContextVar.
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="缺少 Authorization: Bearer <token>")
    token = auth.split(" ", 1)[1].strip()
    return _user_from_token(token)


def _sign_key() -> bytes:
    raw = (config.APP_SECRET or config.JWT_SECRET or "").encode("utf-8")
    if raw:
        return raw
    if config.ALLOW_DEV_SECRET:
        return b"myfund-dev-file-sig"
    raise RuntimeError("APP_SECRET/JWT_SECRET 未配置，无法签发文件签名")


def make_signed_file_qs(
    user_id: int, ttl: int = _FILE_SIG_TTL, purpose: str = "avatar"
) -> str:
    """短时 HMAC 签名查询串；purpose 绑定用途，避免 avatar QS 复用到产物。"""
    exp = int(time.time()) + max(30, int(ttl))
    scope = (purpose or "file").strip() or "file"
    msg = f"{int(user_id)}:{scope}:{exp}".encode("utf-8")
    sig = hmac.new(_sign_key(), msg, hashlib.sha256).hexdigest()
    return urlencode({"uid": int(user_id), "exp": exp, "sig": sig, "p": scope})


def verify_signed_file_qs(
    uid: str, exp: str, sig: str, purpose: str = "avatar"
) -> int:
    try:
        user_id = int(uid)
        exp_i = int(exp)
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="签名参数无效")
    if exp_i < int(time.time()):
        raise HTTPException(status_code=401, detail="签名已过期")
    scope = (purpose or "avatar").strip() or "avatar"
    msg = f"{user_id}:{scope}:{exp_i}".encode("utf-8")
    expect = hmac.new(_sign_key(), msg, hashlib.sha256).hexdigest()
    if not secrets.compare_digest(expect, str(sig or "")):
        raise HTTPException(status_code=401, detail="签名无效")
    return user_id


def _get_scoped_file_user(request: Request, *, expected_purpose: str) -> dict:
    """文件鉴权：Bearer 优先，或使用与当前接口绑定的短时签名。

    长期 JWT 不接受查询参数传递，避免它进入浏览器历史、代理访问日志与
    Referer。签名用途必须由服务端接口决定，不能信任请求中的 ``p``。
    """
    auth = request.headers.get("Authorization", "")
    token = ""
    if auth.lower().startswith("bearer "):
        token = auth.split(" ", 1)[1].strip()
    if token:
        return _user_from_token(token)
    uid = (request.query_params.get("uid") or "").strip()
    exp = (request.query_params.get("exp") or "").strip()
    sig = (request.query_params.get("sig") or "").strip()
    purpose = (request.query_params.get("p") or request.query_params.get("purpose") or "").strip()
    if uid and exp and sig and purpose:
        if not secrets.compare_digest(purpose, expected_purpose):
            raise HTTPException(status_code=401, detail="签名用途无效")
        user_id = verify_signed_file_qs(
            uid, exp, sig, purpose=expected_purpose
        )
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id, username, email, google_sub, display_name, avatar_type, "
                "avatar_text, avatar_color, avatar_url, preferences, role, enabled, created_at, "
                "password_hash, token_version FROM user WHERE id = ?",
                (user_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail="用户不存在")
        if not bool(row["enabled"]):
            raise HTTPException(status_code=403, detail="账号已禁用")
        user = dict(row)
        user.pop("enabled", None)
        return user
    raise HTTPException(status_code=401, detail="缺少 Authorization: Bearer <token>")


def get_avatar_file_user(request: Request) -> dict:
    """头像读取鉴权；短时签名只接受 ``p=avatar``。"""
    return _get_scoped_file_user(request, expected_purpose="avatar")


def get_artifact_file_user(request: Request) -> dict:
    """产物读取鉴权；短时签名只接受 ``p=artifact``。"""
    return _get_scoped_file_user(request, expected_purpose="artifact")


# ---------------------------------------------------------------------------
# 图形验证码 / 邮箱验证码（内存表，单进程；用后即焚）
# ---------------------------------------------------------------------------

def _generate_captcha_image(code: str) -> str:
    """Pillow 生成含 4 位验证码的 PNG，返回 base64（不带 data URI 前缀）。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        raise RuntimeError("Pillow 未安装，无法生成图形验证码")
    width, height = 132, 44
    img = Image.new("RGB", (width, height), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    for _ in range(6):  # 干扰线
        draw.line(
            [
                (secrets.randbelow(width), secrets.randbelow(height)),
                (secrets.randbelow(width), secrets.randbelow(height)),
            ],
            fill=(200, 200, 200),
            width=1,
        )
    for _ in range(80):  # 噪点
        draw.point(
            (secrets.randbelow(width), secrets.randbelow(height)),
            fill=(190, 190, 190),
        )
    try:
        font = ImageFont.truetype(_CAPTCHA_FONT_PATH, 28)
    except OSError:
        font = ImageFont.load_default()
    x = 8
    for ch in code:
        color = tuple(secrets.randbelow(120) for _ in range(3))
        draw.text((x, 6), ch, font=font, fill=color)
        x += 30
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _prune_expiring_store_locked(
    store: dict,
    expiry_of,
    *,
    now: float,
) -> None:
    """调用方持锁时清理过期项，并为下一次插入预留一个槽位。"""
    for key in [k for k, value in store.items() if expiry_of(value) <= now]:
        store.pop(key, None)
    overflow = len(store) - _AUTH_EPHEMERAL_STORE_MAX_ITEMS + 1
    if overflow <= 0:
        return
    oldest = sorted(store, key=lambda key: expiry_of(store[key]))[:overflow]
    for key in oldest:
        store.pop(key, None)


def _verify_captcha(captcha_id: str, captcha_text: str) -> bool:
    """校验图形码；无论成败均用后即焚。"""
    captcha_id = (captcha_id or "").strip()
    text = (captcha_text or "").strip().upper()
    with _captcha_lock:
        entry = _captcha_store.pop(captcha_id, None)
    if entry is None or time.time() > entry["expire"]:
        return False
    return secrets.compare_digest(str(entry["code"]).upper(), text)


def _consume_email_code(email: str, purpose: str, code: str) -> bool:
    """校验邮箱验证码（目的匹配 + 常数时间比对）。

    成功即焚。过期/目的不匹配也删除。错误码**不消耗**，以便用户重试。
    """
    submitted = (code or "").strip()
    if not submitted:
        return False
    with _email_code_lock:
        entry = _email_code_store.get(email)
        if entry is None:
            return False
        if time.time() > entry["expire"] or entry["purpose"] != purpose:
            _email_code_store.pop(email, None)
            return False
        expected = str(entry.get("code") or "")
        if len(expected) != len(submitted) or not secrets.compare_digest(
            expected, submitted
        ):
            return False
        _email_code_store.pop(email, None)
        return True


_MAIL_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_CF_EMAIL_SEND_URL = (
    "https://api.cloudflare.com/client/v4/accounts/{account_id}/email/sending/send"
)


def _json_dict(raw: bytes) -> dict:
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _mail_error_summary(body: dict) -> str:
    errors = body.get("errors")
    if not isinstance(errors, list):
        return ""
    parts: list[str] = []
    for item in errors[:3]:
        if not isinstance(item, dict):
            continue
        code = item.get("code")
        message = item.get("message")
        if code is None and not message:
            continue
        parts.append(f"{code}:{message}")
    return "; ".join(parts)


def _redact_mail_detail(text: str) -> str:
    """日志只留状态与错误码，不留下 token。"""
    redacted = _MAIL_BEARER_RE.sub("Bearer [redacted]", text or "")
    for secret in (config.CF_EMAIL_API_TOKEN, config.RESEND_API_KEY):
        if secret and secret in redacted:
            redacted = redacted.replace(secret, "[redacted]")
    return redacted[:300]


def _mail_error_detail(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        summary = f"HTTP {exc.code}"
        try:
            raw = exc.read()
        except Exception:  # noqa: BLE001 - 读失败响应体不影响回退
            raw = b""
        errors = _mail_error_summary(_json_dict(raw or b""))
        if errors:
            summary = f"{summary} {errors}"
        return _redact_mail_detail(summary)
    return _redact_mail_detail(f"{type(exc).__name__}: {exc}")


def _post_mail_json(url: str, token: str, payload: dict) -> tuple[int, bytes]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "myfund-server/1.0 (self-hosted mail relay)",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, resp.read()


def _send_via_cloudflare(to: str, subject: str, text: str) -> bool:
    """POST Cloudflare Email Sending REST。非 2xx、网络错误或 success:false 都算失败。"""
    if not config.cloudflare_email_configured():
        logger.warning("Cloudflare 邮件未完整配置，跳过 to=%s", to)
        return False
    account_id = quote(str(config.CF_ACCOUNT_ID).strip(), safe="")
    url = _CF_EMAIL_SEND_URL.format(account_id=account_id)
    payload = {
        "from": config.CF_EMAIL_FROM,
        "to": to,
        "subject": subject,
        "text": text,
    }
    try:
        status, raw = _post_mail_json(url, config.CF_EMAIL_API_TOKEN, payload)
    except Exception as exc:  # noqa: BLE001 - 发信失败交给 Resend 回退
        logger.warning("Cloudflare 发信失败 to=%s: %s", to, _mail_error_detail(exc))
        return False
    if not 200 <= status < 300:
        logger.warning("Cloudflare 发信失败 to=%s status=%s", to, status)
        return False
    body = _json_dict(raw)
    if body.get("success") is False:
        logger.warning(
            "Cloudflare 发信失败 to=%s status=%s errors=%s",
            to,
            status,
            _mail_error_summary(body) or "success=false",
        )
        return False
    logger.info("Cloudflare 发信成功 to=%s", to)
    return True


def _send_via_resend(to: str, subject: str, text: str) -> bool:
    """POST Resend。保留为显式 provider 与 Cloudflare 失败后的回退。"""
    if not config.resend_email_configured():
        logger.warning("RESEND_API_KEY 未配置，跳过 Resend 发信 to=%s", to)
        return False
    payload = {
        "from": config.RESEND_FROM,
        "to": to,
        "subject": subject,
        "text": text,
    }
    try:
        status, _raw = _post_mail_json(
            config.RESEND_API_URL, config.RESEND_API_KEY, payload
        )
    except Exception as exc:  # noqa: BLE001 - 发信失败不阻塞注册流程
        logger.warning("Resend 发信失败 to=%s: %s", to, _mail_error_detail(exc))
        return False
    if 200 <= status < 300:
        logger.info("Resend 发信成功 to=%s", to)
        return True
    logger.warning("Resend 发信失败 to=%s status=%s", to, status)
    return False


def _send_email(to: str, subject: str, text: str) -> bool:
    """产品系统邮件。Cloudflare 优先，失败回退 Resend。

    ``MAIL_PROVIDER=resend`` 时只走 Resend。两边都未配置则跳过，失败不崩。
    """
    provider = config.resolved_mail_provider()
    if provider == "resend":
        return _send_via_resend(to, subject, text)
    if provider != "cloudflare":
        logger.warning("邮件服务未配置，跳过发信 to=%s", to)
        return False
    if config.cloudflare_email_configured():
        if _send_via_cloudflare(to, subject, text):
            return True
        logger.warning("Cloudflare 发信失败，回退 Resend to=%s", to)
    else:
        logger.warning("Cloudflare 邮件未完整配置，尝试 Resend 回退 to=%s", to)
    if config.resend_email_configured():
        return _send_via_resend(to, subject, text)
    logger.warning("Resend 未配置，无法回退 to=%s", to)
    return False


def _issue_email_code(email: str, purpose: str, subject: str, body_template: str) -> bool:
    """生成并发送 8 位邮箱码；发送失败时不留下可验证的验证码。"""
    if not config.email_sender_configured():
        logger.warning("邮件服务未配置，无法发送邮箱验证码")
        return False
    now = time.time()
    with _email_rate_lock:
        _prune_expiring_store_locked(
            _email_last_sent,
            lambda sent_at: float(sent_at) + config.EMAIL_SEND_COOLDOWN_SECONDS,
            now=now,
        )
        if now - _email_last_sent.get(email, 0.0) < config.EMAIL_SEND_COOLDOWN_SECONDS:
            raise HTTPException(status_code=429, detail="发送过于频繁，请稍后再试")
        _email_last_sent[email] = now
    code = f"{secrets.randbelow(10 ** 8):08d}"
    with _email_code_lock:
        _prune_expiring_store_locked(
            _email_code_store,
            lambda entry: float(entry.get("expire", 0.0)),
            now=now,
        )
        _email_code_store[email] = {
            "code": code,
            "purpose": purpose,
            "expire": now + config.EMAIL_CODE_EXPIRE_SECONDS,
        }
    if _send_email(email, subject, body_template.format(code=code)):
        return True
    with _email_code_lock:
        current = _email_code_store.get(email)
        if current is not None and current.get("code") == code:
            _email_code_store.pop(email, None)
    return False


def _require_email_sender_configured() -> None:
    """在查找账户前检查配置，避免邮件服务未配置时泄露账户是否存在。"""
    if not config.email_sender_configured():
        raise HTTPException(
            status_code=503,
            detail="邮箱验证码服务未配置，请联系管理员",
        )


def _lookup_by_email(conn: sqlite3.Connection, email: str):
    """仅按 email 查询（唯一索引）；不再支持 username 登录。"""
    return conn.execute(
        "SELECT id, username, email, password_hash, enabled FROM user WHERE email = ?",
        (email.lower(),),
    ).fetchone()


# ---------------------------------------------------------------------------
# 注册 / 登录
# ---------------------------------------------------------------------------

class RegisterIn(BaseModel):
    """注册：支持新邮箱流程（email+两次密码+图形码）与旧 username 流程（兼容既有客户端/测试）。"""

    email: Optional[str] = Field(default=None, min_length=3, max_length=254)
    username: Optional[str] = Field(default=None, min_length=2, max_length=64)
    password: str = Field(min_length=6, max_length=128)
    password_confirm: Optional[str] = Field(default=None, min_length=6, max_length=128)
    captcha_id: Optional[str] = Field(default=None, max_length=128)
    captcha_text: Optional[str] = Field(default=None, max_length=16)
    timezone: Optional[str] = Field(default=None, max_length=64)


class LoginIn(BaseModel):
    """登录：仅支持邮箱（email）；图形码字段可选，提供则必须校验。"""

    email: Optional[str] = Field(default=None, max_length=254)
    email_or_username: Optional[str] = Field(default=None, max_length=254)  # 兼容旧字段
    username: Optional[str] = Field(default=None, max_length=64)  # 兼容旧字段
    password: str = Field(min_length=1, max_length=128)
    captcha_id: Optional[str] = Field(default=None, max_length=128)
    captcha_text: Optional[str] = Field(default=None, max_length=16)


class RegisterVerifyIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    code: str = Field(min_length=6, max_length=8)
    register_token: str = Field(min_length=8, max_length=128)


def _assert_password_policy(password: str) -> None:
    text = password or ""
    if len(text) < 8 or not re.search(r"[A-Za-z]", text) or not re.search(r"\d", text):
        raise HTTPException(status_code=400, detail="密码至少 8 位，且须包含字母与数字")


class EmailCaptchaIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    captcha_id: str = Field(min_length=1, max_length=128)
    captcha_text: str = Field(min_length=1, max_length=16)


class EmailCodeVerifyIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    code: str = Field(min_length=6, max_length=8)


class ResetPasswordIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    code: str = Field(min_length=6, max_length=8)
    new_password: str = Field(min_length=6, max_length=128)


@router.get("/captcha")
def captcha():
    """图形验证码：生成 4 位数字/字母 PNG（base64），5 分钟有效，用后即焚。"""
    now = time.time()
    code = "".join(secrets.choice(_CAPTCHA_CHARS) for _ in range(_CAPTCHA_LENGTH))
    captcha_id = secrets.token_urlsafe(16)
    try:
        image = _generate_captcha_image(code)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    with _captcha_lock:
        _prune_expiring_store_locked(
            _captcha_store,
            lambda entry: float(entry.get("expire", 0.0)),
            now=now,
        )
        _captcha_store[captcha_id] = {
            "code": code,
            "expire": now + config.CAPTCHA_EXPIRE_SECONDS,
        }
    logger.info("图形验证码生成 captcha_id=%s", captcha_id)
    return {"captcha_id": captcha_id, "captcha_image": image}


@router.post("/register")
def register(body: RegisterIn):
    """注册入口：带 email 走邮箱验证码流程（不建号）；带 username 走旧流程（兼容）。"""
    if body.email:
        return _register_email(body)
    return _register_legacy(body)


def _clear_register_pending(email: str, register_token: str) -> None:
    with _register_pending_lock:
        pending = _register_pending_store.get(email)
        if pending and pending.get("register_token") == register_token:
            _register_pending_store.pop(email, None)


def _register_email(body: RegisterIn) -> JSONResponse:
    email = body.email.strip().lower()
    if not _EMAIL_RE.fullmatch(email):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")
    if body.password != body.password_confirm:
        raise HTTPException(status_code=400, detail="两次输入的密码不一致")
    _assert_password_policy(body.password)
    if not _verify_captcha(body.captcha_id or "", body.captcha_text or ""):
        raise HTTPException(status_code=400, detail="图形验证码错误或已过期")
    _require_email_sender_configured()
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM user WHERE email = ?", (email,)).fetchone()
    if row is not None:
        raise HTTPException(status_code=409, detail="该邮箱已被注册")
    password_hash = hash_password(body.password)
    register_token = secrets.token_urlsafe(24)
    now = time.time()
    with _register_pending_lock:
        _prune_expiring_store_locked(
            _register_pending_store,
            lambda entry: float(entry.get("expire", 0.0)),
            now=now,
        )
        _register_pending_store[email] = {
            "password_hash": password_hash,
            "register_token": register_token,
            "expire": now + config.EMAIL_CODE_EXPIRE_SECONDS,
            "timezone": body.timezone.strip() if body.timezone is not None else None,
        }
    try:
        sent = _issue_email_code(
            email,
            "register",
            config.REGISTER_EMAIL_SUBJECT,
            "您的 InvstBot 注册验证码是：{code}，5 分钟内有效。",
        )
    except HTTPException:
        _clear_register_pending(email, register_token)
        raise
    if not sent:
        _clear_register_pending(email, register_token)
        raise HTTPException(
            status_code=503,
            detail="邮箱验证码发送失败，请检查发信配置后重试",
        )
    return JSONResponse(
        status_code=200,
        content={"sent": True, "email": email, "register_token": register_token},
    )


def _register_legacy(body: RegisterIn) -> JSONResponse:
    if not config.ALLOW_LEGACY_REGISTER:
        raise HTTPException(
            status_code=403,
            detail="已关闭用户名密码直接注册，请使用邮箱验证码注册",
        )
    username = (body.username or "").strip()
    if not username:
        raise HTTPException(status_code=400, detail="用户名不能为空")
    _assert_password_policy(body.password)
    password_hash = hash_password(body.password)
    timezone_value = body.timezone.strip() if body.timezone is not None else None
    try:
        with get_conn() as conn:
            if timezone_value is None:
                cur = conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    (username, password_hash),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO user (username, password_hash, preferences) "
                    "VALUES (?, ?, ?)",
                    (
                        username,
                        password_hash,
                        json.dumps({"timezone": timezone_value}, ensure_ascii=False),
                    ),
                )
            user_id = cur.lastrowid
            balance = grant_signup(user_id, conn=conn)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="用户名已存在")
    token = create_token(user_id, username)
    return JSONResponse(
        status_code=201,
        content={
            "id": user_id,
            "username": username,
            "token": token,
            "balance": balance,
        },
    )


def _login_lock_key(email: str) -> str:
    return email.strip().lower()


def _login_is_locked(email: str) -> bool:
    key = _login_lock_key(email)
    now = time.time()
    with _login_fail_lock:
        _prune_expiring_store_locked(
            _login_failures,
            lambda item: max(
                float(item.get("locked_until", 0.0)),
                float(item.get("updated_at", 0.0)) + _LOGIN_FAILURE_WINDOW_SECONDS,
            ),
            now=now,
        )
        entry = _login_failures.get(key)
        if not entry:
            return False
        if entry.get("locked_until", 0) > now:
            return True
        if entry.get("locked_until", 0) and entry["locked_until"] <= now:
            _login_failures.pop(key, None)
        return False


def _login_record_failure(email: str, account: str | None = None) -> None:
    """记一次失败。``account`` 仅 IP 维度传入：记录该 IP 打过的账号集合。"""
    key = _login_lock_key(email)
    now = time.time()
    with _login_fail_lock:
        _prune_expiring_store_locked(
            _login_failures,
            lambda item: max(
                float(item.get("locked_until", 0.0)),
                float(item.get("updated_at", 0.0)) + _LOGIN_FAILURE_WINDOW_SECONDS,
            ),
            now=now,
        )
        entry = _login_failures.get(key) or {"count": 0, "locked_until": 0.0}
        if (
            entry.get("locked_until", 0) and entry["locked_until"] <= now
        ) or now - float(entry.get("updated_at", 0.0)) > _LOGIN_FAILURE_WINDOW_SECONDS:
            entry = {"count": 0, "locked_until": 0.0}
        entry["count"] = int(entry.get("count") or 0) + 1
        entry["updated_at"] = now
        if account is not None:
            accounts = entry.setdefault("accounts", set())
            if len(accounts) < _LOGIN_IP_LOCK_MIN_ACCOUNTS:
                accounts.add(_login_lock_key(account))
        spread = len(entry.get("accounts") or ())
        if entry["count"] >= _LOGIN_FAIL_LIMIT and (
            account is None or spread >= _LOGIN_IP_LOCK_MIN_ACCOUNTS
        ):
            entry["locked_until"] = now + _LOGIN_LOCK_SECONDS
        _login_failures[key] = entry


def _login_client_ip(request: Request) -> str | None:
    """参与 IP 维度限流的客户端地址；反代未透传真实 IP 时返回 None。

    uvicorn 只在反代设置了 X-Forwarded-For 时才能拿到真实地址；否则所有请求的
    client.host 都是 127.0.0.1，此时按 IP 锁等于一把锁锁全站，只能跳过。
    """
    global _login_loopback_warned
    host = ((request.client.host if request.client else "") or "").strip()
    if not host or host == "unknown":
        return None
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return host
    if addr.is_loopback or addr.is_unspecified:
        if not _login_loopback_warned:
            _login_loopback_warned = True
            logger.warning(
                "登录请求 client.host=%s 为回环地址：反代未透传 X-Forwarded-For，"
                "已跳过 IP 维度登录限流（邮箱维度仍生效）",
                host,
            )
        return None
    return host


def _login_clear_failures(email: str) -> None:
    with _login_fail_lock:
        _login_failures.pop(_login_lock_key(email), None)


@router.post("/login")
def login(body: LoginIn, request: Request):
    # email 优先；兼容旧字段 email_or_username / username（旧客户端传入的邮箱仍可用）
    email = (body.email or body.email_or_username or body.username or "").strip()
    if not email:
        raise HTTPException(status_code=400, detail="请输入邮箱")
    if "@" not in email:
        raise HTTPException(status_code=400, detail="仅支持邮箱登录")
    client_ip = _login_client_ip(request)
    ip_key = f"ip:{client_ip}" if client_ip else None
    if _login_is_locked(email) or (ip_key and _login_is_locked(ip_key)):
        raise HTTPException(status_code=429, detail="登录失败次数过多，请稍后再试")
    # 生产强制图形码；ALLOW_DEV_SECRET 下仍可选（兼容单测）。
    if not config.ALLOW_DEV_SECRET or body.captcha_id or body.captcha_text:
        if not _verify_captcha(body.captcha_id or "", body.captcha_text or ""):
            raise HTTPException(status_code=400, detail="图形验证码错误或已过期")
    with get_conn() as conn:
        row = _lookup_by_email(conn, email)
    if row is None or not verify_password(body.password, row["password_hash"]):
        _login_record_failure(email)
        if ip_key:
            _login_record_failure(ip_key, account=email)
        raise HTTPException(status_code=401, detail="邮箱或密码错误")
    if not bool(row["enabled"]):
        raise HTTPException(status_code=403, detail="账号已禁用")
    _login_clear_failures(email)
    if ip_key:
        _login_clear_failures(ip_key)
    token = create_token(row["id"], row["username"])
    return {
        "id": row["id"],
        "email": row["email"],
        "username": row["username"],
        "token": token,
        "balance": get_balance(row["id"]),
    }


@router.post("/register/verify")
def register_verify(body: RegisterVerifyIn):
    email = body.email.strip().lower()
    with _register_pending_lock:
        pending = _register_pending_store.get(email)
        if pending is not None and time.time() > pending["expire"]:
            _register_pending_store.pop(email, None)
            pending = None
    if pending is None:
        raise HTTPException(status_code=400, detail="注册会话已过期，请重新注册")
    if not secrets.compare_digest(
        str(body.register_token or ""), str(pending["register_token"])
    ):
        raise HTTPException(status_code=400, detail="注册令牌无效")
    if not _consume_email_code(email, "register", body.code):
        raise HTTPException(status_code=400, detail="邮箱验证码错误或已过期")
    password_hash = pending["password_hash"]
    preferences = dict(_DEFAULT_PREFERENCES)
    if pending.get("timezone") is not None:
        preferences["timezone"] = pending["timezone"]
    with _register_pending_lock:
        _register_pending_store.pop(email, None)
    username = email
    display_name = email.split("@", 1)[0]
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user "
                "(username, password_hash, email, display_name, preferences) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    username,
                    password_hash,
                    email,
                    display_name,
                    json.dumps(preferences, ensure_ascii=False),
                ),
            )
            user_id = cur.lastrowid
            balance = grant_signup(user_id, conn=conn)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="该邮箱已被注册")
    token = create_token(user_id, username)
    return {
        "id": user_id,
        "email": email,
        "username": username,
        "token": token,
        "balance": balance,
    }


def _load_email_user(conn, email: str):
    return conn.execute(
        "SELECT id, username, email, enabled FROM user WHERE email = ?",
        (email,),
    ).fetchone()


def _username_taken(conn, username: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM user WHERE username = ?", (username,)
        ).fetchone()
        is not None
    )


def _pick_username_for_email(conn, email: str) -> str:
    """新账号用户名默认用邮箱（与邮箱注册一致）；超长或撞车时改用本地部分加后缀。"""
    if len(email) <= _USERNAME_MAX_LEN and not _username_taken(conn, email):
        return email
    local = email.split("@", 1)[0] or "user"
    for n in range(0, 10000):
        suffix = "" if n == 0 else f"_{n}"
        stem_len = _USERNAME_MAX_LEN - len(suffix)
        candidate = f"{(local[:stem_len] or 'user')}{suffix}"
        if not _username_taken(conn, candidate):
            return candidate
    return f"u_{secrets.token_hex(8)}"[:_USERNAME_MAX_LEN]


def _provision_email_otp_user(email: str) -> dict:
    """登录验证码已通过且邮箱尚无账号时建户。并发已存在则返回原账号，不重复插入。"""
    display_name = email.split("@", 1)[0] or email
    preferences = json.dumps(dict(_DEFAULT_PREFERENCES), ensure_ascii=False)
    with get_conn() as conn:
        existing = _load_email_user(conn, email)
        if existing is not None:
            return dict(existing)
        user_id = None
        for attempt in range(3):
            username = (
                _pick_username_for_email(conn, email)
                if attempt == 0
                else f"u_{secrets.token_hex(6)}"[:_USERNAME_MAX_LEN]
            )
            try:
                cur = conn.execute(
                    "INSERT INTO user "
                    "(username, password_hash, email, display_name, preferences) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        username,
                        _NO_PASSWORD_MARK,
                        email,
                        display_name,
                        preferences,
                    ),
                )
                user_id = cur.lastrowid
                break
            except sqlite3.IntegrityError:
                existing = _load_email_user(conn, email)
                if existing is not None:
                    return dict(existing)
        if user_id is None:
            raise HTTPException(status_code=503, detail="服务暂时不可用，请稍后重试")
        grant_signup(user_id, conn=conn)
        created = _load_email_user(conn, email)
        logger.info("邮箱验证码登录自动注册 email=%s user_id=%s", email, user_id)
        created_row = dict(created) if created is not None else None
    if created_row is None:
        raise HTTPException(status_code=503, detail="服务暂时不可用，请稍后重试")
    return created_row


def _email_login_session(row: dict) -> dict:
    if not bool(row["enabled"]):
        raise HTTPException(status_code=403, detail="账号已禁用")
    token = create_token(row["id"], row["username"])
    return {
        "id": row["id"],
        "email": row["email"],
        "username": row["username"],
        "token": token,
        "balance": get_balance(row["id"]),
    }


@router.post("/login/code")
def login_code(body: EmailCaptchaIn):
    """发送登录邮箱验证码。未注册邮箱同样发码，验码通过后再建户。

    无论邮箱是否已注册，都返回 ``{"sent": true}``（发信失败时也不改状态码），
    避免用响应区分账号是否存在。限流与验证码错误仍按原样返回。
    """
    email = body.email.strip().lower()
    if not _EMAIL_RE.fullmatch(email):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")
    if not _verify_captcha(body.captcha_id, body.captcha_text):
        raise HTTPException(status_code=400, detail="图形验证码错误或已过期")
    _require_email_sender_configured()
    _issue_email_code(
        email,
        "login",
        config.REGISTER_EMAIL_SUBJECT,
        "您的登录验证码是：{code}，5 分钟内有效。",
    )
    return {"sent": True}


@router.post("/login/code/verify")
def login_code_verify(body: EmailCodeVerifyIn):
    """校验登录验证码。通过且邮箱未注册时建户，并签发与登录相同的会话。

    验证码错误、过期或目的不匹配时直接拒绝，不会建户。
    """
    email = body.email.strip().lower()
    if not _EMAIL_RE.fullmatch(email):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")
    if not _consume_email_code(email, "login", body.code):
        raise HTTPException(status_code=400, detail="邮箱验证码错误或已过期")
    with get_conn() as conn:
        row = _load_email_user(conn, email)
        loaded = dict(row) if row is not None else None
    if loaded is None:
        loaded = _provision_email_otp_user(email)
    return _email_login_session(loaded)


@router.post("/forgot")
def forgot_password(body: EmailCaptchaIn):
    email = body.email.strip().lower()
    if not _EMAIL_RE.fullmatch(email):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")
    if not _verify_captcha(body.captcha_id, body.captcha_text):
        raise HTTPException(status_code=400, detail="图形验证码错误或已过期")
    _require_email_sender_configured()
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM user WHERE email = ?", (email,)).fetchone()
    if row is not None:
        _issue_email_code(
            email,
            "reset",
            "【myfund】重置密码验证码",
            "您的重置密码验证码是：{code}，5 分钟内有效。",
        )
    return {"sent": True}


@router.post("/reset")
def reset_password(body: ResetPasswordIn):
    email = body.email.strip().lower()
    if not _consume_email_code(email, "reset", body.code):
        raise HTTPException(status_code=400, detail="邮箱验证码错误或已过期")
    _assert_password_policy(body.new_password)
    new_hash = hash_password(body.new_password)
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM user WHERE email = ?", (email,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        conn.execute(
            "UPDATE user SET password_hash = ? WHERE id = ?",
            (new_hash, row["id"]),
        )
        _bump_token_version(row["id"], conn)
    return {"ok": True}


@router.get("/me")
def auth_me(user: dict = Depends(get_current_user)):
    """/api/auth/me 兼容入口（与 /api/user/me 等价）。"""
    return _user_response(user)


# ---------------------------------------------------------------------------
# Google OAuth（authorization code 模式，未配置时 501）
# ---------------------------------------------------------------------------

def _oauth_configured() -> bool:
    return bool(config.GOOGLE_CLIENT_ID and config.GOOGLE_CLIENT_SECRET)


class DesktopGoogleStartIn(BaseModel):
    code_challenge: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")


class DesktopGooglePollIn(BaseModel):
    flow_id: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    code_verifier: str = Field(pattern=r"^[A-Za-z0-9._~-]{43,128}$")


@router.post("/oauth/google/desktop/start")
def desktop_google_start(body: DesktopGoogleStartIn):
    if not _oauth_configured():
        raise HTTPException(status_code=501, detail="Google 登录暂未启用")
    try:
        flow_id = desktop_oauth_flows.create(body.code_challenge)
    except FlowError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    base = config.MYFUND_PUBLIC_BASE_URL.rstrip("/")
    return JSONResponse({"flow_id": flow_id, "expires_in": 600,
                         "authorize_url": f"{base}/api/auth/oauth/google?{urlencode({'desktop_flow': flow_id})}"},
                        headers={"Cache-Control": "no-store"})


@router.post("/oauth/google/desktop/poll")
def desktop_google_poll(body: DesktopGooglePollIn):
    try:
        result = desktop_oauth_flows.poll(body.flow_id, body.code_verifier)
    except FlowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/oauth/google/desktop/cancel")
def desktop_google_cancel(body: DesktopGooglePollIn):
    try:
        desktop_oauth_flows.cancel(body.flow_id, body.code_verifier)
    except FlowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return JSONResponse({"cancelled": True}, headers={"Cache-Control": "no-store"})


def _desktop_google_done(result: str):
    base = config.MYFUND_PUBLIC_BASE_URL.rstrip("/")
    return RedirectResponse(f"{base}/oauth/google/desktop/complete?{urlencode({'result': result})}",
                            status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def _desktop_google_failed(flow_id: str, error: str):
    try:
        desktop_oauth_flows.finish(flow_id, error=error)
    except FlowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _desktop_google_done("cancelled" if error == "cancelled" else "error")


@router.get("/oauth/google")
def oauth_google_start(desktop_flow: Optional[str] = None):
    """跳转到 Google 授权页。未配置 GOOGLE_CLIENT_ID/SECRET 时返回 501。"""
    if not _oauth_configured():
        raise HTTPException(
            status_code=501,
            detail=(
                "Google OAuth 未启用：请设置 GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET "
                "环境变量。第一期请使用用户名密码注册登录（POST /api/auth/register）。"
            ),
        )
    state = secrets.token_urlsafe(32)
    if desktop_flow:
        try:
            desktop_oauth_flows.authorize(desktop_flow, state)
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    with _oauth_state_lock:
        now = time.time()
        _prune_expiring_store_locked(
            _oauth_state_store, lambda entry: float(entry["expire"] if isinstance(entry, dict) else entry), now=now
        )
        _oauth_state_store[state] = {"expire": now + 600, "flow_id": desktop_flow} if desktop_flow else now + 600
    params = {
        "client_id": config.GOOGLE_CLIENT_ID,
        "redirect_uri": config.GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email profile",
        "access_type": "online",
        "state": state,
    }
    return RedirectResponse(url=f"{config.GOOGLE_AUTH_URL}?{urlencode(params)}")


@router.get("/oauth/google/callback")
async def oauth_google_callback(code: Optional[str] = None, state: Optional[str] = None, error: Optional[str] = None):
    """Google 授权回调：换 token -> 取用户信息 -> 建号/登录 -> 返回 JWT。"""
    if not _oauth_configured():
        raise HTTPException(
            status_code=501,
            detail=(
                "Google OAuth 未配置（GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET 为空）。"
                "第一期请使用用户名密码登录。"
            ),
        )
    incoming = (state or "").strip()
    with _oauth_state_lock:
        entry = _oauth_state_store.pop(incoming, None) if incoming else None
    expire = entry.get("expire") if isinstance(entry, dict) else entry
    if not incoming or expire is None or expire < time.time():
        raise HTTPException(status_code=400, detail="OAuth state 无效或已过期")
    desktop_flow = entry.get("flow_id") if isinstance(entry, dict) else None
    if desktop_flow:
        try:
            desktop_oauth_flows.claim(desktop_flow, incoming)
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if error or not code:
        if desktop_flow:
            return _desktop_google_failed(desktop_flow, "cancelled")
        raise HTTPException(status_code=400, detail="Google 登录已取消或未返回授权码")
    token_data = {
        "code": code,
        "client_id": config.GOOGLE_CLIENT_ID,
        "client_secret": config.GOOGLE_CLIENT_SECRET,
        "redirect_uri": config.GOOGLE_REDIRECT_URI,
        "grant_type": "authorization_code",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            token_resp = await client.post(config.GOOGLE_TOKEN_URL, data=token_data)
            token_resp.raise_for_status()
            access_token = token_resp.json()["access_token"]
            user_resp = await client.get(
                config.GOOGLE_USERINFO_URL,
                headers={"Authorization": f"Bearer {access_token}"},
            )
            user_resp.raise_for_status()
            info = user_resp.json()
    except Exception as exc:  # 网络 / 上游错误统一归为 502
        if desktop_flow:
            return _desktop_google_failed(desktop_flow, "upstream_failed")
        raise HTTPException(status_code=502, detail=f"Google OAuth 换取用户信息失败: {exc}")

    google_sub = str(info.get("id") or info.get("sub") or "")
    email = (info.get("email") or "").strip().lower()
    verified = info.get("verified_email")
    if verified is None:
        verified = info.get("email_verified")
    if verified not in (True, "true", "True", 1, "1"):
        if desktop_flow:
            return _desktop_google_failed(desktop_flow, "email_unverified")
        raise HTTPException(status_code=400, detail="Google 邮箱尚未验证")
    if not google_sub or not email:
        if desktop_flow:
            return _desktop_google_failed(desktop_flow, "invalid_identity")
        raise HTTPException(status_code=502, detail="Google 未返回用户标识")
    if desktop_flow:
        try:
            desktop_oauth_flows.check_processing(desktop_flow)
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    username = email.split("@")[0] or f"google_{google_sub[:8]}"

    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username FROM user WHERE google_sub = ?", (google_sub,)
        ).fetchone()
        if row is None:
            # 未绑定过：按 email 查是否已有账号
            existing = conn.execute(
                "SELECT id, username FROM user WHERE email = ?", (email,)
            ).fetchone()
            if existing is not None:
                # 邮箱已被注册（如 benking 绑定过）→ 引导绑定：验证该账号密码后关联 google_sub
                bind_token = _issue_google_bind_token(email, google_sub, desktop_flow=desktop_flow)
                base = config.MYFUND_PUBLIC_BASE_URL.rstrip("/")
                redirect = f"{base}/oauth/google/bind?email={urlencode({'email': email})[6:]}&token={bind_token}"
                return RedirectResponse(url=redirect, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            base, suffix = username, 1
            while conn.execute(
                "SELECT 1 FROM user WHERE username = ?", (base,)
            ).fetchone():
                base = f"{username}_{suffix}"
                suffix += 1
            cur = conn.execute(
                "INSERT INTO user (username, password_hash, email, google_sub) "
                "VALUES (?, ?, ?, ?)",
                # 无密码标记：Google 建号用户没有密码，改密码时无需旧密码
                (base, _NO_PASSWORD_MARK, email, google_sub),
            )
            user_id, username = cur.lastrowid, base
            balance = grant_signup(user_id, conn=conn)
        else:
            user_id, username = row["id"], row["username"]
            enabled = conn.execute("SELECT enabled FROM user WHERE id = ?", (user_id,)).fetchone()
            if not enabled or not bool(enabled["enabled"]):
                if desktop_flow:
                    return _desktop_google_failed(desktop_flow, "account_disabled")
                raise HTTPException(status_code=403, detail="账号已禁用")
            balance = get_balance(user_id)

    token = create_token(user_id, username)
    if desktop_flow:
        try:
            desktop_oauth_flows.finish(desktop_flow, result={"token": token, "username": username, "id": user_id, "balance": balance})
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _desktop_google_done("complete")
    # 不把 JWT 放进 302 query：签发一次性短期 code，前端 POST 换 token。
    one_time = secrets.token_urlsafe(32)
    with _oauth_code_lock:
        now = time.time()
        _prune_expiring_store_locked(
            _oauth_code_store,
            lambda entry: float(entry.get("expire", 0.0)),
            now=now,
        )
        _oauth_code_store[one_time] = {
            "token": token,
            "username": username,
            "id": user_id,
            "balance": balance,
            "expire": now + 60,
        }
    from urllib.parse import urlencode as _urlencode

    base = config.MYFUND_PUBLIC_BASE_URL.rstrip("/")
    redirect = f"{base}/oauth/google/callback?{_urlencode({'code': one_time})}"
    resp = RedirectResponse(url=redirect, status_code=307)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    resp.headers["Pragma"] = "no-cache"
    return resp


class GoogleExchangeIn(BaseModel):
    code: str = Field(min_length=8, max_length=256)


@router.post("/oauth/google/exchange")
def oauth_google_exchange(body: GoogleExchangeIn):
    """一次性 code 换 JWT，避免 token 出现在 302 query / 浏览器历史。"""
    code = (body.code or "").strip()
    with _oauth_code_lock:
        pending = _oauth_code_store.pop(code, None)
    if pending is None or pending.get("expire", 0) < time.time():
        raise HTTPException(status_code=400, detail="授权码无效或已过期")
    return {
        "id": pending["id"],
        "username": pending["username"],
        "token": pending["token"],
        "balance": pending["balance"],
    }


def _issue_google_bind_token(email: str, google_sub: str, *, desktop_flow: Optional[str] = None) -> str:
    """签发一次性 Google 绑定凭证（5 分钟有效）。"""
    bind_token = secrets.token_urlsafe(32)
    if desktop_flow:
        desktop_oauth_flows.binding(desktop_flow)
    with _google_bind_lock:
        now = time.time()
        _prune_expiring_store_locked(
            _google_bind_store,
            lambda entry: float(entry.get("expire", 0.0)),
            now=now,
        )
        _google_bind_store[bind_token] = {
            "email": email,
            "google_sub": google_sub,
            "expire": now + 300,
            "desktop_flow": desktop_flow,
        }
    return bind_token


class GoogleBindIn(BaseModel):
    """Google 绑定：验证既有账号密码后，将 google_sub 关联到该账号。"""

    bind_token: str = Field(min_length=8, max_length=128)
    password: str = Field(min_length=1, max_length=128)


@router.post("/oauth/google/bind")
def oauth_google_bind(body: GoogleBindIn):
    """绑定流程：用户用 Google 邮箱登录但该邮箱已被注册 →
    前端拿到 bind_token 后要求输入该账号密码 → 验证通过 → 关联 google_sub 并登录。
    密码错误不消耗 token，允许重试；token 仅在使用成功后焚毁。"""
    with _google_bind_lock:
        pending = _google_bind_store.get(body.bind_token)
        if pending is not None and pending["expire"] < time.time():
            _google_bind_store.pop(body.bind_token, None)
            pending = None
    if pending is None:
        raise HTTPException(status_code=400, detail="绑定凭证无效或已过期，请重新登录")
    email, google_sub = pending["email"], pending["google_sub"]
    desktop_flow = pending.get("desktop_flow")
    if desktop_flow:
        try:
            desktop_oauth_flows.check_binding(desktop_flow)
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, enabled FROM user WHERE email = ?",
            (email,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=400, detail="该邮箱对应的账号不存在")
        if not verify_password(body.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="密码错误")
        if not bool(row["enabled"]):
            raise HTTPException(status_code=403, detail="账号已禁用")
        # 防止覆盖已绑定的其他 google_sub
        existing_sub = conn.execute(
            "SELECT google_sub FROM user WHERE id = ?", (row["id"],)
        ).fetchone()["google_sub"]
        if existing_sub and existing_sub != google_sub:
            raise HTTPException(status_code=409, detail="该账号已绑定其他 Google 账号")
        conn.execute(
            "UPDATE user SET google_sub = ? WHERE id = ?", (google_sub, row["id"])
        )
        user_id, username = row["id"], row["username"]
        balance = get_balance(user_id)

    # 绑定成功后才焚毁 token
    with _google_bind_lock:
        _google_bind_store.pop(body.bind_token, None)

    token = create_token(user_id, username)
    if desktop_flow:
        try:
            desktop_oauth_flows.finish(desktop_flow, result={"id": user_id, "username": username, "token": token, "balance": balance})
        except FlowError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"desktop_complete": True}
    return {"id": user_id, "username": username, "token": token, "balance": balance}


# ---------------------------------------------------------------------------
# 当前用户
# ---------------------------------------------------------------------------

class PreferencesPatch(BaseModel):
    theme: Literal["light", "dark"] | None = None
    language: Literal["zh", "en"] | None = None
    agent_persona: Optional[str] = Field(default=None, max_length=2000)
    timezone: Optional[str] = Field(default=None, max_length=64)

    @field_validator("theme", "language")
    @classmethod
    def _preference_value_must_not_be_null(cls, value: Optional[str]) -> str:
        if value is None:
            raise ValueError("偏好设置值不能为空")
        return value

    @field_validator("timezone")
    @classmethod
    def _timezone_must_be_valid(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        value = value.strip()
        if not value:
            return ""
        try:
            ZoneInfo(value)
        except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("时区无效") from exc
        return value


class UserProfilePatch(BaseModel):
    display_name: Optional[str] = Field(default=None)
    email: Optional[str] = Field(default=None)
    avatar_type: Literal["text", "image"] | None = None
    avatar_text: Optional[str] = Field(default=None)
    avatar_color: Optional[str] = Field(default=None)
    preferences: PreferencesPatch | None = None

    @field_validator("display_name", "avatar_text")
    @classmethod
    def _non_empty_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            raise ValueError("字段不能为空")
        value = value.strip()
        if not value:
            raise ValueError("字段不能为空")
        return value

    @field_validator("email")
    @classmethod
    def _valid_email(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return value
        value = value.strip()
        if not _EMAIL_RE.fullmatch(value):
            raise ValueError("邮箱格式不正确")
        return value

    @field_validator("avatar_color")
    @classmethod
    def _valid_avatar_color(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            raise ValueError("头像颜色不能为空")
        value = value.strip()
        if not _AVATAR_COLOR_RE.fullmatch(value):
            raise ValueError("头像颜色必须是 #RRGGBB 格式")
        return value

    @field_validator("avatar_type")
    @classmethod
    def _avatar_type_must_not_be_null(
        cls, value: Literal["text", "image"] | None
    ) -> str:
        if value is None:
            raise ValueError("头像类型不能为空")
        return value

    @field_validator("preferences")
    @classmethod
    def _preferences_must_be_object(
        cls, value: PreferencesPatch | None
    ) -> PreferencesPatch | None:
        if value is None:
            raise ValueError("preferences 必须是 JSON 对象")
        return value


class PasswordUpdateIn(BaseModel):
    old_password: Optional[str] = Field(default=None, max_length=128)
    new_password: str = Field(min_length=6, max_length=128)


def _parse_preferences(raw: object) -> dict[str, object]:
    """解析用户偏好；非法 JSON 或字段值异常时按默认值返回。"""
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError, json.JSONDecodeError):
        value = None
    if not isinstance(value, dict):
        return dict(_DEFAULT_PREFERENCES)
    preferences = dict(_DEFAULT_PREFERENCES)
    if value.get("theme") in {"light", "dark"}:
        preferences["theme"] = value["theme"]
    if value.get("language") in {"zh", "en"}:
        preferences["language"] = value["language"]
    if "agent_persona" in value:
        persona = value.get("agent_persona")
        if isinstance(persona, str):
            preferences["agent_persona"] = persona.strip() or None
        elif persona is None:
            preferences["agent_persona"] = None
    if "timezone" in value:
        raw_timezone = value.get("timezone")
        if raw_timezone is None:
            preferences["timezone"] = None
        elif isinstance(raw_timezone, str):
            raw_timezone = raw_timezone.strip()
            if not raw_timezone:
                preferences["timezone"] = ""
            else:
                try:
                    ZoneInfo(raw_timezone)
                except (TypeError, ValueError, ZoneInfoNotFoundError):
                    pass
                else:
                    preferences["timezone"] = raw_timezone
    return preferences


def _default_avatar_text(username: object) -> str:
    return str(username or "")[:2].upper()


def _user_response(user: dict) -> dict:
    """把数据库用户行转换成个人中心稳定响应结构。"""
    username = str(user.get("username") or "")
    raw_display_name = user.get("display_name")
    display_name = str(raw_display_name).strip() if raw_display_name is not None else ""
    if not display_name:
        display_name = username

    avatar_type = user.get("avatar_type")
    if avatar_type not in {"text", "image"}:
        avatar_type = "text"
    raw_avatar_text = user.get("avatar_text")
    avatar_text = str(raw_avatar_text).strip() if raw_avatar_text is not None else ""
    if not avatar_text:
        avatar_text = _default_avatar_text(username)
    raw_color = str(user.get("avatar_color") or "")
    avatar_color = raw_color if _AVATAR_COLOR_RE.fullmatch(raw_color) else "#1f2937"
    # 对外只返回可访问的相对路径，不暴露 uploads 本地绝对路径。
    avatar_url = PUBLIC_AVATAR_URL if avatar_type == "image" else None
    google_sub = user.get("google_sub")
    google_sub = str(google_sub) if google_sub else None
    return {
        "id": int(user["id"]),
        "username": username,
        "email": user.get("email"),
        "has_password": user.get("password_hash") != _NO_PASSWORD_MARK,
        "role": user.get("role", "user"),
        "created_at": user["created_at"],
        "balance": get_balance(int(user["id"])),
        "display_name": display_name,
        "avatar_type": avatar_type,
        "avatar_text": avatar_text,
        "avatar_color": avatar_color,
        "avatar_url": avatar_url,
        "avatar_file_qs": make_signed_file_qs(int(user["id"]), purpose="avatar") if avatar_type == "image" else None,
        "google_sub": google_sub,
        "preferences": _parse_preferences(user.get("preferences")),
    }


@user_router.get("/me")
def user_me(user: dict = Depends(get_current_user)):
    return _user_response(user)


@user_router.patch("/profile")
@user_router.patch("/me")
def user_profile(
    body: UserProfilePatch,
    user: dict = Depends(get_current_user),
):
    updates = body.model_dump(exclude_unset=True)
    if "preferences" in updates and updates["preferences"] is None:
        raise HTTPException(status_code=422, detail="preferences 必须是 JSON 对象")

    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, email, google_sub, display_name, avatar_type, "
            "avatar_text, avatar_color, avatar_url, preferences, role, created_at "
            "FROM user WHERE id = ?",
            (int(user["id"]),),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="用户不存在")

        assignments: list[str] = []
        values: list[object] = []
        if "email" in updates:
            # 客户端整表提交时会把只读邮箱一起带上。值没变就忽略，否则会连带
            # 阻断显示名/头像/颜色的保存（编辑资料整表失败）。真正要改邮箱
            # 仍必须走两步验证接口。
            submitted = updates["email"]
            current = row["email"]
            normalized = (
                submitted.strip().casefold()
                if isinstance(submitted, str)
                else submitted
            )
            normalized_current = (
                current.strip().casefold() if isinstance(current, str) else current
            )
            if normalized != normalized_current:
                raise HTTPException(
                    status_code=400,
                    detail="请使用 /api/user/email/request 与 /api/user/email/verify 变更邮箱",
                )
        for name in ("display_name", "avatar_type", "avatar_text", "avatar_color"):
            if name in updates:
                assignments.append(f"{name} = ?")
                values.append(updates[name])
        if "preferences" in updates:
            merged = _parse_preferences(row["preferences"])
            merged.update(updates["preferences"])
            assignments.append("preferences = ?")
            values.append(json.dumps(merged, ensure_ascii=False, separators=(",", ":")))
        if updates.get("avatar_type") == "text":
            assignments.append("avatar_url = ?")
            values.append(None)
        if assignments:
            values.append(int(user["id"]))
            conn.execute(
                f"UPDATE user SET {', '.join(assignments)} WHERE id = ?", values
            )
        refreshed = conn.execute(
            "SELECT id, username, password_hash, email, google_sub, display_name, avatar_type, "
            "avatar_text, avatar_color, avatar_url, preferences, role, created_at "
            "FROM user WHERE id = ?",
            (int(user["id"]),),
        ).fetchone()
    return _user_response(dict(refreshed))


class EmailChangeRequestIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    captcha_id: str = Field(min_length=1, max_length=128)
    captcha_text: str = Field(min_length=1, max_length=16)


class EmailChangeVerifyIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    code: str = Field(min_length=6, max_length=8)


@user_router.post("/email/request")
def user_email_request(
    body: EmailChangeRequestIn,
    user: dict = Depends(get_current_user),
):
    email = body.email.strip().lower()
    if not _EMAIL_RE.fullmatch(email):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")
    if not _verify_captcha(body.captcha_id, body.captcha_text):
        raise HTTPException(status_code=400, detail="图形验证码错误或已过期")
    if (user.get("email") or "").strip().lower() == email:
        raise HTTPException(status_code=400, detail="新邮箱与当前邮箱相同")
    with get_conn() as conn:
        taken = conn.execute("SELECT id FROM user WHERE email = ?", (email,)).fetchone()
    if taken is not None:
        raise HTTPException(status_code=409, detail="该邮箱已被注册")
    sent = _issue_email_code(
        email,
        f"email_change:{int(user['id'])}",
        "【myfund】变更邮箱验证码",
        "您的邮箱变更验证码是：{code}，5 分钟内有效。",
    )
    if not sent:
        raise HTTPException(
            status_code=503,
            detail="邮箱验证码发送失败，请检查发信配置后重试",
        )
    return {"sent": True}


@user_router.post("/email/verify")
def user_email_verify(
    body: EmailChangeVerifyIn,
    user: dict = Depends(get_current_user),
):
    email = body.email.strip().lower()
    if not _consume_email_code(email, f"email_change:{int(user['id'])}", body.code):
        raise HTTPException(status_code=400, detail="邮箱验证码错误或已过期")
    try:
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET email = ? WHERE id = ?",
                (email, int(user["id"])),
            )
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="该邮箱已被注册")
    return {"ok": True, "email": email}


@user_router.put("/password")
def user_password(
    body: PasswordUpdateIn,
    user: dict = Depends(get_current_user),
):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT password_hash FROM user WHERE id = ?", (int(user["id"]),)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=400, detail="用户不存在")
        stored = row["password_hash"]
        has_password = stored != _NO_PASSWORD_MARK
        if has_password:
            # 有密码：必须提供并验证旧密码
            if not body.old_password or not verify_password(
                body.old_password, stored
            ):
                raise HTTPException(status_code=400, detail="旧密码不正确")
        _assert_password_policy(body.new_password)
        conn.execute(
            "UPDATE user SET password_hash = ? WHERE id = ?",
            (hash_password(body.new_password), int(user["id"])),
        )
        if has_password:
            _bump_token_version(int(user["id"]), conn)
    return {"ok": True}


@user_router.post("/avatar")
async def user_avatar(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    chunks: list[bytes] = []
    total = 0
    while True:
        piece = await file.read(1024 * 1024)
        if not piece:
            break
        total += len(piece)
        if total > AVATAR_MAX_BYTES:
            raise HTTPException(status_code=413, detail="头像文件超过 5MB 上限")
        chunks.append(piece)
    stored_path = save_avatar_bytes(
        b"".join(chunks), file.filename, file.content_type, int(user["id"])
    )
    with get_conn() as conn:
        conn.execute(
            "UPDATE user SET avatar_type = 'image', avatar_url = ? WHERE id = ?",
            (stored_path, int(user["id"])),
        )
    return {"ok": True, "avatar_url": PUBLIC_AVATAR_URL}


@user_router.get("/avatar")
def read_user_avatar(user: dict = Depends(get_avatar_file_user)):
    """按当前用户读取 uploads/{user_id}/avatar.*；支持 Bearer 或头像短签名。"""
    if user.get("avatar_type") != "image":
        raise HTTPException(status_code=404, detail="头像不存在")
    path = resolve_avatar_path(int(user["id"]))
    if path is None:
        raise HTTPException(status_code=404, detail="头像不存在")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media_type,
        filename=path.name,
        content_disposition_type="inline",
    )


@user_router.get("/points")
def user_points(user: dict = Depends(get_current_user)):
    with get_conn() as conn:
        summary = get_user_point_summary(conn, int(user["id"]))
    return {
        "balance": summary["balance"],
        "total_granted": summary["total_granted"],
        "total_consumed": summary["total_consumed"],
        "recharge_total": summary["recharge_total"],
        "reserved": summary.get("reserved", 0),
        "available": summary.get("available", summary["balance"]),
    }


@user_router.get("/points/transactions")
def user_point_transactions(
    type: Literal["grant", "consume", "admin_adjust"] | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    timezone: Optional[str] = Query(default=None, max_length=64),
    min_points: int | None = Query(default=None, ge=0),
    max_points: int | None = Query(default=None, ge=0),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user: dict = Depends(get_current_user),
):
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(status_code=422, detail="date_from 不能晚于 date_to")
    if min_points is not None and max_points is not None and min_points > max_points:
        raise HTTPException(status_code=422, detail="min_points 不能大于 max_points")

    resolved_timezone = timezone
    if resolved_timezone is None:
        resolved_timezone = _parse_preferences(user.get("preferences")).get("timezone")
    timezone_name = (
        str(resolved_timezone).strip()
        if resolved_timezone is not None
        else _DEFAULT_TIMEZONE
    ) or _DEFAULT_TIMEZONE
    try:
        user_timezone = ZoneInfo(timezone_name)
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        user_timezone = ZoneInfo(_DEFAULT_TIMEZONE)
    def _boundary(value: date) -> str:
        return format_utc_storage(
            datetime.combine(value, datetime_time.min, tzinfo=user_timezone)
        )

    where = ["user_id = ?"]
    args: list[object] = [int(user["id"])]
    if type is not None:
        where.append("type = ?")
        args.append(type)
    if date_from is not None:
        where.append("created_at >= ?")
        args.append(_boundary(date_from))
    if date_to is not None:
        where.append("created_at < ?")
        args.append(_boundary(date_to + timedelta(days=1)))
    if min_points is not None:
        where.append("ABS(delta) >= ?")
        args.append(min_points)
    if max_points is not None:
        where.append("ABS(delta) <= ?")
        args.append(max_points)

    where_sql = " AND ".join(where)
    from_sql = f"FROM user_point_transaction WHERE {where_sql}"
    offset = (page - 1) * page_size
    with get_conn() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) {from_sql}", args
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT {', '.join(_TRANSACTION_FIELDS)} {from_sql} "
            "ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            [*args, page_size, offset],
        ).fetchall()
    return {
        "items": [
            {field: row[field] for field in _TRANSACTION_FIELDS}
            for row in rows
        ],
        "total": int(total),
        "page": page,
        "page_size": page_size,
    }
