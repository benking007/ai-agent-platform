# -*- coding: utf-8 -*-
"""Task Creator: compile user intent into a validated TaskDraft JSON contract.

The creator never persists tasks.  Model/runtime failures use the same deterministic
contract, so callers always receive valid JSON and missing intent stays explicit.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Mapping
from typing import Any

from .agent_prompts import CREATOR_SYSTEM_PROMPT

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
GENERIC_OUTPUT_SKELETON = (
    "核心结论",
    "关键依据",
    "推断及置信度",
    "缺口与下一观察点",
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
            "format": _sourced("markdown", "system_default", 1.0),
            "skeleton": [
                _sourced(section, "system_default", 1.0)
                for section in GENERIC_OUTPUT_SKELETON
            ],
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
    if not raw.startswith("{") or not raw.endswith("}"):
        return None, "creator 输出含 prose、markdown 围栏或非 JSON 前后缀"
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        return None, f"creator 输出不是合法 JSON：{exc}"
    if not isinstance(parsed, dict):
        return None, "TaskDraft 必须是 JSON 对象"
    return parsed, None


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
        question_like = question.endswith(("?", "？")) or any(
            marker in question
            for marker in ("是否", "什么", "如何", "哪项", "为何", "能否")
        )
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
    if requested_skeleton:
        draft["output_contract"]["skeleton"] = requested_skeleton
    else:
        unresolved.append(
            _unresolved_item(
                "output_contract.skeleton",
                "未声明输出骨架，已使用带 provenance 的系统默认四段",
            )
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
            "template_prompt",
        )
        if req.get(key) not in (None, "", [], {})
    }
    return (
        "把以下自动化创建输入编译为 TaskDraft。只保留支持用户决策所需信息；"
        "输入未出现的内容不得标为 user。\n"
        + json.dumps(payload, ensure_ascii=False, default=str)
    )


def extract_four_sections(answer: str) -> str:
    """Compatibility name: strictly validate and canonicalize TaskDraft JSON."""
    parsed, error = _strict_json_object(answer)
    return _json_text(_normalize_task_draft(parsed, error))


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


def fallback_task_prompt(req: Mapping[str, Any] | None = None) -> str:
    """Deterministically compile a valid TaskDraft without inventing user intent."""
    req = req or {}
    draft = _empty_task_draft()
    name = str(req.get("name") or "").strip()
    description = str(req.get("description") or "").strip()
    objective = description or name
    if objective:
        draft["objective"] = _sourced(
            objective,
            "user" if description else "inferred",
            1.0 if description else 0.75,
        )
    task_type = str(req.get("task_type") or "").strip()
    draft["scope"]["included"] = (
        _sourced([f"任务分类：{task_type}"], "user", 1.0) if task_type else _sourced()
    )
    draft["scope"]["excluded"] = _sourced()
    symbols = _symbols(req)
    if symbols:
        draft["universe"]["symbols"] = _sourced(symbols, "user", 1.0)
        draft["universe"]["semantics"] = _sourced(
            "仅分析该固定标的列表", "inferred", 0.95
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

    if objective:
        draft["dimensions"]["required"] = [
            {
                "question": f"关于『{objective}』，当前证据支持的核心结论是什么？",
                "source": "inferred",
                "confidence": 0.7,
            }
        ]
    draft["completion_criteria"] = [
        _sourced(
            "逐项回答全部 required dimensions；不能确认的项目必须说明证据缺口",
            "system_default",
            1.0,
        )
    ]
    draft["data_requirements"] = [
        _sourced(
            "支撑结论的事实需声明时间、口径、单位（如适用）与证据归属",
            "system_default",
            1.0,
        )
    ]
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
    return _json_text(_normalize_task_draft(draft))


def generate_task_prompt(req: Mapping[str, Any], user_id: int | None = None) -> str:
    """Invoke creator and return canonical TaskDraft JSON; never raise to the API."""
    payload = req or {}
    try:
        need = assemble_user_need(payload)
        from .automation_runner import charge_llm_result, invoke_agent

        try:
            parsed = invoke_agent(need, role="creator", user_id=user_id)
        except Exception as exc:  # noqa: BLE001 - creator must degrade, never fail API
            logger.warning("task creator 调用异常: %s", exc)
            return fallback_task_prompt(payload)

        if not parsed or not parsed.get("ok"):
            return fallback_task_prompt(payload)
        answer = parsed.get("answer")
        if not isinstance(answer, str) or not answer.strip():
            return fallback_task_prompt(payload)
        try:
            request_key = (
                str(
                    payload.get("request_id")
                    or payload.get("task_id")
                    or payload.get("id")
                    or "request"
                ).strip()
                or "request"
            )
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
        strict, contract_error = _strict_json_object(answer)
        if contract_error:
            fallback = json.loads(fallback_task_prompt(payload))
            fallback["unresolved"] = [
                _unresolved_item("$", contract_error, blocking=False),
                *list(fallback.get("unresolved") or []),
            ][:128]
            return _json_text(fallback)
        return _json_text(_normalize_task_draft(strict))
    except Exception as exc:  # noqa: BLE001 - contract guarantees a JSON fallback
        logger.warning("task creator 降级: %s", exc)
        try:
            return fallback_task_prompt(payload)
        except Exception:  # noqa: BLE001 - static empty fallback is the final boundary
            return fallback_task_prompt({})
