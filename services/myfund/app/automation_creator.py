# -*- coding: utf-8 -*-
"""任务创建者（Task Creator）：把用户需求转成自由任务 prompt。

实际角色注入以 app.agent_prompts.CREATOR_SYSTEM_PROMPT 为准；
本模块 TASK_CREATOR_SYSTEM 只做兜底说明。
generate 不落库；任何失败降级本地建议模板，保证调用方永不 500。
"""
from __future__ import annotations

import logging
import time
from typing import Any, Mapping, Optional

from .agent_prompts import CREATOR_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

# 兜底说明：实际 system prompt 以 agent_prompts.CREATOR_SYSTEM_PROMPT 为准。
TASK_CREATOR_SYSTEM = CREATOR_SYSTEM_PROMPT

_HARD_FALLBACK = (
    "## 目标\n"
    "执行「{name}」：{description}\n\n"
    "## 标的\n{symbols}\n\n"
    "## 参数\n按任务定义中的阈值、频率和通知设置执行；未提供的参数不得编造。\n\n"
    "## 完成判据\n给出明确结论及关键证据；数据缺失时写明缺口。\n"
)


def _symbols_text(symbols: Any) -> str:
    if isinstance(symbols, str):
        return symbols.strip() or "（未指定标的）"
    if isinstance(symbols, (list, tuple)):
        parts = [str(s).strip() for s in symbols if str(s).strip()]
        return "、".join(parts) if parts else "（未指定标的）"
    return "（未指定标的）"


def assemble_user_need(req: Mapping[str, Any]) -> str:
    """名称 / 说明 / 类型 / 标的 → 一段需求描述。"""
    name = str(req.get("name") or "").strip() or "未命名任务"
    description = str(req.get("description") or "").strip() or "（无补充说明）"
    task_type = str(req.get("task_type") or "").strip() or "（未指定类型）"
    symbols = _symbols_text(req.get("symbols"))
    return (
        "请把以下需求改写为清晰、简洁的自动化任务提示词。"
        "建议说明目标、标的、参数、完成判据；这是软引导，不要求固定标题或长度。"
        "不要写无关的工具目录、通用执行步骤或重复内容。\n"
        f"名称：{name}\n"
        f"说明：{description}\n"
        f"类型：{task_type}\n"
        f"标的：{symbols}\n"
    )


def extract_four_sections(answer: str) -> str:
    """兼容旧函数名；自由化后只做空白清理，不校验标题或长度。"""
    return (answer or "").strip()


def fallback_task_prompt(req: Optional[Mapping[str, Any]] = None) -> str:
    """本地建议模板；再失败则硬编码通用模板，保证非空。"""
    req = req or {}
    name = str(req.get("name") or "").strip()
    description = str(req.get("description") or "").strip()
    task_type = str(req.get("task_type") or "").strip() or "W6_SCHEDULED_REPORT"
    symbols = req.get("symbols")
    if not isinstance(symbols, list):
        symbols = []
    try:
        from .automation import render_task_prompt

        text = render_task_prompt(
            task_type, name=name, description=description, symbols=symbols
        )
        if text and text.strip():
            return text.strip()
    except Exception as exc:
        logger.warning("task creator 模板渲染失败: %s", exc)
    symbols_text = _symbols_text(symbols)
    return (
        _HARD_FALLBACK.replace("{name}", name or "未命名任务")
        .replace("{description}", description or "（无补充说明）")
        .replace("{symbols}", symbols_text)
    ).strip()


def generate_task_prompt(
    req: Mapping[str, Any], user_id: Optional[int] = None
) -> str:
    """组装需求 → creator；失败则本地精简模板。永不抛给 API。"""
    payload = req or {}
    try:
        need = assemble_user_need(payload)
        from .automation_runner import charge_llm_result, invoke_agent

        try:
            parsed = invoke_agent(need, role="creator", user_id=user_id)
        except Exception as exc:
            logger.warning("task creator 调用异常: %s", exc)
            return fallback_task_prompt(payload)

        if not parsed or not parsed.get("ok"):
            return fallback_task_prompt(payload)
        answer = parsed.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            return fallback_task_prompt(payload)
        try:
            request_key = str(
                payload.get("request_id")
                or payload.get("task_id")
                or payload.get("id")
                or "request"
            ).strip() or "request"
            charge_llm_result(
                user_id,
                parsed,
                need,
                ref_id=f"gen:{request_key}:{time.time_ns()}",
            )
        except Exception:
            logger.exception(
                "charge creator generate points failed user_id=%s", user_id
            )
        return extract_four_sections(answer)
    except Exception as exc:
        logger.warning("task creator 降级: %s", exc)
        try:
            return fallback_task_prompt(payload)
        except Exception:
            return fallback_task_prompt({})
