# -*- coding: utf-8 -*-
"""确定性摘要生成：非 LLM 的证据链终态总结与响应分类。"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from typing import Any

from .text_quality import text_quality_issue

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 常量：终态分类标签
# ---------------------------------------------------------------------------

FINAL = "FINAL"
TOOL_REQUEST = "TOOL_REQUEST"
TRUNCATED = "TRUNCATED"
CONTENT_FILTERED = "CONTENT_FILTERED"
PROTOCOL_ERROR = "PROTOCOL_ERROR"
MAX_ITER_INCOMPLETE = "MAX_ITER_INCOMPLETE"

# ---------------------------------------------------------------------------
# 常量：工具结果标记
# ---------------------------------------------------------------------------

DEDUP_PLACEHOLDER = (
    "[该工具同一参数已调用过，结果相同，勿重复调用；需要新数据请换参数]"
)

EMPTY_RESULT_MARKERS = (
    "未找到搜索结果",
    "查询结果为空",
    "无数据",
)

_TOOL_FAILURE_MARKERS = (
    "工具执行失败",
    "工具执行超时",
    "工具超时",
    "查询失败",
    "搜索失败",
    "抓取失败",
    "上游不可达",
    "暂不可用",
)

# ---------------------------------------------------------------------------
# 常量：正则
# ---------------------------------------------------------------------------

_MARKDOWN_HEADING_RE = re.compile(r"(?m)^\s*#")
_PLAN_TEXT_RE = re.compile(
    r"\b(?:Let me|I (?:will|need|should))\b|"
    r"接下来|我将|我要|首先|现在我需要|让我(?:获取|继续)|接下来补充|"
    r"我先查询|还需要(?:确认|获取)|待补充",
    re.IGNORECASE,
)
_CHINESE_REPORT_FEATURE_RE = re.compile(
    r"报告|分析|结论|建议|风险|行情|数据|价格|涨跌|趋势|观点|估值|持仓|财报|"
    r"机会|市场|摘要|表现|策略|原因|影响|支撑|压力"
)

# ---------------------------------------------------------------------------
# 辅助函数
# ---------------------------------------------------------------------------


def _normalize_finish_reason(finish_reason: Any) -> str:
    """归一化 OpenAI 兼容接口的 finish_reason，未知值原样保留为小写。"""
    return str(finish_reason or "").strip().lower()


def _classify_termination(
    finish_reason: Any,
    calls: list[dict[str, Any]],
    content: str,
) -> str:
    """按 finish_reason / 工具调用 / 内容分类单轮响应。

    ``content`` 保留在签名中是为了让分类的输入契约显式覆盖三元组；
    空内容仍交给 FINAL 分支的过程文本检查处理。
    """
    del content
    if calls:
        return TOOL_REQUEST
    reason = _normalize_finish_reason(finish_reason)
    if reason == "stop":
        return FINAL
    if reason in {"length", "max_tokens"}:
        return TRUNCATED
    if reason == "content_filter":
        return CONTENT_FILTERED
    if reason == "max_iter":
        return MAX_ITER_INCOMPLETE
    # tool_calls/function_call、end_turn、空值及未知值都不能在无 calls 时
    # 被误判为完成：前两类更接近协议错误，end_turn 在 OpenAI 兼容层中
    # 也要求再次确认最终正文。
    return PROTOCOL_ERROR


def _is_plan_like_content(content: str) -> bool:
    """识别没有标题的计划/过程文本，避免把它当作最终报告。"""
    text = str(content or "").strip()
    if not text or _MARKDOWN_HEADING_RE.search(text):
        return False
    return bool(_PLAN_TEXT_RE.search(text)) or (
        len(text) < 80 and not _CHINESE_REPORT_FEATURE_RE.search(text)
    )


def _result_matches_any(text: str, markers: tuple[str, ...]) -> bool:
    return any(m in (text or "") for m in markers)


def _is_document_tool_result(value: str) -> bool:
    return len(value) > 400 or bool(_MARKDOWN_HEADING_RE.search(value))


def _has_explicit_tool_failure_prefix(value: str) -> bool:
    prefixes = (*_TOOL_FAILURE_MARKERS, "fin-data 上游不可达")
    for prefix in prefixes:
        if not value.startswith(prefix):
            continue
        suffix = value[len(prefix) : len(prefix) + 1]
        if not suffix or suffix.isspace() or suffix in ":：（(":
            return True
    return value.startswith("[工具超时]")


def _tool_result_empty(text: str) -> bool:
    """识别短文本业务空结果；长正文中的同名词不算空载荷。"""
    value = str(text or "").strip()
    if not value or _is_document_tool_result(value):
        return False
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        return _result_matches_any(value, EMPTY_RESULT_MARKERS)
    if not isinstance(payload, dict):
        return False
    if (
        payload.get("error")
        or payload.get("ok") is False
        or payload.get("success") is False
    ):
        return False
    if payload.get("ok") is not True and payload.get("success") is not True:
        return False
    data_keys = ("data", "items", "rows", "results")
    present = [key for key in data_keys if key in payload]
    return bool(present) and all(payload.get(key) in (None, [], {}) for key in present)


def _tool_result_failed(text: str) -> bool:
    """识别硬失败；业务空结果与正文回显不计入连续失败。"""
    value = str(text or "").strip()
    if not value:
        return True
    if text_quality_issue(value):
        return True
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        if _is_document_tool_result(value):
            return _has_explicit_tool_failure_prefix(value)
        return _result_matches_any(value, _TOOL_FAILURE_MARKERS)
    if _result_matches_any(value, _TOOL_FAILURE_MARKERS):
        return True
    if payload in (None, [], {}):
        return True
    if isinstance(payload, dict):
        if payload.get("error"):
            return True
        if payload.get("ok") is False or payload.get("success") is False:
            return True
        if payload.get("ok") is True or payload.get("success") is True:
            return False
        data_keys = ("data", "items", "rows", "results")
        present = [key for key in data_keys if key in payload]
        if present and all(payload.get(key) in (None, [], {}) for key in present):
            return True
    return False


# ---------------------------------------------------------------------------
# 主函数
# ---------------------------------------------------------------------------


def build_deterministic_chat_summary(
    user_prompt: str,
    *,
    events: Iterable[Any] | None = None,
    tool_calls: Iterable[str] | None = None,
    reason: str = "",
    elapsed_sec: float | None = None,
    attempt_count: int | None = None,
) -> str:
    """Build the non-LLM, evidence-only terminal summary for ordinary chat.

    This is the last-resort invariant: provider failures, empty tool payloads and
    exhausted budgets must still leave a truthful, non-empty answer.  It never
    infers an investment conclusion from a failed or empty tool response.
    """

    def _field(item: Any, name: str) -> Any:
        if isinstance(item, dict):
            return item.get(name)
        return getattr(item, name, None)

    event_items = list(events or [])
    tool_events: list[tuple[str, str]] = []
    for event in event_items:
        if str(_field(event, "kind") or "") != "tool":
            continue
        text = re.sub(r"\s+", " ", str(_field(event, "text") or "")).strip()
        label = str(_field(event, "label") or "工具").strip() or "工具"
        tool_events.append((label, text))

    specialist_materials: list[str] = []
    specialist_calls: list[str] = []
    for event in event_items:
        if str(_field(event, "kind") or "") != "subagent_terminal":
            continue
        if str(_field(event, "status") or "").lower() not in {"success", "partial"}:
            continue
        summary = re.sub(r"\s+", " ", str(_field(event, "summary") or "")).strip()
        raw_claims = _field(event, "claims")
        claims = raw_claims if isinstance(raw_claims, list) else []
        statements = [
            re.sub(r"\s+", " ", str(item.get("statement") or "")).strip()
            for item in claims
            if isinstance(item, dict) and str(item.get("statement") or "").strip()
        ]
        if not summary and not statements:
            continue
        label = str(
            _field(event, "display_name") or _field(event, "subagent") or "专职子代理"
        ).strip()
        material = "；".join([summary, *statements[:3]])
        specialist_materials.append(f"{label}：{material[:500]}")
        raw_calls = _field(event, "tool_calls")
        if isinstance(raw_calls, list):
            specialist_calls.extend(str(name) for name in raw_calls if str(name))

    failed_events = [
        (label, text)
        for label, text in tool_events
        if text and not text.startswith("[工具跳过]") and _tool_result_failed(text)
    ]
    empty_events = [
        (label, text)
        for label, text in tool_events
        if not text or (
            not text.startswith("[工具跳过]")
            and not _tool_result_failed(text)
            and _tool_result_empty(text)
        )
    ]
    # Tool discovery/navigation is not financial evidence. In particular a
    # successful catalog JSON must not become an "已确认" investment conclusion.
    from .research_evidence import _EXCLUDED as navigation_tools
    valid_tool_events = [
        (label, text)
        for label, text in tool_events
        if text
        and label not in navigation_tools
        and not _tool_result_failed(text)
        and not _tool_result_empty(text)
        and text != DEDUP_PLACEHOLDER
        and not text.startswith("[工具跳过]")
    ]
    tool_materials: list[str] = []
    for label, text in valid_tool_events[-3:]:
        try:
            structured = isinstance(json.loads(text), (dict, list))
        except (ValueError, TypeError):
            structured = False
        excerpt = "已返回结构化数据，尚未完成核验与解读。" if structured else text[:220]
        tool_materials.append(f"{label}：{excerpt}")
    materials = [*tool_materials, *specialist_materials][-6:]
    call_names = [str(name) for name in tool_calls or [] if str(name)]
    if not call_names:
        call_names.extend(specialist_calls)
    call_count = max(len(tool_events), len(call_names))
    unavailable_count = len(failed_events) + len(empty_events)
    material_count = len(valid_tool_events) + len(specialist_materials)
    unreadable_count = sum(bool(text_quality_issue(text)) for _, text in tool_events)
    if material_count:
        data_line = f"- 数据获取：全程取得 {material_count} 条非空资料返回；返回成功不等于结论已核验。"
    else:
        data_line = "- 数据获取：未取得数据；没有可核验的工具材料可用于回答。"

    target = re.sub(r"\s+", " ", str(user_prompt or "")).strip()
    target = re.sub(r"\[图片附件[:：]\s*[^\]\n]+\]", "[图片附件]", target)
    target = target[:300] or "完成本次投资问询"
    detail = re.sub(r"\s+", " ", str(reason or "未产出可用最终正文")).strip()[:300]
    logger.warning("chat fallback summary detail: %s", detail)
    diagnostic = " ".join([detail, *(text for _, text in failed_events)])
    diagnostic_lower = diagnostic.lower()

    main_budget_exhausted = bool(re.search(
        r"墙钟.{0,16}(?:耗尽|到期|截止)|wall_timeout|主执行.{0,16}(?:耗尽|截止)|"
        r"执行窗口.{0,12}(?:耗尽|结束)|收尾.{0,12}独立截止|main.{0,8}deadline",
        detail, re.I,
    ))
    timeout_pattern = r"超时|timeout|timed out|deadline"
    has_timeout = bool(
        (not main_budget_exhausted and re.search(timeout_pattern, detail, re.I))
        or any(re.search(timeout_pattern, text, re.I) for _, text in failed_events)
    )
    has_config_gap = bool(
        re.search(
            r"未配置|配置(?:缺失|缺口)|缺少配置|api[_ -]?key|模型(?:未找到|已禁用)|"
            r"权限不足|点数不足",
            diagnostic_lower,
        )
    )
    has_upstream_failure = bool(
        re.search(
            r"llmerror|上游|provider|connection|网络|请求失败|工具执行失败|"
            r"查询失败|搜索失败|抓取失败|http\s*[45]\d\d|invalid protocol",
            diagnostic_lower,
        )
    )

    elapsed_text = (
        f"{max(0.0, float(elapsed_sec)):.1f} 秒"
        if elapsed_sec is not None
        else "未记录"
    )
    _ = attempt_count  # 轮次仅供内部调用方传入，不再写入对外正文
    lines = [
        "## 本次请求目标",
        f"- {target}",
        "",
        "## 执行情况",
        f"- 总耗时：{elapsed_text}。",
        f"- 工具调用：{call_count} 次；失败或空结果：{unavailable_count} 次。",
        *(
            [f"- 已取得 {len(specialist_materials)} 项可用材料。"]
            if specialist_materials
            else []
        ),
        data_line,
        *([f"- 编码损坏或不可读返回：{unreadable_count} 次，未作为可用资料。"] if unreadable_count else []),
        "",
        "## 未能回答的原因",
    ]
    if main_budget_exhausted:
        lines.append("- 研究执行时间预算已用尽，尚未完成完整分析；不能把阶段性资料当作最终报告。")
    if has_timeout:
        lines.append("- 部分工具或模型调用超时，相关结果未能返回。" if main_budget_exhausted or material_count else "- 工具或上游调用超时，执行窗口内未返回可核验结果。")
    if has_upstream_failure:
        lines.append("- 数据源或模型上游调用失败，未获得稳定响应。")
    if has_config_gap:
        lines.append("- 运行所需的模型、数据源、权限或账户条件存在配置缺口。")
    if not materials:
        lines.append("- 查询无数据：本次未取得数据，无法据此形成事实性结论。")
    if not any((main_budget_exhausted, has_timeout, has_upstream_failure, has_config_gap)):
        lines.append("- 执行未完整完成：本次运行未产出可核验结论，请稍后重试或缩小问题范围。")

    lines.extend(["", "## 已确认的有限结论"])
    if materials:
        lines.append("- 以下仅为已返回资料的摘录，不代表事实已核验或研究已完成：")
        lines.extend(f"  - {item}" for item in materials)
    else:
        lines.append("- 无法确认请求中的事实、数值或投资结论；本总结未编造缺失数据。")

    suggestions: list[str] = []
    if has_config_gap:
        suggestions.append("补齐模型/数据源配置、权限或账户条件后重试")
    if main_budget_exhausted:
        suggestions.append("保留已有资料继续研究，或将问题拆分后重新核验")
    elif has_timeout or has_upstream_failure:
        suggestions.append("待上游恢复后重试失败的数据源")
    if not materials:
        suggestions.append("核对标的代码、市场和日期范围，或缩小查询范围")
    if not suggestions:
        suggestions.append("补充更明确的标的和时间范围后重新核验")
    lines.extend(["", "## 建议下一步", f"- {'；'.join(dict.fromkeys(suggestions))}。"])
    return "\n".join(lines).strip()
