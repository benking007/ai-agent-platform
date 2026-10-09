# -*- coding: utf-8 -*-
"""Agent 核心类型定义：事件、结果、错误与回调协议。"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# AgentEvent.kind 全集。与 chat.py `_is_reason_event` 的兼容关系：
#   tool      → 显式非 reason（工具活动）
#   thinking  → 显式 reason（实质文本保留；「分析中」3 字被 ≥6 过滤）
#   answer    → 显式非 reason（终答走 payload.answer）
#   error     → 显式非 reason（门禁/运行失败）
#   todo      → 显式非 reason（循环前计划快照）
#   todo_step → 显式非 reason（仅本轮执行过工具且存在对应计划项时发送）
#   todo_clear → 显式非 reason（清除已有计划；供编排器/前端协议使用）
#   answer_delta / answer_reset → 轮询通道中的临时正文，不进入终态 events
#   answer_draft_progress → 初稿隐藏时的字数进度，同样只在轮询通道
#   answer_stream_fallback → 上游不支持完整 SSE 时的非阻塞降级提示
EVENT_KINDS = (
    "thinking",
    "tool",
    "answer",
    "error",
    "todo",
    "todo_step",
    "todo_clear",
    "answer_delta",
    "answer_reset",
    "answer_draft_progress",
    "answer_stream_fallback",
)

EventCallback = Callable[["AgentEvent"], Any]


class AgentError(Exception):
    """角色约束文件缺失或不可读。调用方应视为配置错误，不要当普通回答。"""

    def __init__(self, message: str) -> None:
        self.message = (message or "agent error").strip()[:400]
        super().__init__(self.message)


@dataclass
class AgentEvent:
    kind: str
    text: str
    icon: str | None = None
    label: str | None = None
    items: list | None = None
    index: int | None = None
    total: int | None = None
    seq: int | None = None
    ts: int = field(default_factory=lambda: int(time.time() * 1000))
    duration_ms: int | None = None
    metadata: dict[str, Any] | None = None
    status: str | None = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "kind": self.kind,
            "text": self.text,
            "icon": self.icon,
            "label": self.label,
        }
        if self.items is not None:
            payload["items"] = self.items
        if self.index is not None:
            payload["index"] = self.index
        if self.total is not None:
            payload["total"] = self.total
        if self.seq is not None:
            payload["seq"] = self.seq
        payload["ts"] = self.ts
        if self.duration_ms is not None:
            payload["durationMs"] = self.duration_ms
        if self.kind == "tool":
            payload["status"] = self.status or "completed"
        elif self.status is not None:
            payload["status"] = self.status
        if self.metadata:
            payload.update(
                {
                    key: value
                    for key, value in self.metadata.items()
                    if key not in payload
                }
            )
        return payload


def _empty_usage() -> dict[str, int]:
    return {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "cached_input_tokens": 0,
        "prompt_cache_hit_tokens": 0,
        "prompt_cache_miss_tokens": 0,
        "input_tokens": 0,
        "output_tokens": 0,
    }


@dataclass
class AgentResult:
    answer: str
    events: list[AgentEvent] = field(default_factory=list)
    usage: dict = field(default_factory=_empty_usage)
    tool_calls: list[str] = field(default_factory=list)
    finish_reason: str = ""
    error: str | None = None
    # 兼容 automation_runner 的运行观测；运行时不再统计取数次数，始终使用默认值 0。
    fetch_calls: int = 0
    llm_round_ms: list[float] = field(default_factory=list)
    trace_id: str | None = None
