# -*- coding: utf-8 -*-
"""Planning, feasibility, and main-agent fast path for chat orchestration."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from . import config
from .agent_harness import read_agent_run_context
from .agent_prompts import is_watchlist_fund_portfolio_review
from .agent_runtime import (
    AgentEvent,
    AgentResult,
    EventCallback,
    _add_usage,
    _emit,
    run_agent,
)
from .asset_registry import get_asset_registry
from .automation_policy import (
    AUTOMATION_CHILD_INDEX_TOOLS,
    AUTOMATION_TOOL_GROUPS,
    child_tools_for,
    report_writer_tools_for,
)
from .facade_compat import resolve_facade_dependency
from .guides_files import guide_report_modules
from .llm import chat_completion
from .mybot_research import (
    is_mybot_research, research_backend, research_images,
    research_system_extra, research_tools, research_main_tools,
)
from .orchestration_core import (
    TokenBudget,
    UsageAccumulator,
    assignment_scope_hash,
    extract_structured_rule_contract,
    narrow_tool_scope,
    normalize_string_list,
    sanitize_report_body,
)
from .orchestration_shared import (
    _context_phase_timeout,
    _extract_json_object,
    _public_label,
    _public_text,
    _with_specialist_terminal_counts,
)
from .report_quality import (
    assess_guide_module_coverage,
    assess_report_dimension_coverage,
    evaluate_report_quality_safely,
)
from .session_store import default_store
from .subagent_dispatch import subagent_dispatch_snapshot
from .validation_contracts import dimension_contracts, validation_contract_defaults

logger = logging.getLogger(f"{__package__}.agent_orchestrator")

ORCHESTRATED_PLANNER_TIMEOUT_SEC = 30.0
# These are cumulative provider-token budgets, not per-call context windows or
# point-billing totals. A two-child run plus a bounded multi-turn harness has
# reached ~389k raw input / ~26k output in production.
ORCHESTRATED_INPUT_BUDGET = 512_000
ORCHESTRATED_OUTPUT_BUDGET = 48_000
ORCHESTRATED_PLANNER_INPUT_RESERVE = 8_000
ORCHESTRATED_PLANNER_OUTPUT_RESERVE = 2_048
ORCHESTRATED_FINAL_INPUT_RESERVE = 240_000
ORCHESTRATED_FINAL_OUTPUT_RESERVE = 24_000
ORCHESTRATED_MAX_CHILDREN = 2
ORCHESTRATED_MAX_TOOLS_PER_CHILD = 10
_ASSET_REGISTRY = get_asset_registry()
ORCHESTRATED_GUIDE_TYPES = frozenset(_ASSET_REGISTRY.guide_types)
_GUIDE_TYPE_SCHEMA = "|".join(_ASSET_REGISTRY.guide_types)
_GUIDE_TYPE_DESCRIPTIONS = "；".join(
    f"{item['label']} 使用 {item['name']}"
    for item in _ASSET_REGISTRY.guide_prompt_catalog()
)

ORCHESTRATED_PLANNER_SYSTEM = (
    "你是主代理的只读证据面规划器。先列出回答问题所需的证据面，不把全框架默认外包。"
    "预算/时间估算建议 delegated 时，才按本次给定上限生成可并行候选任务；比较请求优先按证据面，"
    "而不是按标的机械拆分。只输出 JSON 对象："
    '{"schema_version":1,"evidence_surfaces":[{"dimension":"证据面",'
    '"objective":"核验目标","suggested_sources":["来源或只读工具"],'
    f'"guide_type":"{_GUIDE_TYPE_SCHEMA}|null"}}],"tasks":[{{'
    '"public_label":"公开简短标签",'
    f'"objective":"研究目标","guide_type":"{_GUIDE_TYPE_SCHEMA}|null",'
    '"named_dimensions":["逐字引用 evidence_surfaces 中点名维度"],'
    '"source_requirements":["点名来源或只读工具"],'
    '"require_source_fallback":true,"require_dual_source":false,'
    '"delegation_reason":"parallelism|time_overload|token_overload|cross_source_verification",'
    '"suggested_tools":["只读工具名"]}],"planning_notes":"..."}。'
    f"分析或诊断任务按 registry 判断对象类型：{_GUIDE_TYPE_DESCRIPTIONS}。"
    "每个相关 task 都要写 guide_type，"
    "objective 明确要求『按 <guide_type> 分析框架的维度收集材料』，"
    "每个 task 是主代理点名任务包，只能承接 named_dimensions，不能自行扩成全框架取数。"
    "source_requirements 必须点名优先来源；require_source_fallback 明确空结果后是否换源；"
    "新闻或交叉验证包 require_dual_source=true。suggested_tools 的首项"
    "必须是 load_analysis_guide。named_dimensions 只从 evidence_surfaces 原文选择；"
    "实际框架章节及其详略以 child 调用 load_analysis_guide 返回的全文为准，"
    "规划器不得臆造或"
    "硬编码框架细节。未登记 guide 或显式 fallback 的对象 guide_type 写 null。"
    "不得输出 child 编号、文件路径、工作区信息或任何执行指令。"
)

MAIN_AGENT_FAST_PATH_SYSTEM = (
    "你是本次分析的主代理和默认执行主体。直接使用获准的只读工具完成取数、换源、核验、"
    "框架自检和最终成稿。简单任务保持零子代理；只有出现多源并行、专门复核或明确资源瓶颈时，"
    "才可由你决定调用 dispatch_subagent 点名 enabled 专职外援。若 guide_types 非空，首个工具调用"
    "必须是对应的 load_analysis_guide，并以本轮实际返回的 guide 为框架唯一真源。"
    "若 guide_statuses 标记 generic_fallback，必须在正文自然说明对应框架当前不可用，"
    "按通用研究结构降级，不臆造维度或模块。事实写清来源、时点和口径；新闻仍执行内部 news"
    "与外部 web_search 双源核验。输出只包含给用户的最终正文，不披露估算、清单或执行机制。"
)

_ORIGINAL_CHAT_COMPLETION = chat_completion
_ORIGINAL_RUN_AGENT = run_agent
_ORIGINAL_QUALITY_EVALUATOR = evaluate_report_quality_safely
_ORIGINAL_DEFAULT_STORE = default_store


def _compat_callable(name: str, current: Any, original: Any) -> Any:
    """Honor patches on either the implementation or legacy façade module."""

    return resolve_facade_dependency(
        f"{__package__}.agent_orchestrator",
        name,
        current,
        original,
    )


def _context_number(
    context: Mapping[str, Any] | None, key: str, default: float
) -> float:
    try:
        return max(0.001, float((context or {}).get(key, default)))
    except (TypeError, ValueError, OverflowError):
        return float(default)


def _policy_number(
    values: Mapping[str, Any] | None,
    key: str,
    default: float,
    *,
    integer: bool = False,
) -> int | float:
    if not isinstance(values, Mapping) or key not in values:
        logger.warning(
            "orchestration config missing %s; using legacy default %s",
            key,
            default,
        )
        return int(default) if integer else float(default)
    try:
        if isinstance(values[key], bool):
            raise TypeError
        return int(values[key]) if integer else float(values[key])
    except (TypeError, ValueError, OverflowError):
        logger.warning(
            "invalid orchestration config %s=%r; using legacy default %s",
            key,
            values.get(key),
            default,
        )
        return int(default) if integer else float(default)


def _quality_thresholds(context: Mapping[str, Any] | None) -> dict[str, int | float]:
    values = (
        context.get("_automation_config")
        if isinstance(context, Mapping)
        and isinstance(context.get("_automation_config"), Mapping)
        else {}
    )
    validation = values.get("validation_contract")
    if not isinstance(validation, Mapping):
        logger.warning(
            "automation config missing validation_contract; using legacy defaults"
        )
        validation = validation_contract_defaults()
    report_quality = validation.get("report_quality")
    if not isinstance(report_quality, Mapping):
        logger.warning(
            "validation_contract missing report_quality; using legacy defaults"
        )
        report_quality = validation_contract_defaults()["report_quality"]
    return {
        "warn_below": int(
            _policy_number(values, "quality_warn_below", 55, integer=True)
        ),
        "observe_below": int(
            _policy_number(values, "quality_observe_below", 65, integer=True)
        ),
        "dimension_limit": int(report_quality.get("dimension_limit", 32)),
        "keyword_coverage_threshold": float(
            report_quality.get("keyword_coverage_threshold", 0.5)
        ),
    }


def _chat_acceptance_contract(
    context: Mapping[str, Any] | None,
    user_prompt: str,
    required_dimensions: Sequence[Any],
    guide_modules: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compile the reader-facing chat completion policy for this request."""

    values = (
        context.get("_chat_gate_config")
        if isinstance(context, Mapping)
        and isinstance(context.get("_chat_gate_config"), Mapping)
        else {}
    )
    rule_contract = extract_structured_rule_contract(str(user_prompt or ""))
    core_guides = [dict(item) for item in guide_modules if item.get("required") is not False]
    degradable_guides = [
        dict(item) for item in guide_modules if item.get("required") is False
    ]
    return {
        "schema_version": 1,
        "request_type": "rule" if rule_contract.get("applicable") else "analysis",
        "artifact_type": "rule_output" if rule_contract.get("applicable") else "report",
        "thresholds": {
            "required_coverage": float(
                _policy_number(
                    values,
                    "orchestration_required_coverage_threshold",
                    1.0,
                )
            ),
            "guide_accountability": float(
                _policy_number(
                    values,
                    "orchestration_guide_accountability_threshold",
                    1.0,
                )
            ),
            "request_coverage": float(
                _policy_number(
                    values,
                    "orchestration_request_coverage_threshold",
                    1.0,
                )
            ),
        },
        "dimensions": {
            "core": dimension_contracts(required_dimensions, default_tier="core"),
            "degradable": [
                {
                    "id": "guide:" + str(item.get("key") or item.get("module_id") or index),
                    "question": str(item.get("label") or item.get("title") or ""),
                    "tier": "degradable",
                }
                for index, item in enumerate(degradable_guides, 1)
                if str(item.get("label") or item.get("title") or "").strip()
            ],
        },
        "guide_modules": {
            "core": core_guides,
            "degradable": degradable_guides,
        },
    }


