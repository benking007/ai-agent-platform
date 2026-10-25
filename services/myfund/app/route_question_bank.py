# -*- coding: utf-8 -*-
"""mybot 路由题库：Jev 式并行三题（choice / noul / score）。

题库是数据常量，不是运行时关键词表。P0 内置 v1；P1 把纠偏写入
``route_example``，不静默改本题库或关键词表。P3 把人工确认的 criteria
发成新的 ``bank_version``；在线决策只加载已发布版本。
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

BANK_ID = "route_question_bank"
BANK_VERSION = "v1"
_BANK_VERSION_RE = re.compile(r"^v[1-9]\d*$")

ROUTE_OPTIONS = (
    "local_lookup",
    "local_chat",
    "expert_research",
    "expert_strategy",
    "expert_factor",
    "expert_watch",
    "clarify",
)

# 版本化 JSON：加载后只读使用。改选项必须升 version。
ROUTE_QUESTION_BANK_V1: dict[str, Any] = {
    "id": BANK_ID,
    "version": BANK_VERSION,
    "status": "published",
    "questions": [
        {
            "id": "route",
            "type": "choice",
            "prompt": "本轮用户消息应走哪条执行面？",
            "options": [
                {
                    "id": "local_lookup",
                    "label": "查数即可",
                    "destination": "local",
                    "criteria": (
                        "用户只要现价、仓位、自选、日线、估值或大盘指数等"
                        "一查就有的数据，没有分析、策略或研报诉求。"
                    ),
                    "examples": ["600519 现价", "看仓位", "自选"],
                },
                {
                    "id": "local_chat",
                    "label": "短答闲聊或轻解释",
                    "destination": "local",
                    "criteria": (
                        "身份介绍、问候、帮助，或一句轻解释即可。"
                        "半分析口令（值不值得买、基本面对比、今天怎么走）"
                        "默认也留在这里，并提示「要研报可以说请专家」。"
                    ),
                    "examples": ["你好", "你是谁", "再看一眼", "今天怎么走（短）"],
                },
                {
                    "id": "expert_research",
                    "label": "深度分析 / 研报 / 尽调",
                    "destination": "expert",
                    "criteria": (
                        "显式要深度分析、研报、尽调、全面/详细分析，"
                        "或长文多维研究。不含策略创建、因子选股或盯盘提案。"
                    ),
                    "examples": ["写一份深度研报", "请专家", "深入研究茅台"],
                },
                {
                    "id": "expert_strategy",
                    "label": "自动化 / 策略创建",
                    "destination": "expert",
                    "criteria": "用户要做成可运行的自动化策略或任务，而不是只问一句看法。",
                    "examples": ["帮我做一个自动化策略", "这种该走自动化"],
                },
                {
                    "id": "expert_factor",
                    "label": "因子 / 选股 / 复盘",
                    "destination": "expert",
                    "criteria": (
                        "因子构建、选股扫描、操作复盘。"
                        "「自选股」不是选股，应走 local_lookup。"
                    ),
                    "examples": ["帮我做一个因子", "帮我选股", "复盘本周操作"],
                },
                {
                    "id": "expert_watch",
                    "label": "盯盘提醒 / 定时条件",
                    "destination": "expert",
                    "criteria": "条件触发提醒或定时盯盘，通常会落到提案/自动化。",
                    "examples": ["盯着茅台跌破 1300 提醒我"],
                },
                {
                    "id": "clarify",
                    "label": "意图不清",
                    "destination": "clarify",
                    "criteria": "消息过短、指代不明或无法判断该查数还是升专家，应先追问一句。",
                    "examples": ["嗯？", "帮我弄一下"],
                },
            ],
        },
        {
            "id": "needs_expert",
            "type": "noul",
            "prompt": "是否必须走 ExpertCall？",
            "yes": {
                "label": "yes",
                "criteria": "必须 ExpertCall：深度研报、策略/自动化、因子/选股/复盘、盯盘提案。",
            },
            "no": {
                "label": "no",
                "criteria": "Bot 可独立完成：查数、短答闲聊、轻解释；意图不清时先追问。",
            },
        },
        {
            "id": "complexity",
            "type": "score",
            "prompt": "完成该请求需要的复杂度。",
            "min": 0,
            "max": 3,
            "levels": [
                {
                    "value": 0,
                    "label": "一查就有",
                    "criteria": "单次工具调用即可返回答案（行情/持仓/自选/日线/估值）。",
                },
                {
                    "value": 1,
                    "label": "短答够用",
                    "criteria": "身份介绍、闲聊，或一句轻解释/追问。",
                },
                {
                    "value": 2,
                    "label": "要多步分析",
                    "criteria": "需要多步推理或对照，但尚未到策略、自动化或研报。",
                },
                {
                    "value": 3,
                    "label": "要策略/自动化/研报",
                    "criteria": "策略创建、盯盘提案、深度研报或尽调。",
                },
            ],
        },
    ],
}


def is_bank_version(version: str) -> bool:
    return bool(_BANK_VERSION_RE.fullmatch(str(version or "").strip()))


def parse_bank_version(version: str) -> int:
    text = str(version or "").strip()
    if not is_bank_version(text):
        raise ValueError(f"unsupported route_question_bank version: {version}")
    return int(text[1:])


def next_bank_version(version: str) -> str:
    return f"v{parse_bank_version(version) + 1}"


def load_route_question_bank(version: str = BANK_VERSION) -> dict[str, Any]:
    """返回内置版本题库的深拷贝；未知内置版本抛 ValueError。

    在线决策应走 ``mybot_route_bank.load_online_question_bank``，以便加载
    已发布的 ``bank_version``，而不是未发布草稿。
    """
    if version != BANK_VERSION:
        raise ValueError(f"unsupported route_question_bank version: {version}")
    bank = json.loads(json.dumps(ROUTE_QUESTION_BANK_V1, ensure_ascii=False))
    return validate_route_question_bank(bank)


def validate_route_question_bank(bank: Mapping[str, Any]) -> dict[str, Any]:
    """校验题库结构：三道题、七个 route 选项、noul、0–3 分；version 为 vN。"""
    if not isinstance(bank, Mapping):
        raise ValueError("route_question_bank must be an object")
    if bank.get("id") != BANK_ID:
        raise ValueError("route_question_bank.id must be route_question_bank")
    if not is_bank_version(str(bank.get("version") or "")):
        raise ValueError("route_question_bank.version must be vN")
    questions = bank.get("questions")
    if not isinstance(questions, list) or len(questions) != 3:
        raise ValueError("route_question_bank.questions must have exactly 3 items")
    by_id = {}
    for item in questions:
        if not isinstance(item, Mapping) or not item.get("id"):
            raise ValueError("each question needs an id")
        by_id[str(item["id"])] = item

    route = by_id.get("route")
    if route is None or route.get("type") != "choice":
        raise ValueError("question route must be type=choice")
    options = route.get("options") or []
    option_ids = [str(opt.get("id")) for opt in options]
    if option_ids != list(ROUTE_OPTIONS):
        raise ValueError(f"route options must be {ROUTE_OPTIONS}, got {option_ids}")
    for opt in options:
        if not str(opt.get("criteria") or "").strip():
            raise ValueError(f"route option {opt.get('id')} missing criteria")

    needs = by_id.get("needs_expert")
    if needs is None or needs.get("type") != "noul":
        raise ValueError("question needs_expert must be type=noul")
    for side in ("yes", "no"):
        payload = needs.get(side) or {}
        if not str(payload.get("criteria") or "").strip():
            raise ValueError(f"needs_expert.{side} missing criteria")

    complexity = by_id.get("complexity")
    if complexity is None or complexity.get("type") != "score":
        raise ValueError("question complexity must be type=score")
    levels = complexity.get("levels") or []
    values = [int(level.get("value")) for level in levels]
    if values != [0, 1, 2, 3]:
        raise ValueError(f"complexity levels must be 0..3, got {values}")
    return dict(bank)


def bank_as_json(version: str = BANK_VERSION) -> str:
    return json.dumps(load_route_question_bank(version), ensure_ascii=False, indent=2)
