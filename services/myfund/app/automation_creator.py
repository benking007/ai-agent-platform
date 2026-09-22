# -*- coding: utf-8 -*-
"""Compile creator TaskDraft metadata into an agent-facing Markdown prompt.

The creator model still returns a validated JSON contract for gates/planners.  That
contract is never used as the task prompt: a deterministic compiler exposes the two
human-readable instruction layers that executor and synthesis agents actually need.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from .agent_prompts import CREATOR_SYSTEM_PROMPT
from .analysis_guidance import render_analysis_guidance, resolve_analysis_guidance
from .orchestration_core import detect_asset_types
from .validation_contracts import ARTIFACT_TYPES

logger = logging.getLogger(__name__)

TASK_CREATOR_SYSTEM = CREATOR_SYSTEM_PROMPT
TASK_DRAFT_SCHEMA_VERSION = 1
TASK_DRAFT_CONTRACT = "TaskDraft"
TASK_DRAFT_SOURCES = frozenset({"user", "template", "system_default", "inferred"})
TASK_DRAFT_TOP_LEVEL = (
    "schema_version",
    "contract",
    "objective",
    "scope",
    "universe",
    "schedule",
    "dimensions",
    "completion_criteria",
    "output_contract",
    "data_requirements",
    "parameters",
    "thresholds",
    "unresolved",
    "clarification",
)
LEGACY_GENERIC_OUTPUT_SKELETON = (
    "核心结论",
    "关键依据",
    "推断及置信度",
    "缺口与下一观察点",
)
QUESTION_MARKERS = (
    "是否",
    "什么",
    "如何",
    "哪项",
    "哪些",
    "为何",
    "能否",
    "多少",
    "何时",
    "有无",
)


def _is_question_like(value: str) -> bool:
    text = str(value or "").strip()
    return (
        "?" in text
        or "？" in text
        or any(marker in text for marker in QUESTION_MARKERS)
    )


def _sourced(
    value: Any = None, source: str | None = None, confidence: float = 0.0
) -> dict:
    return {"value": value, "source": source, "confidence": float(confidence)}


def _unresolved_item(field: str, reason: str, *, blocking: bool = False) -> dict:
    return {
        "field": str(field)[:160],
        "reason": str(reason)[:500],
        "blocking": bool(blocking),
    }


def _empty_task_draft() -> dict:
    return {
        "schema_version": TASK_DRAFT_SCHEMA_VERSION,
        "contract": TASK_DRAFT_CONTRACT,
        "objective": _sourced(),
        "scope": {"included": _sourced(), "excluded": _sourced()},
        "universe": {"symbols": _sourced(), "semantics": _sourced()},
        "schedule": {
            "type": _sourced(),
            "value": _sourced(),
            "timezone": _sourced(),
        },
        "dimensions": {"required": [], "optional": []},
        "completion_criteria": [],
        "output_contract": {
            "artifact_type": _sourced("report", "system_default", 1.0),
            "format": _sourced("markdown", "system_default", 1.0),
            # No system-wide chapter skeleton.  A non-empty skeleton/template is
            # task-specific and therefore must retain its provenance.
            "skeleton": [],
            "template": _sourced(),
            "style": _sourced(),
        },
        "data_requirements": [],
        "parameters": [],
        "thresholds": [],
        "unresolved": [],
        "clarification": None,
    }


def _strict_json_object(answer: str) -> tuple[dict | None, str | None]:
    raw = str(answer or "").strip()
    if not raw:
        return None, "creator 输出为空"

    candidates = [raw]
    if raw.startswith("```"):
        lines = raw.splitlines()
        fenced = "\n".join(lines[1:])
        if fenced.rstrip().endswith("```"):
            fenced = fenced.rstrip()[:-3]
        if fenced.strip():
            candidates.insert(0, fenced.strip())

    start: int | None = None
    depth = 0
    in_string = False
    escaped = False
    for index, char in enumerate(raw):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"' and depth:
            in_string = True
        elif char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                candidates.append(raw[start : index + 1])
                start = None

    seen: set[str] = set()
    last_error: Exception | None = None
    saw_non_object = False
    for candidate in candidates:
        value = candidate.strip()
        if not value or value in seen:
            continue
        seen.add(value)
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            last_error = exc
            continue
        if isinstance(parsed, dict):
            return parsed, None
        saw_non_object = True

    if saw_non_object:
        return None, "TaskDraft 必须是 JSON 对象"
    detail = str(last_error) if last_error is not None else "未找到完整 JSON 对象"
    return None, f"creator 输出不是合法 JSON：{detail}"


def invoke_creator_with_retry(need: str, *, user_id: int | None = None) -> dict:
    """Invoke TaskDraft creator once, retrying one malformed JSON response."""
    from .automation_runner import invoke_agent

    response_count = 0
    format_failure_count = 0

    def inspect_answer(candidate: Any) -> str | None:
        nonlocal response_count, format_failure_count
        if not isinstance(candidate, str) or not candidate.strip():
            return None
        response_count += 1
        _parsed, parse_error = _strict_json_object(candidate)
        if parse_error is not None:
            format_failure_count += 1
        return parse_error

    def annotated(
        payload: Any, *, retry_attempted: bool, final_error: str | None = None
    ) -> Any:
        if not isinstance(payload, dict):
            return payload
        enriched = dict(payload)
        enriched["_creator_quality"] = {
            "llm_response_count": response_count,
            "format_failure_count": format_failure_count,
            "final_format_failed": final_error is not None,
            "retry_attempted": retry_attempted,
        }
        return enriched

    result = invoke_agent(need, role="creator", user_id=user_id)
    if not result or not result.get("ok"):
        return annotated(result, retry_attempted=False)
    answer = result.get("answer")
    error = inspect_answer(answer)
    if error is None and isinstance(answer, str) and answer.strip():
        return annotated(result, retry_attempted=False)
    if not isinstance(answer, str) or not answer.strip():
        return annotated(result, retry_attempted=False)

    retry_need = (
        f"{need}\n\n"
        "上一轮输出未通过 TaskDraft JSON 解析。请修复下列原始输出，"
        "只返回一个合法 JSON 对象，不要 markdown 围栏或解释文字。\n"
        f"解析错误：{error}\n"
        f"上一轮原始输出：\n{answer}"
    )
    try:
        retried = invoke_agent(retry_need, role="creator", user_id=user_id)
    except Exception:
        logger.exception("task creator JSON repair retry failed")
        return annotated(result, retry_attempted=True, final_error=error)
    if not retried or not retried.get("ok"):
        return annotated(result, retry_attempted=True, final_error=error)
    retry_answer = retried.get("answer")
    retry_error = inspect_answer(retry_answer)
    if isinstance(retry_answer, str) and retry_answer.strip():
        return annotated(retried, retry_attempted=True, final_error=retry_error)
    return annotated(result, retry_attempted=True, final_error=error)


def _normalize_source_fields(
    raw: Any,
    field: str,
    unresolved: list[dict],
    *,
    value_type: type | tuple[type, ...] | None = None,
) -> dict:
    if not isinstance(raw, Mapping):
        unresolved.append(
            _unresolved_item(field, "缺少或不是 {value,source,confidence} 对象")
        )
        return _sourced()
    value = raw.get("value")
    source = raw.get("source")
    confidence = raw.get("confidence")
    if value is None:
        unresolved.append(_unresolved_item(field, "用户未提供且没有可靠默认值"))
        return _sourced()
    if value_type is not None and (
        not isinstance(value, value_type) or isinstance(value, bool)
    ):
        unresolved.append(_unresolved_item(field, "value 类型不符合 TaskDraft schema"))
        return _sourced()
    if value_type is list and any(
        not isinstance(item, str) or not item.strip() for item in value
    ):
        unresolved.append(_unresolved_item(field, "value 必须是非空字符串数组"))
        return _sourced()
    if source not in TASK_DRAFT_SOURCES:
        unresolved.append(_unresolved_item(field, "非空值缺少合法 source"))
        return _sourced()
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not 0 <= float(confidence) <= 1
    ):
        unresolved.append(_unresolved_item(field, "confidence 必须是 0..1"))
        return _sourced()
    return _sourced(value, str(source), float(confidence))


def _normalize_question_list(
    raw: Any, field: str, unresolved: list[dict]
) -> list[dict]:
    if not isinstance(raw, list):
        unresolved.append(_unresolved_item(field, "必须是问题数组"))
        return []
    out: list[dict] = []
    for index, item in enumerate(raw[:32]):
        item_field = f"{field}[{index}]"
        if not isinstance(item, Mapping):
            unresolved.append(_unresolved_item(item_field, "dimension 必须是对象"))
            continue
        question = str(item.get("question") or "").strip()
        source = item.get("source")
        confidence = item.get("confidence")
        question_like = _is_question_like(question)
        if not question or not question_like or source not in TASK_DRAFT_SOURCES:
            unresolved.append(
                _unresolved_item(
                    item_field,
                    "dimension 必须是报告要回答的问题句，并带合法 source",
                )
            )
            continue
        if (
            isinstance(confidence, bool)
            or not isinstance(confidence, (int, float))
            or not 0 <= float(confidence) <= 1
        ):
            unresolved.append(_unresolved_item(item_field, "confidence 必须是 0..1"))
            continue
        out.append(
            {
                "question": question[:500],
                "source": str(source),
                "confidence": float(confidence),
            }
        )
    return out


def _normalize_sourced_list(raw: Any, field: str, unresolved: list[dict]) -> list[dict]:
    if not isinstance(raw, list):
        unresolved.append(
            _unresolved_item(field, "必须是 {value,source,confidence} 数组")
        )
        return []
    out: list[dict] = []
    for index, item in enumerate(raw[:64]):
        normalized = _normalize_source_fields(
            item, f"{field}[{index}]", unresolved, value_type=str
        )
        if normalized["value"] is not None:
            out.append(normalized)
    return out


def _normalize_named_values(raw: Any, field: str, unresolved: list[dict]) -> list[dict]:
    if not isinstance(raw, list):
        unresolved.append(_unresolved_item(field, "必须是参数对象数组"))
        return []
    out: list[dict] = []
    for index, item in enumerate(raw[:64]):
        if not isinstance(item, Mapping) or not str(item.get("name") or "").strip():
            unresolved.append(_unresolved_item(f"{field}[{index}]", "参数缺少 name"))
            continue
        name = str(item.get("name"))[:160]
        item_field = f"{field}.{name}"
        normalized = _normalize_source_fields(item, item_field, unresolved)
        out.append(
            {
                "name": name,
                "operator": (
                    str(item.get("operator"))[:80]
                    if item.get("operator") is not None
                    else None
                ),
                "value": normalized["value"],
                "unit": (
                    str(item.get("unit"))[:80] if item.get("unit") is not None else None
                ),
                "source": normalized["source"],
                "confidence": normalized["confidence"],
            }
        )
    return out


def _normalize_task_draft(
    parsed: Mapping[str, Any] | None, parse_error: str | None = None
) -> dict:
    draft = _empty_task_draft()
    unresolved: list[dict] = []
    if parsed is None:
        draft["parameters"] = [
            {
                "name": "通知渠道",
                "operator": None,
                "value": None,
                "unit": None,
                "source": None,
                "confidence": 0.0,
            }
        ]
        draft["unresolved"] = [
            _unresolved_item("$", parse_error or "TaskDraft 对象缺失", blocking=True),
            _unresolved_item("objective", "目标完全无法确定", blocking=True),
            _unresolved_item("schedule", "调度完全无法确定", blocking=True),
            _unresolved_item("parameters.通知渠道", "用户未提供通知渠道"),
        ]
        draft["clarification"] = {
            "field": "objective",
            "question": "这个自动化任务最终要回答或决定什么？",
            "choices": [],
        }
        return draft
    raw = dict(parsed or {})
    if parse_error:
        unresolved.append(_unresolved_item("$", parse_error, blocking=True))
    if raw.get("schema_version") != TASK_DRAFT_SCHEMA_VERSION:
        unresolved.append(_unresolved_item("schema_version", "必须为 1"))
    if raw.get("contract") != TASK_DRAFT_CONTRACT:
        unresolved.append(_unresolved_item("contract", "必须为 TaskDraft"))
    for key in TASK_DRAFT_TOP_LEVEL:
        if key not in raw:
            unresolved.append(_unresolved_item(key, "缺少 TaskDraft 必填字段"))
    unknown = sorted(set(raw) - set(TASK_DRAFT_TOP_LEVEL))
    if unknown:
        unresolved.append(
            _unresolved_item("$", "包含 schema 外字段：" + ", ".join(unknown[:16]))
        )

    draft["objective"] = _normalize_source_fields(
        raw.get("objective"), "objective", unresolved, value_type=str
    )
    for section, keys in (
        ("scope", ("included", "excluded")),
        ("universe", ("symbols", "semantics")),
        ("schedule", ("type", "value", "timezone")),
    ):
        section_raw = raw.get(section)
        if not isinstance(section_raw, Mapping):
            unresolved.append(_unresolved_item(section, "必须是对象"))
            section_raw = {}
        for key in keys:
            expected: type | tuple[type, ...] | None = None
            if section == "scope" or (section == "universe" and key == "symbols"):
                expected = list
            elif section == "universe" or section == "schedule":
                expected = str
            draft[section][key] = _normalize_source_fields(
                section_raw.get(key),
                f"{section}.{key}",
                unresolved,
                value_type=expected,
            )

    dimensions = raw.get("dimensions")
    if not isinstance(dimensions, Mapping):
        unresolved.append(_unresolved_item("dimensions", "必须是对象"))
        dimensions = {}
    draft["dimensions"] = {
        "required": _normalize_question_list(
            dimensions.get("required"), "dimensions.required", unresolved
        ),
        "optional": _normalize_question_list(
            dimensions.get("optional"), "dimensions.optional", unresolved
        ),
    }
    if not draft["dimensions"]["required"]:
        unresolved.append(
            _unresolved_item("dimensions.required", "至少需要一个报告必须回答的问题")
        )
    draft["completion_criteria"] = _normalize_sourced_list(
        raw.get("completion_criteria"), "completion_criteria", unresolved
    )
    if not draft["completion_criteria"]:
        unresolved.append(
            _unresolved_item("completion_criteria", "至少需要一项完成判据")
        )
    output_contract = raw.get("output_contract")
    if not isinstance(output_contract, Mapping):
        unresolved.append(_unresolved_item("output_contract", "必须是对象"))
        output_contract = {}
    requested_artifact_type = _normalize_source_fields(
        output_contract.get("artifact_type", _sourced("report", "system_default", 1.0)),
        "output_contract.artifact_type",
        unresolved,
        value_type=str,
    )
    artifact_type = str(requested_artifact_type.get("value") or "").strip().lower()
    if artifact_type not in ARTIFACT_TYPES:
        unresolved.append(
            _unresolved_item(
                "output_contract.artifact_type",
                "不支持的产物类型；可选值: "
                + ", ".join(sorted(ARTIFACT_TYPES))
                + "；扩展位置: app.validation_contracts.ARTIFACT_TYPES",
            )
        )
    else:
        requested_artifact_type["value"] = artifact_type
        draft["output_contract"]["artifact_type"] = requested_artifact_type
    requested_format = _normalize_source_fields(
        output_contract.get("format"),
        "output_contract.format",
        unresolved,
        value_type=str,
    )
    if requested_format["value"] is not None:
        draft["output_contract"]["format"] = requested_format
    requested_skeleton = _normalize_sourced_list(
        output_contract.get("skeleton"), "output_contract.skeleton", unresolved
    )
    legacy_system_default = tuple(
        item.get("value") for item in requested_skeleton
    ) == LEGACY_GENERIC_OUTPUT_SKELETON and all(
        item.get("source") == "system_default" for item in requested_skeleton
    )
    if requested_skeleton and not legacy_system_default:
        draft["output_contract"]["skeleton"] = requested_skeleton
    template_value = output_contract.get("template")
    if template_value is None:
        template_value = output_contract.get("markdown_template")
    has_template_value = (
        template_value.get("value") is not None
        if isinstance(template_value, Mapping)
        else template_value is not None
    )
    if has_template_value:
        draft["output_contract"]["template"] = _normalize_source_fields(
            template_value,
            "output_contract.template",
            unresolved,
            value_type=str,
        )
    style_value = output_contract.get("style")
    if style_value is None:
        style_value = output_contract.get("tone")
    has_style_value = (
        style_value.get("value") is not None
        if isinstance(style_value, Mapping)
        else style_value is not None
    )
    if has_style_value:
        draft["output_contract"]["style"] = _normalize_source_fields(
            style_value,
            "output_contract.style",
            unresolved,
            value_type=str,
        )
    draft["data_requirements"] = _normalize_sourced_list(
        raw.get("data_requirements"), "data_requirements", unresolved
    )
    if not draft["data_requirements"]:
        unresolved.append(
            _unresolved_item("data_requirements", "缺少数据时间/口径/证据声明")
        )
    draft["parameters"] = _normalize_named_values(
        raw.get("parameters"), "parameters", unresolved
    )
    draft["thresholds"] = _normalize_named_values(
        raw.get("thresholds"), "thresholds", unresolved
    )

    if not any(item.get("name") == "通知渠道" for item in draft["parameters"]):
        draft["parameters"].append(
            {
                "name": "通知渠道",
                "operator": None,
                "value": None,
                "unit": None,
                "source": None,
                "confidence": 0.0,
            }
        )
        unresolved.append(_unresolved_item("parameters.通知渠道", "用户未提供通知渠道"))

    model_unresolved = raw.get("unresolved")
    if isinstance(model_unresolved, list):
        for item in model_unresolved[:64]:
            if (
                not isinstance(item, Mapping)
                or not str(item.get("field") or "").strip()
            ):
                continue
            unresolved.append(
                _unresolved_item(
                    str(item.get("field")),
                    str(item.get("reason") or "未解决"),
                    blocking=bool(item.get("blocking")),
                )
            )

    objective_missing = draft["objective"]["value"] is None
    schedule_missing = (
        draft["schedule"]["type"]["value"] is None
        or draft["schedule"]["value"]["value"] is None
    )
    if objective_missing:
        unresolved.append(
            _unresolved_item("objective", "目标完全无法确定", blocking=True)
        )
        draft["clarification"] = {
            "field": "objective",
            "question": "这个自动化任务最终要回答或决定什么？",
            "choices": [],
        }
    elif schedule_missing:
        unresolved.append(
            _unresolved_item("schedule", "调度完全无法确定", blocking=True)
        )
        draft["clarification"] = {
            "field": "schedule",
            "question": "这个任务应在什么时间或频率运行？",
            "choices": [],
        }
    else:
        draft["clarification"] = None

    deduped: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in unresolved:
        marker = (item["field"], item["reason"])
        if marker not in seen:
            seen.add(marker)
            deduped.append(item)
    draft["unresolved"] = deduped[:128]
    _ensure_news_freshness_contract(draft)
    return draft


def _json_text(draft: Mapping[str, Any]) -> str:
    return json.dumps(draft, ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def _symbols(req: Mapping[str, Any]) -> list[str]:
    raw = req.get("symbols")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def assemble_user_need(req: Mapping[str, Any]) -> str:
    """Serialize only creator-relevant inputs; system prompt owns the schema."""
    payload = {
        key: req.get(key)
        for key in (
            "name",
            "description",
            "task_type",
            "symbols",
            "schedule_type",
            "schedule_value",
            "timezone",
            "notify_channel",
            "params",
            "conditions",
            "universe",
            "required_dimensions",
            "optional_dimensions",
            "metrics",
            "output_contract",
            "data_plan",
            "completion_criteria",
            "data_requirements",
            "template_prompt",
        )
        if req.get(key) not in (None, "", [], {})
    }
    return (
        "把以下自动化创建输入编译为 TaskDraft。只保留支持用户决策所需信息；"
        "输入未出现的内容不得标为 user。\n"
        + json.dumps(payload, ensure_ascii=False, default=str)
    )


def canonicalize_task_draft(answer: str) -> dict:
    """Strictly validate creator JSON and return canonical machine metadata."""
    parsed, error = _strict_json_object(answer)
    return _normalize_task_draft(parsed, error)


def _request_source(req: Mapping[str, Any], field: str, *, default: str) -> str:
    declared = req.get("field_sources") or req.get("_field_sources")
    if isinstance(declared, Mapping) and declared.get(field) in TASK_DRAFT_SOURCES:
        return str(declared[field])
    return default


def _raw_params(req: Mapping[str, Any]) -> dict:
    raw = req.get("params")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = None
    return dict(raw) if isinstance(raw, Mapping) else {}


def _value(raw: Any, default: Any = None) -> Any:
    if isinstance(raw, Mapping) and "value" in raw:
        return raw.get("value")
    return default if raw is None else raw


def _text_values(raw: Any, *, limit: int = 64) -> list[str]:
    values = raw if isinstance(raw, (list, tuple)) else [raw]
    out: list[str] = []
    for item in values[:limit]:
        value = _value(item)
        if isinstance(value, (list, tuple)):
            nested = value
        else:
            nested = [value]
        for candidate in nested:
            text = str(candidate or "").strip()
            if text and text not in out:
                out.append(text[:6000])
    return out


def _dimension_values(raw: Any, *, limit: int = 32) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw[:limit]:
        if isinstance(item, Mapping):
            text = str(item.get("question") or item.get("value") or "").strip()
        else:
            text = str(item or "").strip()
        if text and text not in out:
            out.append(text[:500])
    return out


def _question(text: str) -> str:
    value = str(text or "").strip()
    if _is_question_like(value):
        return value
    return f"{value}的结论是什么？"


def _direct_contract_source(req: Mapping[str, Any]) -> str:
    return "template" if str(req.get("source") or "") == "template" else "user"


_NEWS_TOPIC_RE = re.compile(r"新闻|资讯|快讯|消息|舆情", re.IGNORECASE)
NEWS_FRESHNESS_COMPLETION_CRITERION = (
    "当日无相关新闻时必须明确写‘当日无’，并列出搜索关键词、来源与时间窗；"
    "不得用运行日前一日及更早的旧闻充当当日事实或当日结论"
)
NEWS_FRESHNESS_DATA_REQUIREMENT = (
    "核验运行日当日新闻（时间窗：当日 00:00 至运行时刻，按任务时区）；"
    "逐项记录搜索关键词、来源、发布时间与搜索时间窗"
)
RUN_CONTEXT_HEADING = "### 本次运行上下文"


def _is_news_topic(objective: str) -> bool:
    return bool(_NEWS_TOPIC_RE.search(str(objective or "")))


def _fallback_dimension_contract(
    objective: str,
    symbols: list[str],
    req: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Resolve fallback questions without carrying topic-specific prompt policy."""

    guidance = resolve_analysis_guidance(objective, symbols, task=req)
    source = (
        "template" if guidance["status"] == "strategy_revision" else "system_default"
    )
    questions = [
        {"question": _question(item), "source": source, "confidence": 1.0}
        for item in guidance.get("required_dimensions") or []
    ]
    if questions:
        return questions, guidance

    original = (
        objective
        if _is_question_like(objective)
        else f"如何核验用户原目标：{objective}？"
    )
    objective_node = req.get("objective")
    objective_source = (
        str(objective_node.get("source") or "inferred")
        if isinstance(objective_node, Mapping)
        else ("user" if str(req.get("description") or "").strip() else "inferred")
    )
    objective_confidence = (
        float(objective_node.get("confidence") or 0.0)
        if isinstance(objective_node, Mapping)
        else (1.0 if objective_source == "user" else 0.0)
    )
    return [
        {
            "question": original,
            "source": objective_source,
            "confidence": objective_confidence,
        }
    ], guidance


