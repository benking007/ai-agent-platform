# -*- coding: utf-8 -*-
"""旧「深度分析」路径：拆解 → 并行子研究 → 主代理汇总 → 数字自洽校验。

从 agent_orchestrator 提取的独立模块，agent_orchestrator 通过 re-export 保持
外部接口不变。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import threading
import time
import weakref
from collections.abc import Mapping, Sequence
from typing import Any

from .agent_harness import (
    AgentExecutionMode,
    AgentRunIdentity,
    AgentSurface,
    bind_agent_run_context,
    build_subagent_run,
    correlated_event_callback,
    read_agent_run_context,
    subagent_runs_from_events,
)
from .agent_prompt_templates import build_analysis_subagent_prompt
from .agent_runtime import (
    AgentEvent,
    AgentResult,
    EventCallback,
    _add_usage,
    _emit,
    _empty_usage,
    ensure_child_execution_registry,
    run_agent,
)
from .llm import chat_completion
from .orchestration_core import (
    build_child_complete_event,
    build_child_started_event,
    child_complete_events_enabled,
    extract_key_findings,
    sanitize_report_body,
    strip_unparsed_tool_call_xml,
    summarize_child_card_events,
)
from .orchestration_core import (
    collect_numeric_tokens as _collect_numbers,
)
from .subagent_dispatch import (
    bind_subagent_dispatch_state,
    subagent_dispatch_snapshot,
)

logger = logging.getLogger(f"{__package__}.agent_orchestrator")

_ORIGINAL_CHAT_COMPLETION = chat_completion
_ORIGINAL_RUN_AGENT = run_agent


def _compat_callable(name: str, current: Any, original: Any) -> Any:
    """Honor patches on either the implementation or legacy façade module."""
    facade = sys.modules.get(f"{__package__}.agent_orchestrator")
    candidate = getattr(facade, name, original) if facade is not None else original
    return candidate if candidate is not original else current

# ---------------------------------------------------------------------------
# Constants – deep-research path
# ---------------------------------------------------------------------------

DEEP_INTENT_RE = re.compile(r"全面分析|深度分析|完整分析报告|详细分析")
ASSET_RE = re.compile(
    r"股票|个股|基金|港股|美股|A股|a股|沪深|ETF|etf|"
    r"(?<![0-9])[0-9]{5,6}(?![0-9])|"
    r"\b[A-Za-z]{1,5}\b"
)

DEFAULT_SUBTASKS: list[dict[str, str]] = [
    {"topic": "公告", "tools_hint": "announcements / news / corporate_events"},
    {"topic": "研报", "tools_hint": "research / web_quote"},
    {"topic": "资金", "tools_hint": "moneyflow / flow_trade / quote_*_realtime"},
]

DECOMPOSE_SYSTEM = (
    "把用户的深度分析请求拆成 2-4 个并行研究子任务"
    "（如公告事件、研报观点、资金动向、一致预期），"
    "每项一句话研究目标，严格 JSON "
    '[{"topic":"..","tools_hint":".."}]'
)

JUDGE_SYSTEM = (
    "任务：核对终稿中引用的数字是否内部自洽"
    "（同一指标前后矛盾、明显数量级错误；仅依据给定终稿与关键数字）。"
    "要求：1) 只输出一行 JSON，不要 markdown 围栏、不要解释性前后文；"
    '2) 格式固定为 {"hit": true/false, "reason": "..."};'
    "3) hit 必须是布尔，true 表示数字自洽可接受，false 表示发现矛盾；"
    "4) reason 用中文简述依据；5) 禁止编造终稿或关键数字列表中没有的数字。"
)

RESEARCH_CONTEXT_LIMIT = 20_000
SUB_MAX_ITER = 6
_DEEP_SUB_SEMS: dict[int, asyncio.Semaphore] = {}
_DEEP_SUB_LOOP_REFS: dict[
    int, weakref.ReferenceType[asyncio.AbstractEventLoop]
] = {}
_DEEP_SUB_SEMS_LOCK = threading.Lock()

_JSON_ARRAY_RE = re.compile(r"\[.*\]", re.DOTALL)
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)

_PUBLIC_INTERNAL_RE = re.compile(
    r"(?i)(?:\bchild(?:ren)?(?:_[0-9]+)?\b|\bevidence(?:_path|_locator)?\b|"
    r"\bderived(?:/|\b)|result\.json|accepted_child_materials|"
    r"(?:^|[\s`])workspace(?:/|\b)|维度核对|结论边界|成稿降级原因|"
    r"必答维度|分项材料|已有分项材料支持|未覆盖该维度|审计字段|成稿机制)"
)

_CHILD_DATA_FAILURE_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "authorization_error",
        re.compile(
            r"fin_data_automation_config_(?:missing|invalid)|"
            r"(?:HTTP\s*)?403\b|fail-closed|(?:工具组|权限).{0,24}(?:缺少|拒绝|阻断)",
            re.IGNORECASE,
        ),
        "只读数据查询的授权或工具组配置不完整",
    ),
    (
        "upstream_error",
        re.compile(
            r"(?:HTTP\s*)?(?:429|500|502|503|504)\b|"
            r"(?:上游|数据源|网络|连接).{0,30}(?:错误|失败|不可用|中断|超时)|"
            r"connection (?:reset|refused|error)",
            re.IGNORECASE,
        ),
        "上游数据源返回错误或不可用",
    ),
    (
        "invalid_target",
        re.compile(
            r"无效标的|不存在(?:的)?(?:标的|代码)|标的有效性验证失败|"
            r"代码格式.{0,20}(?:无效|不符合)",
            re.IGNORECASE,
        ),
        "标的无效或不存在",
    ),
    (
        "empty_data",
        re.compile(
            r"(?:返回|查询|检索|三个独立数据源.{0,20})\s*0\s*条(?:记录|数据)?|"
            r"[\"'](?:count|returned)[\"']\s*:\s*0\b|"
            r"无任何(?:可查询|可用|资金流向|规模).{0,12}数据",
            re.IGNORECASE,
        ),
        "查询结果为零条或没有可用数据",
    ),
    (
        "data_unavailable",
        re.compile(
            r"数据(?:不可得|不可用)|无法(?:直接)?(?:获取|量化).{0,24}数据|"
            r"数据通道.{0,20}(?:阻断|不可用)|数据源限制.{0,24}未能",
            re.IGNORECASE,
        ),
        "部分所需数据不可得",
    ),
)

_CHILD_DIAGNOSTIC_IGNORED_TOOLS = {
    "data_index_search",
    "fin_data_catalog",
    "load_analysis_guide",
    "list_skills",
    "read_skill",
}
_FINANCIAL_METRIC_RE = re.compile(
    r"(?P<number>[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*"
    r"(?P<unit>%|亿元|亿份|万元|万份|元|点|倍|bps?)(?![A-Za-z])",
    re.IGNORECASE,
)
_CHILD_OPERATIONAL_TEXT_RE = re.compile(
    r"工具(?:调用|执行|使用)|调用(?:了)?\s*\d*\s*(?:个|次)?工具|"
    r"使用(?:了)?\s*\d*\s*(?:个|次)?工具|执行(?:情况|统计|完成)|"
    r"运行(?:情况|统计|耗时|时长)|(?:总|执行)?耗时|"
    r"(?:input|output|cached)?_?tokens?|查询(?:次数|完成|成功)",
    re.IGNORECASE,
)
_CHILD_RESULT_SIGNAL_RE = re.compile(
    r"价格|收盘|开盘|涨跌|成交|净值|收益|回撤|波动|估值|市盈率|市净率|"
    r"盈利|营收|利润|现金流|资金流|持仓|份额|规模|风险|"
    r"上升|下降|增加|减少|高于|低于|"
    r"建议|结论|表明|显示|意味着|失效",
    re.IGNORECASE,
)
_CHILD_GENERIC_COMPLETION_RE = re.compile(
    r"(?:本次|本轮|该)?(?:分项|子任务|研究|分析|数据|查询)?\s*"
    r"(?:已)?(?:执行|研究|分析|查询|获取)?\s*(?:完成|成功|结束)[。.!！]?",
    re.IGNORECASE,
)

_INFERENCE_DISCLOSURE_RE = re.compile(
    r"公开知识推断.{0,12}非本会话核验|方向性公开样本.{0,20}(?:需|待)复核",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Shared utility functions (also imported back by agent_orchestrator)
# ---------------------------------------------------------------------------


def _public_text(value: Any, *, fallback: str = "") -> str:
    text = strip_unparsed_tool_call_xml(value)
    text = re.sub(r"\[证据已落盘\][^\n]*", "", text)
    text = sanitize_report_body(text)
    text = _PUBLIC_INTERNAL_RE.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip(" -_:：\n")
    return text or fallback


def _public_label(value: Any, *, fallback: str = "分项研究") -> str:
    label = _public_text(value, fallback=fallback).replace("\n", " ")
    return label[:80] or fallback


def _strip_fence(raw: str) -> str:
    text = (raw or "").strip()
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    return fence.group(1).strip() if fence else text


def _extract_json_object(text: str) -> dict[str, Any] | None:
    raw = _strip_fence(text)
    candidates = [raw]
    match = _JSON_OBJECT_RE.search(raw)
    if match and match.group(0) != raw:
        candidates.append(match.group(0))
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return None


def _is_substantive_child_finding(value: Any) -> bool:
    text = strip_unparsed_tool_call_xml(_public_text(value)).strip()
    if not text:
        return False
    compact = re.sub(r"[\s#>*_`\-:：，,；;。.!！]", "", text)
    if len(compact) < 4 or _CHILD_GENERIC_COMPLETION_RE.fullmatch(text.strip()):
        return False
    if _CHILD_OPERATIONAL_TEXT_RE.search(text):
        return bool(_CHILD_RESULT_SIGNAL_RE.search(text))
    return True


def _child_material_contract(
    answer: str,
    source_tools: Sequence[str] | None,
) -> tuple[str, list[dict[str, Any]], list[str], bool]:
    """Normalize a structured research brief while preserving legacy prose."""

    safe_tools = list(
        dict.fromkeys(str(name) for name in source_tools or [] if str(name))
    )
    payload = _extract_json_object(answer)
    structured = bool(
        isinstance(payload, Mapping) and isinstance(payload.get("claims"), list)
    )
    if not structured:
        summary = _public_text(answer)
        claims = [
            {
                "kind": "research_finding",
                "statement": finding,
                "source_tools": safe_tools,
            }
            for finding in extract_key_findings(summary)
            if _is_substantive_child_finding(finding)
        ]
        return summary, claims, [], False

    summary = _public_text(payload.get("summary"))[:4_000]
    claims: list[dict[str, Any]] = []
    for raw_claim in payload.get("claims")[:64]:
        if not isinstance(raw_claim, Mapping):
            continue
        statement = _public_text(raw_claim.get("statement"))[:1_000]
        if not statement or not _is_substantive_child_finding(statement):
            continue
        kind = str(raw_claim.get("kind") or "").strip().lower()
        if kind == "inference":
            reasoning_chain = [
                _public_text(step)[:500]
                for step in raw_claim.get("reasoning_chain") or []
                if _public_text(step)
            ][:6]
            confidence = str(raw_claim.get("confidence") or "").strip().lower()
            as_of = _public_text(raw_claim.get("as_of"))[:120]
            would_change_if = _public_text(raw_claim.get("would_change_if"))[:500]
            if not (
                _INFERENCE_DISCLOSURE_RE.search(statement)
                and reasoning_chain
                and confidence in {"low", "medium", "high"}
                and as_of
                and would_change_if
            ):
                continue
            claim = {
                "kind": "inference",
                "statement": statement,
                "reasoning_chain": reasoning_chain,
                "confidence": confidence,
                "as_of": as_of,
                "would_change_if": would_change_if,
                "source_tools": safe_tools,
            }
            dimension = _public_text(raw_claim.get("dimension"))[:500]
            if dimension:
                claim["dimension"] = dimension
            claims.append(claim)
            continue
        if kind != "research_finding":
            continue
        # Source-free numbers cannot be promoted to verified research findings.
        # Directional public numbers remain possible through the labelled inference
        # branch above, which carries disclosure and falsification metadata.
        if re.search(r"\d", statement) and not safe_tools:
            continue
        claim = {
            "kind": "research_finding",
            "statement": statement,
            "source_tools": safe_tools,
        }
        dimension = _public_text(raw_claim.get("dimension"))[:500]
        if dimension:
            claim["dimension"] = dimension
        claims.append(claim)

    gaps: list[str] = []
    for item in payload.get("gaps") or []:
        value = item.get("description") if isinstance(item, Mapping) else item
        detail = _public_text(value)[:500]
        if detail and detail not in gaps:
            gaps.append(detail)
    material_lines = [summary] if summary else []
    material_lines.extend(f"- {item['statement']}" for item in claims)
    return "\n".join(material_lines).strip(), claims, gaps[:8], True


def _with_specialist_terminal_counts(
    base: Mapping[str, Any] | None,
    specialist_dispatch: Mapping[str, Any],
) -> dict[str, int]:
    counts = {
        status: int((base or {}).get(status) or 0)
        for status in ("success", "partial", "failed", "timeout", "cancelled")
    }
    specialist_counts = specialist_dispatch.get("terminal_counts")
    if isinstance(specialist_counts, Mapping):
        for status in ("success", "partial", "failed"):
            counts[status] += int(specialist_counts.get(status) or 0)
    return counts


# ---------------------------------------------------------------------------
# Deep-research–specific functions
# ---------------------------------------------------------------------------


def _deep_sub_sem() -> asyncio.Semaphore:
    """Return a shared concurrency gate scoped to the current event loop."""
    loop = asyncio.get_running_loop()
    key = id(loop)
    with _DEEP_SUB_SEMS_LOCK:
        for stale_key, loop_ref in list(_DEEP_SUB_LOOP_REFS.items()):
            cached_loop = loop_ref()
            if cached_loop is None or cached_loop.is_closed():
                _DEEP_SUB_LOOP_REFS.pop(stale_key, None)
                _DEEP_SUB_SEMS.pop(stale_key, None)
        sem = _DEEP_SUB_SEMS.get(key)
        loop_ref = _DEEP_SUB_LOOP_REFS.get(key)
        if sem is None or loop_ref is None or loop_ref() is not loop:
            sem = asyncio.Semaphore(2)
            _DEEP_SUB_SEMS[key] = sem
            _DEEP_SUB_LOOP_REFS[key] = weakref.ref(loop)
        return sem


def should_deep_research(prompt: str) -> bool:
    """命中深度分析意图且含股票/基金/港股/美股等标的词。"""
    text = prompt or ""
    return bool(DEEP_INTENT_RE.search(text) and ASSET_RE.search(text))


def parse_subtasks_json(text: str) -> list[dict[str, str]]:
    """解析拆解 JSON；不足 2 项或非法则返回空列表（由调用方退化默认任务）。"""
    raw = _strip_fence(text)
    if not raw:
        return []
    data: Any
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        match = _JSON_ARRAY_RE.search(raw)
        if not match:
            return []
        try:
            data = json.loads(match.group(0))
        except (TypeError, ValueError):
            return []
    if not isinstance(data, list):
        return []
    out: list[dict[str, str]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        topic = str(item.get("topic") or "").strip()
        if not topic:
            continue
        hint = str(item.get("tools_hint") or item.get("tools") or "").strip()
        out.append({"topic": topic[:40], "tools_hint": hint})
        if len(out) >= 4:
            break
    return out if len(out) >= 2 else []


def parse_judge_json(text: str) -> dict[str, Any]:
    """解析 {"hit","reason"}；失败视为 hit=true（不误伤终稿）。"""
    raw = _strip_fence(text)
    data: Any = None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        match = _JSON_OBJECT_RE.search(raw)
        if match:
            try:
                data = json.loads(match.group(0))
            except (TypeError, ValueError):
                data = None
    if not isinstance(data, dict):
        return {"hit": True, "reason": "校验跳过"}
    hit = data.get("hit")
    if isinstance(hit, str):
        hit = hit.strip().lower() in {"1", "true", "yes"}
    reason = str(data.get("reason") or "").strip() or "未给出原因"
    return {"hit": bool(hit), "reason": reason[:300]}


def _summarize_backend(backend_key: str) -> str:
    key = (backend_key or "").strip().lower()
    if key in {"pro", "vision"}:
        return key
    return "pro"


def _research_prompt(user_prompt: str, task: dict[str, str]) -> str:
    topic = task.get("topic") or "分项"
    hint = task.get("tools_hint") or ""
    legacy_prompt = (
        f"研究目标：{topic}。围绕该分项收集内部数据源事实并写出简报。\n"
        f"工具提示：{hint}\n"
        f"用户原请求：{user_prompt}\n"
        "只覆盖本分项目标，不要写总报告，不要提问或提案。"
    )
    return build_analysis_subagent_prompt(
        variables={
            "background": f"主代理正在处理以下用户请求：\n{user_prompt}",
            "objective": f"围绕“{topic}”收集内部数据源事实并形成可复用分项简报。",
            "non_goals": "不写总报告，不代替主代理作最终综合，不创建任务或向用户提问。",
            "data_sources": (
                f"| 内部金融数据源 | 核验“{topic}”相关事实 | "
                "以端点返回的 as_of / 更新时间为准 |"
            ),
            "tool_allowlist": (
                "以运行时实际挂载的只读工具为准。优先工具提示："
                f"{hint or '按研究目标选择内部数据工具'}。"
            ),
            "endpoint_notes": "不得把工具提示当成授权；端点为空或失败时记录失败原因并换用获准来源。",
            "scope": f"仅分析“{topic}”以及它对用户原请求的直接影响。",
            "prohibited": "禁止写总报告、编造数据、请求写操作、提问、提案或二次派发。",
            "timeliness": "对价格、资金和事件数据写明 as_of；无法确认最新状态时显式标注。",
            "trust_baseline": "内部结构化数据优先；事实、推断和缺口必须分开表达。",
            "checkpoints": [
                "确认分项目标与用户问题的对应关系。",
                "调用获准工具并记录关键数据的时间口径。",
                "交叉检查数字、主体和日期是否一致。",
                "把未覆盖内容写成证据缺口后收尾。",
            ],
            "report_structure": "中文 Markdown 分项简报：结论、关键证据、时效与缺口。",
            "completion_criteria": "分项目标已有可核验结论，关键数据含时间口径，缺口已如实披露。",
            "exception_handling": "数据为空或工具不可用时换用获准来源；仍失败则报告原因和最小补证建议。",
            "token_budget": "由父代理共享预算控制；证据足够后立即停止。",
            "deadline": "由父代理运行时硬截止控制。",
            "priority": "先覆盖目标，再补充背景；结论和证据优先于过程描述。",
            "api_call_limit": f"最多 {SUB_MAX_ITER} 个 Agent 循环内按需调用。",
            "max_rounds": SUB_MAX_ITER,
            "artifact_budget": "由父代理共享输出预算控制",
            "acknowledgement": "直接执行；最终回执给出完整分项简报与未解决缺口。",
        },
        legacy_prompt=legacy_prompt,
        fixed_contract=(
            "只覆盖本分项目标，不写总报告，不提问或提案；"
            "最终用中文返回完整分项简报。"
        ),
    )


def _build_research_block(pairs: list[tuple[str, AgentResult]]) -> str:
    parts = [
        (
            "子研究结果（以下为并行子代理的分项调研，请综合后按投资顾问结构回答用户原问题；"
            "数字以内部数据源为准，不要编造）："
        )
    ]
    for topic, result in pairs:
        if result.error and not result.answer:
            body = f"（子研究失败）{result.error}"
        else:
            body = (result.answer or "（无产出）").strip()
        parts.append(f"\n## {topic}\n{body}")
    text = "\n".join(parts)
    if len(text) > RESEARCH_CONTEXT_LIMIT:
        text = text[:RESEARCH_CONTEXT_LIMIT] + "\n…[已截断]"
    return text


def _prefixed_label(original: str | None, prefix: str) -> str:
    raw = (original or "").strip()
    if raw.startswith("子研究:"):
        return raw
    return prefix


def _child_diagnostic_text(
    result: AgentResult | None, error: BaseException | None
) -> str:
    parts = [
        _public_text(result.answer) if result is not None else "",
        _public_text(error or (result.error if result is not None else "")),
    ]
    for event in result.events if result is not None else []:
        if isinstance(event, Mapping):
            kind = str(event.get("kind") or "")
            label = str(event.get("label") or "")
            text = event.get("text")
        else:
            kind = str(getattr(event, "kind", "") or "")
            label = str(getattr(event, "label", "") or "")
            text = getattr(event, "text", "")
        if kind == "tool" and label not in _CHILD_DIAGNOSTIC_IGNORED_TOOLS:
            parts.append(_public_text(text))
    return "\n".join(part for part in parts if part)


def _assess_child_result(
    result: AgentResult | None,
    *,
    error: BaseException | None = None,
    status_hint: str | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Return terminal status, confidence, and explainable data status.

    A non-empty prose answer is not proof of successful retrieval.  Known
    upstream/auth/invalid-target/zero-row signals downgrade the child even when
    the model wrapped them in a polished summary.
    """

    answer = _public_text(result.answer) if result is not None else ""
    error_text = _public_text(error or (result.error if result is not None else ""))
    finish_reason = str(result.finish_reason or "") if result is not None else ""
    timed_out = bool(
        status_hint == "timeout"
        or isinstance(error, asyncio.TimeoutError)
        or re.search(
            r"timeout|超时|deadline|截止",
            f"{finish_reason} {error_text}",
            re.IGNORECASE,
        )
    )
    diagnostic_text = _child_diagnostic_text(result, error)
    _, substantive_claims, _, _ = _child_material_contract(
        answer, result.tool_calls if result is not None else []
    )
    has_substantive_findings = bool(substantive_claims)
    reasons = [
        (code, message)
        for code, pattern, message in _CHILD_DATA_FAILURE_RULES
        if pattern.search(diagnostic_text)
    ]
    if timed_out:
        status = "timeout"
        reasons.insert(0, ("timeout", "分项研究达到时间上限"))
    elif status_hint == "failed" or (error_text and not answer):
        status = "failed"
        reasons.insert(0, ("execution_error", error_text[:160] or "分项执行失败"))
    elif reasons:
        status = "partial"
    elif not has_substantive_findings:
        status = "partial"
        reasons.append(
            ("insufficient_findings", "分项为空或仅返回执行统计，未形成实质研究结论")
        )
    elif status_hint == "partial" or error_text or not answer:
        status = "partial"
        reasons.append(
            ("insufficient_evidence", error_text[:160] or "未取得完整可核验材料")
        )
    else:
        status = "success"

    has_tools = bool(result and result.tool_calls)
    has_financial_metrics = bool(_FINANCIAL_METRIC_RE.search(answer))
    if status == "success" and has_tools and has_financial_metrics:
        confidence = "high"
    elif (
        status in {"success", "partial"}
        and has_tools
        and (has_financial_metrics or status == "success")
    ):
        confidence = "medium"
    else:
        confidence = "low"

    deduped = list(dict.fromkeys(code for code, _ in reasons))
    messages = list(dict.fromkeys(message for _, message in reasons))
    data_status = {
        "state": "available" if status == "success" else status,
        "reason_codes": deduped,
        "message": "；".join(messages)[:300] if messages else "已取得可核验数据",
    }
    return status, confidence, data_status