def _emit_orchestrated(
    events: list[AgentEvent],
    kind: str,
    text: str,
    *,
    label: str | None = None,
    items: list | None = None,
    index: int | None = None,
    total: int | None = None,
    on_event: EventCallback | None = None,
) -> None:
    _emit(
        events,
        kind,
        _public_text(text),
        label=_public_label(label, fallback="研究进度") if label else None,
        items=items,
        index=index,
        total=total,
        on_event=on_event,
    )


def _orchestrated_automation_config(
    context: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Bind one complete, immutable tool-group snapshot to child and harness."""

    defaults = {name: True for name in AUTOMATION_TOOL_GROUPS}
    existing = (
        context.get("_automation_config") if isinstance(context, Mapping) else None
    )
    if isinstance(existing, Mapping):
        configured_groups = existing.get("tool_groups")
        if isinstance(configured_groups, Mapping):
            groups = dict(defaults)
            groups.update(
                {
                    str(name): enabled
                    for name, enabled in configured_groups.items()
                    if name in defaults and isinstance(enabled, bool)
                }
            )
            snapshot = dict(existing)
            snapshot["tool_groups"] = groups
            return snapshot
    try:
        from .automation_config import get_automation_config

        return get_automation_config().to_dict()
    except Exception:
        logger.exception(
            "orchestrated chat automation config unavailable; using policy defaults"
        )
        return {"tool_groups": defaults}


def _chat_child_tools(tool_groups: Mapping[str, Any] | None = None) -> list[str]:
    excluded = {
        "read_run_file",
        "read_snapshot_file",
        "read_child_result",
        "memory_save",
        "ask_user",
        "propose_task",
    }
    enabled = [name for name in child_tools_for(tool_groups) if name not in excluded]
    resident_index = [
        name for name in AUTOMATION_CHILD_INDEX_TOOLS if name in set(enabled)
    ]
    return list(dict.fromkeys((*resident_index, *enabled)))


_ORIGINAL_CHAT_CHILD_TOOLS = _chat_child_tools


def _chat_main_tools(tool_groups: Mapping[str, Any] | None = None) -> list[str]:
    """Read-only report tools plus the chat-only specialist control surface."""

    return list(
        dict.fromkeys((*report_writer_tools_for(tool_groups), "dispatch_subagent"))
    )


def _analysis_guide_type(
    value: Any,
    *,
    objective: str = "",
    user_prompt: str = "",
) -> str | None:
    """Normalize planner output and recover the guide type for obvious assets."""

    registry = get_asset_registry()
    normalized = str(value or "").strip().lower()
    if normalized in registry.guide_types:
        return normalized
    for text in (objective, user_prompt):
        if not text:
            continue
        for asset_type in registry.resolve_types(text):
            if asset_type in registry.guide_types:
                return asset_type
    return None


def _normalize_chat_plan(
    raw: str,
    allocation,
    tool_groups: Mapping[str, Any] | None = None,
    *,
    user_prompt: str = "",
    max_children: int = ORCHESTRATED_MAX_CHILDREN,
    input_budget: int = ORCHESTRATED_INPUT_BUDGET,
    output_budget: int = ORCHESTRATED_OUTPUT_BUDGET,
    goal_dimensions: Sequence[str] | None = None,
    feasibility_estimate: Mapping[str, Any] | None = None,
    available_tools: Sequence[str] | None = None,
) -> dict[str, Any]:
    payload = _extract_json_object(raw)
    tasks = payload.get("tasks") if isinstance(payload, dict) else None
    if not isinstance(tasks, list):
        raise ValueError("planner 未返回 tasks")
    chat_child_tools = resolve_facade_dependency(
        f"{__package__}.agent_orchestrator",
        "_chat_child_tools",
        _chat_child_tools,
        _ORIGINAL_CHAT_CHILD_TOOLS,
    )
    available = list(available_tools) if available_tools is not None else chat_child_tools(tool_groups)
    available_set = set(available)
    normalized: list[dict[str, Any]] = []
    child_limit = max(1, int(max_children))
    for index, item in enumerate(tasks[:child_limit], 1):
        if not isinstance(item, Mapping):
            continue
        objective = _public_text(item.get("objective"))[:500]
        if not objective:
            continue
        guide_type = _analysis_guide_type(
            item.get("guide_type"),
            objective=objective,
            user_prompt=user_prompt,
        )
        if available_tools is not None and "load_analysis_guide" not in available_set:
            guide_type = None
        framework_objective = (
            f"按 {guide_type} 分析框架的维度收集材料" if guide_type else ""
        )
        if framework_objective and framework_objective not in objective:
            objective = f"{objective.rstrip('。；;')}；{framework_objective}。"[:500]
        label = _public_label(item.get("public_label") or objective)
        required = normalize_string_list(item.get("named_dimensions"), limit=64)
        if not required:
            required = normalize_string_list(item.get("required_dimensions"), limit=64)
        if not required:
            required = [label]
        suggested = normalize_string_list(
            item.get("suggested_tools"),
            limit=ORCHESTRATED_MAX_TOOLS_PER_CHILD,
            allowed=available_set,
        )
        if guide_type and "load_analysis_guide" in available_set:
            suggested = [
                "load_analysis_guide",
                *(name for name in suggested if name != "load_analysis_guide"),
            ]
        source_requirements = normalize_string_list(
            item.get("source_requirements"), limit=32
        ) or list(suggested)
        fallback_value = item.get("require_source_fallback")
        require_source_fallback = (
            fallback_value if isinstance(fallback_value, bool) else True
        )
        dual_source_value = item.get("require_dual_source")
        require_dual_source = (
            dual_source_value
            if isinstance(dual_source_value, bool)
            else any(
                re.search(r"news|web_search|新闻|资讯|交叉", source, re.IGNORECASE)
                for source in source_requirements
            )
        )
        if require_source_fallback:
            source_requirements = list(
                dict.fromkeys(
                    [
                        *source_requirements,
                        *(
                            name
                            for name in ("web_search", "web_fetch")
                            if name in available_set
                        ),
                    ]
                )
            )
        if require_dual_source:
            source_requirements = list(
                dict.fromkeys(
                    [
                        *source_requirements,
                        *(
                            name
                            for name in ("news", "web_search")
                            if name in available_set
                        ),
                    ]
                )
            )
        suggested = list(
            dict.fromkeys(
                [
                    *suggested,
                    *(name for name in source_requirements if name in available_set),
                ]
            )
        )[:ORCHESTRATED_MAX_TOOLS_PER_CHILD]
        allowed_delegation_reasons = {
            "parallelism",
            "time_overload",
            "token_overload",
            "cross_source_verification",
        }
        delegation_reason = str(item.get("delegation_reason") or "").strip()
        if delegation_reason not in allowed_delegation_reasons:
            estimate_reasons = list(
                (feasibility_estimate or {}).get("decision", {}).get("reason_codes", [])
            )
            delegation_reason = (
                "token_overload"
                if "single_token_estimate_exceeds_budget" in estimate_reasons
                else "time_overload"
                if "single_time_estimate_exceeds_budget" in estimate_reasons
                else "parallelism"
            )
        narrowed = narrow_tool_scope(
            {
                "objective": objective,
                "suggested_tools": suggested,
                "available_tools": available,
                "denied_tools": [],
            }
        )
        selected = [
            name for name in AUTOMATION_CHILD_INDEX_TOOLS if name in available_set
        ]
        selected.extend(
            name
            for name in narrowed["allowed_tools"]
            if name not in selected
            and name in available_set
            and len(selected) < ORCHESTRATED_MAX_TOOLS_PER_CHILD
        )
        task: dict[str, Any] = {
            "packet_type": "named_research_packet",
            "packet_version": 1,
            "subtask_id": f"chat-task-{index}",
            "public_label": label,
            "objective": objective,
            "guide_type": guide_type,
            "named_dimensions": required,
            "required_dimensions": required,
            "dimension_contracts": dimension_contracts(required),
            "source_requirements": source_requirements,
            "require_source_fallback": require_source_fallback,
            "require_dual_source": require_dual_source,
            "delegation_reason": delegation_reason,
            "target_gap_ids": [],
            "suggested_tools": suggested,
            "tool_scope": {
                "allowed_tools": selected,
                "denied_tools": [],
                "reasons": list(narrowed["reasons"])
                + [
                    "resident_semantic_index_triple"
                    if all(name in selected for name in AUTOMATION_CHILD_INDEX_TOOLS)
                    else "resident_semantic_index_policy_filtered"
                ],
            },
            "budget": dict(allocation.child),
        }
        normalized.append(task)
    if not normalized:
        raise ValueError("planner 未生成可执行任务")
    required_goal = normalize_string_list(goal_dimensions, limit=64)
    if required_goal:
        required_goal_set = set(required_goal)
        for task in normalized:
            # The planner may choose how to group work, but it may neither
            # rename the deterministic goal nor silently expand completion
            # criteria with invented dimensions.
            task["required_dimensions"] = [
                dimension
                for dimension in task.get("required_dimensions") or []
                if dimension in required_goal_set
            ]
            task["named_dimensions"] = list(task["required_dimensions"])
            task["dimension_contracts"] = dimension_contracts(
                task["required_dimensions"]
            )
        normalized = [task for task in normalized if task.get("named_dimensions")]
        if not normalized:
            raise ValueError("planner 未生成包含有效点名维度的任务包")
    assigned_dimensions = list(
        dict.fromkeys(
            dimension
            for task in normalized
            for dimension in task.get("named_dimensions") or []
        )
    )
    missing_packet_dimensions = [
        dimension for dimension in required_goal if dimension not in assigned_dimensions
    ]
    packet_coverage = {
        "required_dimensions": required_goal,
        "assigned_dimensions": assigned_dimensions,
        "missing_dimensions": missing_packet_dimensions,
        "complete": not missing_packet_dimensions,
    }
    for task in normalized:
        task["scope_hash"] = assignment_scope_hash(task)
    raw_surfaces = (
        payload.get("evidence_surfaces") if isinstance(payload, Mapping) else None
    )
    evidence_surfaces: list[dict[str, Any]] = []
    if isinstance(raw_surfaces, list):
        for item in raw_surfaces[:64]:
            if not isinstance(item, Mapping):
                continue
            dimension = _public_text(item.get("dimension"))[:500]
            if not dimension:
                continue
            if required_goal and dimension not in set(required_goal):
                continue
            evidence_surfaces.append(
                {
                    "dimension": dimension,
                    "objective": _public_text(item.get("objective"))[:500],
                    "suggested_sources": normalize_string_list(
                        item.get("suggested_sources"), limit=16
                    ),
                    "guide_type": _analysis_guide_type(item.get("guide_type")),
                }
            )
    if not evidence_surfaces:
        evidence_surfaces = [
            {
                "dimension": dimension,
                "objective": f"核验{dimension}",
                "suggested_sources": [],
                "guide_type": None,
            }
            for dimension in required_goal
        ]
    plan = {
        "schema_version": 1,
        "evidence_surfaces": evidence_surfaces,
        "tasks": normalized,
        "packet_coverage": packet_coverage,
        "planning_notes": _public_text((payload or {}).get("planning_notes"))[:500],
        "budget": {
            "input_tokens": max(0, int(input_budget)),
            "output_tokens": max(0, int(output_budget)),
        },
    }
    return plan


_ORIGINAL_NORMALIZE_CHAT_PLAN = _normalize_chat_plan


def _planner_prompt(
    user_prompt: str,
    symbols: Sequence[str] | None,
    research_decision: Mapping[str, Any] | None = None,
    feasibility_estimate: Mapping[str, Any] | None = None,
    child_cap: int = ORCHESTRATED_MAX_CHILDREN,
) -> str:
    symbol_text = "、".join(str(item) for item in (symbols or []) if str(item).strip())
    scope_instruction = ""
    if is_watchlist_fund_portfolio_review(user_prompt):
        scope_instruction = (
            "范围识别：用户问的是当前账号的完整自选基金组合。每个任务都要先读取自选基金清单，"
            "再严格按下方 registry guide 当前适用模块与用户明确关注点组织任务包；"
            "下方关联标的只用于范围交叉核对，不得被当成自选基金清单。\n"
        )
    decision = research_decision if isinstance(research_decision, Mapping) else {}
    goal_dimensions = normalize_string_list(
        decision.get("required_dimensions"), limit=64
    )
    child_count = max(
        1,
        min(
            max(1, int(child_cap)),
            int(decision.get("initial_child_count") or ORCHESTRATED_MAX_CHILDREN),
        ),
    )
    goal_instruction = (
        "\n主代理必答证据面（evidence_surfaces 逐项列出；候选外援只选择确需并行的部分）："
        + "、".join(goal_dimensions)
        if goal_dimensions
        else ""
    )
    return (
        f"用户原问题：{user_prompt}\n"
        f"关联标的：{symbol_text or '从问题中识别'}\n"
        f"{scope_instruction}"
        f"研究深度：{decision.get('depth') or 'comprehensive'}。"
        f"先列完整证据面清单；估算建议 delegated 时生成 1..{child_count} 个候选外援任务。"
        f"{goal_instruction}"
        "\n预算/时间可行性估算（规则优先、历史分位校准，仅供规划决策）："
        + json.dumps(dict(feasibility_estimate or {}), ensure_ascii=False)
    )


_ORIGINAL_PLANNER_PROMPT = _planner_prompt


def _feasibility_history_records(
    context: Mapping[str, Any], *, limit: int = 128
) -> list[Mapping[str, Any]]:
    """Read bounded, already-persisted chat/automation observations."""

    override = context.get("_orchestration_history_records")
    if isinstance(override, Sequence) and not isinstance(override, (str, bytes)):
        return [item for item in override[:limit] if isinstance(item, Mapping)]
    records: list[Mapping[str, Any]] = []
    identity = read_agent_run_context(context)
    session_id = identity.get("session_id") if isinstance(identity, Mapping) else None
    if session_id:
        try:
            store_factory = _compat_callable(
                "default_store", default_store, _ORIGINAL_DEFAULT_STORE
            )
            messages = store_factory().read_messages(str(session_id), limit=limit)
        except (OSError, TypeError, ValueError):
            messages = None
        records.extend(item for item in messages or [] if isinstance(item, Mapping))
    try:
        observability_root = Path(
            getattr(config, "OBSERVABILITY_DIR", None)
            or (config.SERVICE_DIR / "data" / "observability")
        )
        path = observability_root / "runs.jsonl"
        if path.is_file():
            with path.open("r", encoding="utf-8") as handle:
                recent = deque(handle, maxlen=limit)
            for raw in recent:
                try:
                    item = json.loads(raw)
                except (TypeError, json.JSONDecodeError):
                    continue
                if isinstance(item, Mapping):
                    records.append(item)
    except OSError:
        logger.debug("feasibility history unavailable", exc_info=True)
    return records[-limit:]


def _guide_modules_for_decision(
    research_decision: Mapping[str, Any],
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, str]]]:
    statuses = [
        {
            "asset_type": str(item.get("asset_type") or ""),
            "status": str(item.get("status") or "generic_fallback"),
            "reason": str(item.get("reason") or "guide_unavailable"),
        }
        for item in research_decision.get("guide_statuses") or []
        if isinstance(item, Mapping)
    ]
    guide_types = list(
        dict.fromkeys(
            item["asset_type"]
            for item in statuses
            if item["status"] == "guide"
            and item["asset_type"] in ORCHESTRATED_GUIDE_TYPES
        )
    )
    modules = [
        dict(module)
        for guide_type in guide_types
        for module in guide_report_modules(guide_type)
    ]
    return guide_types, modules, statuses


def _main_agent_evidence_surfaces(
    research_decision: Mapping[str, Any], source_count: int
) -> list[dict[str, Any]]:
    return [
        {
            "dimension": dimension,
            "owner": "main_agent",
            "required_source_count": max(1, int(source_count)),
        }
        for dimension in normalize_string_list(
            research_decision.get("required_dimensions"), limit=64
        )
    ]


def _single_fast_path_eligible(
    user_prompt: str,
    research_decision: Mapping[str, Any],
    feasibility_estimate: Mapping[str, Any],
    *,
    source_count: int,
    context: Mapping[str, Any],
) -> bool:
    if context.get("_force_child_dispatch") is True:
        return False
    if not research_decision.get("asset_research"):
        return False
    if str(research_decision.get("depth") or "") == "comprehensive":
        return False
    if max(0, int(research_decision.get("target_count") or 0)) != 1:
        return False
    if source_count > 2 or is_watchlist_fund_portfolio_review(user_prompt):
        return False
    return bool(
        (feasibility_estimate.get("single") or {}).get("feasible")
        and (feasibility_estimate.get("decision") or {}).get("recommended_strategy")
        == "single"
    )


_RULE_UNCERTAINTY_RE = re.compile(r"无法|不能|未能|不足以|不确定|缺少|尚缺")


def _request_target_aliases(user_prompt: str) -> list[str]:
    text = str(user_prompt or "")
    aliases: list[str] = []
    rule_indicators = {
        str(value or "").strip().upper()
        for item in extract_structured_rule_contract(text).get("indicators") or []
        if isinstance(item, Mapping)
        for value in (item.get("raw"), item.get("name"))
    }
    for located in get_asset_registry().find_references(text):
        reference = located.reference
        if reference.raw.upper() in rule_indicators:
            continue
        aliases.extend(
            [reference.raw.upper(), reference.code.upper(), reference.canonical.upper()]
        )
        left = text[max(0, located.start - 18) : located.start]
        right = text[located.end : located.end + 18]
        name_match = re.search(r"([\u4e00-\u9fff]{2,12})\s*$", left)
        if name_match:
            name = re.sub(
                r"^(?:请|帮我|看看|分析|研究|评估|诊断|一下)+",
                "",
                name_match.group(1),
            )
            if len(name) >= 2:
                aliases.append(name)
        name_match = re.match(r"\s*([\u4e00-\u9fff]{2,12})", right)
        if name_match:
            aliases.append(name_match.group(1))
    return list(dict.fromkeys(alias for alias in aliases if alias))


def _requirement_is_answered(body: str, aliases: Sequence[str]) -> bool:
    for alias in aliases:
        escaped = re.escape(str(alias or "")).replace(r"\ ", r"\s*")
        if not escaped:
            continue
        for match in re.finditer(escaped, body, re.IGNORECASE):
            context = body[max(0, match.start() - 18) : match.end() + 18]
            if not _RULE_UNCERTAINTY_RE.search(context):
                return True
    return False


def _assess_original_request_coverage(report: str, user_prompt: str) -> dict[str, Any]:
    prompt = str(user_prompt or "")
    body = str(report or "")
    contract = extract_structured_rule_contract(prompt)
    requirements = [
        item
        for key in ("indicators", "operators", "signals")
        for item in contract.get(key) or []
        if isinstance(item, Mapping)
    ] if contract.get("applicable") else []
    required = [str(item.get("label") or "") for item in requirements]
    missing = [
        str(item.get("label") or "")
        for item in requirements
        if not _requirement_is_answered(body, item.get("aliases") or [])
    ]
    aliases = _request_target_aliases(prompt)
    target_mentioned = not aliases or any(alias in body.upper() for alias in aliases)
    if (
        required
        and not target_mentioned
        and not re.search(r"该股|该标的|该公司|这只股票|这只基金", body)
    ):
        missing.insert(0, "针对用户目标实体的结论")
    answered_count = max(0, len(required) - len(list(dict.fromkeys(missing))))
    score = answered_count / len(required) if required else 1.0
    return {
        "applicable": bool(contract.get("applicable")),
        "rule_contract": contract,
        "target_aliases": aliases,
        "target_mentioned": target_mentioned,
        "required_signals": required,
        "missing_signals": list(dict.fromkeys(missing)),
        "score": score,
        "complete": not missing,
    }


def _forward_public_event(
    ev: AgentEvent,
    *,
    public_label: str | None,
    events: list[AgentEvent],
    on_event: EventCallback | None,
) -> None:
    if ev.kind in {"todo", "todo_step", "todo_clear", "answer", "error"}:
        return
    kind = "tool" if ev.kind in {"op", "skill", "agent", "action", "call"} else ev.kind
    label = _public_label(ev.label, fallback=public_label or "研究进度")
    if public_label and public_label not in label:
        label = f"{public_label} · {label}"[:80]
    text = _public_text(ev.text, fallback=f"{public_label or '研究'}进行中")
    forwarded = AgentEvent(
        kind=kind,
        text=text,
        icon=ev.icon,
        label=label,
        items=ev.items,
        index=ev.index,
        total=ev.total,
        ts=ev.ts,
        duration_ms=ev.duration_ms,
        metadata=ev.metadata,
        status=ev.status,
    )
    events.append(forwarded)
    if on_event is not None:
        try:
            on_event(forwarded)
        except Exception:
            logger.exception("orchestrated chat public event callback failed")


def _reserve_mybot_main_budget(context: Mapping[str, Any], budget: TokenBudget) -> tuple[int, dict[str, int]]:
    """Allocate the remaining run to one researcher/writer without new tokens."""
    snapshot = budget.snapshot()
    limits = {}
    inherited = context.get("_regular_token_budget")
    for key in ("input_tokens", "output_tokens"):
        available = max(0, snapshot["limit"][key] - snapshot["fallback_reserve"][key]
                        - max(snapshot["actual"][key], snapshot["accounted"][key]) - snapshot["reserved"][key])
        if isinstance(inherited, Mapping) and key in inherited:
            available = min(available, max(0, int(inherited[key])))
        limits[key] = available
    reservation = budget.reserve(limits["input_tokens"], limits["output_tokens"], final=True) if all(limits.values()) else None
    if reservation is None:
        raise RuntimeError("main research token budget exhausted")
    limits["final_input_reserve"] = min(limits["input_tokens"], budget.final_input_reserve)
    limits["final_output_reserve"] = min(limits["output_tokens"], budget.final_output_reserve)
    return reservation, limits


async def _run_main_agent_single_fast_path(
    backend_key: str,
    user_prompt: str,
    *,
    history: list[dict] | None,
    context: dict[str, Any],
    role: str,
    persona: str | None,
    symbols: list[str] | None,
    max_iter: int | None,
    usage: dict[str, int],
    usage_ledger: UsageAccumulator,
    events: list[AgentEvent],
    on_event: EventCallback | None,
    research_decision: Mapping[str, Any],
    feasibility_estimate: Mapping[str, Any],
    source_count: int,
    tool_groups: Mapping[str, Any] | None,
    budget: TokenBudget,
) -> AgentResult:
    """Let the main agent execute a feasible low-complexity request directly."""

    guide_types, guide_modules, guide_statuses = _guide_modules_for_decision(
        research_decision
    )
    if is_mybot_research(context):
        guide_modules = []
    required_dimensions = normalize_string_list(
        research_decision.get("required_dimensions"), limit=64
    )
    task_contract = _chat_acceptance_contract(
        context, user_prompt, required_dimensions, guide_modules
    )
    thresholds = dict(task_contract["thresholds"])
    evidence_surfaces = _main_agent_evidence_surfaces(research_decision, source_count)
    report_tools = research_main_tools(_chat_main_tools(tool_groups), context)
    execution_contract = {
        "guide_types": guide_types,
        "guide_statuses": guide_statuses,
        "guide_module_checklist": guide_modules,
        "evidence_surfaces": evidence_surfaces,
        "feasibility_estimate": dict(feasibility_estimate),
        "task_contract": task_contract,
    }
    def main_event(ev: AgentEvent) -> None:
        _forward_public_event(
            ev,
            public_label=None,
            events=events,
            on_event=on_event,
        )

    main_context = dict(context)
    main_context["_main_agent_single_fast_path"] = True
    reservation = None
    if is_mybot_research(main_context):
        main_context["_mybot_research_finalizer"] = True
        main_context["_skip_todo_plan"] = True
        reservation, limits = _reserve_mybot_main_budget(main_context, budget)
        main_context["_regular_token_budget"] = limits
    chat_policy = (
        context.get("_chat_gate_config")
        if isinstance(context.get("_chat_gate_config"), Mapping)
        else {}
    )
    final_output_reserve = int(
        _policy_number(
            chat_policy,
            "orchestration_final_output_reserve_tokens",
            ORCHESTRATED_FINAL_OUTPUT_RESERVE,
            integer=True,
        )
    )
    agent_runner = _compat_callable("run_agent", run_agent, _ORIGINAL_RUN_AGENT)
    result = None
    try:
        result = await agent_runner(
            backend_key,
            user_prompt,
            role=role or "invest",
            persona=persona,
            symbols=symbols,
            history=history,
            context=main_context,
            max_iter=max(1, int(max_iter)) if max_iter is not None else 12,
            max_tokens=max(1, final_output_reserve),
            tools_allowlist=report_tools,
            system_extra=research_system_extra(context, (
                MAIN_AGENT_FAST_PATH_SYSTEM
                + "\n\n主代理执行契约："
                + json.dumps(execution_contract, ensure_ascii=False)
            )),
            image_paths=research_images(context),
            on_event=main_event,
        )
    finally:
        if reservation is not None:
            budget.commit(reservation, result.usage if result is not None else {})
    _add_usage(usage, result.usage)
    usage_ledger.add(result.usage, stage="main_agent_single", model=backend_key)
    answer = sanitize_report_body(str(result.answer or "").strip())
    quality_options = _quality_thresholds(context)
    required_coverage = assess_report_dimension_coverage(
        answer,
        required_dimensions,
        dimension_limit=int(quality_options["dimension_limit"]),
        keyword_coverage_threshold=float(
            quality_options["keyword_coverage_threshold"]
        ),
    )
    guide_coverage = assess_guide_module_coverage(answer, guide_modules)
    degradable_modules = task_contract["guide_modules"]["degradable"]
    degradable_coverage = assess_guide_module_coverage(
        answer, [{**item, "required": True} for item in degradable_modules]
    )
    degraded = bool(
        degradable_modules
        and float(degradable_coverage.get("score") or 0.0) < 1.0
    )
    request_coverage = _assess_original_request_coverage(answer, user_prompt)
    missing_guides = [item for item in guide_statuses if item.get("status") != "guide"]
    goal_reached = bool(
        answer
        and not result.error
        and not getattr(result, "deterministic_fallback", False)
        and float(required_coverage.get("score") or 0.0)
        >= float(thresholds["required_coverage"])
        and float(guide_coverage.get("accountability_score") or 0.0)
        >= float(thresholds["guide_accountability"])
        and float(request_coverage.get("score") or 0.0)
        >= float(thresholds["request_coverage"])
        and not missing_guides
    )
    core_goal_reached = goal_reached
    goal_reached = bool(core_goal_reached and not degraded)
    quality_evaluator = _compat_callable(
        "evaluate_report_quality_safely",
        evaluate_report_quality_safely,
        _ORIGINAL_QUALITY_EVALUATOR,
    )
    quality = quality_evaluator(
        answer,
        user_prompt,
        required_dimensions,
        {"format": "markdown", "body_only": True},
        [],
        [],
        "main_agent_single",
        guide_modules=guide_modules,
        **quality_options,
    )
    duration_ms = max(
        0,
        int(
            (
                time.monotonic()
                - float(context.get("_orchestration_started_at") or time.monotonic())
            )
            * 1000
        ),
    )
    usage_snapshot = usage_ledger.snapshot()
    specialist_dispatch = subagent_dispatch_snapshot(context)
    specialist_runs = list(specialist_dispatch.get("subagent_runs") or [])
    context["_orchestration_summary"] = {
        "effective_mode": "single",
        "requested_mode": "orchestrated",
        "execution_strategy": "single",
        "child_total": len(specialist_runs),
        "child_running": 0,
        "running_children": [],
        "subagent_runs": specialist_runs,
        "specialist_dispatch": specialist_dispatch,
        "child_terminal_counts": _with_specialist_terminal_counts(
            None, specialist_dispatch
        ),
        "partial": not goal_reached or degraded,
        "usage": usage_snapshot["total"],
        "usage_breakdown": usage_snapshot,
        "duration_ms": duration_ms,
        "source_count": source_count,
        "feasibility_estimate": dict(feasibility_estimate),
        "research_decision": dict(research_decision),
        "rounds": [],
        "planner": {
            "status": "main_agent_evidence_checklist",
            "task_count": 0,
            "evidence_surfaces": evidence_surfaces,
            "task_packets": [],
            "feasibility_estimate": dict(feasibility_estimate),
        },
        "gate": {
            "pass": core_goal_reached,
            "usable": bool(answer),
            "evidence_goal_reached": core_goal_reached,
            "report_goal_reached": core_goal_reached,
            "guide_goal_reached": float(
                guide_coverage.get("accountability_score") or 0.0
            )
            >= float(thresholds["guide_accountability"]),
            "request_answered": float(request_coverage.get("score") or 0.0)
            >= float(thresholds["request_coverage"]),
            "goal_reached": goal_reached,
            "core_goal_reached": core_goal_reached,
            "task_contract": task_contract,
            "degraded": degraded,
            "degradable_coverage": degradable_coverage,
            "coverage": required_coverage,
            "required_coverage": required_coverage,
            "guide_coverage": guide_coverage,
            "report_required_coverage": required_coverage,
            "report_guide_coverage": guide_coverage,
            "unresolved_gap_count": len(missing_guides),
        },
        "evidence_provenance": {
            "tool_calls": list(dict.fromkeys(result.tool_calls or [])),
        },
        "finalization_method": "main_agent_single",
        "quality": quality,
    }
    wrapped_result = AgentResult(
        answer=answer,
        events=events,
        usage=usage,
        tool_calls=list(
            dict.fromkeys(
                [
                    *(result.tool_calls or []),
                    *(specialist_dispatch.get("tool_calls") or []),
                ]
            )
        ),
        finish_reason=(
            "main_agent_single_stop" if goal_reached else "main_agent_single_partial"
        ),
        error=result.error,
    )
    wrapped_result.deterministic_fallback = bool(getattr(result, "deterministic_fallback", False))
    wrapped_result.termination_reason = str(getattr(result, "termination_reason", "") or result.finish_reason or "")
    return wrapped_result


async def _plan_orchestrated_chat(
    user_prompt: str,
    symbols: Sequence[str] | None,
    *,
    context: dict[str, Any],
    budget: TokenBudget,
    usage: dict[str, int],
    usage_ledger: UsageAccumulator,
    allocation,
    tool_groups: Mapping[str, Any] | None,
) -> dict[str, Any]:
    chat_policy = (
        context.get("_chat_gate_config")
        if isinstance(context.get("_chat_gate_config"), Mapping)
        else {}
    )
    automation_policy = (
        context.get("_automation_config")
        if isinstance(context.get("_automation_config"), Mapping)
        else {}
    )
    timeout = _context_number(
        context,
        "_orchestration_planner_timeout_sec",
        ORCHESTRATED_PLANNER_TIMEOUT_SEC,
    )
    parent_remaining = _context_phase_timeout(
        context, deadline_keys=("_hard_deadline_monotonic",)
    )
    if parent_remaining is not None:
        timeout = min(timeout, parent_remaining)
    planner_input_reserve = int(
        _policy_number(
            chat_policy,
            "orchestration_planner_input_reserve_tokens",
            ORCHESTRATED_PLANNER_INPUT_RESERVE,
            integer=True,
        )
    )
    planner_output_reserve = int(
        _policy_number(
            chat_policy,
            "orchestration_planner_output_reserve_tokens",
            ORCHESTRATED_PLANNER_OUTPUT_RESERVE,
            integer=True,
        )
    )
    reservation = budget.reserve(planner_input_reserve, planner_output_reserve)
    if reservation is None:
        raise RuntimeError("planner token budget exhausted")
    response: dict[str, Any] | None = None
    try:
        completion = _compat_callable(
            "chat_completion", chat_completion, _ORIGINAL_CHAT_COMPLETION
        )
        planner_prompt = _compat_callable(
            "_planner_prompt", _planner_prompt, _ORIGINAL_PLANNER_PROMPT
        )
        planner_messages = [
            {"role": "system", "content": research_system_extra(context, ORCHESTRATED_PLANNER_SYSTEM)},
            {
                "role": "user",
                "content": planner_prompt(
                    user_prompt, symbols, context.get("_research_decision"),
                    context.get("_feasibility_estimate"),
                    child_cap=int(_policy_number(automation_policy, "child_cap", 3, integer=True)),
                ),
            },
        ]
        from .agent_runtime import _request_input_bound
        request_bound = _request_input_bound(planner_messages, None)
        if request_bound > planner_input_reserve:
            # Full authorized guides can exceed the configured estimate. Book
            # the actual outbound upper bound from regular work only; the
            # final report reserve remains unavailable to the planner.
            budget.commit(reservation, {})
            reservation = budget.reserve(request_bound, planner_output_reserve)
            if reservation is None:
                raise RuntimeError("planner input allowance cannot fit request")
        if is_mybot_research(context):
            from .agent_runtime_context import estimate_mybot_request_tokens
            from .llm import LLMError
            from .mybot_model_policy import DEFAULT_INPUT_TOKENS

            input_limit = int(context.get("_mybot_input_tokens") or DEFAULT_INPUT_TOKENS)
            if estimate_mybot_request_tokens(planner_messages, None) > input_limit:
                # The existing bounded single-agent fallback applies runtime
                # fitting. Never send an over-budget planner request or cut
                # the current question merely to keep parallel planning alive.
                raise LLMError("MyBot 研究规划输入超过预算，改由受控主代理核验")
        from .mybot_turn_budget import metered_completion

        response = await asyncio.wait_for(
            metered_completion(completion,
                research_backend(context, "flash"),
                planner_messages,
                context=context,
                stage="planner",
                stream=False,
                tools=None,
                max_tokens=max(1, planner_output_reserve),
            ),
            timeout=max(0.001, timeout),
        )
        if not isinstance(response, dict):
            raise ValueError("planner 响应格式无效")
        response_usage = response.get("usage")
        _add_usage(usage, response_usage)
        usage_ledger.add(response_usage, stage="planner", model=research_backend(context, "flash"))
        normalize_plan = _compat_callable(
            "_normalize_chat_plan",
            _normalize_chat_plan,
            _ORIGINAL_NORMALIZE_CHAT_PLAN,
        )
        normalize_kwargs = {
            "user_prompt": user_prompt,
            "max_children": int(
                (
                    context.get("_research_decision")
                    if isinstance(context.get("_research_decision"), Mapping)
                    else {}
                ).get("initial_child_count")
                or ORCHESTRATED_MAX_CHILDREN
            ),
            "input_budget": int(
                _policy_number(
                    chat_policy,
                    "orchestration_input_budget_tokens",
                    ORCHESTRATED_INPUT_BUDGET,
                    integer=True,
                )
            ),
            "output_budget": int(
                _policy_number(
                    chat_policy,
                    "orchestration_output_budget_tokens",
                    ORCHESTRATED_OUTPUT_BUDGET,
                    integer=True,
                )
            ),
            "goal_dimensions": (
                context.get("_research_decision")
                if isinstance(context.get("_research_decision"), Mapping)
                else {}
            ).get("required_dimensions"),
            "feasibility_estimate": (
                context.get("_feasibility_estimate")
                if isinstance(context.get("_feasibility_estimate"), Mapping)
                else None
            ),
        }
        if is_mybot_research(context):
            normalize_kwargs["available_tools"] = research_tools(list(context.get("_mybot_research_tools") or []), context)
        plan = normalize_plan(
            str(response.get("content") or ""),
            allocation,
            tool_groups,
            **normalize_kwargs,
        )
        if is_mybot_research(context):
            # The planner is untrusted output. Never let it enlarge Bot tools.
            for task in plan.get("tasks") or []:
                scope = task.get("tool_scope") or {}
                scope["allowed_tools"] = research_tools(scope.get("allowed_tools") or [], context)
                task["tool_scope"] = scope
        tasks = plan.get("tasks") or []
        if tasks:
            available = budget.allocate_children(len(tasks))
            for task in tasks:
                for key in ("input_tokens", "output_tokens"):
                    task["budget"][key] = min(task["budget"][key], available[key])
        return plan
    finally:
        budget.commit(reservation, response.get("usage") if response else {})
