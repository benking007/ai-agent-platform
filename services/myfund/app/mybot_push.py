# -*- coding: utf-8 -*-
"""关页后的 Web Push。和用户级 SSE 共用 run_finished，不经 SSE 帧重推。

只在终态之后旁路投递。默认只推 schedule / wake / once；普通聊天终态要用户
打开「全部终态」。不推 run_started。载荷只有 bot_id、run_id、status、任务名
和极短摘要，不含 answer / user_message。

VAPID 从环境变量读取，不进仓库：

- MYBOT_VAPID_PUBLIC_KEY：urlsafe base64，未压缩 P-256 公钥（65 字节，0x04 开头）
- MYBOT_VAPID_PRIVATE_KEY：PKCS8 PEM，单行时用 \\n 表示换行
- MYBOT_VAPID_SUBJECT：mailto: 或 https:// 联系地址

生成：``python scripts/generate_vapid.py``
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from .db import _is_mysql_conn, get_conn, table_columns

logger = logging.getLogger(__name__)

PUSH_ORIGINS = frozenset({"schedule", "wake", "once"})
_MAX_DEVICES = 20
_TITLE_LIMIT = 80
_SUMMARY_LIMIT = 80
_ENDPOINT_LIMIT = 2000
_B64_RE = re.compile(r"^[A-Za-z0-9_\-]+={0,2}$")
_STATUS_LABELS = {
    "succeeded": "已完成",
    "success": "已完成",
    "partial": "已完成",
    "failed": "未完成",
    "error": "未完成",
    "cancelled": "已取消",
    "canceled": "已取消",
}

_SQLITE_DDL = """
CREATE TABLE IF NOT EXISTS mybot_push_subscription (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    endpoint TEXT NOT NULL,
    endpoint_hash TEXT NOT NULL,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (endpoint_hash)
);
CREATE INDEX IF NOT EXISTS idx_mybot_push_sub_user
    ON mybot_push_subscription(user_id);

