# -*- coding: utf-8 -*-
"""任务创建者（Task Creator）：把用户需求转成四段式任务 prompt。

实际角色注入以 scripts/agim_ask.mjs 的 CREATOR_SYSTEM_PROMPT 为准；
本模块 TASK_CREATOR_SYSTEM 只做兜底说明，不注入 subprocess。
generate 不落库；任何失败降级本地四段模板，保证调用方永不 500。
"""
from __future__ import annotations

import json
import logging
import subprocess
from typing import Any, Mapping, Optional

from . import config

logger = logging.getLogger(__name__)

ASK_TIMEOUT_SEC = 120
PROCESS_TIMEOUT_SEC = 180

# 兜底说明：实际 ephemeralContext 以 mjs CREATOR_SYSTEM_PROMPT 为准，勿双维护全文。
TASK_CREATOR_SYSTEM = (
    "你是 myfund 的任务创建者（Task Creator）。"
    "职责：把用户对自动化任务的需求转写为可直接交给执行 agent 的完整任务提示词，"
    "必须含四部分：目标 / 任务内容 / 自检方式 / 输出约束。"
    "实际注入以 scripts/agim_ask.mjs 的 CREATOR_SYSTEM_PROMPT 为准。"
)

FOUR_HEADINGS = ("目标", "任务内容", "自检方式", "输出约束")

_HARD_FALLBACK = (
    "## 目标\n"
    "执行任务「{name}」。标的：{symbols}。\n"
    "补充说明：{description}\n\n"
    "## 任务内容\n"
    "- 所需数据：按任务说明拉取行情、资讯、公告或财务。\n"
    "- 工具/技能：fin-data 只读工具；缺数据写明未取到。\n"
    "- 执行步骤：确认标的 → 取数 → 归纳变化 → 给出观察点。\n\n"
    "## 自检方式\n"
    "- 核对是否覆盖关键事实；缺数据写明「未取到」。\n"
    "- 复读全文：有无买卖建议、无来源数字。\n\n"
    "## 输出约束\n"
    "- 使用 Markdown。不做买卖建议。\n"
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
        "请根据以下自动化任务需求，撰写可直接交给执行 agent 的完整任务提示词。\n"
        f"名称：{name}\n"
        f"说明：{description}\n"
        f"类型：{task_type}\n"
        f"标的：{symbols}\n"
    )


def _parse_ask_json(stdout: str) -> Optional[dict]:
    if not stdout:
        return None
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _has_four_sections(text: str) -> bool:
    if not text:
        return False
    return all(key in text for key in FOUR_HEADINGS)


def extract_four_sections(answer: str) -> str:
    """含四部分标题则原样返回（即使不以「# 目标」开头）；否则尝试抽取。"""
    text = (answer or "").strip()
    if not text:
        return ""
    if _has_four_sections(text):
        return text
    for marker in ("# 目标", "## 目标"):
        idx = text.find(marker)
        if idx >= 0:
            chunk = text[idx:].strip()
            if _has_four_sections(chunk):
                return chunk
    return ""


def fallback_task_prompt(req: Optional[Mapping[str, Any]] = None) -> str:
    """本地 W1–W6 四段模板；再失败则硬编码四段。保证非空。"""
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
        if text and _has_four_sections(text):
            return text
    except Exception as exc:
        logger.warning("task creator 模板渲染失败: %s", exc)
    symbols_text = _symbols_text(symbols)
    return (
        _HARD_FALLBACK.replace("{name}", name or "未命名任务")
        .replace("{description}", description or "（无补充说明）")
        .replace("{symbols}", symbols_text)
    )


def build_creator_argv(need: str) -> list[str]:
    return [
        config.AGIM_NODE,
        config.AGIM_CLI_ENTRY,
        "--role",
        "creator",
        "--prompt",
        need,
        "--json",
        "--timeout",
        str(ASK_TIMEOUT_SEC),
    ]


def generate_task_prompt(req: Mapping[str, Any]) -> str:
    """组装需求 → 调 agim_ask --role creator；失败则本地四段模板。永不抛给 API。"""
    payload = req or {}
    try:
        need = assemble_user_need(payload)
        argv = build_creator_argv(need)
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=PROCESS_TIMEOUT_SEC,
            )
        except subprocess.TimeoutExpired:
            logger.warning("task creator 进程超时（%ss）", PROCESS_TIMEOUT_SEC)
            return fallback_task_prompt(payload)
        except Exception as exc:
            logger.warning("task creator 进程异常: %s", exc)
            return fallback_task_prompt(payload)

        if proc.returncode != 0:
            return fallback_task_prompt(payload)
        parsed = _parse_ask_json(proc.stdout or "")
        if not parsed or not parsed.get("ok"):
            return fallback_task_prompt(payload)
        answer = parsed.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            return fallback_task_prompt(payload)
        cleaned = extract_four_sections(answer)
        if cleaned:
            return cleaned
        return fallback_task_prompt(payload)
    except Exception as exc:
        logger.warning("task creator 降级: %s", exc)
        try:
            return fallback_task_prompt(payload)
        except Exception:
            return fallback_task_prompt({})
