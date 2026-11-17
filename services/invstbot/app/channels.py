# -*- coding: utf-8 -*-
"""消息通道旧占位（需 JWT）。

- PUT /api/channels/{type}     更新或创建 {enabled, config?}；type 枚举校验（非法 422）

表 message_channel：user_id + channel_type 唯一（UPSERT）。
真实通道 CRUD / 投递见 app.notify（notification_* 三表）。
本模块仅保留 PUT，避免设置页开关 404；GET 已由 notify 接管。
"""
from __future__ import annotations

import json
from typing import Dict, Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StrictBool

from .auth import get_current_user
from .db import get_conn

router = APIRouter(prefix="/api/channels", tags=["channels"])

ChannelType = Literal["wechat", "email", "telegram"]


class ChannelPut(BaseModel):
    enabled: StrictBool
    config: Optional[Dict[str, object]] = Field(default=None)


def _row_to_dict(row) -> dict:
    return {
        "channel_type": row["channel_type"],
        "enabled": bool(row["enabled"]),
        "config": json.loads(row["config_json"] or "{}"),
        "created_at": row["created_at"],
    }


@router.put("/{channel_type}")
def upsert_channel(
    channel_type: ChannelType, body: ChannelPut, user: dict = Depends(get_current_user)
):
    """更新或创建通道配置（UPSERT）。channel_type 非法值返回 422。"""
    config_json = json.dumps(body.config or {}, ensure_ascii=False)
    enabled = 1 if body.enabled else 0
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO message_channel (user_id, channel_type, config_json, enabled) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, channel_type) DO UPDATE SET "
            "config_json = excluded.config_json, enabled = excluded.enabled",
            (user["id"], channel_type, config_json, enabled),
        )
        row = conn.execute(
            "SELECT * FROM message_channel WHERE user_id = ? AND channel_type = ?",
            (user["id"], channel_type),
        ).fetchone()
    return _row_to_dict(row)