CREATE TABLE IF NOT EXISTS mybot_push_pref (
    user_id INTEGER PRIMARY KEY,
    all_finishes INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

_MYSQL_SUBSCRIPTION_DDL = (
    "CREATE TABLE IF NOT EXISTS mybot_push_subscription ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "user_id BIGINT NOT NULL, "
    "endpoint TEXT NOT NULL, "
    "endpoint_hash CHAR(64) NOT NULL, "
    "p256dh VARCHAR(255) NOT NULL, "
    "auth VARCHAR(255) NOT NULL, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
    "ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "UNIQUE KEY uq_mybot_push_endpoint (endpoint_hash), "
    "KEY idx_mybot_push_sub_user (user_id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_MYSQL_PREF_DDL = (
    "CREATE TABLE IF NOT EXISTS mybot_push_pref ("
    "user_id BIGINT NOT NULL, "
    "all_finishes TINYINT(1) NOT NULL DEFAULT 0, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
    "ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (user_id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_inline = False
_sender: Callable[..., None] | None = None


class PushKeysIn(BaseModel):
    p256dh: str
    auth: str


class PushSubscriptionIn(BaseModel):
    endpoint: str = Field(min_length=1, max_length=_ENDPOINT_LIMIT)
    keys: PushKeysIn


class PushSubscriptionDeleteIn(BaseModel):
    endpoint: str = Field(min_length=1, max_length=_ENDPOINT_LIMIT)


class PushPrefIn(BaseModel):
    all_finishes: bool


@dataclass(frozen=True)
class PushTarget:
    endpoint: str
    p256dh: str
    auth: str


@dataclass(frozen=True)
class PushPlan:
    user_id: int
    run_id: int
    payload: dict[str, Any]
    targets: tuple[PushTarget, ...]
    private_key: str
    subject: str


def set_delivery_inline(enabled: bool) -> None:
    """测试里同步投递。生产走守护线程，避免挡住终态落库。"""

    global _inline
    _inline = bool(enabled)


def set_push_sender(sender: Callable[..., None] | None) -> None:
    """替换真正的 Web Push 发送。测试不要打到推送服务。"""

    global _sender
    _sender = sender


def ensure_mybot_push_schema(conn=None) -> None:
    """幂等建订阅表和用户偏好。建不出来时调用方跳过推送，不挡终态。"""

    def apply(owned) -> None:
        try:
            if _is_mysql_conn(owned):
                if not table_columns(owned, "mybot_push_subscription"):
                    owned.execute(_MYSQL_SUBSCRIPTION_DDL)
                if not table_columns(owned, "mybot_push_pref"):
                    owned.execute(_MYSQL_PREF_DDL)
                return
            if not table_columns(owned, "mybot_push_subscription") or not table_columns(
                owned, "mybot_push_pref"
            ):
                owned.executescript(_SQLITE_DDL)
        except Exception as exc:  # noqa: BLE001 - 缺表只让推送停用
            logger.warning("mybot push schema unavailable: %s", exc)

    if conn is not None:
        apply(conn)
        return
    try:
        with get_conn() as owned:
            apply(owned)
    except Exception:  # noqa: BLE001
        logger.warning("mybot push schema ensure failed", exc_info=True)


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def status_label(status: str) -> str:
    return _STATUS_LABELS.get(str(status or "").strip().lower(), "有新动态")


def should_push_finish(origin: str, *, all_finishes: bool) -> bool:
    """schedule / wake / once 默认推。其它来源只在「全部终态」打开时推。"""

    if str(origin or "").strip().lower() in PUSH_ORIGINS:
        return True
    return bool(all_finishes)


def build_push_payload(
    *,
    bot_id: int,
    run_id: int,
    status: str,
    title: str = "",
    bot_name: str = "",
) -> dict[str, Any]:
    """允许字段白名单。调用方即使传入回答正文也不会进载荷。"""

    label = status_label(status)
    name = _clip(bot_name, 40)
    summary = f"{name} · {label}" if name else label
    payload: dict[str, Any] = {
        "bot_id": int(bot_id),
        "run_id": int(run_id),
        "status": _clip(status, 32),
    }
    shown = _clip(title, _TITLE_LIMIT)
    if shown:
        payload["title"] = shown
    brief = _clip(summary, _SUMMARY_LIMIT)
    if brief:
        payload["summary"] = brief
    return payload


def _b64_decode(value: str) -> bytes | None:
    raw = str(value or "").strip()
    if not raw or not _B64_RE.fullmatch(raw):
        return None
    pad = "=" * ((4 - len(raw) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(raw + pad)
    except Exception:  # noqa: BLE001 - 非法 base64 当无效密钥
        return None


def valid_vapid_public_key(value: str) -> bool:
    raw = _b64_decode(value)
    return bool(raw) and len(raw) == 65 and raw[0] == 0x04


def _normalize_private_key(value: str) -> str:
    text = str(value or "").strip().strip('"').strip("'")
    if "\\n" in text and "\n" not in text:
        text = text.replace("\\n", "\n")
    return text.strip()


def vapid_settings() -> dict[str, str] | None:
    """未配齐或公钥不是未压缩点时返回 None。每次现读环境变量。"""

    public = os.getenv("MYBOT_VAPID_PUBLIC_KEY", "").strip()
    private = _normalize_private_key(os.getenv("MYBOT_VAPID_PRIVATE_KEY", ""))
    subject = os.getenv("MYBOT_VAPID_SUBJECT", "").strip()
    if not public or not private or not subject:
        return None
    if not (subject.startswith("mailto:") or subject.startswith("https://")):
        logger.warning("MYBOT_VAPID_SUBJECT must be mailto: or https://")
        return None
    if not valid_vapid_public_key(public):
        logger.warning("MYBOT_VAPID_PUBLIC_KEY is not an uncompressed P-256 point")
        return None
    if "BEGIN" not in private or "PRIVATE KEY" not in private:
        logger.warning("MYBOT_VAPID_PRIVATE_KEY is not a PEM")
        return None
    return {"public_key": public, "private_key": private, "subject": subject}


def valid_push_endpoint(value: str) -> bool:
    text = str(value or "").strip()
    if not text or len(text) > _ENDPOINT_LIMIT or any(ch.isspace() for ch in text):
        return False
    parts = urlsplit(text)
    if parts.username or parts.password or parts.fragment:
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    if parts.scheme == "https":
        return True
    return parts.scheme == "http" and host in {"localhost", "127.0.0.1"}


def _key_material(value: str, expected: int) -> str | None:
    raw = _b64_decode(value)
    if raw is None or len(raw) != expected:
        return None
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def _schema_ready(conn) -> bool:
    ensure_mybot_push_schema(conn)
    return bool(table_columns(conn, "mybot_push_subscription")) and bool(
        table_columns(conn, "mybot_push_pref")
    )


def _all_finishes(conn, user_id: int) -> bool:
    row = conn.execute(
        "SELECT all_finishes FROM mybot_push_pref WHERE user_id = ?",
        (int(user_id),),
    ).fetchone()
    if row is None:
        return False
    return bool(int(row["all_finishes"] or 0))


def _targets(conn, user_id: int) -> list[PushTarget]:
    rows = conn.execute(
        "SELECT endpoint, p256dh, auth FROM mybot_push_subscription "
        "WHERE user_id = ? ORDER BY id",
        (int(user_id),),
    ).fetchall()
    return [
        PushTarget(
            endpoint=str(row["endpoint"]),
            p256dh=str(row["p256dh"]),
            auth=str(row["auth"]),
        )
        for row in rows
    ]


def push_overview(user_id: int) -> dict[str, Any]:
    settings = vapid_settings()
    ready = False
    finishes = False
    endpoints: list[str] = []
    try:
        with get_conn() as conn:
            ready = _schema_ready(conn)
            if ready:
                finishes = _all_finishes(conn, user_id)
                endpoints = [item.endpoint for item in _targets(conn, user_id)]
    except Exception:  # noqa: BLE001 - 读失败时设置页仍能打开
        logger.exception("mybot push overview failed user_id=%s", user_id)
        ready = False
    return {
        "configured": settings is not None,
        "public_key": settings["public_key"] if settings else None,
        "ready": ready,
        "all_finishes": finishes,
        "endpoints": endpoints,
    }


def save_push_subscription(user_id: int, body: PushSubscriptionIn) -> dict[str, Any]:
    if vapid_settings() is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=503, detail="推送未配置")
    endpoint = body.endpoint.strip()
    if not valid_push_endpoint(endpoint):
        from fastapi import HTTPException

        raise HTTPException(status_code=400, detail="推送地址无效")
    p256dh = _key_material(body.keys.p256dh, 65)
    auth = _key_material(body.keys.auth, 16)
    if not p256dh or not auth:
        from fastapi import HTTPException

        raise HTTPException(status_code=400, detail="推送密钥无效")
    digest = endpoint_hash(endpoint)
    with get_conn() as conn:
        if not _schema_ready(conn):
            from fastapi import HTTPException

            raise HTTPException(status_code=503, detail="推送订阅还没就绪")
        conn.execute(
            "INSERT INTO mybot_push_subscription "
            "(user_id, endpoint, endpoint_hash, p256dh, auth, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP) "
            "ON CONFLICT(endpoint_hash) DO UPDATE SET "
            "user_id = excluded.user_id, "
            "endpoint = excluded.endpoint, "
            "p256dh = excluded.p256dh, "
            "auth = excluded.auth, "
            "updated_at = CURRENT_TIMESTAMP",
            (int(user_id), endpoint, digest, p256dh, auth),
        )
        rows = conn.execute(
            "SELECT id FROM mybot_push_subscription WHERE user_id = ? ORDER BY id",
            (int(user_id),),
        ).fetchall()
        extra = len(rows) - _MAX_DEVICES
        for row in rows[:extra] if extra > 0 else []:
            conn.execute(
                "DELETE FROM mybot_push_subscription WHERE id = ? AND user_id = ?",
                (int(row["id"]), int(user_id)),
            )
    return push_overview(user_id)


def delete_push_subscription(user_id: int, endpoint: str) -> dict[str, Any]:
    text = str(endpoint or "").strip()
    with get_conn() as conn:
        if _schema_ready(conn) and text:
            conn.execute(
                "DELETE FROM mybot_push_subscription "
                "WHERE user_id = ? AND endpoint_hash = ?",
                (int(user_id), endpoint_hash(text)),
            )
    return push_overview(user_id)


def update_push_pref(user_id: int, *, all_finishes: bool) -> dict[str, Any]:
    with get_conn() as conn:
        if not _schema_ready(conn):
            from fastapi import HTTPException

            raise HTTPException(status_code=503, detail="推送订阅还没就绪")
        conn.execute(
            "INSERT INTO mybot_push_pref (user_id, all_finishes, updated_at) "
            "VALUES (?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "all_finishes = excluded.all_finishes, updated_at = CURRENT_TIMESTAMP",
            (int(user_id), 1 if all_finishes else 0),
        )
    return push_overview(user_id)


def _run_origin(conn, run_id: int, user_id: int) -> str | None:
    cols = table_columns(conn, "mybot_run") or set()
    if "origin" not in cols:
        return ""
    row = conn.execute(
        "SELECT origin FROM mybot_run WHERE id = ? AND user_id = ?",
        (int(run_id), int(user_id)),
    ).fetchone()
    if row is None:
        return None
    return str(row["origin"] or "")


def _bot_name(conn, bot_id: int, user_id: int) -> str:
    row = conn.execute(
        "SELECT name FROM mybot WHERE id = ? AND user_id = ?",
        (int(bot_id), int(user_id)),
    ).fetchone()
    if row is None:
        return ""
    return str(row["name"] or "")


def plan_run_finished_push(
    *,
    run_id: int,
    user_id: int,
    bot_id: int,
    status: str,
    title: str = "",
) -> PushPlan | None:
    """决定要不要推、推给哪些设备。不发网络请求。"""

    settings = vapid_settings()
    with get_conn() as conn:
        if not _schema_ready(conn):
            return None
        origin = _run_origin(conn, run_id, user_id)
        if origin is None:
            return None
        finishes = _all_finishes(conn, user_id)
        if not should_push_finish(origin, all_finishes=finishes):
            return None
        targets = tuple(_targets(conn, user_id))
        if not targets:
            return None
        if settings is None:
            logger.info(
                "mybot web push skipped; VAPID is not configured user_id=%s run_id=%s",
                user_id,
                run_id,
            )
            return None
        name = _bot_name(conn, bot_id, user_id)
    payload = build_push_payload(
        bot_id=bot_id,
        run_id=run_id,
        status=status,
        title=title,
        bot_name=name,
    )
    return PushPlan(
        user_id=int(user_id),
        run_id=int(run_id),
        payload=payload,
        targets=targets,
        private_key=settings["private_key"],
        subject=settings["subject"],
    )


def _status_code(exc: BaseException) -> int | None:
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None)
    try:
        return int(code) if code is not None else None
    except (TypeError, ValueError):
        return None


def _vapid_for_send(private_key: str):
    """pywebpush 把字符串当 raw/DER，PEM 要先做成 Vapid 再传入。"""

    from py_vapid import Vapid

    if "BEGIN" in private_key:
        return Vapid.from_pem(private_key.encode("utf-8"))
    return private_key


def _default_sender(target: PushTarget, payload: dict[str, Any], plan: PushPlan) -> None:
    from pywebpush import webpush

    webpush(
        subscription_info={
            "endpoint": target.endpoint,
            "keys": {"p256dh": target.p256dh, "auth": target.auth},
        },
        data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        vapid_private_key=_vapid_for_send(plan.private_key),
        vapid_claims={"sub": plan.subject},
        ttl=24 * 60 * 60,
        timeout=10,
    )


def _drop_endpoint(endpoint: str, user_id: int) -> None:
    try:
        with get_conn() as conn:
            if not table_columns(conn, "mybot_push_subscription"):
                return
            conn.execute(
                "DELETE FROM mybot_push_subscription "
                "WHERE user_id = ? AND endpoint_hash = ?",
                (int(user_id), endpoint_hash(endpoint)),
            )
    except Exception:  # noqa: BLE001 - 清失效订阅失败不影响其它设备
        logger.exception("mybot web push drop failed user_id=%s", user_id)


def deliver_plan(plan: PushPlan) -> None:
    send = _sender or _default_sender
    for target in plan.targets:
        try:
            send(target, plan.payload, plan)
        except Exception as exc:  # noqa: BLE001 - 一台失败不影响其它设备
            code = _status_code(exc)
            if code in {404, 410}:
                logger.info(
                    "mybot web push expired user_id=%s run_id=%s status=%s",
                    plan.user_id,
                    plan.run_id,
                    code,
                )
                _drop_endpoint(target.endpoint, plan.user_id)
                continue
            logger.warning(
                "mybot web push failed user_id=%s run_id=%s status=%s",
                plan.user_id,
                plan.run_id,
                code if code is not None else type(exc).__name__,
            )


def _submit(work: Callable[[], None]) -> None:
    def run() -> None:
        try:
            work()
        except Exception:  # noqa: BLE001 - 推送失败不得挡终态
            logger.exception("mybot web push failed")

    if _inline:
        run()
        return
    threading.Thread(target=run, name="mybot-web-push", daemon=True).start()


def schedule_run_finished_push(
    *,
    run_id: int,
    user_id: int,
    bot_id: int,
    status: str,
    title: str = "",
) -> None:
    """hub 广播成功之后调用。没有订阅或规则不命中时什么都不做。"""

    try:
        plan = plan_run_finished_push(
            run_id=int(run_id),
            user_id=int(user_id),
            bot_id=int(bot_id),
            status=str(status or ""),
            title=title or "",
        )
    except Exception:  # noqa: BLE001
        logger.exception("mybot web push plan failed run_id=%s", run_id)
        return
    if plan is None:
        return
    _submit(lambda: deliver_plan(plan))