def _forward_event(
    ev: AgentEvent,
    *,
    prefix: str,
    events: list[AgentEvent],
    on_event: EventCallback | None,
) -> None:
    labeled = AgentEvent(
        kind=ev.kind,
        text=ev.text,
        icon=ev.icon,
        label=_prefixed_label(ev.label, prefix),
        items=ev.items,
        index=ev.index,
        total=ev.total,
        ts=ev.ts,
        duration_ms=ev.duration_ms,
        metadata=ev.metadata,
        status=ev.status,
    )
    events.append(labeled)
    if on_event is None:
        return
    try:
        on_event(labeled)
    except Exception:
        logger.exception("deep_research on_event failed prefix=%s", prefix)


def _emit_child_complete_card(
    *,
    topic: str,
    result: AgentResult | None,
    elapsed_ms: int,
    events: list[AgentEvent],
    on_event: EventCallback | None,
    error: BaseException | None = None,
    objective_summary: str | None = None,
    status_override: str | None = None,
    confidence_override: str | None = None,
    data_status: Mapping[str, Any] | None = None,
    card_key: str | None = None,
    start_ts: int | None = None,
) -> None:
    """Emit one public M2 result card after a child reaches a terminal state."""

    answer = _public_text(result.answer) if result is not None else ""
    error_text = _public_text(
        error or (result.error if result is not None else "子研究未返回结果") or ""
    )
    assessed_status, assessed_confidence, assessed_data_status = _assess_child_result(
        result,
        error=error,
        status_hint=status_override,
    )
    status = status_override or assessed_status
    material, claims, _, _ = _child_material_contract(
        answer, result.tool_calls if result is not None else []
    )
    findings = [
        str(item.get("statement") or "")
        for item in claims
        if _is_substantive_child_finding(item.get("statement"))
    ]
    if not findings:
        findings = [
            item
            for item in extract_key_findings(material)
            if _is_substantive_child_finding(item)
        ]
    confidence = confidence_override or assessed_confidence
    safe_data_status = dict(data_status or assessed_data_status)
    evidence_note = (
        f"{safe_data_status.get('message') or '已取得可核验数据'}；"
        f"已使用 {len(result.tool_calls)} 个工具。"
        if result and result.tool_calls
        else (error_text[:300] or "未取得可核验工具证据。")
    )
    card = build_child_complete_event(
        child_label=_public_label(topic),
        objective_summary=_public_text(objective_summary or f"完成「{topic}」分项研究"),
        key_findings=findings,
        confidence=confidence,
        status=status,
        duration_ms=elapsed_ms,
        tool_calls=result.tool_calls if result is not None else [],
        token_usage=result.usage if result is not None else {},
        evidence_note=evidence_note,
        data_status=safe_data_status,
        card_key=card_key,
        start_ts=start_ts,
    )
    event = AgentEvent(
        kind=card["kind"],
        text=card["objective_summary"],
        label=card["child_label"],
        items=card["key_findings"],
        duration_ms=card["duration_ms"],
        metadata={key: value for key, value in card.items() if key not in {"kind"}},
    )
    events.append(event)
    if on_event is None:
        return
    try:
        on_event(event)
    except Exception:
        logger.exception("child_complete on_event failed topic=%s", topic)


