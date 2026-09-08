"""Pure contract compilation and plan normalization for automation orchestration."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .assignment_contract import assignment_stage_value
from .automation_policy import (
    AUTOMATION_CHILD_TOOLS,
    is_news_dimension,
)
from .orchestration_core import (
    assignment_scope_hash as task_scope_hash,
)
from .orchestration_core import (
    decide_adaptive_research,
)
from .orchestration_core import (
    normalize_string_list as _string_list,
)
from .validation_contracts import ARTIFACT_TYPES, dimension_contracts

_SUBTASK_ID_RE = re.compile(r"^r[0-9]{2}_t[0-9]{2}$")
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)
_STATUS_ALIASES = {
    "complete": "success",
    "completed": "success",
    "success": "success",
    "partial": "partial",
    "failed": "failed",
    "timeout": "timeout",
    "cancelled": "cancelled",
}


def _json_default(value: Any) -> Any:
    if isinstance(value, (Path, datetime, date)):
        return str(value)
    return str(value)


def _mapping_list(value: Any, *, limit: int) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value[: max(0, int(limit))] if isinstance(item, Mapping)]


def _safe_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return int(default)


def _truncate_child_result(
    result: Mapping[str, Any],
    *,
    child_id: str,
    limits: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, dict[str, int]]]:
    """Keep the first configured entries and disclose every discarded tail."""

    accepted = dict(result)
    overflow: dict[str, dict[str, int]] = {}
    for field in ("facts", "calculations", "gaps", "errors", "target_gap_ids"):
        value = accepted.get(field)
        maximum = max(1, _safe_int(limits.get(field), 1))
        if isinstance(value, list) and len(value) > maximum:
            overflow[field] = {
                "received": len(value),
                "kept": maximum,
                "discarded": len(value) - maximum,
            }
            accepted[field] = value[:maximum]
    summary = accepted.get("summary")
    summary_limit = max(1, _safe_int(limits.get("summary_chars"), 1))
    if isinstance(summary, str) and len(summary) > summary_limit:
        overflow["summary"] = {
            "received": len(summary),
            "kept": summary_limit,
            "discarded": len(summary) - summary_limit,
        }
        accepted["summary"] = summary[:summary_limit]
    coverage = accepted.get("coverage")
    if isinstance(coverage, Mapping):
        normalized_coverage = dict(coverage)
        maximum = max(1, _safe_int(limits.get("required_dimensions"), 1))
        for field in (
            "required_dimensions",
            "covered_dimensions",
            "missing_dimensions",
        ):
            value = normalized_coverage.get(field)
            if isinstance(value, list) and len(value) > maximum:
                overflow[f"coverage.{field}"] = {
                    "received": len(value),
                    "kept": maximum,
                    "discarded": len(value) - maximum,
                }
                normalized_coverage[field] = value[:maximum]
        required = list(normalized_coverage.get("required_dimensions") or [])
        covered = [
            item
            for item in normalized_coverage.get("covered_dimensions") or []
            if item in required
        ]
        normalized_coverage["covered_dimensions"] = covered
        normalized_coverage["missing_dimensions"] = [
            item for item in required if item not in set(covered)
        ]
        normalized_coverage["score"] = (
            len(covered) / len(required) if required else 0.0
        )
        normalized_coverage["dimension_contracts"] = dimension_contracts(required)
        accepted["coverage"] = normalized_coverage
    if overflow:
        overflow_gap = {
            "gap_id": f"overflow:{child_id or 'unknown'}",
            "dimension_id": "contract:child_result_overflow",
            "dimension": "ChildResult contract",
            "description": "ChildResult 超限字段已按契约截断，尾部材料未进入验收",
            "severity": "non_blocking",
            "retryable": False,
            "required": True,
            "unbound_gap": True,
            "overflow": overflow,
        }
        accepted["gaps"] = [*(accepted.get("gaps") or []), overflow_gap]
    return accepted, overflow


def _decode_json_object(text: str) -> dict | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    decoder = json.JSONDecoder()
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return parsed
    except (ValueError, TypeError):
        pass
    idx = 0
    while True:
        start = raw.find("{", idx)
        if start < 0:
            return None
        try:
            parsed, _end = decoder.raw_decode(raw[start:])
        except (ValueError, TypeError):
            idx = start + 1
            continue
        if isinstance(parsed, dict):
            return parsed
        idx = start + 1


def _alias_child_status(value: Any) -> str:
    return _STATUS_ALIASES.get(str(value or "").strip().lower(), "")


def _json_object(text: Any) -> dict | None:
    """Extract a JSON object, tolerating prose prefixes and Markdown fences."""
    if isinstance(text, Mapping):
        return dict(text)
    raw = str(text or "").strip()
    if not raw:
        return None
    candidates: list[dict] = []
    seen: set[int] = set()

    def _remember(parsed: dict | None) -> None:
        if not parsed:
            return
        marker = id(parsed)
        if marker in seen:
            return
        seen.add(marker)
        candidates.append(parsed)

    for match in _JSON_FENCE_RE.finditer(raw):
        _remember(_decode_json_object(match.group(1)))
    _remember(_decode_json_object(raw))
    if not candidates:
        return None
    for item in candidates:
        if item.get("schema_version") == 1 and (
            item.get("facts") is not None or item.get("coverage") is not None
        ):
            return item
    for item in candidates:
        if item.get("schema_version") == 1:
            return item
    return candidates[0]


def _task_draft(text: Any) -> dict:
    """Return only a canonical TaskDraft embedded at the start of a run prompt."""
    parsed = _json_object(text)
    if (
        isinstance(parsed, dict)
        and parsed.get("schema_version") == 1
        and parsed.get("contract") == "TaskDraft"
    ):
        return parsed
    return {}


def _contract_texts(value: Any, *, limit: int = 64) -> list[str]:
    """Read text from deterministic contract values, never arbitrary objects."""
    if isinstance(value, str):
        text = value.strip()
        return [text[:500]] if text else []
    if isinstance(value, Mapping):
        if "value" in value:
            return _contract_texts(value.get("value"), limit=limit)
        return []
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        for text in _contract_texts(item, limit=limit):
            if text not in out:
                out.append(text)
            if len(out) >= limit:
                return out
    return out


def _contract_text(value: Any, *, max_chars: int = 6_000) -> str:
    """Read one trusted contract text while preserving free-form Markdown."""
    if isinstance(value, Mapping) and "value" in value:
        value = value.get("value")
    text = str(value or "").strip()
    return text[: max(0, int(max_chars))]


def _is_system_default(value: Any) -> bool:
    return isinstance(value, Mapping) and value.get("source") == "system_default"


def _compile_output_contract(
    task: Mapping[str, Any], pkg: Mapping[str, Any], prompt: str
) -> dict[str, Any]:
    """Resolve task-specific presentation without manufacturing a default shape."""
    draft = _task_draft(prompt)
    draft_output = (
        draft.get("output_contract")
        if isinstance(draft.get("output_contract"), Mapping)
        else {}
    )
    resolved: dict[str, Any] = {
        "schema_version": 1,
        "artifact_type": "report",
        "customized": False,
        "format": "markdown",
        "skeleton": [],
        "template": "",
        "style": "",
        "instructions": [],
    }
    # Later sources have higher precedence; the durable task definition wins.
    sources = (
        draft_output,
        pkg.get("output_contract"),
        pkg.get("report_spec"),
        task.get("output_contract"),
    )
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        declared_custom = source.get("customized")
        if declared_custom is False:
            resolved.update(
                {
                    "customized": False,
                    "artifact_type": "report",
                    "format": "markdown",
                    "skeleton": [],
                    "template": "",
                    "style": "",
                    "instructions": [],
                }
            )
        artifact_type = _contract_text(
            source.get("artifact_type"), max_chars=64
        ).lower()
        if artifact_type:
            if artifact_type not in ARTIFACT_TYPES:
                raise ValueError(
                    "output_contract.artifact_type 不支持 "
                    f"{artifact_type!r}；可选值: {', '.join(sorted(ARTIFACT_TYPES))}；"
                    "扩展位置: app.validation_contracts.ARTIFACT_TYPES"
                )
            resolved["artifact_type"] = artifact_type
            if artifact_type != "report":
                resolved["customized"] = True
        format_node = source.get("format")
        format_value = _contract_text(format_node, max_chars=120)
        if format_value:
            resolved["format"] = format_value
            if declared_custom is True or (
                format_value.lower() != "markdown"
                and not _is_system_default(format_node)
            ):
                resolved["customized"] = True
        skeleton_node = source.get("skeleton") or source.get("sections")
        skeleton = _contract_texts(skeleton_node, limit=32)
        legacy_default = (
            tuple(skeleton)
            == ("核心结论", "关键依据", "推断及置信度", "缺口与下一观察点")
            and isinstance(skeleton_node, list)
            and skeleton_node
            and all(_is_system_default(item) for item in skeleton_node)
        )
        if skeleton and not legacy_default:
            resolved["skeleton"] = skeleton
            resolved["customized"] = True
        template_node = (
            source.get("template")
            or source.get("markdown_template")
            or source.get("example")
        )
        template = _contract_text(template_node)
        if template and not _is_system_default(template_node):
            resolved["template"] = template
            resolved["customized"] = True
        style_node = (
            source.get("style") or source.get("tone") or source.get("writing_style")
        )
        style = _contract_text(style_node, max_chars=1_000)
        if style and not _is_system_default(style_node):
            resolved["style"] = style
            resolved["customized"] = True
        instructions = _contract_texts(source.get("instructions"), limit=16)
        if instructions:
            resolved["instructions"] = instructions
            resolved["customized"] = True
    return resolved


def _dimension_questions(value: Any, *, limit: int = 32) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value[:limit]:
        if isinstance(item, Mapping):
            question = str(item.get("question") or item.get("value") or "").strip()
        else:
            question = str(item or "").strip()
        question = question[:500]
        if question and question not in out:
            out.append(question)
    return out


def _compile_required_dimensions(
    task: Mapping[str, Any], pkg: Mapping[str, Any], prompt: str
) -> list[str]:
    """Resolve required dimensions from the durable task contract by precedence."""
    draft = _task_draft(prompt)
    dimensions = (
        draft.get("dimensions") if isinstance(draft.get("dimensions"), Mapping) else {}
    )
    required = _dimension_questions(dimensions.get("required"))
    for source in (task, pkg):
        direct = _dimension_questions(source.get("required_dimensions"))
        if direct:
            required = direct
        for key in ("output_contract", "report_spec"):
            contract = source.get(key)
            if not isinstance(contract, Mapping):
                continue
            nested = _dimension_questions(contract.get("required_dimensions"))
            if nested:
                required = nested
    # Creator-generated legacy drafts often contain only one generic question,
    # which lets an asset report technically pass while remaining shallow. Keep
    # explicit task dimensions authoritative; enrich only an absent/generic goal.
    generic_default = bool(
        len(required) == 1
        and re.search(r"当前证据支持的核心结论|核心结论是什么", required[0])
    )
    if not required or generic_default:
        universe = (
            draft.get("universe") if isinstance(draft.get("universe"), Mapping) else {}
        )
        symbols = _contract_texts(universe.get("symbols"), limit=32)
        for source in (task, pkg):
            symbols.extend(_contract_texts(source.get("symbols"), limit=32))
        adaptive = decide_adaptive_research(
            prompt,
            list(dict.fromkeys(symbols)),
        )
        if adaptive.asset_research and adaptive.required_dimensions:
            return list(adaptive.required_dimensions)
    return required


def _compile_completion_criteria(
    task: Mapping[str, Any], pkg: Mapping[str, Any], prompt: str
) -> list[str]:
    """Compile completion criteria by precedence; descriptions are not criteria."""
    for candidate in (task.get("completion_criteria"), pkg.get("completion_criteria")):
        values = _contract_texts(candidate)
        if values:
            return values
    draft = _task_draft(prompt)
    values = _contract_texts(draft.get("completion_criteria"))
    if values:
        return values
    return ["逐项回答全部 required dimensions；不能确认的项目必须说明证据缺口"]


def _compile_report_instructions(
    task: Mapping[str, Any], pkg: Mapping[str, Any], prompt: str
) -> list[str]:
    """Compile report shape from task contracts; no verdict-authored prose enters."""
    draft = _task_draft(prompt)
    dimensions = (
        draft.get("dimensions") if isinstance(draft.get("dimensions"), Mapping) else {}
    )
    required = _compile_required_dimensions(task, pkg, prompt)
    optional = _dimension_questions(dimensions.get("optional"))
    for source in (pkg, task):
        direct_optional = _dimension_questions(source.get("optional_dimensions"))
        if direct_optional:
            optional = direct_optional
    for source in (
        pkg.get("output_contract"),
        pkg.get("report_spec"),
        task.get("output_contract"),
    ):
        if not isinstance(source, Mapping):
            continue
        source_required = _dimension_questions(source.get("required_dimensions"))
        source_optional = _dimension_questions(source.get("optional_dimensions"))
        required = source_required or required
        optional = source_optional or optional

    instructions: list[str] = [
        (
            "写成可直接交付最终读者的完整报告：结论先行，以任务分析目标为主线自然叙述；"
            "标题、小标题、表格与清单由撰写者按内容需要选择，不复述任务问题或编排过程"
        )
    ]
    if required:
        instructions.append(
            "正文须自然覆盖全部 required dimensions：" + "；".join(required)
        )
    if optional:
        instructions.append(
            "optional dimensions 仅在影响结论时展开：" + "；".join(optional)
        )
    output = _compile_output_contract(task, pkg, prompt)
    if output["customized"]:
        instructions.append("任务自定义格式、模板和文体要求优先于通用写作习惯")
        if output["format"]:
            instructions.append("输出形式：" + str(output["format"]))
        if output["skeleton"]:
            instructions.append(
                "任务自定义章节及顺序：" + " → ".join(output["skeleton"])
            )
        if output["template"]:
            instructions.append(
                "任务自定义 Markdown 模板或样例（保持结构与语气）：\n"
                + str(output["template"])
            )
        if output["style"]:
            instructions.append("任务自定义文体：" + str(output["style"]))
        instructions.extend(output["instructions"])
    return instructions


def _compile_gate_report_instructions(gate: Mapping[str, Any]) -> list[str]:
    """Turn gate facts into bounded instructions instead of trusting verdict prose."""
    instructions: list[str] = []
    gaps = _mapping_list(gate.get("unresolved_gaps"), limit=256)
    dimensions = _string_list(
        [item.get("dimension") for item in gaps if item.get("dimension")], limit=32
    )
    if gaps:
        suffix = "：" + "、".join(dimensions) if dimensions else ""
        instructions.append(
            "在相关结论处用一句话披露数据缺口（缺什么 → 哪项结论不能确认）" + suffix
        )
    if _mapping_list(gate.get("conflicts"), limit=256):
        instructions.append("冲突资料并列来源、时点、口径与取值，禁止机械平均")
    return instructions


def _reported_status_from_raw(child_root: Path | None) -> str:
    """Read the model-reported status from raw_output.txt without rewriting it."""
    if child_root is None:
        return ""
    path = Path(child_root) / "derived" / "raw_output.txt"
    try:
        parsed = _json_object(path.read_text(encoding="utf-8"))
    except OSError:
        return ""
    if not isinstance(parsed, dict):
        return ""
    return _alias_child_status(parsed.get("status"))


def _normalize_assignment(raw: Mapping[str, Any], round_no: int, index: int) -> dict:
    objective = str(raw.get("objective") or "").strip()[:500]
    if not objective:
        raise ValueError("subtask objective 不能为空")
    required = _string_list(raw.get("required_dimensions"), limit=32)
    if not required:
        required = ["task_result"]
    gap_ids = _string_list(raw.get("target_gap_ids"), limit=16)
    if not gap_ids:
        gap_ids = [f"initial:{required[0]}"] if round_no == 1 else []
    subtask_id = str(raw.get("subtask_id") or f"r{round_no:02d}_t{index:02d}")
    expected_prefix = f"r{round_no:02d}_"
    if not _SUBTASK_ID_RE.fullmatch(subtask_id) or not subtask_id.startswith(
        expected_prefix
    ):
        subtask_id = f"r{round_no:02d}_t{index:02d}"
    suggested = _string_list(
        raw.get("suggested_tools"),
        limit=len(AUTOMATION_CHILD_TOOLS),
        allowed=AUTOMATION_CHILD_TOOLS,
    )
    if any(is_news_dimension(value) for value in (objective, *required)):
        # F1 is a runtime contract, not a planner hint. Persist the mandatory
        # dual-source surface in plan.json even when the planner only suggests
        # run-local reads (the production run-866 failure mode).
        suggested = list(
            dict.fromkeys([*suggested, "news", "web_search", "web_fetch"])
        )
    item = {
        "subtask_id": subtask_id,
        "objective": objective,
        "required_dimensions": required,
        "dimension_contracts": dimension_contracts(required),
        "target_gap_ids": gap_ids,
        "suggested_tools": suggested,
    }
    item.update(assignment_stage_value(raw))
    item["scope_hash"] = task_scope_hash(item)
    return item


def validate_plan(raw: Any, *, child_count: int, round_no: int = 1) -> dict:
    plan = _json_object(raw)
    if not isinstance(plan, dict) or plan.get("schema_version") != 1:
        raise ValueError("plan schema_version 必须为 1")
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= min(4, int(child_count)):
        raise ValueError("plan tasks 数量非法")
    normalized = []
    seen: set[str] = set()
    for index, task in enumerate(tasks, 1):
        if not isinstance(task, Mapping):
            raise ValueError("plan task 必须是对象")  # noqa: TRY004 - schema error
        item = _normalize_assignment(task, round_no, index)
        if item["scope_hash"] in seen:
            continue
        seen.add(item["scope_hash"])
        normalized.append(item)
    if not normalized:
        raise ValueError("plan 无有效 task")
    return {
        "schema_version": 1,
        "tasks": normalized,
        "planning_notes": str(plan.get("planning_notes") or "")[:1000],
    }


def deterministic_plan(
    prompt: str, *, required_dimensions: Sequence[str] = ()
) -> dict:
    draft = _task_draft(prompt)
    objective_values = _contract_texts(draft.get("objective"), limit=1)
    dimensions = (
        draft.get("dimensions") if isinstance(draft.get("dimensions"), Mapping) else {}
    )
    required = (
        _string_list(required_dimensions, limit=32)
        or _dimension_questions(dimensions.get("required"))
        or ["task_result"]
    )
    assignment = _normalize_assignment(
        {
            "objective": (
                objective_values[0]
                if objective_values
                else str(prompt or "完成原始自动化任务")[:500]
            ),
            "required_dimensions": required,
            "target_gap_ids": [f"initial:{required[0]}"],
        },
        1,
        1,
    )
    return {
        "schema_version": 1,
        "tasks": [assignment],
        "planning_notes": "主 Agent 规划不可用，使用确定性单子任务降级。",
    }


def _ensure_plan_covers_required_dimensions(
    plan: Mapping[str, Any], required_dimensions: Sequence[str]
) -> dict:
    """Bind planner output to required dimensions from the durable task contract."""
    normalized = dict(plan)
    tasks = [
        dict(item) for item in plan.get("tasks") or [] if isinstance(item, Mapping)
    ]
    required = _string_list(required_dimensions, limit=32)
    if not tasks or not required:
        return normalized
    covered = {
        dimension
        for item in tasks
        for dimension in _string_list(item.get("required_dimensions"), limit=32)
    }
    missing = [dimension for dimension in required if dimension not in covered]
    if missing:
        first = tasks[0]
        first["required_dimensions"] = _string_list(
            [*(first.get("required_dimensions") or []), *missing], limit=32
        )
        first["target_gap_ids"] = _string_list(
            [
                *(first.get("target_gap_ids") or []),
                *(f"initial:{dimension}" for dimension in missing),
            ],
            limit=16,
        )
        first["scope_hash"] = task_scope_hash(first)
    normalized["tasks"] = tasks
    return normalized
