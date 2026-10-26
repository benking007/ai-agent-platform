# -*- coding: utf-8 -*-
"""Expert 派发前任务简报：由本 bot LLM 写成结构化交接，而不是转发用户原话。

只在 live destination=expert（含投递到 peer_bot 的同一 ExpertCall 路径）调用。
失败 / 超时降级为轻量模板，不阻断派发。不改 MYBOT_DECISION_ROUTING 语义。
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Sequence

from .agent_runtime import run_agent
from .db import get_conn

logger = logging.getLogger(__name__)

BRIEF_VERSION = "v1"
DEFAULT_BRIEF_TIMEOUT_SEC = 12.0
_BRIEF_MAX_CHARS = 12_000
_RECENT_TURN_LIMIT = 4
_RECENT_SNIPPET = 240
_BRIEF_MARKERS = ("需求背景", "目标", "需求内容", "实现指引", "交付要求")
_DEFAULT_SYSTEM_EXTRA = (
    "你是用户在 mybot 里创建的一个 bot，只服务当前这条对话。"
    "解释和盯盘，不替用户下单，不承诺收益。"
)


@dataclass(frozen=True)
class DispatchBrief:
    """派发给专家的任务简报 + 审计字段。"""

    text: str
    fallback: bool
    version: str = BRIEF_VERSION
    user_text: str = ""
    exec_text: str = ""


def brief_timeout_sec() -> float:
    raw = os.getenv("MYBOT_BRIEF_TIMEOUT_SEC")
    if raw is None or not str(raw).strip():
        return DEFAULT_BRIEF_TIMEOUT_SEC
    try:
        return max(0.05, float(raw))
    except (TypeError, ValueError):
        logger.warning("invalid MYBOT_BRIEF_TIMEOUT_SEC=%r; using default", raw)
        return DEFAULT_BRIEF_TIMEOUT_SEC


def brief_request_meta(brief: DispatchBrief) -> dict[str, object]:
    """写入 expert_call.request_json 的审计旁路，不进用户主会话气泡。

    真正发出的简报正文由 ``create_expert_call`` 以 ``input_text`` 写入同一 JSON，
    供 pill 内只读对话流读取。主会话仍不展示简报全文。
    """

    return {
        "user_text": brief.user_text,
        "exec_text": brief.exec_text,
        "brief_version": brief.version,
        "brief_fallback": 1 if brief.fallback else 0,
    }


def load_recent_turns(
    *,
    bot_id: int,
    user_id: int,
    before_run_id: int,
    limit: int = _RECENT_TURN_LIMIT,
) -> tuple[str, ...]:
    """同一 bot/用户、本轮之前最近几条，仅取已有 mybot_run 窗口。"""

    cap = max(0, int(limit))
    if cap <= 0:
        return ()
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT user_message, answer FROM mybot_run "
                "WHERE bot_id = ? AND user_id = ? AND id < ? "
                "AND status = 'succeeded' "
                "ORDER BY id DESC LIMIT ?",
                (int(bot_id), int(user_id), int(before_run_id), cap),
            ).fetchall()
    except Exception:  # noqa: BLE001 - 近窗失败不得挡派发
        logger.exception(
            "load recent turns failed bot_id=%s run_id=%s", bot_id, before_run_id
        )
        return ()
    lines: list[str] = []
    for row in reversed(list(rows or ())):
        user = _clip_snippet(str(row["user_message"] or "").strip())
        if user:
            lines.append(f"用户：{user}")
        answer = _clip_snippet(str(row["answer"] or "").strip())
        if answer:
            lines.append(f"助手：{answer}")
    return tuple(lines)


def fallback_dispatch_brief(
    *,
    user_text: str,
    exec_text: str = "",
    recent_context: Sequence[str] = (),
    persona: str = "",
    bot_name: str = "",
) -> DispatchBrief:
    """LLM 失败时的轻量模板：包装用户原话，仍比裸转发好。"""

    raw = (user_text or "").strip()
    work = (exec_text or "").strip() or raw
    title = (bot_name or "").strip() or "Bot"
    background = _background_from_recent(recent_context)
    extra = (persona or "").strip()
    persona_line = f"人设：{extra}\n" if extra else ""
    quoted = _quote_block(work)
    original = ""
    if raw and raw != work:
        original = f"\n用户原话：\n{_quote_block(raw)}\n"
    text = (
        f"## 需求背景\n{background}\n\n"
        f"## 目标\n请专家接手完成本轮深度分析，并给出可核验的结论。\n\n"
        f"## 需求内容\n上游 Bot「{title}」将下列用户需求交给你。\n"
        f"{quoted}{original}\n"
        f"## 实现指引\n"
        f"{persona_line}"
        "根据已有数据与工具作答，禁止编造行情或财报数字。"
        "解释和盯盘，不替用户下单，不承诺收益。\n\n"
        "## 交付要求\n用中文作答；结论先行；必要时列出假设与失效条件。不要复述本简报。"
    )
    return DispatchBrief(
        text=_clip_brief(text),
        fallback=True,
        version=BRIEF_VERSION,
        user_text=raw,
        exec_text=work,
    )


async def compose_dispatch_brief(
    *,
    user_text: str,
    exec_text: str = "",
    persona: str = "",
    bot_name: str = "",
    bot_id: int | None = None,
    user_id: int | None = None,
    run_id: int | None = None,
    recent_context: Sequence[str] | None = None,
    system_extra: str | None = None,
) -> DispatchBrief:
    """用本 bot 的 ``run_agent`` 写结构化中文简报；失败则模板降级。"""

    raw = (user_text or "").strip()
    work = (exec_text or "").strip() or raw
    if recent_context is None and bot_id is not None and user_id is not None and run_id is not None:
        recent = load_recent_turns(
            bot_id=int(bot_id), user_id=int(user_id), before_run_id=int(run_id)
        )
    else:
        recent = tuple(str(item).strip() for item in (recent_context or ()) if str(item).strip())
    try:
        drafted = await asyncio.wait_for(
            _llm_compose_brief(
                user_text=raw,
                exec_text=work,
                persona=persona,
                bot_name=bot_name,
                bot_id=bot_id,
                user_id=user_id,
                recent_context=recent,
                system_extra=system_extra,
            ),
            timeout=brief_timeout_sec(),
        )
    except Exception:  # noqa: BLE001 - 简报失败不得阻断专家派发
        logger.warning(
            "compose_dispatch_brief failed; using fallback run_id=%s",
            run_id,
            exc_info=True,
        )
        return fallback_dispatch_brief(
            user_text=raw,
            exec_text=work,
            recent_context=recent,
            persona=persona,
            bot_name=bot_name,
        )
    if not _usable_brief(drafted, raw, work):
        logger.info("compose_dispatch_brief unusable; using fallback run_id=%s", run_id)
        return fallback_dispatch_brief(
            user_text=raw,
            exec_text=work,
            recent_context=recent,
            persona=persona,
            bot_name=bot_name,
        )
    return DispatchBrief(
        text=_clip_brief(drafted),
        fallback=False,
        version=BRIEF_VERSION,
        user_text=raw,
        exec_text=work,
    )


async def _llm_compose_brief(
    *,
    user_text: str,
    exec_text: str,
    persona: str,
    bot_name: str,
    bot_id: int | None,
    user_id: int | None,
    recent_context: Sequence[str],
    system_extra: str | None,
) -> str:
    title = (bot_name or "").strip() or "Bot"
    extra = (persona or "").strip()
    compliance = (system_extra or "").strip() or _DEFAULT_SYSTEM_EXTRA
    writer = (
        f"你是用户的上游 Bot「{title}」，正在把工作交给专家同事。"
        "不要直接回答用户，不要写给用户看的气泡。"
        "只输出一份简报 Markdown，按需要裁剪章节，空节省略，不要注水。"
        "章节顺序：需求背景、目标、需求内容、实现指引、交付要求。"
        "需求背景：从近窗提炼会话焦点 / 标的 / 约束；没有就写「无更多上下文」。"
        "目标：这一跳要达成什么。"
        "需求内容：转写用户原意，可引用用户原话，但不能只扔原话。"
        "实现指引：建议数据 / 工具 / 分析角度；禁止编造；解释和盯盘，不给买卖指令，不承诺收益。"
        "交付要求：结构、篇幅、语言；必要时写失效条件。"
        f"\n合规与身份：{compliance}"
    )
    if extra:
        writer = f"{writer}\n人设：{extra}"
    prompt = _brief_user_prompt(
        user_text=user_text,
        exec_text=exec_text,
        recent_context=recent_context,
    )
    context: dict[str, object] = {
        "surface": "mybot_dispatch_brief",
        "_accept_short_final": True,
        "_agent_run": {"surface": "mybot_dispatch_brief"},
        "_input_gate_text": exec_text or user_text,
    }
    if user_id is not None:
        context["user_id"] = int(user_id)
    if bot_id is not None:
        context["bot_id"] = int(bot_id)
    result = await run_agent(
        "auto",
        prompt,
        role="invest",
        persona=extra or None,
        context=context,
        system_extra=writer,
        max_iter=1,
        tools_allowlist=[],
    )
    answer = str(getattr(result, "answer", "") or "").strip()
    if answer:
        return answer
    error = str(getattr(result, "error", "") or "").strip()
    reason = str(getattr(result, "finish_reason", "") or "").strip()
    raise RuntimeError(error or reason or "empty_brief")


def _brief_user_prompt(
    *,
    user_text: str,
    exec_text: str,
    recent_context: Sequence[str],
) -> str:
    parts = ["请根据下列材料写任务简报，不要直接回答用户。"]
    if recent_context:
        parts.append("近窗：\n" + "\n".join(f"- {item}" for item in recent_context))
    else:
        parts.append("近窗：无更多上下文")
    parts.append(f"本轮执行文本：\n{exec_text}")
    if user_text and user_text != exec_text:
        parts.append(f"用户原话：\n{user_text}")
    return "\n\n".join(parts)


def _usable_brief(text: str, user_text: str, exec_text: str) -> bool:
    body = (text or "").strip()
    if len(body) < 24:
        return False
    if body == (user_text or "").strip() or body == (exec_text or "").strip():
        return False
    if any(marker in body for marker in _BRIEF_MARKERS):
        return True
    return len(body) >= 80


def _background_from_recent(recent_context: Sequence[str]) -> str:
    lines = [str(item).strip() for item in recent_context if str(item).strip()]
    if not lines:
        return "无更多上下文"
    return "近窗：\n" + "\n".join(f"- {item}" for item in lines)


def _quote_block(text: str) -> str:
    body = (text or "").strip() or "（空）"
    return "\n".join(f"> {line}" if line else ">" for line in body.splitlines())


def _clip_snippet(text: str) -> str:
    if len(text) <= _RECENT_SNIPPET:
        return text
    return text[: _RECENT_SNIPPET - 1] + "…"


def _clip_brief(text: str) -> str:
    body = (text or "").strip()
    if len(body) <= _BRIEF_MAX_CHARS:
        return body
    return body[: _BRIEF_MAX_CHARS - 12] + "\n…(已截断)"
