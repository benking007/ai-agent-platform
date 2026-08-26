# -*- coding: utf-8 -*-
"""消息通道配置（需 JWT）。

- GET /api/channels            当前用户全部通道；未配置时返回默认三条
                               wechat / email / telegram（enabled=false）
- PUT /api/channels/{type}     更新或创建 {enabled, config?}；type 枚举校验（非法 422）

表 message_channel：user_id + channel_type 唯一（UPSERT）。
一期只做配置占位，不接真实推送。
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
DEFAULT_CHANNELS: tuple = ("wechat", "email", "telegram")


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


@router.get("")
def list_channels(user: dict = Depends(get_current_user)):
    """当前用户全部通道。未配置的通道以默认三条（enabled=false）补齐返回。"""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM message_channel WHERE user_id = ?", (user["id"],)
        ).fetchall()
    configured = {r["channel_type"]: _row_to_dict(r) for r in rows}
    result = []
    for ctype in DEFAULT_CHANNELS:
        if ctype in configured:
            result.append(configured[ctype])
        else:
            result.append(
                {
                    "channel_type": ctype,
                    "enabled": False,
                    "config": {},
                    "created_at": None,
                }
            )
    return result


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