def _emit_child_started_card(
    *,
    topic: str,
    objective_summary: str,
    events: list[AgentEvent],
    on_event: EventCallback | None,
) -> tuple[str, int]:
    """Emit one public running card and return its stable pairing identity."""

    start_ts = int(time.time() * 1_000)
    card = build_child_started_event(
        child_label=_public_label(topic),
        objective_summary=_public_text(objective_summary),
        start_ts=start_ts,
    )
    event = AgentEvent(
        kind=card["kind"],
        text=card["objective_summary"] or "研究中",
        label=card["child_label"],
        ts=card["start_ts"],
        duration_ms=card["duration_ms"],
        metadata={key: value for key, value in card.items() if key != "kind"},
    )
    events.append(event)
    if on_event is not None:
        try:
            on_event(event)
        except Exception:
            logger.exception("child_started on_event failed topic=%s", topic)
    return card["card_key"], card["start_ts"]


def _context_phase_timeout(
    context: dict | None,
    *,
    deadline_keys: tuple[str, ...],
) -> float | None:
    """深度分析辅助调用与工具共用 120s 外层上限及 chat 主墙钟。"""
    if not isinstance(context, dict):
        return None
    try:
        cap = max(0.01, float(context.get("_tool_timeout_sec", 120.0)))
    except (TypeError, ValueError, OverflowError):
        cap = 120.0
    values = [cap]
    now = time.monotonic()
    for key in deadline_keys:
        raw = context.get(key)
        if raw is None:
            continue
        try:
            values.append(max(0.0, float(raw) - now))
        except (TypeError, ValueError, OverflowError):
            continue
    return min(values)


