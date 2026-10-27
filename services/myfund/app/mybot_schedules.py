# -*- coding: utf-8 -*-
"""按 bot 列出 automation_task，并切换 enabled。

列表只返回 ``bot_id`` 等于路径 bot 的行。``bot_id`` 为空的历史任务仍留在
myfund 账号级自动化里，不混进某个 bot，也不在这里补归属。

通知渠道行复用 ``notification_channel``（飞书/钉钉 Webhook 与其它 IM），
不新增 webhook 触发器，也不在这里改渠道配置。
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool

from .automation import TERMINAL_STATUSES, _raise_if_building, _task_status
from .db import table_columns

_IM_CHANNEL_LABELS = {
    "wechat": "微信",
    "feishu": "飞书",
    "dingtalk": "钉钉",
    "qq": "QQ",
    "telegram": "Telegram",
}
_WEBHOOK_PLATFORMS = frozenset({"feishu", "dingtalk"})


class ScheduleEnabledPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


def _text(value: Any) -> str:
    return str(value or "").strip()


def _schedule_item(row) -> dict[str, Any]:
    keys = row.keys() if hasattr(row, "keys") else []
    notify = row["notify_channel"] if "notify_channel" in keys else None
    bot_id = row["bot_id"] if "bot_id" in keys else None
    return {
        "id": int(row["id"]),
        "bot_id": int(bot_id) if bot_id is not None else None,
        "name": _text(row["name"]),
        "description": _text(row["description"]) if "description" in keys else "",
        "prompt": _text(row["prompt"]) if "prompt" in keys else "",
        "enabled": bool(row["enabled"]),
        "status": _task_status(row),
        "schedule_type": _text(row["schedule_type"]),
        "schedule_value": _text(row["schedule_value"]),
        "timezone": _text(row["timezone"]) if "timezone" in keys else "Asia/Shanghai",
        "notify_channel": _text(notify) or None,
        "task_type": _text(row["task_type"]) if "task_type" in keys else "",
    }


def _notify_channels(conn, user_id: int) -> list[dict[str, Any]]:
    if "platform" not in table_columns(conn, "notification_channel"):
        return []
    rows = conn.execute(
        "SELECT id, platform, enabled FROM notification_channel "
        "WHERE user_id = ? ORDER BY id",
        (int(user_id),),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        platform = _text(row["platform"]).lower()
        if platform not in _IM_CHANNEL_LABELS:
            continue
        out.append(
            {
                "id": int(row["id"]),
                "platform": platform,
                "kind": "webhook" if platform in _WEBHOOK_PLATFORMS else "im",
                "enabled": bool(row["enabled"]),
                "label": _IM_CHANNEL_LABELS[platform],
            }
        )
    return out


def list_schedules(conn, user_id: int, bot_id: int) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM automation_task "
        "WHERE user_id = ? AND bot_id = ? "
        "ORDER BY id DESC",
        (int(user_id), int(bot_id)),
    ).fetchall()
    items = [_schedule_item(row) for row in rows]
    return {
        "items": items,
        "notify_channels": _notify_channels(conn, user_id),
        "enabled_count": sum(1 for item in items if item["enabled"]),
    }


def set_schedule_enabled(
    conn,
    user_id: int,
    bot_id: int,
    task_id: int,
    enabled: bool,
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM automation_task "
        "WHERE id = ? AND user_id = ? AND bot_id = ?",
        (int(task_id), int(user_id), int(bot_id)),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="定时任务不存在")
    _raise_if_building(row)
    status = _task_status(row)
    if status in TERMINAL_STATUSES:
        raise HTTPException(status_code=409, detail="已结束任务不可修改")
    if status == "pending_approval":
        raise HTTPException(status_code=409, detail="待批准任务请先批准或拒绝")
    if status in ("active", "paused"):
        next_status = "active" if enabled else "paused"
    else:
        next_status = status
    conn.execute(
        "UPDATE automation_task SET enabled = ?, status = ? "
        "WHERE id = ? AND user_id = ? AND bot_id = ?",
        (
            1 if enabled else 0,
            next_status,
            int(task_id),
            int(user_id),
            int(bot_id),
        ),
    )
    updated = conn.execute(
        "SELECT * FROM automation_task WHERE id = ?",
        (int(task_id),),
    ).fetchone()
    return _schedule_item(updated)
