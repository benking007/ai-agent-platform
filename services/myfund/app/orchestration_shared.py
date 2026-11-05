# -*- coding: utf-8 -*-
"""Shared, policy-neutral helpers for chat and deep-research orchestration.

This module owns only primitives used by both orchestration paths.  It does
not import either orchestrator, so dependency flow remains one-way.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from typing import Any

from .agent_runtime import AgentEvent, AgentResult, EventCallback
from .facade_compat import resolve_facade_dependency
from .orchestration_core import (
    build_child_complete_event,
    build_child_started_event,
    extract_key_findings,
    sanitize_report_body,
    strip_unparsed_tool_call_xml,
)

logger = logging.getLogger(f"{__package__}.agent_orchestrator")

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


def _public_text(value: Any, *, fallback: str = "") -> str:
    text = strip_unparsed_tool_call_xml(value)
    text = re.sub(r"\[证据已落盘\][^\n]*", "", text)
    text = sanitize_report_body(text)
    text = _PUBLIC_INTERNAL_RE.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip(" -_:：\n")
    return text or fallback


_ORIGINAL_PUBLIC_TEXT = _public_text


def _public_label(value: Any, *, fallback: str = "分项研究") -> str:
    public_text = resolve_facade_dependency(
        f"{__package__}.agent_orchestrator",
        "_public_text",
        _public_text,
        _ORIGINAL_PUBLIC_TEXT,
    )
    label = public_text(value, fallback=fallback).replace("\n", " ")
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


def _child_contract_answer(value: Any) -> str:
    """Keep recognized internal JSON intact until its public leaves are read."""
    raw = str(value or "").strip()
    payload = _extract_json_object(raw)
    if (
        isinstance(payload, dict)
        and type(payload.get("schema_version")) is int
        and payload["schema_version"] == 1
        and isinstance(payload.get("status"), str)
        and payload["status"] in {"success", "partial"}
        and isinstance(payload.get("claims"), list)
    ):
        return raw
    return _public_text(raw)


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


def _summarize_backend(backend_key: str) -> str:
    key = (backend_key or "").strip().lower()
    if key in {"pro", "vision"}:
        return key
    return "pro"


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
    """Return terminal status, confidence, and explainable data status."""

    answer = _child_contract_answer(result.answer) if result is not None else ""
    payload = _extract_json_object(answer)
    declared_partial = bool(
        isinstance(payload, dict)
        and payload.get("schema_version") == 1
        and payload.get("status") == "partial"
        and isinstance(payload.get("claims"), list)
    )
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
    elif status_hint == "partial" or declared_partial or error_text or not answer:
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

    answer = _child_contract_answer(result.answer) if result is not None else ""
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
    """Apply the tool cap and the nearest orchestration wall-clock deadline."""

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