async def _decompose_subtasks(
    user_prompt: str,
    usage: dict[str, int],
    context: dict | None = None,
) -> list[dict[str, str]]:
    try:
        completion = _compat_callable(
            "chat_completion", chat_completion, _ORIGINAL_CHAT_COMPLETION
        )
        request = completion(
            "flash",
            [
                {"role": "system", "content": DECOMPOSE_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            stream=False,
            tools=None,
            max_tokens=1024,
        )
        timeout = _context_phase_timeout(
            context,
            deadline_keys=("_hard_deadline_monotonic",),
        )
        resp = (
            await request
            if timeout is None
            else await asyncio.wait_for(request, timeout)
        )
        if isinstance(resp, dict):
            _add_usage(usage, resp.get("usage"))
            content = str(resp.get("content") or "")
        else:
            content = ""
        parsed = parse_subtasks_json(content)
        if parsed:
            return parsed
    except Exception as exc:
        logger.warning("deep_research decompose failed: %s", exc)
    return [dict(item) for item in DEFAULT_SUBTASKS]


async def _judge_answer(
    answer: str,
    numbers: list[str],
    usage: dict[str, int],
    context: dict | None = None,
) -> dict[str, Any]:
    blob = f"终稿：\n{answer}\n\n关键数字：\n" + (
        "\n".join(numbers) if numbers else "（无）"
    )
    try:
        completion = _compat_callable(
            "chat_completion", chat_completion, _ORIGINAL_CHAT_COMPLETION
        )
        request = completion(
            "flash",
            [
                {"role": "system", "content": JUDGE_SYSTEM},
                {"role": "user", "content": blob},
            ],
            stream=False,
            tools=None,
            max_tokens=512,
        )
        timeout = _context_phase_timeout(
            context,
            deadline_keys=("_hard_deadline_monotonic",),
        )
        resp = (
            await request
            if timeout is None
            else await asyncio.wait_for(request, timeout)
        )
        if isinstance(resp, dict):
            _add_usage(usage, resp.get("usage"))
            content = str(resp.get("content") or "")
        else:
            content = ""
        return parse_judge_json(content)
    except Exception as exc:
        logger.warning("deep_research judge failed: %s", exc)
        return {"hit": True, "reason": "校验跳过"}


_ORIGINAL_DECOMPOSE_SUBTASKS = _decompose_subtasks
_ORIGINAL_JUDGE_ANSWER = _judge_answer


async def run_deep_research(
    backend_key: str,
    user_prompt: str,
    *,
    history: list[dict] | None = None,
    context: dict | None = None,
    role: str = "invest",
    persona: str | None = None,
    symbols: list[str] | None = None,
    max_iter: int | None = None,
    on_event: EventCallback | None = None,
) -> AgentResult:
    """拆解 → gather 子研究 → 主代理汇总 → flash judge。"""
    ctx: dict[str, Any] = context if isinstance(context, dict) else {}
    if read_agent_run_context(ctx) is None:
        bind_agent_run_context(
            ctx,
            AgentRunIdentity.create(
                run_id=ctx.get("run_id"),
                parent_run_id=ctx.get("parent_run_id"),
                surface=AgentSurface.CHAT,
                mode=AgentExecutionMode.DEEP_RESEARCH,
                role=role or "invest",
                backend=backend_key,
            ),
        )
    ctx["_child_complete_events_enabled"] = True
    ensure_child_execution_registry(ctx)
    context = ctx
    events: list[AgentEvent] = []
    usage = _empty_usage()
    tool_names: list[str] = []
    bind_subagent_dispatch_state(ctx, usage_target=usage)
    agent_runner = _compat_callable("run_agent", run_agent, _ORIGINAL_RUN_AGENT)

    _emit(
        events,
        "thinking",
        "正在把深度分析请求拆成并行子任务",
        label="拆解",
        on_event=on_event,
    )
    decompose = _compat_callable(
        "_decompose_subtasks",
        _decompose_subtasks,
        _ORIGINAL_DECOMPOSE_SUBTASKS,
    )
    subtasks = await decompose(user_prompt, usage, context)
    topics = "、".join(t["topic"] for t in subtasks)
    _emit(
        events,
        "thinking",
        f"已拆成 {len(subtasks)} 项：{topics}",
        label="拆解",
        on_event=on_event,
    )

    async def _one(task: dict[str, str]) -> tuple[str, AgentResult]:
        topic = task["topic"]
        prefix = f"子研究:{topic}"
        child_started = time.monotonic()
        objective_summary = _public_text(
            task.get("objective") or f"完成「{topic}」分项研究"
        )
        card_key: str | None = None
        start_ts: int | None = None
        if child_complete_events_enabled(context):
            card_key, start_ts = _emit_child_started_card(
                topic=topic,
                objective_summary=objective_summary,
                events=events,
                on_event=on_event,
            )

        def _on_sub(ev: AgentEvent) -> None:
            _forward_event(ev, prefix=prefix, events=events, on_event=on_event)

        child_context = dict(ctx)
        child_context.pop("_agent_task", None)
        child_context.pop("_agent_thread", None)
        child_record = build_subagent_run(
            parent=read_agent_run_context(ctx),
            child_key=card_key or topic,
            surface=AgentSurface.CHAT,
            objective=objective_summary,
            status="running",
            role="executor",
            backend="flash",
        )
        parent_identity = read_agent_run_context(ctx) or {}
        child_identity = AgentRunIdentity.create(
            run_id=child_record["run_id"],
            trace_id=child_record["trace_id"],
            parent_run_id=parent_identity.get("run_id"),
            session_id=parent_identity.get("session_id"),
            surface=AgentSurface.CHAT,
            mode=AgentExecutionMode.SINGLE,
            role="executor",
            backend="flash",
        )
        bind_agent_run_context(child_context, child_identity)
        try:
            async with _deep_sub_sem():
                result = await agent_runner(
                    "flash",
                    _research_prompt(user_prompt, task),
                    role="executor",
                    persona=None,
                    symbols=symbols,
                    max_iter=SUB_MAX_ITER,
                    history=None,
                    context=child_context,
                    on_event=correlated_event_callback(child_identity, _on_sub),
                )
                result.trace_id = child_identity.trace_id
        except BaseException as exc:
            if child_complete_events_enabled(context):
                _emit_child_complete_card(
                    topic=topic,
                    result=None,
                    elapsed_ms=int((time.monotonic() - child_started) * 1000),
                    events=events,
                    on_event=on_event,
                    error=exc,
                    objective_summary=objective_summary,
                    card_key=card_key,
                    start_ts=start_ts,
                )
            raise
        if child_complete_events_enabled(context):
            _emit_child_complete_card(
                topic=topic,
                result=result,
                elapsed_ms=int((time.monotonic() - child_started) * 1000),
                events=events,
                on_event=on_event,
                objective_summary=objective_summary,
                card_key=card_key,
                start_ts=start_ts,
            )
        return topic, result

    gathered = await asyncio.gather(
        *[_one(task) for task in subtasks],
        return_exceptions=True,
    )
    pairs: list[tuple[str, AgentResult]] = []
    for task, item in zip(subtasks, gathered):
        if isinstance(item, BaseException):
            logger.warning("deep_research subtask %s failed: %s", task["topic"], item)
            failed = AgentResult(
                answer="", error=str(item)[:300], finish_reason="error"
            )
            pairs.append((task["topic"], failed))
            _emit(
                events,
                "thinking",
                f"子研究失败：{failed.error}",
                label=f"子研究:{task['topic']}",
                on_event=on_event,
            )
            continue
        topic, result = item
        pairs.append((topic, result))
        _add_usage(usage, result.usage)
        tool_names.extend(result.tool_calls)

    research_block = _build_research_block(pairs)
    _emit(
        events,
        "thinking",
        "正在汇总各子研究结果",
        label="汇总",
        on_event=on_event,
    )

    def _on_main(ev: AgentEvent) -> None:
        events.append(ev)
        if on_event is None:
            return
        try:
            on_event(ev)
        except Exception:
            logger.exception("deep_research summarize on_event failed")

    main = await agent_runner(
        _summarize_backend(backend_key),
        user_prompt,
        role=role or "invest",
        persona=persona,
        symbols=symbols,
        history=history,
        context=context,
        max_iter=max(1, int(max_iter)) if max_iter is not None else 12,
        system_extra=research_block,
        on_event=_on_main,
    )
    _add_usage(usage, main.usage)
    tool_names.extend(main.tool_calls)

    answer = main.answer or ""
    if main.error and not answer:
        child_events = [event.as_dict() for event in events]
        child_progress = summarize_child_card_events(child_events)
        specialist_dispatch = subagent_dispatch_snapshot(ctx)
        generic_runs = subagent_runs_from_events(
            child_events,
            parent=read_agent_run_context(ctx),
            surface=AgentSurface.CHAT,
            role="executor",
            backend="flash",
        )
        specialist_runs = list(specialist_dispatch.get("subagent_runs") or [])
        ctx["_orchestration_summary"] = {
            "effective_mode": "deep_research",
            "requested_mode": "deep_research",
            **child_progress,
            "child_total": int(child_progress.get("child_total") or 0)
            + len(specialist_runs),
            "child_terminal_counts": _with_specialist_terminal_counts(
                child_progress.get("child_terminal_counts"), specialist_dispatch
            ),
            "subagent_runs": [*generic_runs, *specialist_runs],
            "specialist_dispatch": specialist_dispatch,
            "partial": True,
            "usage": dict(usage),
            "finalization_method": "parent_failed",
        }
        return AgentResult(
            answer="",
            events=events,
            usage=usage,
            tool_calls=tool_names,
            finish_reason=main.finish_reason or "error",
            error=main.error,
        )

    number_texts = [answer, *(r.answer or "" for _, r in pairs)]
    numbers = _collect_numbers(*number_texts)
    _emit(
        events,
        "thinking",
        "正在校验终稿数字是否自洽",
        label="校验",
        on_event=on_event,
    )
    judge = _compat_callable("_judge_answer", _judge_answer, _ORIGINAL_JUDGE_ANSWER)
    verdict = await judge(answer, numbers, usage, context)
    reason = str(verdict.get("reason") or "").strip()
    if not verdict.get("hit"):
        hint = f"数据校验提示：{reason or '发现不一致'}"
        if hint not in answer:
            answer = f"{answer.rstrip()}\n\n{hint}"
        _emit(events, "thinking", hint, label="校验", on_event=on_event)
    else:
        _emit(
            events,
            "thinking",
            reason or "数字自洽",
            label="校验",
            on_event=on_event,
        )

    child_events = [event.as_dict() for event in events]
    child_progress = summarize_child_card_events(child_events)
    subagent_runs = subagent_runs_from_events(
        child_events,
        parent=read_agent_run_context(ctx),
        surface=AgentSurface.CHAT,
        role="executor",
        backend="flash",
    )
    specialist_dispatch = subagent_dispatch_snapshot(ctx)
    specialist_runs = list(specialist_dispatch.get("subagent_runs") or [])
    all_subagent_runs = [*subagent_runs, *specialist_runs]
    ctx["_orchestration_summary"] = {
        "effective_mode": "deep_research",
        "requested_mode": "deep_research",
        **child_progress,
        "child_total": int(child_progress.get("child_total") or 0)
        + len(specialist_runs),
        "child_terminal_counts": _with_specialist_terminal_counts(
            child_progress.get("child_terminal_counts"), specialist_dispatch
        ),
        "subagent_runs": all_subagent_runs,
        "specialist_dispatch": specialist_dispatch,
        "partial": any(
            item.get("status") != "completed" for item in all_subagent_runs
        ),
        "usage": dict(usage),
        "finalization_method": "parent_harness",
    }

    return AgentResult(
        answer=answer,
        events=events,
        usage=usage,
        tool_calls=list(
            dict.fromkeys([*tool_names, *(specialist_dispatch.get("tool_calls") or [])])
        ),
        finish_reason=main.finish_reason or "stop",
        error=None,
    )
