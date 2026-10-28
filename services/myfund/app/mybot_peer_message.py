# -*- coding: utf-8 -*-
"""把一条消息送进用户名下另一只 bot 的对话。

最小路径：写入 mybot_run（origin=peer）并交给既有 execute_mybot_run。
不改专家投递 pill，也不改 ROUTING / CUTOVER。
"""
from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any, Callable

from .mybot_mentions import (
    BotMention,
    BotRef,
    list_owned_bots,
    resolve_send_target,
)

logger = logging.getLogger(__name__)

PEER_ORIGIN = "peer"
_BODY_LIMIT = 4000
_WINDOW_SEC = 300
_TARGET_MAX = 8
_USER_MAX = 24


def peer_receipt(payload: dict[str, Any]) -> str:
    body = {"ok": False, "delivered": False}
    body.update(payload)
    body["ok"] = bool(body.get("ok"))
    body["delivered"] = bool(body.get("delivered"))
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def peer_user_message(source_name: str, body: str) -> str:
    name = str(source_name or "").strip() or "bot"
    text = str(body or "").strip()
    return f"来自「{name}」的消息：\n{text}"


def _detail_for(mention: BotMention) -> str:
    if mention.status == "self":
        return "不能给当前这个 bot 发消息。"
    if mention.status == "disabled" and mention.bot is not None:
        name = mention.bot.name.strip() or f"bot {mention.bot.id}"
        return f"「{name}」已停用，消息没有发出。"
    if mention.status == "ambiguous":
        names = "、".join(
            f"「{bot.name.strip() or f'bot {bot.id}'}」"
            for bot in list(mention.candidates)[:8]
        )
        return f"你有多只 bot：{names}。请说明要发给哪一只。"
    if mention.status == "unavailable":
        return "其他 bot 都已停用，消息没有发出。"
    if mention.status == "missing":
        label = mention.token.strip()
        if label:
            return f"没有找到名为「{label}」的其他 bot。"
        return "请说明要发给哪一只 bot。"
    return "没有找到要发送的 bot。"


def _too_many(conn, *, user_id: int, target_bot_id: int) -> str:
    from .db import table_columns
    from .time_semantics import format_utc_storage, utc_now

    cols = table_columns(conn, "mybot_run") or set()
    if "origin" not in cols or "created_at" not in cols:
        return ""
    cutoff = format_utc_storage(utc_now() - timedelta(seconds=_WINDOW_SEC))
    target_row = conn.execute(
        "SELECT COUNT(*) AS n FROM mybot_run "
        "WHERE user_id = ? AND bot_id = ? AND origin = ? AND created_at >= ?",
        (int(user_id), int(target_bot_id), PEER_ORIGIN, cutoff),
    ).fetchone()
    if int(target_row["n"] or 0) >= _TARGET_MAX:
        return "发给这只 bot 太频繁，请稍后再试。"
    user_row = conn.execute(
        "SELECT COUNT(*) AS n FROM mybot_run "
        "WHERE user_id = ? AND origin = ? AND created_at >= ?",
        (int(user_id), PEER_ORIGIN, cutoff),
    ).fetchone()
    if int(user_row["n"] or 0) >= _USER_MAX:
        return "发给其他 bot 太频繁，请稍后再试。"
    return ""


def _insert_peer_run(
    conn,
    *,
    user_id: int,
    target_bot_id: int,
    message: str,
) -> int:
    from .db import table_columns
    from .time_semantics import format_utc_storage

    cols = table_columns(conn, "mybot_run") or set()
    columns = ["user_id", "bot_id", "status", "user_message"]
    values: list[Any] = [int(user_id), int(target_bot_id), "running", message]
    if "origin" in cols:
        columns.append("origin")
        values.append(PEER_ORIGIN)
    if "created_at" in cols:
        columns.append("created_at")
        values.append(format_utc_storage())
    placeholders = ", ".join("?" for _ in columns)
    cur = conn.execute(
        f"INSERT INTO mybot_run ({', '.join(columns)}) VALUES ({placeholders})",
        tuple(values),
    )
    return int(cur.lastrowid)