def _ensure_news_freshness_contract(draft: dict[str, Any]) -> None:
    """Make current-day evidence semantics deterministic for every news draft."""
    objective = str(_value(draft.get("objective")) or "").strip()
    if not _is_news_topic(objective):
        return
    criteria = draft.get("completion_criteria")
    if not isinstance(criteria, list):
        criteria = []
        draft["completion_criteria"] = criteria
    criterion_text = "\n".join(_text_values(criteria))
    if not all(marker in criterion_text for marker in ("当日无", "搜索", "旧闻")):
        criteria.append(
            _sourced(NEWS_FRESHNESS_COMPLETION_CRITERION, "system_default", 1.0)
        )

    requirements = draft.get("data_requirements")
    if not isinstance(requirements, list):
        requirements = []
        draft["data_requirements"] = requirements
    requirement_text = "\n".join(_text_values(requirements))
    if not all(marker in requirement_text for marker in ("运行日", "时间窗", "来源")):
        requirements.append(
            _sourced(NEWS_FRESHNESS_DATA_REQUIREMENT, "system_default", 1.0)
        )


def fallback_task_draft(req: Mapping[str, Any] | None = None) -> dict:
    """Build canonical metadata deterministically without inventing user intent."""
    req = req or {}
    draft = _empty_task_draft()
    name = str(req.get("name") or "").strip()
    description = str(req.get("description") or "").strip()
    user_prompt = str(req.get("prompt") or "").strip()
    objective = user_prompt or description or name
    if objective:
        draft["objective"] = _sourced(
            objective,
            "user" if user_prompt or description else "inferred",
            1.0 if user_prompt or description else 0.75,
        )
    task_type = str(req.get("task_type") or "").strip()
    draft["scope"]["included"] = (
        _sourced([f"任务分类：{task_type}"], "user", 1.0) if task_type else _sourced()
    )
    draft["scope"]["excluded"] = _sourced()
    symbols = _symbols(req)
    asset_types = detect_asset_types(objective, symbols) if objective else ()
    confident_asset_type = bool(
        symbols or any(item != "market" for item in asset_types)
    )
    news_topic = _is_news_topic(objective)
    if symbols:
        draft["universe"]["symbols"] = _sourced(symbols, "user", 1.0)
        draft["universe"]["semantics"] = _sourced(
            "仅分析该固定标的列表", "inferred", 0.95
        )
    elif news_topic:
        draft["universe"]["semantics"] = _sourced(
            f"新闻主题：{objective}；未指定固定标的",
            "inferred",
            0.85,
        )
    elif confident_asset_type:
        draft["universe"]["semantics"] = _sourced(
            f"资产主题：{'、'.join(asset_types)}；未指定固定标的",
            "inferred",
            0.8,
        )
    schedule_type = str(req.get("schedule_type") or "").strip()
    schedule_value = str(req.get("schedule_value") or "").strip()
    timezone = str(req.get("timezone") or "").strip()
    if schedule_type:
        draft["schedule"]["type"] = _sourced(
            schedule_type, _request_source(req, "schedule_type", default="user"), 1.0
        )
    if schedule_value:
        draft["schedule"]["value"] = _sourced(
            schedule_value, _request_source(req, "schedule_value", default="user"), 1.0
        )
    if timezone:
        timezone_source = _request_source(
            req,
            "timezone",
            default="system_default" if timezone == "Asia/Shanghai" else "user",
        )
        draft["schedule"]["timezone"] = _sourced(timezone, timezone_source, 1.0)
    else:
        draft["schedule"]["timezone"] = _sourced("Asia/Shanghai", "system_default", 1.0)

    requested_required = _dimension_values(req.get("required_dimensions"))
    requested_optional = _dimension_values(req.get("optional_dimensions"))
    dimension_source = _direct_contract_source(req)
    if requested_required:
        draft["dimensions"]["required"] = [
            {
                "question": _question(item),
                "source": dimension_source,
                "confidence": 1.0,
            }
            for item in requested_required
        ]
    elif objective:
        resolved_dimensions, guidance = _fallback_dimension_contract(
            objective, symbols, req
        )
        draft["dimensions"]["required"] = resolved_dimensions
        if guidance["status"] == "generic_fallback":
            draft["unresolved"].append(
                _unresolved_item(
                    "dimensions.required",
                    "generic_fallback: 当前无可用 guide/strategy revision，"
                    "仅保留用户原目标，无法展开资产专用维度",
                )
            )
    draft["dimensions"]["optional"] = [
        {
            "question": _question(item),
            "source": dimension_source,
            "confidence": 1.0,
        }
        for item in requested_optional
    ]
    requested_criteria = _text_values(req.get("completion_criteria"))
    draft["completion_criteria"] = (
        [_sourced(item, dimension_source, 1.0) for item in requested_criteria]
        if requested_criteria
        else [
            _sourced(
                (
                    "逐项回答全部必答问题；运行时间窗内没有相关新闻时必须明说"
                    "‘当日无’并给出搜索依据，不得用旧闻充数"
                    if news_topic
                    else "逐项回答全部必答问题；不能确认的项目必须说明证据缺口"
                ),
                "system_default",
                1.0,
            )
        ]
    )
    requested_data = _text_values(req.get("data_requirements"))
    draft["data_requirements"] = (
        [_sourced(item, dimension_source, 1.0) for item in requested_data]
        if requested_data
        else [
            _sourced(
                (
                    "新闻事实需按任务时间窗分别记录内部源与公开 Web 来源、发布时间和检索口径"
                    if news_topic
                    else "支撑结论的事实需声明时间、口径、单位（如适用）与证据归属"
                ),
                "system_default",
                1.0,
            )
        ]
    )
    direct_output = req.get("output_contract")
    if isinstance(direct_output, Mapping):
        direct_artifact_type = _value(direct_output.get("artifact_type"))
        if direct_artifact_type:
            artifact_type = str(direct_artifact_type).strip().lower()
            if artifact_type in ARTIFACT_TYPES:
                draft["output_contract"]["artifact_type"] = _sourced(
                    artifact_type, dimension_source, 1.0
                )
        direct_format = _value(direct_output.get("format"))
        if direct_format:
            draft["output_contract"]["format"] = _sourced(
                str(direct_format), dimension_source, 1.0
            )
        direct_skeleton = _text_values(
            direct_output.get("skeleton") or direct_output.get("sections")
        )
        if direct_skeleton:
            draft["output_contract"]["skeleton"] = [
                _sourced(item, dimension_source, 1.0) for item in direct_skeleton
            ]
        direct_template = _value(
            direct_output.get("template")
            or direct_output.get("markdown_template")
            or direct_output.get("example")
        )
        if direct_template:
            draft["output_contract"]["template"] = _sourced(
                str(direct_template)[:6000], dimension_source, 1.0
            )
        direct_style = _value(direct_output.get("style") or direct_output.get("tone"))
        if direct_style:
            draft["output_contract"]["style"] = _sourced(
                str(direct_style)[:1000], dimension_source, 1.0
            )
    template_hint = str(req.get("template_prompt") or "").strip()
    if template_hint:
        draft["data_requirements"].insert(
            0,
            _sourced(
                "模板约束：" + template_hint[:2000],
                "template",
                1.0,
            ),
        )
    notify = str(req.get("notify_channel") or "").strip()
    draft["parameters"].append(
        {
            "name": "通知渠道",
            "operator": None,
            "value": notify or None,
            "unit": None,
            "source": "user" if notify else None,
            "confidence": 1.0 if notify else 0.0,
        }
    )
    for key, value in _raw_params(req).items():
        if value is None:
            continue
        item = {
            "name": str(key)[:160],
            "operator": None,
            "value": value,
            "unit": None,
            "source": "user",
            "confidence": 1.0,
        }
        target = "thresholds" if "threshold" in str(key).lower() else "parameters"
        draft[target].append(item)
    if req.get("threshold") is not None and not any(
        item.get("name") == "threshold" for item in draft["thresholds"]
    ):
        draft["thresholds"].append(
            {
                "name": "threshold",
                "operator": (
                    str(req.get("operator"))[:80]
                    if req.get("operator") is not None
                    else None
                ),
                "value": req.get("threshold"),
                "unit": None,
                "source": "user",
                "confidence": 1.0,
            }
        )
    return _normalize_task_draft(draft)


