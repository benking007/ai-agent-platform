# -*- coding: utf-8 -*-
"""Pydantic request / patch schemas shared by the chat module."""

from __future__ import annotations

from typing import List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .asset_identity import validate_symbols
from .chat_auto_command import _normalize_auto_meta


class AttachmentIn(BaseModel):
    id: str = Field(min_length=8, max_length=64, pattern=r"^[0-9a-fA-F-]{8,64}$")
    kind: Literal["image", "file"] = "file"
    name: Optional[str] = Field(default=None, max_length=256)


class ChatIn(BaseModel):
    # Rolling compatibility: retired client-only controls are ignored, while
    # the published schema contains only server-supported request fields.
    model_config = ConfigDict(extra="ignore")

    # 长消息保护：PRD 未定义 message 长度上限（验收规范取 8000），超长返回 422
    # （Pydantic 自动校验），避免超长 prompt 打爆 harness / 拖垮任务日志。
    # 仅附件、无正文时允许空 message（由 attachments 补齐标记）。
    message: str = Field(default="", max_length=8000)
    model: str = Field(
        default="auto",
        max_length=64,
        description="支持 model 表中的任意 key/backend；auto=表默认模型，图片内容使用配置的视觉模型",
    )
    symbols: Optional[List[str]] = Field(
        default=None,
        max_length=32,
        description="关联标的，如 ['sh600519', '00700']",
    )
    session_id: Optional[Union[int, str]] = Field(
        default=None,
        description="复用 chat_session.session_uuid 续聊；兼容旧数字 id",
    )
    attachments: Optional[List[AttachmentIn]] = Field(
        default=None,
        max_length=8,
        description="已上传附件引用（id=uploads 目录 uuid，服务端映射绝对路径）",
    )
    ask_user_answer: Optional[str] = Field(
        default=None,
        max_length=1000,
        description="对上一轮 ask_user 澄清卡的点选/自定义回答",
    )
    auto_meta: Optional[dict] = Field(
        default=None,
        description=(
            "自动化模板确认参数与 TaskDraft 草案：调度、模板、维度、参数、"
            "universe、输出契约"
        ),
    )

    @field_validator("symbols", mode="before")
    @classmethod
    def normalize_symbols(cls, value: object) -> object:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)) or len(value) > 32:
            return value
        return validate_symbols(value)

    @model_validator(mode="after")
    def _require_message_or_attachments(self):
        if (
            not (self.message or "").strip()
            and not self.attachments
            and not (self.ask_user_answer or "").strip()
        ):
            raise ValueError("消息或附件至少提供一项")
        if self.auto_meta is not None:
            normalized = _normalize_auto_meta(self.auto_meta)
            if normalized is None:
                raise ValueError("auto_meta 调度或 TaskDraft 字段不合法")
            object.__setattr__(self, "auto_meta", normalized)
        return self


class ChatSessionPatch(BaseModel):
    name: Optional[str] = Field(default=None, max_length=128)
    is_pinned: Optional[bool] = None
    is_archived: Optional[bool] = None