def _mark_failed(run_id: int, detail: str) -> None:
    from .db import get_conn

    try:
        with get_conn() as conn:
            conn.execute(
                "UPDATE mybot_run SET status = 'failed', error = ? WHERE id = ?",
                (detail[:500], int(run_id)),
            )
    except Exception:
        logger.warning("mybot peer run fail mark skipped", exc_info=True)


def _enqueue_peer_run(run_id: int) -> None:
    from .background_tasks import spawn_background_task
    from .mybot import execute_mybot_run
    from .mybot_events import publish_run_started_from_row

    publish_run_started_from_row(int(run_id))
    spawn_background_task(
        execute_mybot_run(int(run_id)),
        name=f"mybot-peer-{int(run_id)}",
    )


def deliver_peer_message(
    *,
    user_id: int,
    source_bot_id: int,
    target: str,
    message: str,
    bots: list[BotRef] | None = None,
    enqueue: bool | Callable[[int], None] | None = True,
) -> str:
    """写入对方对话并返回短回执。enqueue=False 时只落库，方便测试。"""

    body = str(message or "").strip()
    if not body:
        return peer_receipt({"code": "empty", "detail": "请写上要发给对方的内容。"})
    body = body[:_BODY_LIMIT]
    try:
        owned = list(bots) if bots is not None else list_owned_bots(int(user_id))
    except Exception:
        logger.warning("mybot peer bot list failed", exc_info=True)
        return peer_receipt({"code": "internal", "detail": "暂时列不出你的 bot，消息没有发出。"})
    source = next((bot for bot in owned if bot.id == int(source_bot_id)), None)
    if source is None:
        return peer_receipt({"code": "invalid_request", "detail": "当前 bot 不存在，消息没有发出。"})
    mention = resolve_send_target(target, owned, int(source_bot_id))
    if mention.status != "resolved" or mention.bot is None:
        code = mention.status if mention.status in {
            "self",
            "disabled",
            "ambiguous",
            "unavailable",
            "missing",
        } else "missing"
        return peer_receipt({"code": code, "detail": _detail_for(mention)})
    target_bot = mention.bot
    from .db import get_conn

    try:
        with get_conn() as conn:
            limited = _too_many(
                conn, user_id=int(user_id), target_bot_id=int(target_bot.id)
            )
            if limited:
                return peer_receipt({"code": "rate_limit", "detail": limited})
            stored = peer_user_message(source.name, body)
            run_id = _insert_peer_run(
                conn,
                user_id=int(user_id),
                target_bot_id=int(target_bot.id),
                message=stored,
            )
    except Exception:
        logger.warning("mybot peer insert failed", exc_info=True)
        return peer_receipt({"code": "internal", "detail": "消息没有写入对方对话。"})

    starter: Callable[[int], None] | None
    if enqueue is False or enqueue is None:
        starter = None
    elif enqueue is True:
        starter = _enqueue_peer_run
    else:
        starter = enqueue
    if starter is not None:
        try:
            starter(run_id)
        except Exception:
            logger.warning("mybot peer enqueue failed run_id=%s", run_id, exc_info=True)
            detail = "消息已记下，但对方暂时没有开始处理。"
            _mark_failed(run_id, detail)
            return peer_receipt(
                {
                    "code": "enqueue_failed",
                    "detail": detail,
                    "bot_id": int(target_bot.id),
                    "bot_name": target_bot.name,
                    "run_id": run_id,
                }
            )
    name = target_bot.name.strip() or f"bot {target_bot.id}"
    return peer_receipt(
        {
            "ok": True,
            "delivered": True,
            "bot_id": int(target_bot.id),
            "bot_name": name,
            "run_id": run_id,
            "detail": f"已发给「{name}」。对方会在自己的对话里处理。",
        }
    )