def fallback_task_draft_json(req: Mapping[str, Any] | None = None) -> str:
    """Compatibility helper for callers that explicitly need machine JSON."""
    return _json_text(fallback_task_draft(req))


def _format_named_values(items: Any) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for item in items[:64]:
        if not isinstance(item, Mapping) or item.get("value") is None:
            continue
        name = str(item.get("name") or "参数").strip()
        operator = str(item.get("operator") or "").strip()
        value = item.get("value")
        unit = str(item.get("unit") or "").strip()
        rendered = " ".join(
            part for part in (name, operator, str(value), unit) if str(part).strip()
        )
        if rendered and rendered not in out:
            out.append(rendered[:500])
    return out


def _custom_output_preferences(
    draft: Mapping[str, Any], req: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    output = draft.get("output_contract")
    output = output if isinstance(output, Mapping) else {}
    artifact_type = str(_value(output.get("artifact_type"), "report") or "report")
    artifact_type = artifact_type.strip().lower()
    if artifact_type not in ARTIFACT_TYPES:
        artifact_type = "report"
    format_node = output.get("format")
    format_value = str(_value(format_node, "markdown") or "markdown").strip()
    format_source = (
        format_node.get("source") if isinstance(format_node, Mapping) else None
    )
    skeleton = _text_values(output.get("skeleton"))
    template_node = output.get("template")
    template = str(_value(template_node, "") or "").strip()[:6000]
    template_source = (
        template_node.get("source") if isinstance(template_node, Mapping) else None
    )
    style_node = output.get("style")
    style = str(_value(style_node, "") or "").strip()[:1000]
    style_source = style_node.get("source") if isinstance(style_node, Mapping) else None
    custom = bool(
        artifact_type != "report"
        or skeleton
        or (template and template_source != "system_default")
        or (style and style_source != "system_default")
        or (format_value.lower() != "markdown" and format_source != "system_default")
    )

    direct = req.get("output_contract") if isinstance(req, Mapping) else None
    if isinstance(direct, Mapping):
        direct_artifact_type = _value(direct.get("artifact_type"))
        if direct_artifact_type:
            candidate = str(direct_artifact_type).strip().lower()
            if candidate in ARTIFACT_TYPES:
                artifact_type = candidate
                custom = custom or artifact_type != "report"
        direct_format = _value(direct.get("format"))
        if direct_format:
            format_value = str(direct_format).strip()
            custom = custom or format_value.lower() != "markdown"
        direct_skeleton = _text_values(direct.get("skeleton") or direct.get("sections"))
        if direct_skeleton:
            skeleton = direct_skeleton
            custom = True
        direct_template = _value(
            direct.get("template")
            or direct.get("markdown_template")
            or direct.get("example")
        )
        if direct_template:
            template = str(direct_template).strip()[:6000]
            custom = True
        direct_style = _value(direct.get("style") or direct.get("tone"))
        if direct_style:
            style = str(direct_style).strip()[:1000]
            custom = True
        if (
            direct.get("customized") is False
            and not skeleton
            and not template
            and not style
        ):
            custom = False
    return {
        "customized": custom,
        "artifact_type": artifact_type,
        "format": format_value or "markdown",
        "skeleton": skeleton,
        "template": template,
        "style": style,
    }


def _reporting_markdown(
    draft: Mapping[str, Any], req: Mapping[str, Any] | None = None
) -> str:
    preferences = _custom_output_preferences(draft, req)
    lines: list[str] = []
    if preferences["customized"]:
        lines.append("任务自定义的汇报格式优先于通用写作习惯。")
        if preferences["format"]:
            lines.append(f"- **输出形式**：{preferences['format']}")
        if preferences["skeleton"]:
            lines.append("- **章节/顺序**：" + " → ".join(preferences["skeleton"]))
        if preferences["template"]:
            lines.extend(
                [
                    "- **Markdown 模板或样例**（保持其结构与语气，勿把占位提示当事实）：",
                    "",
                    "```markdown",
                    preferences["template"],
                    "```",
                ]
            )
        if preferences["style"]:
            lines.append(f"- **文体/语气**：{preferences['style']}")
    else:
        lines.append(
            "默认采用研报式叙述：以任务分析目标/问题为主线，结论先行，自然行文；"
            "没有固定四段骨架，由撰写者按内容需要选择小标题、表格与清单，也不要为了形式完整而补空章节。"
        )
    lines.extend(
        [
            "- 报告以任务分析目标为主线，直接回答目标并自然覆盖必须回答的维度；不复述『要回答的问题』，目标之外的旁支不铺陈。",
            "- 使用清楚的报告标题，开头用一两句白话直接给核心结论（像给决策者汇报）；随后按读者理解顺序展开，小标题、表格与清单按内容需要使用。",
            "- 事实与推断用自然语言区分，不逐句加括号标签：事实写“据 X 公告/数据/口径，时间……”；推断写“目前缺 X 数据，此为推断”；无法确认的写“尚不确定”；置信度只在关键判断出现一次。",
            "- 数据缺口在相关结论处一句话披露，不强制专章；不得由缺失数据推出无变化、无风险或未触发。",
            "- 数字只用于支持判断，不堆指标或无意义小数位；关键数值适合对照时用紧凑表格。",
            "- 证据用自然语言点出出处；正文不得出现 child_xx、evidence 文件名等审计字段。",
            "- 反模式（不要这样写，仅示例）：①复述『本次要回答的问题』；②每段都是『粗体标签：一整段』；③每段结尾括号标签“（事实，置信度中低）”；④表格列“证据归属｜child_02”；⑤通篇“→ 因此”推导句。",
        ]
    )
    return "\n".join(lines)


def compile_task_prompt(
    draft: Mapping[str, Any],
    req: Mapping[str, Any] | None = None,
    *,
    run_context: Mapping[str, Any] | None = None,
) -> str:
    """Compile machine metadata into the two agent-facing Markdown layers."""
    payload = deepcopy(dict(draft or {}))
    _ensure_news_freshness_contract(payload)
    objective = str(_value(payload.get("objective"), "") or "").strip()
    scope = payload.get("scope") if isinstance(payload.get("scope"), Mapping) else {}
    universe = (
        payload.get("universe") if isinstance(payload.get("universe"), Mapping) else {}
    )
    schedule = (
        payload.get("schedule") if isinstance(payload.get("schedule"), Mapping) else {}
    )
    dimensions = (
        payload.get("dimensions")
        if isinstance(payload.get("dimensions"), Mapping)
        else {}
    )
    required = _dimension_values(dimensions.get("required"))
    optional = _dimension_values(dimensions.get("optional"))
    criteria = _text_values(payload.get("completion_criteria"))
    data_requirements = _text_values(payload.get("data_requirements"))
    parameters = _format_named_values(payload.get("parameters"))
    thresholds = _format_named_values(payload.get("thresholds"))
    included = _text_values(scope.get("included"))
    excluded = _text_values(scope.get("excluded"))
    symbols = _text_values(universe.get("symbols"))
    semantics = str(_value(universe.get("semantics"), "") or "").strip()
    schedule_bits = [
        str(_value(schedule.get(key), "") or "").strip()
        for key in ("type", "value", "timezone")
    ]
    schedule_text = " / ".join(item for item in schedule_bits if item)
    runtime = dict(run_context or {})
    runtime_timezone = str(
        runtime.get("timezone") or schedule_bits[2] or "Asia/Shanghai"
    ).strip()
    run_date = str(runtime.get("run_date") or "{{run_date}}").strip()
    window_start = str(runtime.get("window_start") or "{{window_start}}").strip()
    window_end = str(runtime.get("window_end") or "{{window_end}}").strip()

    lines = ["## 执行指引", ""]
    lines.append(f"- **目标**：{objective or '目标尚未明确；仅执行可确认部分。'}")
    if included:
        lines.append("- **纳入范围**：" + "；".join(included))
    if excluded:
        lines.append("- **排除范围**：" + "；".join(excluded))
    if symbols or semantics:
        universe_text = "、".join(symbols) if symbols else "未指定固定标的"
        if semantics:
            universe_text += f"（{semantics}）"
        lines.append("- **对象/标的**：" + universe_text)
    if schedule_text:
        lines.append("- **运行语境**：" + schedule_text)
    lines.extend(
        [
            "",
            RUN_CONTEXT_HEADING,
            "",
            f"- **运行日**：{run_date}（{runtime_timezone}）",
            f"- **证据时间窗**：{window_start} 至 {window_end}",
            "- 相对时间词（当日、昨日、最近）只按本次运行上下文解释，不沿用构建日。",
        ]
    )
    if parameters:
        lines.append("- **参数**：" + "；".join(parameters))
    if thresholds:
        lines.append("- **阈值**：" + "；".join(thresholds))
    if required:
        lines.extend(["", "### 必须回答", ""])
        lines.extend(f"{index}. {item}" for index, item in enumerate(required, 1))
    if optional:
        lines.extend(["", "### 可选分析", ""])
        lines.extend(f"- {item}" for item in optional)
    if criteria:
        lines.extend(["", "### 验收标准", ""])
        lines.extend(f"- {item}" for item in criteria)
    if data_requirements:
        lines.extend(["", "### 数据要求", ""])
        lines.extend(f"- {item}" for item in data_requirements)
    lines.extend(
        [
            "",
            "### 禁止与降级规则",
            "",
            "- 不编造数据、证据、事件或结论，不把工具/接口失败写成业务事实。",
            "- 部分数据可用时继续完成可确认部分，并明确适用边界；全部取数失败时如实说明原因。",
            "- 陈旧数据不得写成当日事实；若当日新闻为空，必须明确写‘当日无’并给出搜索依据。",
            "- 不向用户反问，不创建或修改任务，不输出 ask_user/proposal JSON。",
            "",
            "## 汇报指引",
            "",
            _reporting_markdown(payload, req),
        ]
    )
    lines.extend(
        [
            "",
            render_analysis_guidance(
                objective,
                symbols,
                task=req,
            ),
        ]
    )
    return "\n".join(lines).strip()


def bind_task_run_context(prompt: str, run_context: Mapping[str, Any] | None) -> str:
    """Bind one run's date/window into compiled or legacy task Markdown."""
    context = dict(run_context or {})
    timezone_name = str(context.get("timezone") or "Asia/Shanghai").strip()
    values = {
        "{{run_date}}": str(context.get("run_date") or "未提供").strip(),
        "{{window_start}}": str(context.get("window_start") or "未提供").strip(),
        "{{window_end}}": str(context.get("window_end") or "未提供").strip(),
    }
    rendered = str(prompt or "")
    for marker, value in values.items():
        rendered = rendered.replace(marker, value)
    if RUN_CONTEXT_HEADING not in rendered:
        block = "\n".join(
            [
                RUN_CONTEXT_HEADING,
                "",
                f"- **运行日**：{values['{{run_date}}']}（{timezone_name}）",
                (
                    "- **证据时间窗**："
                    f"{values['{{window_start}}']} 至 {values['{{window_end}}']}"
                ),
                "- 相对时间词（当日、昨日、最近）只按本次运行上下文解释，不沿用构建日。",
            ]
        )
        rendered = f"{rendered.rstrip()}\n\n{block}"
    return rendered.strip()


def wrap_agent_prompt_markdown(text: str, req: Mapping[str, Any] | None = None) -> str:
    """Wrap legacy/free-form/template text without changing its task-specific voice."""
    body = str(text or "").strip()
    if "## 执行指引" in body and "## 汇报指引" in body:
        return body
    parsed, error = _strict_json_object(body)
    if parsed is not None and parsed.get("contract") == TASK_DRAFT_CONTRACT:
        return compile_task_prompt(_normalize_task_draft(parsed, error), req)
    if not body:
        return compile_task_prompt(fallback_task_draft(req), req)
    # Embedded headings belong to the execution material; demote them so the two
    # instruction layers remain the only H2 sections in the generated prompt.
    body = re.sub(r"(?m)^#{1,2}\s+", "### ", body)
    draft = fallback_task_draft(req)
    return (
        "## 执行指引\n\n"
        + body
        + "\n\n## 汇报指引\n\n"
        + _reporting_markdown(draft, req)
    ).strip()


def extract_four_sections(answer: str) -> str:
    """Compatibility name: creator JSON now compiles to two-layer Markdown."""
    return compile_task_prompt(canonicalize_task_draft(answer))


def task_draft_metadata(draft: Mapping[str, Any]) -> dict[str, Any]:
    """Project canonical TaskDraft fields into durable planner/gate metadata."""
    payload = dict(draft or {})
    dimensions = (
        payload.get("dimensions")
        if isinstance(payload.get("dimensions"), Mapping)
        else {}
    )
    output = _custom_output_preferences(payload)
    plain_output: dict[str, Any] = {"artifact_type": output["artifact_type"]}
    if output["customized"]:
        plain_output.update(
            {
                "customized": True,
                "format": output["format"],
            }
        )
        if output["skeleton"]:
            plain_output["skeleton"] = output["skeleton"]
        if output["template"]:
            plain_output["template"] = output["template"]
        if output["style"]:
            plain_output["style"] = output["style"]
    universe = (
        payload.get("universe") if isinstance(payload.get("universe"), Mapping) else {}
    )
    symbols_node = universe.get("symbols")
    inferred_symbols: dict[str, Any] | None = None
    if isinstance(symbols_node, Mapping) and symbols_node.get("source") == "inferred":
        symbols = _text_values(symbols_node.get("value"), limit=200)
        if symbols:
            inferred_symbols = {
                "symbols": symbols,
                "source": "inferred",
                "confidence": float(symbols_node.get("confidence") or 0.0),
            }
    return {
        "creator_task_draft": payload,
        "required_dimensions": _dimension_values(dimensions.get("required")),
        "optional_dimensions": _dimension_values(dimensions.get("optional")),
        "completion_criteria": _text_values(payload.get("completion_criteria")),
        "data_requirements": _text_values(payload.get("data_requirements")),
        "output_contract": plain_output,
        "inferred_symbols": inferred_symbols,
    }


def fallback_task_prompt(req: Mapping[str, Any] | None = None) -> str:
    """Return a non-empty two-layer Markdown prompt for creator degradation."""
    return compile_task_prompt(fallback_task_draft(req), req)


def generate_charge_ref(
    user_id: int | None,
    *,
    request_id: str | None = None,
    name: str = "",
    description: str = "",
    task_type: str | None = None,
    symbols: list[str] | None = None,
) -> str:
    """Stable generate billing key: same request retries share one consume row."""
    key = str(request_id or "").strip()
    if key:
        return f"gen:{key}"
    raw = json.dumps(
        {
            "u": user_id,
            "n": name,
            "d": description,
            "t": task_type,
            "s": list(symbols or []),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return f"gen:{hashlib.sha256(raw.encode()).hexdigest()[:16]}"


def generate_task_prompt_bundle(
    req: Mapping[str, Any], user_id: int | None = None
) -> dict[str, Any]:
    """Return agent Markdown plus canonical machine metadata; never raise to API."""
    payload = req or {}
    draft: dict[str, Any]
    result: dict[str, Any] | None = None
    request_ref = generate_charge_ref(
        user_id,
        request_id=str(
            payload.get("request_id")
            or payload.get("task_id")
            or payload.get("id")
            or ""
        ).strip()
        or None,
        name=str(payload.get("name") or ""),
        description=str(payload.get("description") or ""),
        task_type=payload.get("task_type"),
        symbols=list(payload.get("symbols") or []),
    )
    recorded = False

    def finish(
        current_draft: dict[str, Any],
        *,
        fallback_hit: bool,
        outcome: str,
    ) -> dict[str, Any]:
        nonlocal recorded
        from .creator_observability import record_creator_quality

        if not recorded:
            record_creator_quality(
                result=result,
                draft=current_draft,
                fallback_hit=fallback_hit,
                source="generate",
                task_id=payload.get("task_id") or payload.get("id"),
                user_id=user_id,
                task_type=payload.get("task_type"),
                request_ref=request_ref,
                outcome=outcome,
            )
            recorded = True
        return {
            "prompt": compile_task_prompt(current_draft, payload),
            "task_draft": current_draft,
        }

    try:
        need = assemble_user_need(payload)
        from .automation_runner import charge_llm_result

        try:
            result = invoke_creator_with_retry(need, user_id=user_id)
        except Exception as exc:  # noqa: BLE001 - creator must degrade, never fail API
            logger.warning("task creator 调用异常: %s", exc)
            draft = fallback_task_draft(payload)
            return finish(draft, fallback_hit=True, outcome="llm_call_exception")

        if not result or not result.get("ok"):
            draft = fallback_task_draft(payload)
            return finish(draft, fallback_hit=True, outcome="llm_call_failed")
        answer = result.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            draft = fallback_task_draft(payload)
            return finish(draft, fallback_hit=True, outcome="empty_output")
        try:
            charge_llm_result(
                user_id,
                result,
                need,
                ref_id=request_ref,
            )
        except Exception as exc:
            from .points import InsufficientPointsError

            if isinstance(exc, InsufficientPointsError):
                logger.warning(
                    "creator generate pending charge user_id=%s ref=%s",
                    user_id,
                    request_ref,
                )
            else:
                logger.exception(
                    "charge creator generate points failed user_id=%s", user_id
                )
        strict, contract_error = _strict_json_object(answer)
        if contract_error:
            draft = fallback_task_draft(payload)
            draft["unresolved"] = [
                _unresolved_item("$", contract_error, blocking=True),
                *list(draft.get("unresolved") or []),
            ][:128]
            return finish(draft, fallback_hit=True, outcome="fallback")
        else:
            draft = _normalize_task_draft(strict)
        return finish(draft, fallback_hit=False, outcome="completed")
    except Exception as exc:  # noqa: BLE001 - final deterministic boundary
        logger.warning("task creator 降级: %s", exc)
        draft = fallback_task_draft(payload)
        return finish(draft, fallback_hit=True, outcome="boundary_exception")


def generate_task_prompt(req: Mapping[str, Any], user_id: int | None = None) -> str:
    """Return the agent-facing Markdown body; machine metadata stays separate."""
    return str(generate_task_prompt_bundle(req, user_id=user_id)["prompt"])
