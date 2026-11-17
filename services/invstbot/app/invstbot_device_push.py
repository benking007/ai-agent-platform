# -*- coding: utf-8 -*-
"""InvstBot 移动端原生推送（APNs / FCM 经 Expo Push Service 转发）。

和 Web Push 共用同一条终态规则与载荷白名单（:mod:`mybot_push`）：只在
run_finished 之后旁路投递，默认只推 schedule / wake / webhook / once，
「全部终态」偏好同样生效。载荷只有 bot_id、run_id、status、任务名和极短摘要。

设备令牌是 Expo push token（``ExponentPushToken[...]``），只发往固定的
Expo 推送服务，不接受用户给的地址。

- ``INVSTBOT_NATIVE_PUSH``：设为 0 关闭原生推送（默认开）。
- ``INVSTBOT_EXPO_PUSH_ACCESS_TOKEN``：Expo 项目开启「增强推送安全」时必填。
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from dataclasses import dataclass
from typing import Any, Callable

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import config
from .db import get_conn, table_columns
from .mybot_push import (
    _all_finishes,
    _bot_name,
    _run_origin,
    _schema_ready as _web_push_schema_ready,
    build_push_payload,
    should_push_finish,
)
from .time_semantics import format_utc_storage

logger = logging.getLogger(__name__)

EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
PLATFORMS = frozenset({"ios", "android"})
_MAX_DEVICES = 10
_BATCH = 100
_TOKEN_RE = re.compile(r"^(?:ExponentPushToken|ExpoPushToken)\[[A-Za-z0-9_\-]{8,200}\]$")
_TABLE = "invstbot_push_device"

_inline = False
_sender: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None


class DeviceIn(BaseModel):
    token: str = Field(min_length=1, max_length=255)
    platform: str = Field(default="", max_length=16)


class DeviceDeleteIn(BaseModel):
    token: str = Field(min_length=1, max_length=255)


@dataclass(frozen=True)
class DevicePlan:
    user_id: int
    run_id: int
    messages: tuple[dict[str, Any], ...]


def set_delivery_inline(enabled: bool) -> None:
    """测试里同步投递。生产走守护线程，不挡终态落库。"""

    global _inline
    _inline = bool(enabled)


def set_device_sender(sender: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None) -> None:
    """替换真正的 Expo 请求。sender 收一批消息，返回同序的 ticket 列表。"""

    global _sender
    _sender = sender


def native_push_enabled() -> bool:
    return os.getenv("INVSTBOT_NATIVE_PUSH", "1").strip().lower() not in {"0", "false", "off", "no"}


def valid_device_token(value: str) -> bool:
    return bool(_TOKEN_RE.fullmatch(str(value or "").strip()))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _ready(conn) -> bool:
    return bool(table_columns(conn, _TABLE))


def _devices(conn, user_id: int) -> list[str]:
    rows = conn.execute(
        f"SELECT token FROM {_TABLE} WHERE user_id = ? ORDER BY id",
        (int(user_id),),
    ).fetchall()
    return [str(row["token"]) for row in rows]


def device_overview(user_id: int, token: str = "") -> dict[str, Any]:
    ready = False
    tokens: list[str] = []
    try:
        with get_conn() as conn:
            ready = _ready(conn)
            if ready:
                tokens = _devices(conn, user_id)
    except Exception:  # noqa: BLE001 - 读失败时设置页仍能打开
        logger.exception("invstbot device push overview failed user_id=%s", user_id)
        ready = False
    shown = str(token or "").strip()
    return {
        "enabled": native_push_enabled(),
        "ready": ready,
        "device_count": len(tokens),
        "registered": bool(shown) and shown in tokens,
    }


def save_device(user_id: int, body: DeviceIn) -> dict[str, Any]:
    if not native_push_enabled():
        raise HTTPException(status_code=503, detail="推送未开启")
    token = body.token.strip()
    if not valid_device_token(token):
        raise HTTPException(status_code=400, detail="推送令牌无效")
    platform = body.platform.strip().lower()
    platform = platform if platform in PLATFORMS else ""
    now = format_utc_storage()
    with get_conn() as conn:
        if not _ready(conn):
            raise HTTPException(status_code=503, detail="推送还没就绪")
        conn.execute(
            f"INSERT INTO {_TABLE} (user_id, token, token_hash, platform, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(token_hash) DO UPDATE SET "
            "user_id = excluded.user_id, token = excluded.token, "
            "platform = excluded.platform, updated_at = excluded.updated_at",
            (int(user_id), token, token_hash(token), platform, now, now),
        )
        rows = conn.execute(
            f"SELECT id FROM {_TABLE} WHERE user_id = ? ORDER BY updated_at, id",
            (int(user_id),),
        ).fetchall()
        extra = len(rows) - _MAX_DEVICES
        for row in rows[:extra] if extra > 0 else []:
            conn.execute(
                f"DELETE FROM {_TABLE} WHERE id = ? AND user_id = ?",
                (int(row["id"]), int(user_id)),
            )
    return device_overview(user_id, token)


def delete_device(user_id: int, token: str) -> dict[str, Any]:
    text = str(token or "").strip()
    with get_conn() as conn:
        if _ready(conn) and text:
            conn.execute(
                f"DELETE FROM {_TABLE} WHERE user_id = ? AND token_hash = ?",
                (int(user_id), token_hash(text)),
            )
    return device_overview(user_id)


def build_messages(tokens: list[str], payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Expo 消息只带白名单载荷；标题用任务名或品牌名，正文是极短摘要。"""

    title = str(payload.get("title") or config.BRAND_NAME)
    body = str(payload.get("summary") or "")
    data = {key: payload[key] for key in ("bot_id", "run_id", "status") if key in payload}
    return [
        {
            "to": token,
            "title": title,
            "body": body,
            "data": data,
            "sound": "default",
            "priority": "high",
            "channelId": "default",
        }
        for token in tokens
    ]


