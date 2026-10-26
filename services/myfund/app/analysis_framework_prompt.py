# -*- coding: utf-8 -*-
"""把已登记分析框架预注入 invest / expert 的系统提示，并校验章节覆盖。

普通对话此前只在模型自己调用 ``load_analysis_guide`` 时才看得到框架，
常驻的「结论 → 分项 → 主要公开来源」会盖过模块 A–L。这里在模型开跑前
由代码选定 guide、写入 system。交付前最多按覆盖结果重写一次；仍有缺模块时
交付当前稿，不清空答案。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

logger = logging.getLogger(__name__)

from .asset_registry import get_asset_registry
from .guides_files import guide_output_bundle
from .report_quality import assess_guide_module_coverage

FRAMEWORK_CONTRACT_MARK = "<!-- analysis-framework:start -->"
FRAMEWORK_SECTION_MAX_CHARS = 16_000
GUIDE_COVERAGE_FINISH_REASON = "guide_coverage"

_GENERIC_STRUCTURE_LINE = (
    "输出结构：结论 → 分项分析 → 末尾单独一小节「主要公开来源」。"
)
_GENERIC_SOURCE_LINE = (
    "数据来源只在末尾单独一小节「主要公开来源」中呈现；正文不得穿插来源说明。"
    "该小节可写人类可读名称、时间和官方公开 http(s) URL。"
)
_GENERIC_ENDPOINT_LINE = (
    "禁止输出内部端点、内网地址、IP、端口、API 路径；"
    "公开数据来源 URL 仅允许放在「主要公开来源」小节。"
)
_FRAMEWORK_STRUCTURE_LINE = (
    "输出结构：严格按本提示末尾已注入的分析框架模块书写；"
    "不得改用「结论 → 分项分析 → 主要公开来源」三段式。"
)
_FRAMEWORK_SOURCE_LINE = (
    "数据来源写在框架指定的覆盖或限制模块中，可写人类可读名称、时间和官方公开 "
    "http(s) URL；不要另起「主要公开来源」总结构替代框架模块。"
)
_FRAMEWORK_ENDPOINT_LINE = "禁止输出内部端点、内网地址、IP、端口或内部 API 路径。"

_ANALYSIS_CUE_RE = re.compile(
    r"分析|评价|诊断|比较|对比|研究|研判|怎么看|怎么样|如何看|"
    r"还能持有|还能拿|值不值得|值不值|值得买|投资价值|"
    r"深度研报|完整报告|全面分析|走势|贵不贵|为什么涨|为什么跌|"
    r"大涨|大跌|还能买|展望|归因|配置"
)
_POINT_LOOKUP_RE = re.compile(
    r"现价|多少钱|最新价|报价多少|涨跌多少|单日涨跌|一根K|今开|昨收|"
    r"现在.{0,8}(?:多少|价格|金价|股价|净值)|"
    r"(?:金价|股价|净值|价格).{0,6}多少"
)
_AUTO_TASK_RE = re.compile(r"(?:^|\n)\s*@auto\b|任务构建者流程", re.IGNORECASE)


def framework_channel_active(
    role: str | None,
    context: Mapping[str, Any] | None,
    mode: str | None = None,
) -> bool:
    """只覆盖 myfund 普通投资对话和 expert 分析，不动 mybot / 编排成稿。"""

    if str(role or "").strip().lower() != "invest":
        return False
    if str(mode or "").strip().lower() == "workflow":
        return False
    if not isinstance(context, Mapping):
        return False
    if context.get("_accept_short_final") or context.get("_report_harness"):
        return False
    if context.get("_workflow_runtime") or context.get("_specialist_subagent"):
        return False
    if context.get("_orchestrated_chat_child"):
        return False
    if isinstance(context.get("_parent_supplement_token_budget"), Mapping):
        return False
    surface = str(context.get("surface") or "")
    if surface.startswith("mybot"):
        return False
    return surface == "expert" or "_chat_gate_config" in context


def select_framed_guide_type(
    request_text: str,
    symbols: Sequence[str] | None = None,
) -> str | None:
    """识别应套用哪一份已登记框架；点价、自动化和因子点查不套。"""

    text = str(request_text or "").strip()
    if not text or _AUTO_TASK_RE.search(text):
        return None
    try:
        from .factor_catalog import is_explicit_factor_lookup

        if is_explicit_factor_lookup(text):
            return None
    except Exception:
        logger.debug("factor lookup check skipped", exc_info=True)
    if not _ANALYSIS_CUE_RE.search(text):
        return None
    if _POINT_LOOKUP_RE.search(text) and not re.search(r"分析|诊断|研究|研判", text):
        return None

    registry = get_asset_registry()
    guide_types = set(registry.guide_types)
    ordered: list[str] = []
    for name, _start, _keyword in registry.guide_keyword_hits(text):
        if name in guide_types and name not in ordered:
            ordered.append(name)
    specific = [name for name in ordered if name != "macro"]
    if specific:
        return specific[0]
    if ordered:
        return ordered[0]
    for name in registry.resolve_types(text, symbols):
        if name in guide_types:
            return name
    return None


def _module_line(module: Mapping[str, Any]) -> str:
    module_id = str(module.get("module_id") or "").strip()
    title = str(module.get("title") or "").strip()
    if module_id and title:
        return f"模块 {module_id}：{title}"
    return str(module.get("label") or title or module_id)


def _required_modules(modules: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [item for item in modules if item.get("required") is not False]


def framework_answer_accepted(answer: str, modules: Sequence[Mapping[str, Any]]) -> bool:
    """必答模块要么写了实质内容，要么明确披露缺口。"""

    required = _required_modules(modules)
    if not required:
        return True
    coverage = assess_guide_module_coverage(answer, required)
    return not list(coverage.get("unaccounted_modules") or [])


def framework_missing_labels(
    answer: str, modules: Sequence[Mapping[str, Any]]
) -> list[str]:
    required = _required_modules(modules)
    if not required:
        return []
    coverage = assess_guide_module_coverage(answer, required)
    labels: list[str] = []
    for item in coverage.get("unaccounted_modules") or []:
        if not isinstance(item, Mapping):
            continue
        label = _module_line(item)
        if label and label not in labels:
            labels.append(label)
    return labels


def framework_repair_instruction(
    answer: str, modules: Sequence[Mapping[str, Any]]
) -> str:
    labels = framework_missing_labels(answer, modules)
    listed = "、".join(labels) if labels else "（见已注入框架）"
    return (
        "上一稿缺少分析框架的必答模块，不能交付。"
        "请重写完整回答，保留已核实事实，不要调用工具，也不要改回"
        "「结论 → 分项分析 → 主要公开来源」三段式。"
        "每个缺失模块都要做成 Markdown 二级标题，标题里写出模块名称；"
        "没有数据时在该节写明数据不足或缺口，禁止整节省略。\n"
        f"缺失模块：{listed}"
    )


def framework_refusal_message(
    answer: str, modules: Sequence[Mapping[str, Any]]
) -> str:
    """覆盖仍不足时的诊断文案，只记日志，不替换已经生成的回答。"""

    labels = framework_missing_labels(answer, modules)
    if not labels:
        return "分析未覆盖框架必答模块"
    shown = labels[:12]
    message = "分析未覆盖框架必答模块：" + "、".join(shown)
    if len(labels) > len(shown):
        message += f" 等 {len(labels)} 项"
    return message


def retain_framework_answer(
    draft: str,
    humanized: str,
    framework: Mapping[str, Any] | None,
) -> str:
    """润色若拆掉框架章节，交回门禁已通过的原稿。"""

    if not isinstance(framework, Mapping) or not framework.get("active"):
        return humanized
    modules = [
        item
        for item in framework.get("modules") or []
        if isinstance(item, Mapping)
    ]
    if framework_answer_accepted(humanized, modules):
        return humanized
    return draft


def _render_contract(bundle: Mapping[str, Any], *, label: str) -> str:
    modules = [item for item in bundle.get("modules") or [] if isinstance(item, Mapping)]
    required = _required_modules(modules)
    optional = [item for item in modules if item.get("required") is False]
    section = str(bundle.get("section_text") or "").strip()
    if len(section) > FRAMEWORK_SECTION_MAX_CHARS:
        section = section[:FRAMEWORK_SECTION_MAX_CHARS].rstrip() + "\n…(框架输出章节已截断)"
    lines = [
        FRAMEWORK_CONTRACT_MARK,
        f"【分析框架契约 · {bundle.get('guide_type')} · {bundle.get('filename')}】",
        (
            f"本轮是{label}分析。代码已加载上列框架的输出章节，这是唯一成稿结构。"
            "不必为了拿到结构再调用 load_analysis_guide；该工具仍可用来核对全文和取数路径。"
        ),
        "必答模块都要作为 Markdown 二级标题出现，标题包含下面的模块名称。",
        "缺数据时保留标题，并写明数据不足、缺口或未覆盖，禁止整节省略。",
        "必答模块：",
    ]
    lines.extend(f"- {_module_line(item)}" for item in required)
    if optional:
        lines.append("以下模块按框架标注为条件触发，与本问无关时可省略：")
        lines.extend(f"- {_module_line(item)}" for item in optional)
    lines.extend(["", "框架输出章节原文：", section])
    return "\n".join(lines).strip()


def prepare_invest_framework(
    system_prompt: str,
    request_text: str,
    symbols: Sequence[str] | None = None,
    *,
    role: str | None,
    context: Mapping[str, Any] | None,
    mode: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """命中框架化分析时替换通用三段式，并把模块契约附在 system 末尾。"""

    prompt = str(system_prompt or "")
    if not framework_channel_active(role, context, mode):
        return prompt, None
    if FRAMEWORK_CONTRACT_MARK in prompt:
        return prompt, None
    guide_type = select_framed_guide_type(request_text, symbols)
    if not guide_type:
        return prompt, None
    bundle = guide_output_bundle(guide_type)
    modules = [
        dict(item)
        for item in bundle.get("modules") or []
        if isinstance(item, Mapping)
    ]
    section = str(bundle.get("section_text") or "").strip()
    if bundle.get("status") != "guide" or not modules or not section:
        return prompt, None
    label = get_asset_registry().type_label(guide_type) or guide_type
    rewritten = prompt
    for old, new in (
        (_GENERIC_STRUCTURE_LINE, _FRAMEWORK_STRUCTURE_LINE),
        (_GENERIC_SOURCE_LINE, _FRAMEWORK_SOURCE_LINE),
        (_GENERIC_ENDPOINT_LINE, _FRAMEWORK_ENDPOINT_LINE),
    ):
        if old in rewritten:
            rewritten = rewritten.replace(old, new, 1)
    contract = _render_contract({**bundle, "modules": modules}, label=label)
    meta = {
        "active": True,
        "guide_type": guide_type,
        "label": label,
        "filename": str(bundle.get("filename") or ""),
        "modules": modules,
    }
    return f"{rewritten.rstrip()}\n\n{contract}", meta