def plan_run_finished_device_push(
    *,
    run_id: int,
    user_id: int,
    bot_id: int,
    status: str,
    title: str = "",
) -> DevicePlan | None:
    """决定要不要推、推给哪些设备。不发网络请求。"""

    if not native_push_enabled():
        return None
    with get_conn() as conn:
        if not _ready(conn):
            return None
        tokens = _devices(conn, user_id)
        if not tokens:
            return None
        origin = _run_origin(conn, run_id, user_id)
        if origin is None:
            return None
        finishes = _web_push_schema_ready(conn) and _all_finishes(conn, user_id)
        if not should_push_finish(origin, all_finishes=finishes):
            return None
        name = _bot_name(conn, bot_id, user_id)
    payload = build_push_payload(
        bot_id=bot_id, run_id=run_id, status=status, title=title, bot_name=name,
    )
    return DevicePlan(
        user_id=int(user_id),
        run_id=int(run_id),
        messages=tuple(build_messages(tokens, payload)),
    )


def _default_sender(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    import httpx

    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    access = os.getenv("INVSTBOT_EXPO_PUSH_ACCESS_TOKEN", "").strip()
    if access:
        headers["Authorization"] = f"Bearer {access}"
    with httpx.Client(timeout=10, follow_redirects=False) as client:
        response = client.post(EXPO_PUSH_URL, json=messages, headers=headers)
    response.raise_for_status()
    data = response.json().get("data")
    return data if isinstance(data, list) else []


def _drop_token(token: str, user_id: int) -> None:
    try:
        with get_conn() as conn:
            if _ready(conn):
                conn.execute(
                    f"DELETE FROM {_TABLE} WHERE user_id = ? AND token_hash = ?",
                    (int(user_id), token_hash(token)),
                )
    except Exception:  # noqa: BLE001 - 清失效设备失败不影响其它设备
        logger.exception("invstbot device push drop failed user_id=%s", user_id)


def deliver_device_plan(plan: DevicePlan) -> None:
    send = _sender or _default_sender
    messages = list(plan.messages)
    for start in range(0, len(messages), _BATCH):
        batch = messages[start:start + _BATCH]
        try:
            tickets = send(batch)
        except Exception as exc:  # noqa: BLE001 - 推送失败不得挡终态
            logger.warning(
                "invstbot device push failed user_id=%s run_id=%s error=%s",
                plan.user_id, plan.run_id, type(exc).__name__,
            )
            continue
        for message, ticket in zip(batch, tickets or []):
            if not isinstance(ticket, dict) or ticket.get("status") != "error":
                continue
            details = ticket.get("details") if isinstance(ticket.get("details"), dict) else {}
            if details.get("error") == "DeviceNotRegistered":
                logger.info(
                    "invstbot device push expired user_id=%s run_id=%s",
                    plan.user_id, plan.run_id,
                )
                _drop_token(str(message["to"]), plan.user_id)
            else:
                logger.warning(
                    "invstbot device push rejected user_id=%s run_id=%s error=%s",
                    plan.user_id, plan.run_id, details.get("error") or "unknown",
                )


def schedule_run_finished_device_push(
    *,
    run_id: int,
    user_id: int,
    bot_id: int,
    status: str,
    title: str = "",
) -> None:
    """hub 广播成功之后调用。没有设备或规则不命中时什么都不做。"""

    try:
        plan = plan_run_finished_device_push(
            run_id=int(run_id), user_id=int(user_id), bot_id=int(bot_id),
            status=str(status or ""), title=title or "",
        )
    except Exception:  # noqa: BLE001
        logger.exception("invstbot device push plan failed run_id=%s", run_id)
        return
    if plan is None:
        return

    def run() -> None:
        try:
            deliver_device_plan(plan)
        except Exception:  # noqa: BLE001
            logger.exception("invstbot device push failed run_id=%s", run_id)

    if _inline:
        run()
        return
    threading.Thread(target=run, name="invstbot-device-push", daemon=True).start()
