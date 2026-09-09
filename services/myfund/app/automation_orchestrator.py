"""Automation-only parent/child orchestration.

The module deliberately owns orchestration state, not chat state.  One shared
deadline covers plan, child fan-out, verdicts, and finalization.  Child output is
untrusted until :func:`deterministic_gate` validates its contract and evidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .agent_harness import (
    AgentExecutionMode,
    AgentRunIdentity,
    AgentSurface,
    bind_agent_run_context,
    build_subagent_run,
    read_agent_run_context,
)
from .agent_prompt_templates import build_analysis_subagent_prompt
from .agent_prompts import (
    AUTOMATION_CHILD_SYSTEM_PROMPT,
    AUTOMATION_PARENT_SYNTHESIS_PROMPT,
)
from .automation_policy import (
    AUTOMATION_CHILD_INDEX_TOOLS,
    AUTOMATION_CHILD_TOOLS,
    AUTOMATION_FRESHNESS_DAYS,
    AUTOMATION_PARENT_PLAN_TOOLS,
    AUTOMATION_PARENT_RESULT_TOOLS,
    automation_parent_tools_for,
    child_tools_for,
    is_news_dimension,
    news_empty_conclusion_lacks_web_evidence,
    news_lacks_dual_source_evidence,
)
from .automation_prompt_context import (
    append_bounded_execution_context,
    build_execution_context,
    enrich_execution_context,
)
from .automation_orchestrator_contracts import (
    _JSON_FENCE_RE as _JSON_FENCE_RE,
    _STATUS_ALIASES as _STATUS_ALIASES,
    _SUBTASK_ID_RE as _SUBTASK_ID_RE,
    _alias_child_status as _alias_child_status,
    _compile_completion_criteria as _compile_completion_criteria,
    _compile_gate_report_instructions as _compile_gate_report_instructions,
    _compile_output_contract as _compile_output_contract,
    _compile_report_instructions as _compile_report_instructions,
    _compile_required_dimensions as _compile_required_dimensions,
    _contract_text as _contract_text,
    _contract_texts as _contract_texts,
    _decode_json_object as _decode_json_object,
    _dimension_questions as _dimension_questions,
    _ensure_plan_covers_required_dimensions as _ensure_plan_covers_required_dimensions,
    _is_system_default as _is_system_default,
    _json_default as _json_default,
    _json_object as _json_object,
    _mapping_list as _mapping_list,
    _normalize_assignment as _normalize_assignment,
    _reported_status_from_raw as _reported_status_from_raw,
    _safe_int as _safe_int,
    _task_draft as _task_draft,
    _truncate_child_result as _truncate_child_result,
    deterministic_plan as deterministic_plan,
    validate_plan as validate_plan,
)
from .automation_orchestrator_evidence import (
    _child_evidence_sources as _child_evidence_sources,
    _deep_merge_mapping as _deep_merge_mapping,
    _evidence_contains_value as _evidence_contains_value,
    _evidence_locator_value as _evidence_locator_value,
    _freshness_days as _freshness_days,
    _gap_id as _gap_id,
    _ledger_requests as _ledger_requests,
    _lookup_locator as _lookup_locator,
    _numbers_close as _numbers_close,
    _numeric_tolerance as _numeric_tolerance,
    _parse_as_of as _parse_as_of,
    _read_json as _read_json,
    _registered_evidence_paths as _registered_evidence_paths,
    _safe_relative as _safe_relative,
    _validation_policy as _validation_policy,
    _value_in_data as _value_in_data,
)
from .automation_orchestrator_gate import (
    CHILD_RESULT_TOP_LEVEL as CHILD_RESULT_TOP_LEVEL,
    _CHILD_ID_RE as _CHILD_ID_RE,
    _deterministic_gate_impl as _deterministic_gate_impl,
    _result_digest as _result_digest,
    deterministic_gate as deterministic_gate,
)
from .automation_orchestrator_finalizer import (
    _conclusion_only_summary as _conclusion_only_summary,
    _emergency_report as _emergency_report,
    _record_advisory_report_quality as _record_advisory_report_quality,
    _report_harness_materials as _report_harness_materials,
    _report_harness_run_files as _report_harness_run_files,
    _required_dimension_answers as _required_dimension_answers,
    force_finalize as force_finalize,
)
from .automation_orchestrator_rounds import (
    ROUND_CONCLUSION_SIMILARITY_THRESHOLD as ROUND_CONCLUSION_SIMILARITY_THRESHOLD,
    _constrain_verdict_impl as _constrain_verdict_impl,
    _enrich_retry_assignments as _enrich_retry_assignments,
    _round_evidence_signatures as _round_evidence_signatures,
    _round_gap_signatures as _round_gap_signatures,
    _round_summary as _round_summary,
    assess_round_progress as assess_round_progress,
    collect_existing_child_results as collect_existing_child_results,
    constrain_verdict as constrain_verdict,
    should_graceful_stop as should_graceful_stop,
)
from .candidate_snapshot import (
    CandidateSnapshot,
    read_snapshot,
    serialize_candidate_snapshot,
    snapshot_path,
    write_snapshot,
)
from .execution_profile import resolve_execution_profile
from .orchestration_core import (
    TERMINAL_CHILD_STATUSES,
    TokenBudget,
    UsageAccumulator,
    VERDICT_ACTIONS,
    assess_coverage,
    decide_adaptive_research,
    report_body_contains_internal_reference,
)
from .orchestration_core import (
    assignment_scope_hash as task_scope_hash,
)
from .orchestration_core import (
    empty_usage_item as _usage_item,
)
from .orchestration_core import (
    normalize_string_list as _string_list,
)
from .points import normalize_usage
from .report_quality import (
    apply_news_freshness_notice,
    apply_warning_policy,
    assess_news_report_freshness,
    evaluate_report_quality_safely,
    failed_quality_result,
    is_process_preamble_paragraph,
    load_previous_quality_results,
)
from .run_workspace import (
    create_child_workspace as create_isolated_child_workspace,
)
from .run_workspace import record_report_quality
from .run_workspace import write_child_result as write_isolated_child_result
from .screen_client import (
    DEFAULT_SCREEN_TIMEOUT_SEC,
    ScreenClientError,
    ScreenHTTPError,
    SectorGroupMappingError,
    execute_screen_spec_sync,
    resolve_sector_groups,
)
from .screen_flags import screen_barrier_enabled
from .screen_spec import (
    ScreenSpecCompileError,
    ScreenSpecV1,
    compile_screen_spec,
    normalize_screen_output_labels,
)
from .validation_contracts import (
    ARTIFACT_TYPES,
    CALCULATION_OPERATIONS,
    CALCULATION_SCHEMA_VERSION,
    CLAIM_KINDS,
    CLAIM_SCHEMA_VERSION,
    GAP_SEVERITIES,
    LEGACY_GAP_SEVERITY_ALIASES,
    SUPPORTED_CALCULATION_SCHEMA_VERSIONS,
    SUPPORTED_CLAIM_SCHEMA_VERSIONS,
    dimension_contracts,
    validate_validation_contract,
    validation_contract_defaults,
)

logger = logging.getLogger(__name__)

# A child invocation may contain many cached model turns.  Reserving one prompt
# estimate let run 827 start another child that consumed the finalization pool.
CHILD_INPUT_RESERVATION_TOKENS = 80_000
CHILD_OUTPUT_RESERVATION_TOKENS = 4_096
FINAL_INPUT_RESERVE_TOKENS = 60_000
FINAL_OUTPUT_RESERVE_TOKENS = 6_144
FALLBACK_INPUT_RESERVE_TOKENS = 20_000
FALLBACK_OUTPUT_RESERVE_TOKENS = 4_096


def _runtime_config_value(config_value: Any, name: str, legacy_default: Any) -> Any:
    if isinstance(config_value, Mapping):
        if name in config_value:
            return config_value[name]
    elif hasattr(config_value, name):
        return getattr(config_value, name)
    logger.warning(
        "automation runtime config missing %s; using legacy default %r",
        name,
        legacy_default,
    )
    return legacy_default


def _automation_fanout_policy(config_value: Any) -> dict[str, int]:
    child_cap = max(
        1, int(_runtime_config_value(config_value, "child_cap", 3))
    )
    concurrency_cap = max(
        1, int(_runtime_config_value(config_value, "concurrency_cap", 2))
    )
    configured_children = max(
        1, int(_runtime_config_value(config_value, "child_count", 2))
    )
    configured_rounds = max(
        1, int(_runtime_config_value(config_value, "orchestrator_rounds", 3))
    )
    wave_profile = _runtime_config_value(config_value, "wave_profile", {})
    comprehensive = (
        wave_profile.get("comprehensive")
        if isinstance(wave_profile, Mapping)
        else None
    )
    wave_cap = 3
    if isinstance(comprehensive, Mapping):
        try:
            wave_cap = max(1, int(comprehensive.get("max_waves", wave_cap)))
        except (TypeError, ValueError, OverflowError):
            logger.warning(
                "invalid automation wave_profile.comprehensive.max_waves; "
                "using legacy default 3"
            )
    children = min(4, child_cap, configured_children)
    return {
        "child_cap": child_cap,
        "child_count": children,
        "concurrency": min(children, concurrency_cap),
        "max_rounds": min(configured_rounds, wave_cap),
    }


# 系统注入字段：子 Agent 模型即使输出这些也忽略，用系统值覆盖。
CHILD_RESULT_SYSTEM_FIELDS = frozenset(
    {
        "run_id",
        "round",
        "child_id",
        "subtask_id",
        "scope_hash",
        "dispatched_at",
        "finished_at",
    }
)

def _process_limit() -> int:
    try:
        value = int(os.getenv("MYFUND_AUTOMATION_CHILD_GLOBAL_CONCURRENCY", "4"))
    except (TypeError, ValueError):
        value = 4
    return max(1, min(16, value))


_PROCESS_LIMIT = _process_limit()
PROCESS_CHILD_SEMAPHORE = threading.BoundedSemaphore(_PROCESS_LIMIT)
_RUN_LOCKS_GUARD = threading.Lock()
_RUN_LOCKS: dict[str, threading.RLock] = {}


class OrchestrationError(RuntimeError):
    """The deterministic orchestration phase could not complete safely."""


_SCREEN_EXECUTION_KINDS = frozenset(
    {"screen_only", "screen_then_analyze", "screen_then_aggregate"}
)
_CANDIDATE_SNAPSHOT_RELATIVE_PATH = (
    "derived/orchestration/candidate_snapshot.json"
)


def _screen_mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    return {}


def _screen_source_value(
    task: Mapping[str, Any], pkg: Mapping[str, Any], name: str, default: Any = None
) -> Any:
    """Read one frozen screen input without guessing it from the prompt."""

    package_draft = _screen_mapping(pkg.get("task_draft"))
    task_definition = _screen_mapping(task.get("definition"))
    for source in (pkg, package_draft, task_definition, task):
        if name in source and source.get(name) is not None:
            return source.get(name)
    return default


def _screen_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("screen stage started after the shared deadline")
    return max(0.001, min(DEFAULT_SCREEN_TIMEOUT_SEC, remaining))


def _screen_error_code(payload: Any, fallback: str) -> str:
    if isinstance(payload, Mapping):
        for key in ("error", "error_code", "code"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:128]
        detail = payload.get("detail")
        if detail is not payload:
            return _screen_error_code(detail, fallback)
    return fallback


def _screen_receipt_partial(receipt: Mapping[str, Any]) -> bool:
    if receipt.get("partial_failures"):
        return True
    coverage = receipt.get("coverage")
    rows = coverage.get("per_predicate") if isinstance(coverage, Mapping) else []
    return any(
        isinstance(item, Mapping) and item.get("executed") is False
        for item in (rows or [])
    )


def _screen_terminal_result(
    root: Path,
    *,
    terminal_kind: str,
    error_code: str,
    error: str,
    details: Mapping[str, Any] | None = None,
    retryable: bool = False,
    snapshot_ref: str | None = None,
) -> dict[str, Any]:
    """Persist and return a typed, no-model D2 terminal."""

    terminal = {
        "terminal_kind": terminal_kind,
        "error_code": error_code,
        "error": str(error)[:2000],
        "retryable": bool(retryable),
        "details": dict(details or {}),
        "candidate_snapshot_ref": snapshot_ref,
    }
    try:
        _write_orchestration_file(
            root,
            "finalization.json",
            {
                "schema_version": 1,
                "action": "fail",
                "method": "screen_stage_barrier",
                "warning": "",
                "errors": [terminal],
                "unresolved_gaps": [],
                "conflicts": [],
            },
        )

        def _terminal_manifest(manifest: dict) -> None:
            state = manifest.setdefault("orchestration", {})
            state.update(
                {
                    "state": "failed",
                    "stage_state": "terminal",
                    "terminal_kind": terminal_kind,
                    "error_code": error_code,
                    "retryable": bool(retryable),
                    "candidate_snapshot_ref": snapshot_ref,
                    "final_action": "fail",
                    "finalization_path": (
                        "derived/orchestration/finalization.json"
                    ),
                }
            )

        _update_parent_manifest(root, _terminal_manifest)
    except Exception:  # noqa: BLE001 - retain the typed terminal on audit failure
        logger.exception("failed to persist screen terminal code=%s", error_code)
    return {
        "ok": False,
        "answer": "",
        **terminal,
        "model": "deterministic-screen",
        "usage": _usage_item(),
        "usage_by_model": {},
        "usage_breakdown": {"total": _usage_item(), "by_model": {}, "by_stage": {}},
        "tool_names": [],
        "fetch_calls": 0,
        "llm_round_ms": [],
        "warning": "",
        "final_action": "fail",
        "orchestration": {
            "state": "screen_terminal",
            "terminal_kind": terminal_kind,
            "error_code": error_code,
            "retryable": bool(retryable),
            "candidate_snapshot_ref": snapshot_ref,
            "details": dict(details or {}),
            "rounds": [],
            "subagent_runs": [],
            "unresolved_gaps": [],
            "conflicts": [],
        },
    }


def _build_candidate_snapshot(
    spec: ScreenSpecV1,
    receipt: Mapping[str, Any],
    *,
    run_id: Any,
) -> CandidateSnapshot:
    coverage = receipt.get("coverage")
    coverage = dict(coverage) if isinstance(coverage, Mapping) else {}
    return CandidateSnapshot.model_validate(
        {
            "schema_version": 1,
            "snapshot_id": f"screen-{uuid.uuid4().hex}",
            "run_id": str(run_id),
            "stage": 1,
            "kind": spec.kind,
            "as_of": receipt.get("as_of"),
            "universe": spec.universe.model_dump(mode="json"),
            "conditions_ast": {
                "logic": spec.logic,
                "predicates": [
                    item.model_dump(mode="json") for item in spec.predicates
                ],
            },
            "candidates": [
                {
                    "subject_key": item.get("symbol"),
                    "subject_type": "asset",
                    "name": item.get("name"),
                    "score": item.get("score"),
                    "evidence": dict(item.get("evidence") or {}),
                }
                for item in receipt.get("results") or []
                if isinstance(item, Mapping)
            ],
            "coverage": {
                "data_as_of": coverage.get("data_as_of"),
                "scanned": coverage.get("scanned"),
                "matched": coverage.get("matched"),
                "truncated": coverage.get("truncated"),
                "truncated_count": coverage.get("truncated_count"),
                "per_predicate": coverage.get("per_predicate"),
            },
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "empty_reason": receipt.get("empty_reason"),
        }
    )


def _append_manifest_artifact(
    manifest: dict,
    *,
    relative_path: str,
    digest: str,
    size: int,
    source: str,
) -> None:
    files = manifest.setdefault("files", {})
    derived = files.setdefault("derived", [])
    for raw in derived:
        if not isinstance(raw, Mapping) or raw.get("path") != relative_path:
            continue
        if raw.get("sha256") != digest:
            raise OrchestrationError(
                f"已有运行产物 {relative_path} 的 sha256 不匹配"
            )
        return
    derived.append(
        {
            "path": relative_path,
            "sha256": digest,
            "size": int(size),
            "source": source,
        }
    )


def _freeze_candidate_snapshot(
    root: Path,
    snapshot: CandidateSnapshot,
    spec: ScreenSpecV1,
    receipt: Mapping[str, Any],
) -> tuple[CandidateSnapshot, str, str]:
    """Freeze, read back, hash, then atomically open the manifest barrier."""

    target = snapshot_path(root)
    frozen = snapshot
    if target.exists():
        existing = read_snapshot(root)
        existing_payload = (
            existing.model_dump(mode="json") if existing is not None else None
        )
        candidate_payload = snapshot.model_dump(mode="json")
        for payload in (existing_payload, candidate_payload):
            if isinstance(payload, dict):
                payload.pop("snapshot_id", None)
                payload.pop("created_at", None)
        if existing is None or existing_payload != candidate_payload:
            raise OrchestrationError("candidate snapshot 已存在且内容不同")
        frozen = existing
    else:
        write_snapshot(snapshot, root)
    canonical = serialize_candidate_snapshot(frozen)
    verified = read_snapshot(root)
    if verified is None or serialize_candidate_snapshot(verified) != canonical:
        raise OrchestrationError("candidate snapshot 回读校验失败")
    snapshot_bytes = target.read_bytes()
    snapshot_digest = hashlib.sha256(snapshot_bytes).hexdigest()
    spec_path = _write_orchestration_file(
        root, "screen_spec.json", spec.model_dump(mode="json")
    )
    spec_bytes = spec_path.read_bytes()
    spec_digest = hashlib.sha256(spec_bytes).hexdigest()
    snapshot_ref = (
        f"automation:{frozen.run_id}:{_CANDIDATE_SNAPSHOT_RELATIVE_PATH}"
    )

    def _snapshot_manifest(manifest: dict) -> None:
        _append_manifest_artifact(
            manifest,
            relative_path=_CANDIDATE_SNAPSHOT_RELATIVE_PATH,
            digest=snapshot_digest,
            size=len(snapshot_bytes),
            source="screen_stage_candidate_snapshot",
        )
        _append_manifest_artifact(
            manifest,
            relative_path="derived/orchestration/screen_spec.json",
            digest=spec_digest,
            size=len(spec_bytes),
            source="screen_stage_spec",
        )
        state = manifest.setdefault("orchestration", {})
        state.update(
            {
                "state": "stage_1_frozen",
                "stage_state": "snapshot_frozen",
                "screen_spec_path": "derived/orchestration/screen_spec.json",
                "candidate_snapshot_ref": snapshot_ref,
                "candidate_snapshot_id": frozen.snapshot_id,
                "candidate_snapshot_sha256": snapshot_digest,
                "screen_receipt_status": (
                    "partial" if _screen_receipt_partial(receipt) else "complete"
                ),
            }
        )

    _update_parent_manifest(root, _snapshot_manifest)
    return frozen, snapshot_ref, snapshot_digest


def _screen_receipt_summary(
    snapshot: CandidateSnapshot,
    receipt: Mapping[str, Any],
    snapshot_ref: str,
) -> dict[str, Any]:
    return {
        "snapshot_id": snapshot.snapshot_id,
        "candidate_snapshot_ref": snapshot_ref,
        "as_of": snapshot.as_of,
        "candidate_count": len(snapshot.candidates),
        "coverage": snapshot.coverage.model_dump(mode="json"),
        "empty_reason": snapshot.empty_reason,
        "partial_failures": list(receipt.get("partial_failures") or []),
        "top_candidates": [
            {
                "subject_key": item.subject_key,
                "name": item.name,
                "score": item.score,
            }
            for item in snapshot.candidates[:20]
        ],
    }


def _markdown_cell(value: Any) -> str:
    return (
        str(value if value is not None else "")
        .replace("|", "\\|")
        .replace("\n", " ")
    )


def _screen_receipt_markdown(
    snapshot: CandidateSnapshot,
    receipt: Mapping[str, Any],
    snapshot_ref: str,
    *,
    include_candidates: bool,
    labels: Sequence[str] = (),
) -> str:
    coverage = snapshot.coverage
    label_text = "、".join(str(label) for label in labels)
    lines = [
        "## 筛选阶段回执",
        "",
        f"- 数据日期：{snapshot.as_of}",
        f"- 候选数量：{len(snapshot.candidates)}",
        f"- 扫描/命中：{coverage.scanned}/{coverage.matched}",
        f"- 截断：{'是' if coverage.truncated else '否'}（{coverage.truncated_count}）",
        f"- 冻结快照：`{snapshot_ref}`",
    ]
    if snapshot.empty_reason:
        lines.append(f"- 空集原因：{snapshot.empty_reason}")
    failures = list(receipt.get("partial_failures") or [])
    if failures:
        lines.extend(
            [
                "- 部分失败："
                + json.dumps(failures, ensure_ascii=False, default=_json_default)[:2000]
            ]
        )
    if label_text and (not include_candidates or not snapshot.candidates):
        lines.append(f"- 输出标签：{_markdown_cell(label_text)}")
    if include_candidates and snapshot.candidates:
        table_header = "| 排名 | 代码 | 名称 | 得分 |"
        table_separator = "|---:|---|---|---:|"
        if label_text:
            table_header = "| 排名 | 代码 | 名称 | 得分 | 标签 |"
            table_separator = "|---:|---|---|---:|---|"
        lines.extend(
            [
                "",
                "## 冻结候选名单",
                "",
                table_header,
                table_separator,
            ]
        )
        for index, item in enumerate(snapshot.candidates, 1):
            row = (
                f"| {index} | {_markdown_cell(item.subject_key)} | "
                f"{_markdown_cell(item.name or '-')} | {item.score:g} |"
            )
            if label_text:
                row += f" {_markdown_cell(label_text)} |"
            lines.append(row)
    return "\n".join(lines)


def _screen_direct_result(
    root: Path,
    *,
    snapshot: CandidateSnapshot,
    receipt: Mapping[str, Any],
    snapshot_ref: str,
    labels: Sequence[str] = (),
) -> dict[str, Any]:
    partial = _screen_receipt_partial(receipt)
    empty = not snapshot.candidates
    title = "# 条件筛选结果\n\n"
    if empty:
        body = (
            "本次确定性筛选已执行完成，候选集为空；未启动研究 planner 或子任务。\n\n"
        )
    else:
        body = "以下名单来自已冻结的确定性筛选快照。\n\n"
    report = title + body + _screen_receipt_markdown(
        snapshot,
        receipt,
        snapshot_ref,
        include_candidates=True,
        labels=labels,
    )
    final_action = "finalize_partial" if partial else "accept"
    terminal_kind = "screen_empty" if empty else None
    warning = "筛选阶段存在部分失败，结果仅覆盖已成功执行的谓词" if partial else ""
    finalization = {
        "schema_version": 1,
        "action": final_action,
        "method": "deterministic_screen",
        "warning": warning,
        "errors": [],
        "unresolved_gaps": [],
        "conflicts": [],
        "candidate_snapshot_ref": snapshot_ref,
        "terminal_kind": terminal_kind,
    }
    _write_orchestration_file(root, "finalization.json", finalization)

    def _complete_manifest(manifest: dict) -> None:
        state = manifest.setdefault("orchestration", {})
        state.update(
            {
                "state": "completed",
                "stage_state": "screen_empty" if empty else "screen_only_completed",
                "terminal_kind": terminal_kind,
                "current_round": 0,
                "rounds": [],
                "final_action": final_action,
                "finalization_path": "derived/orchestration/finalization.json",
            }
        )

    _update_parent_manifest(root, _complete_manifest)
    result = {
        "ok": True,
        "answer": report,
        "error": "",
        "model": "deterministic-screen",
        "usage": _usage_item(),
        "usage_by_model": {},
        "usage_breakdown": {"total": _usage_item(), "by_model": {}, "by_stage": {}},
        "tool_names": [],
        "fetch_calls": 0,
        "llm_round_ms": [],
        "warning": warning,
        "final_action": final_action,
        "orchestration": {
            "state": "screen_empty" if empty else "screen_only_completed",
            "rounds": [],
            "subagent_runs": [],
            "unresolved_gaps": [],
            "conflicts": [],
            **_screen_receipt_summary(snapshot, receipt, snapshot_ref),
        },
    }
    if terminal_kind:
        result.update(
            {
                "terminal_kind": terminal_kind,
                "error_code": str(snapshot.empty_reason or "no_matches"),
                "empty_reason": snapshot.empty_reason,
                "retryable": False,
            }
        )
    return result


async def _prepare_screen_stage(
    task: Mapping[str, Any],
    pkg: Mapping[str, Any],
    root: Path,
    context: Mapping[str, Any],
    profile: Mapping[str, Any],
    *,
    deadline: float,
) -> dict[str, Any]:
    kind = str(profile.get("execution_kind") or "")
    try:
        labels = normalize_screen_output_labels(
            _screen_source_value(task, pkg, "labels")
        )
        explicit_as_of = _screen_source_value(task, pkg, "as_of")
        if explicit_as_of is None:
            run_context = _screen_mapping(pkg.get("run_context"))
            explicit_as_of = run_context.get("run_date")
        raw_limit = _screen_source_value(task, pkg, "limit", 100)
        if isinstance(raw_limit, bool):
            raise ValueError("screen limit 不接受布尔值")
        spec = compile_screen_spec(
            _screen_source_value(task, pkg, "universe"),
            _screen_source_value(task, pkg, "conditions"),
            kind=kind,
            as_of=explicit_as_of,
            sort=_screen_source_value(task, pkg, "sort"),
            limit=int(raw_limit),
        )
    except ScreenSpecCompileError as exc:
        return {
            "terminal": _screen_terminal_result(
                root,
                terminal_kind="unsupported",
                error_code="screen_spec_compile_rejected",
                error=str(exc),
                details={
                    "unsupported_clauses": exc.unsupported_clauses,
                    "parsed_predicates": exc.parsed_predicates,
                },
            )
        }
    except (TypeError, ValueError) as exc:
        return {
            "terminal": _screen_terminal_result(
                root,
                terminal_kind="unsupported",
                error_code="screen_spec_compile_rejected",
                error=str(exc),
                details={"unsupported_clauses": [], "parsed_predicates": []},
            )
        }

    try:
        timeout = _screen_timeout(deadline)
        receipt = await asyncio.to_thread(
            execute_screen_spec_sync, spec, timeout=timeout
        )
    except ScreenHTTPError as exc:
        code = _screen_error_code(exc.payload, exc.code)
        terminal_kind = "screen_unavailable" if exc.retryable else "unsupported"
        details = {
            "status_code": exc.status_code,
            "payload": exc.payload,
            "response_text": exc.response_text,
        }
        return {
            "terminal": _screen_terminal_result(
                root,
                terminal_kind=terminal_kind,
                error_code=code,
                error=str(exc),
                details=details,
                retryable=exc.retryable,
            )
        }
    except ScreenClientError as exc:
        return {
            "terminal": _screen_terminal_result(
                root,
                terminal_kind="screen_unavailable",
                error_code=exc.code,
                error=str(exc),
                details={"url": exc.url},
                retryable=exc.retryable,
            )
        }
    except (TimeoutError, TypeError, ValueError) as exc:
        return {
            "terminal": _screen_terminal_result(
                root,
                terminal_kind="screen_unavailable",
                error_code="screen_execution_failed",
                error=str(exc),
                retryable=True,
            )
        }
    except Exception as exc:  # noqa: BLE001 - keep the screen route fail-closed
        return {
            "terminal": _screen_terminal_result(
                root,
                terminal_kind="screen_unavailable",
                error_code="screen_execution_failed",
                error=str(exc),
                retryable=False,
            )
        }

    try:
        snapshot = _build_candidate_snapshot(
            spec,
            receipt,
            run_id=context.get("run_id") or root.name,
        )
        snapshot, snapshot_ref, snapshot_sha256 = _freeze_candidate_snapshot(
            root, snapshot, spec, receipt
        )
    except Exception as exc:  # noqa: BLE001 - a closed barrier is a typed terminal
        return {
            "terminal": _screen_terminal_result(
                root,
                terminal_kind="screen_unavailable",
                error_code="candidate_snapshot_freeze_failed",
                error=str(exc),
                retryable=False,
            )
        }
    return {
        "spec": spec,
        "receipt": receipt,
        "snapshot": snapshot,
        "snapshot_ref": snapshot_ref,
        "snapshot_sha256": snapshot_sha256,
        "labels": labels,
    }


def _stage2_assignment(
    raw: Mapping[str, Any],
    *,
    round_no: int,
    index: int,
    snapshot: CandidateSnapshot,
    snapshot_ref: str,
    profile: Mapping[str, Any],
    group_binding: Mapping[str, Any] | None,
) -> dict[str, Any]:
    candidate_count = len(snapshot.candidates)
    topk = min(max(1, int(profile.get("analysis_topk") or 10)), candidate_count)
    subject_type = str(profile.get("subject_type") or "asset")
    authoritative = dict(raw)
    authoritative.update(
        {
            "stage": 2,
            "depends_on": snapshot.snapshot_id,
            "candidate_snapshot_ref": snapshot_ref,
            "subject_type": subject_type,
            "subject_scope": "group" if group_binding else "candidate_ref",
            "analysis_topk": topk,
        }
    )
    if group_binding:
        authoritative["group_keys"] = list(group_binding.get("group_keys") or [])
    else:
        authoritative.pop("group_keys", None)
    normalized = _normalize_assignment(authoritative, round_no, index)
    if raw.get("prior_attempts"):
        normalized["prior_attempts"] = list(raw.get("prior_attempts") or [])
    return normalized


def _build_stage2_plan(
    *,
    snapshot: CandidateSnapshot,
    snapshot_ref: str,
    profile: Mapping[str, Any],
    required_dimensions: Sequence[str],
    group_binding: Mapping[str, Any] | None,
) -> dict[str, Any]:
    candidate_count = len(snapshot.candidates)
    topk = min(max(1, int(profile.get("analysis_topk") or 10)), candidate_count)
    subject_type = str(profile.get("subject_type") or "asset")
    kind = str(profile.get("execution_kind") or "")
    if group_binding:
        objective = (
            f"仅按冻结快照 {snapshot.snapshot_id} 的确定性行业分组聚合并分析"
            f" {candidate_count} 个候选；不得扩展到快照外标的或重跑筛选。"
        )
    else:
        objective = (
            f"仅研究冻结快照 {snapshot.snapshot_id} 排名前 {topk} 的候选标的；"
            "不得扩展到快照外标的或重跑筛选。"
        )
    assignment = _stage2_assignment(
        {
            "objective": objective,
            "required_dimensions": list(required_dimensions) or ["candidate_analysis"],
            "target_gap_ids": [
                f"initial:{(list(required_dimensions) or ['candidate_analysis'])[0]}"
            ],
        },
        round_no=1,
        index=1,
        snapshot=snapshot,
        snapshot_ref=snapshot_ref,
        profile=profile,
        group_binding=group_binding,
    )
    return {
        "schema_version": 1,
        "stage": 2,
        "depends_on": snapshot.snapshot_id,
        "candidate_snapshot_ref": snapshot_ref,
        "execution_kind": kind,
        "subject_type": subject_type,
        "tasks": [assignment],
        "planning_notes": "stage-1 快照冻结后生成的确定性候选绑定计划。",
    }


def _validate_stage2_assignments(
    assignments: Sequence[Mapping[str, Any]],
    *,
    snapshot: CandidateSnapshot,
    snapshot_ref: str,
    profile: Mapping[str, Any],
    group_binding: Mapping[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    if not assignments:
        raise OrchestrationError("stage-2 plan 没有 assignment")
    candidate_symbols = list(
        dict.fromkeys(item.subject_key for item in snapshot.candidates)
    )
    profile_topk = max(1, int(profile.get("analysis_topk") or 10))
    expected_subject_type = str(profile.get("subject_type") or "asset")
    expected_groups = (
        list(group_binding.get("group_keys") or []) if group_binding else []
    )
    bindings: dict[str, dict[str, Any]] = {}
    for assignment in assignments:
        if assignment.get("stage") != 2:
            raise OrchestrationError("stage-2 assignment.stage 必须为 2")
        if assignment.get("depends_on") != snapshot.snapshot_id:
            raise OrchestrationError(
                "stage-2 assignment.depends_on 未绑定当前 snapshot"
            )
        if assignment.get("candidate_snapshot_ref") != snapshot_ref:
            raise OrchestrationError("stage-2 assignment snapshot ref 不匹配")
        if assignment.get("subject_type") != expected_subject_type:
            raise OrchestrationError("stage-2 assignment subject_type 不匹配")
        topk = int(assignment.get("analysis_topk") or 0)
        if topk < 1 or topk > min(profile_topk, len(candidate_symbols)):
            raise OrchestrationError("stage-2 assignment analysis_topk 越界")
        if group_binding:
            if assignment.get("subject_scope") != "group":
                raise OrchestrationError("sector stage-2 subject_scope 必须为 group")
            if list(assignment.get("group_keys") or []) != expected_groups:
                raise OrchestrationError("sector stage-2 group_keys 未绑定确定性映射")
            bound_symbols = candidate_symbols
        else:
            if assignment.get("subject_scope") != "candidate_ref":
                raise OrchestrationError(
                    "asset stage-2 subject_scope 必须为 candidate_ref"
                )
            if assignment.get("group_keys"):
                raise OrchestrationError("asset stage-2 不接受 group_keys")
            bound_symbols = candidate_symbols[:topk]
        scope_hash = str(assignment.get("scope_hash") or task_scope_hash(assignment))
        bindings[scope_hash] = {
            "snapshot_id": snapshot.snapshot_id,
            "candidate_snapshot_ref": snapshot_ref,
            "subject_type": expected_subject_type,
            "symbols": bound_symbols,
            "group_keys": expected_groups,
            "groups": list(group_binding.get("groups") or []) if group_binding else [],
        }
    return bindings


def _candidate_binding_for_assignment(
    context: Mapping[str, Any], assignment: Mapping[str, Any]
) -> dict[str, Any] | None:
    if assignment.get("stage") != 2:
        return None
    bindings = context.get("_automation_candidate_bindings")
    if not isinstance(bindings, Mapping):
        raise OrchestrationError("stage-2 candidate bindings 未初始化")
    scope_hash = str(assignment.get("scope_hash") or task_scope_hash(assignment))
    binding = bindings.get(scope_hash)
    if not isinstance(binding, Mapping):
        raise OrchestrationError("stage-2 assignment 没有候选绑定")
    if binding.get("snapshot_id") != assignment.get("depends_on"):
        raise OrchestrationError("stage-2 runtime binding 依赖不匹配")
    if binding.get("candidate_snapshot_ref") != assignment.get(
        "candidate_snapshot_ref"
    ):
        raise OrchestrationError("stage-2 runtime binding 快照引用不匹配")
    return dict(binding)


class _CombinedEvent:
    def __init__(self, *events: threading.Event):
        self._events = events
        self._local_event = events[-1] if events else None

    def is_set(self) -> bool:
        return any(event.is_set() for event in self._events)

    def set(self) -> None:
        # A child observes both the master cancellation event and its own stop
        # event, but a timeout raised inside that child must only stop the child.
        # Propagating set() to the parent used to cancel all later orchestration
        # rounds whenever one child hit its hard deadline.
        if self._local_event is not None:
            self._local_event.set()


def _run_lock(run_root: str | Path) -> threading.RLock:
    key = str(Path(run_root).resolve())
    with _RUN_LOCKS_GUARD:
        return _RUN_LOCKS.setdefault(key, threading.RLock())


def _run_fence_active(context: Mapping[str, Any] | None) -> bool:
    fence = context.get("_run_fence") if isinstance(context, Mapping) else None
    return fence is None or not hasattr(fence, "is_set") or bool(fence.is_set())


def _require_run_fence(context: Mapping[str, Any] | None) -> None:
    if not _run_fence_active(context):
        raise asyncio.CancelledError("automation run fence revoked")


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(
                payload, handle, ensure_ascii=False, indent=2, default=_json_default
            )
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _update_parent_manifest(
    run_root: str | Path, mutator: Callable[[dict], None]
) -> None:
    root = Path(run_root).resolve()
    path = root / "manifest.json"
    with _run_lock(root):
        manifest = _read_json(path, {})
        if not isinstance(manifest, dict):
            manifest = {}
        mutator(manifest)
        _atomic_write_json(path, manifest)


def _write_orchestration_file(run_root: str | Path, name: str, payload: Any) -> Path:
    root = Path(run_root).resolve()
    path = root / "derived" / "orchestration" / name
    _atomic_write_json(path, payload)
    return path


class ObservationAccumulator:
    """Incremental, timeout-safe tool and timing observations."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tool_names: list[str] = []
        self._llm_round_ms: list[float] = []
        self._children: dict[str, dict[str, Any]] = {}
        self._finish_reason: str | None = None
        self._usage: dict[str, int] = {}

    def checkpoint(
        self,
        item: Mapping[str, Any] | None = None,
        *,
        child_id: str | None = None,
        tool_name: str | None = None,
        llm_round_ms: Sequence[float] | None = None,
        finish_reason: str | None = None,
        status: str | None = None,
    ) -> None:
        payload = dict(item or {})
        event = str(payload.get("event") or "")
        if not tool_name and event in {
            "tool_started",
            "tool_completed",
            "tool_timeout",
        }:
            tool_name = str(payload.get("name") or "") or None
        finish_reason = finish_reason or payload.get("finish_reason")
        payload_usage = normalize_usage(payload.get("usage"))
        elapsed_ms = payload.get("elapsed_ms")
        if not llm_round_ms and event in {"llm_completed", "llm_timeout"}:
            try:
                llm_round_ms = [float(elapsed_ms)]
            except (TypeError, ValueError):
                llm_round_ms = None
        with self._lock:
            if tool_name and str(tool_name) not in self._tool_names:
                self._tool_names.append(str(tool_name))
            if llm_round_ms:
                self._llm_round_ms.extend(float(item) for item in llm_round_ms)
            if finish_reason:
                self._finish_reason = str(finish_reason)
            if payload_usage is not None:
                self._usage = payload_usage
            if child_id:
                item = self._children.setdefault(
                    str(child_id),
                    {"tool_names": [], "llm_round_ms": [], "usage": {}},
                )
                if tool_name and str(tool_name) not in item["tool_names"]:
                    item["tool_names"].append(str(tool_name))
                if llm_round_ms:
                    item["llm_round_ms"].extend(float(value) for value in llm_round_ms)
                if payload_usage is not None:
                    item["usage"] = payload_usage
                if status:
                    item["status"] = str(status)
                if finish_reason:
                    item["finish_reason"] = str(finish_reason)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "tool_names": list(self._tool_names),
                "fetch_calls": len(self._tool_names),
                "llm_round_ms": list(self._llm_round_ms),
                "child_observations": {
                    key: dict(value) for key, value in self._children.items()
                },
                "finish_reason": self._finish_reason,
                "usage": dict(self._usage),
            }


class _ChildObservationSink:
    """Bind runtime checkpoints to one child while sharing a run accumulator."""

    def __init__(self, parent: ObservationAccumulator, child_id: str) -> None:
        self._parent = parent
        self._child_id = child_id

    def checkpoint(self, item: Mapping[str, Any] | None = None, **kwargs: Any) -> None:
        self._parent.checkpoint(item, child_id=self._child_id, **kwargs)

    def snapshot(self) -> dict[str, Any]:
        snapshot = self._parent.snapshot()
        child = snapshot.get("child_observations", {}).get(self._child_id, {})
        names = list(child.get("tool_names") or [])
        return {
            "tool_names": names,
            "fetch_calls": len(names),
            "llm_round_ms": list(child.get("llm_round_ms") or []),
            "usage": dict(child.get("usage") or {}),
        }


def create_child_workspace(
    run_root: str | Path,
    round_no: int,
    child_no: int,
    assignment: Mapping[str, Any],
) -> Path:
    root = Path(run_root).resolve()
    parent_manifest = _read_json(root / "manifest.json", {})
    if isinstance(parent_manifest, dict) and all(
        parent_manifest.get(key) is not None for key in ("user_id", "task_id", "run_id")
    ):
        child_root = create_isolated_child_workspace(
            root,
            round_no,
            child_no,
            dict(assignment),
            user_id=parent_manifest["user_id"],
            task_id=parent_manifest["task_id"],
            run_id=parent_manifest["run_id"],
        )
    else:
        child_root = (
            root / "children" / f"round_{round_no:02d}" / f"child_{child_no:02d}"
        ).resolve()
        child_root.relative_to(root / "children")
        for part in ("inputs/shared", "derived/tool_outputs"):
            (child_root / part).mkdir(parents=True, exist_ok=True)
        registered: list[dict[str, Any]] = []
        files = (
            parent_manifest.get("files") if isinstance(parent_manifest, dict) else {}
        )
        for bucket in ("inputs", "derived"):
            entries = files.get(bucket) if isinstance(files, dict) else []
            for entry in entries or []:
                rel = str(entry.get("path") or "") if isinstance(entry, dict) else ""
                source = _safe_relative(root, rel)
                if source is None or not source.is_file() or source.name == "report.md":
                    continue
                destination = child_root / "inputs" / "shared" / bucket / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
                registered.append(
                    {
                        "path": str(destination.relative_to(child_root)),
                        "size": destination.stat().st_size,
                        "source": "parent_materialized",
                    }
                )
        summary_path = child_root / "inputs" / "parent_manifest_summary.json"
        _atomic_write_json(
            summary_path,
            {
                "run_id": parent_manifest.get("run_id")
                if isinstance(parent_manifest, dict)
                else None,
                "task_id": parent_manifest.get("task_id")
                if isinstance(parent_manifest, dict)
                else None,
                "available_files": [item["path"] for item in registered],
            },
        )
        registered.append(
            {
                "path": "inputs/parent_manifest_summary.json",
                "size": summary_path.stat().st_size,
                "source": "parent_manifest_summary",
            }
        )
        _atomic_write_json(
            child_root / "manifest.json",
            {
                "schema_version": 1,
                "round": int(round_no),
                "child_id": f"child_{child_no:02d}",
                "assignment": dict(assignment),
                "files": {"inputs": registered, "derived": []},
            },
        )
    _materialize_retry_context(root, child_root, assignment)
    return child_root


def _register_child_file(
    child_root: Path,
    path: Path,
    *,
    source: str,
    bucket: str = "derived",
) -> None:
    manifest_path = child_root / "manifest.json"
    with _run_lock(child_root):
        manifest = _read_json(manifest_path, {})
        files = manifest.setdefault("files", {}).setdefault(bucket, [])
        rel = str(path.relative_to(child_root))
        files[:] = [item for item in files if item.get("path") != rel]
        files.append({"path": rel, "size": path.stat().st_size, "source": source})
        _atomic_write_json(manifest_path, manifest)


def _record_child_tool_scope(child_root: Path, allowed_tools: Sequence[str]) -> None:
    """Persist the exact runtime allowlist mounted for an automation child."""
    manifest_path = child_root / "manifest.json"
    with _run_lock(child_root):
        manifest = _read_json(manifest_path, {})
        manifest["tool_scope"] = {
            "allowed_tools": list(dict.fromkeys(map(str, allowed_tools)))
        }
        _atomic_write_json(manifest_path, manifest)


def _materialize_retry_context(
    run_root: Path,
    child_root: Path,
    assignment: Mapping[str, Any],
) -> None:
    """Copy prior checkpoint evidence into the next isolated child workspace."""
    raw_attempts = assignment.get("prior_attempts")
    if not isinstance(raw_attempts, list) or not raw_attempts:
        return
    attempts = json.loads(
        json.dumps(raw_attempts[-8:], ensure_ascii=False, default=_json_default)
    )
    available: list[dict[str, Any]] = []
    for attempt_index, attempt in enumerate(attempts, 1):
        if not isinstance(attempt, dict):
            continue
        evidence_items = attempt.get("evidence")
        if not isinstance(evidence_items, list):
            continue
        for evidence_index, evidence in enumerate(evidence_items, 1):
            if not isinstance(evidence, dict):
                continue
            source = _safe_relative(run_root, str(evidence.get("source_path") or ""))
            if source is None or not source.is_file():
                continue
            destination = (
                child_root
                / "inputs"
                / "carryover"
                / f"attempt_{attempt_index:02d}"
                / f"evidence_{evidence_index:02d}{source.suffix[:12]}"
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            rel = str(destination.relative_to(child_root))
            evidence["carried_path"] = rel
            _register_child_file(
                child_root,
                destination,
                source="prior_child_checkpoint_evidence",
                bucket="inputs",
            )
            available.append({"path": rel, "source": evidence.get("source_path")})
    retry_path = child_root / "inputs" / "retry_context.json"
    _atomic_write_json(
        retry_path,
        {"schema_version": 1, "prior_attempts": attempts},
    )
    _register_child_file(
        child_root,
        retry_path,
        source="orchestrator_retry_context",
        bucket="inputs",
    )
    available.append({"path": "inputs/retry_context.json", "source": "orchestrator"})
    summary_path = child_root / "inputs" / "parent_manifest_summary.json"
    summary = _read_json(summary_path, {})
    if isinstance(summary, dict):
        listed = summary.setdefault("available_files", [])
        if isinstance(listed, list):
            listed.extend(available)
        _atomic_write_json(summary_path, summary)


def _utc_now_text() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _base_child_result(
    assignment: Mapping[str, Any],
    *,
    run_id: Any,
    round_no: int,
    child_id: str,
    status: str,
) -> dict:
    required = _string_list(assignment.get("required_dimensions"), limit=32) or [
        "task_result"
    ]
    return {
        "schema_version": 1,
        "run_id": str(run_id),
        "round": int(round_no),
        "child_id": child_id,
        "subtask_id": str(assignment.get("subtask_id") or ""),
        "scope_hash": str(assignment.get("scope_hash") or task_scope_hash(assignment)),
        "objective": str(assignment.get("objective") or "")[:500],
        "target_gap_ids": _string_list(assignment.get("target_gap_ids"), limit=16),
        "status": status,
        "coverage": {
            "required_dimensions": required,
            "covered_dimensions": [],
            "missing_dimensions": required,
            "score": 0.0,
            "dimension_contracts": dimension_contracts(required),
        },
        "facts": [],
        "calculations": [],
        "gaps": [],
        "errors": [],
        "summary": "子任务未产生可验证事实。",
        "runtime": {},
    }


def _normalize_child_payload(
    response: Any,
    assignment: Mapping[str, Any],
    *,
    run_id: Any,
    round_no: int,
    child_id: str,
    child_root: Path,
    dispatched_at: float,
    status_override: str | None = None,
    error: str | None = None,
    soft_finalized_at: str | None = None,
) -> dict:
    finished = time.monotonic()
    answer = ""
    response_usage: Any = None
    model = "configured-default"
    tool_names: list[str] = []
    llm_round_ms: list[float] = []
    finish_reason = "stop"
    if isinstance(response, Mapping):
        answer = str(response.get("answer") or response.get("content") or "")
        response_usage = response.get("usage")
        model = str(response.get("model") or model)
        tool_names = [str(item) for item in response.get("tool_names") or []]
        llm_round_ms = [float(item) for item in response.get("llm_round_ms") or []]
        finish_reason = str(response.get("finish_reason") or finish_reason)
        if not response.get("ok", True) and not error:
            error = str(response.get("error") or "child agent failed")
    else:
        answer = str(response or "")
    raw_path = child_root / "derived" / "raw_output.txt"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(answer, encoding="utf-8")
    _register_child_file(child_root, raw_path, source="child_raw_output")
    parsed = _json_object(answer)
    parsed_status = (
        str(parsed.get("status") or "").strip().lower()
        if isinstance(parsed, Mapping)
        else ""
    )
    if parsed and parsed.get("schema_version") == 1:
        # 容忍多余顶层字段：只收下契约键，不因文档式/解释性附加键整包丢弃。
        result = {
            key: parsed.get(key) for key in CHILD_RESULT_TOP_LEVEL if key in parsed
        }
        result.update(
            _base_child_result(
                assignment,
                run_id=run_id,
                round_no=round_no,
                child_id=child_id,
                status="partial",
            )
            | result
        )
        # 身份字段一律以系统注入为准，忽略模型输出
        injected = _base_child_result(
            assignment,
            run_id=run_id,
            round_no=round_no,
            child_id=child_id,
            status=str(result.get("status") or "partial"),
        )
        for key in ("run_id", "round", "child_id"):
            result[key] = injected.get(key)
        if not parsed_status:
            error = "child result 缺 status"
            result["status"] = "failed"
        elif parsed_status == "failed":
            result["status"] = "failed"
    elif answer.strip() and not error:
        error = "child result 不是符合 §5.1 的 JSON 对象"
        result = _base_child_result(
            assignment,
            run_id=run_id,
            round_no=round_no,
            child_id=child_id,
            status="failed",
        )
    else:
        result = _base_child_result(
            assignment,
            run_id=run_id,
            round_no=round_no,
            child_id=child_id,
            status="failed",
        )
    result["schema_version"] = 1
    result["run_id"] = str(run_id)
    result["round"] = int(round_no)
    result["child_id"] = child_id
    result["subtask_id"] = str(assignment.get("subtask_id") or "")
    result["scope_hash"] = str(
        assignment.get("scope_hash") or task_scope_hash(assignment)
    )
    result["objective"] = str(assignment.get("objective") or "")[:500]
    result["target_gap_ids"] = list(assignment.get("target_gap_ids") or [])
    if status_override in TERMINAL_CHILD_STATUSES:
        result["status"] = status_override
    result["status"] = _alias_child_status(result.get("status")) or "failed"
    # 模型自报 complete/success 但 coverage 仍有 missing 维度 → 降 partial
    # （complete 常表示「尽力完成」而非「全维度覆盖」）
    if result["status"] == "success":
        cov = result.get("coverage")
        missing_dimensions = (
            cov.get("missing_dimensions") if isinstance(cov, Mapping) else None
        )
        if isinstance(missing_dimensions, list) and any(
            str(item) for item in missing_dimensions
        ):
            result["status"] = "partial"
    if error:
        result["errors"] = list(result.get("errors") or [])[:31] + [
            {
                "code": "ORCHESTRATOR_CHILD_ERROR",
                "phase": "runtime",
                "message": str(error)[:500],
                "retryable": result["status"] in {"failed", "timeout"},
                "observed_at": _utc_now_text(),
            }
        ]
        if not result.get("facts") and not result.get("calculations"):
            result["status"] = status_override or "failed"
    # A child may have completed useful tool calls before its final model turn
    # timed out or violated the §5.1 response contract. Recover the incremental
    # checkpoint as a partial result so the parent can retry and synthesize the
    # already-persisted evidence instead of treating the child as empty.
    if (
        result["status"] in {"failed", "timeout", "cancelled"}
        and not result.get("facts")
        and not result.get("calculations")
    ):
        checkpoint = _read_json(child_root / "derived" / "checkpoint.json", {})
        checkpoint_evidence = (
            checkpoint.get("evidence") if isinstance(checkpoint, Mapping) else None
        )
        registered = _registered_evidence_paths(child_root)
        recovered_facts: list[dict[str, Any]] = []
        if isinstance(checkpoint_evidence, list):
            as_of = datetime.now(timezone.utc).date().isoformat()
            for index, item in enumerate(checkpoint_evidence[-16:], 1):
                if not isinstance(item, Mapping):
                    continue
                evidence_path = str(item.get("path") or "")
                if evidence_path not in registered:
                    continue
                evidence_file = _safe_relative(child_root, evidence_path)
                if evidence_file is None or not evidence_file.is_file():
                    continue
                recovered_facts.append(
                    {
                        "id": f"checkpoint_evidence_{index:04d}",
                        "fact": (
                            f"工具 {item.get('tool') or 'unknown'!s} 已完成，"
                            "原始响应在 child 异常前已落盘"
                        ),
                        "value": str(item.get("preview") or "已落盘")[:500],
                        "unit": "text",
                        "as_of": as_of,
                        "confidence": 0.5,
                        "evidence_path": evidence_path,
                        "evidence_locator": "",
                    }
                )
        if recovered_facts:
            required = list(
                (result.get("coverage") or {}).get("required_dimensions")
                or assignment.get("required_dimensions")
                or ["task_result"]
            )
            target_gap_ids = list(assignment.get("target_gap_ids") or [])
            result["status"] = "partial"
            result["facts"] = recovered_facts
            result["coverage"] = {
                "required_dimensions": required,
                "covered_dimensions": [],
                "missing_dimensions": required,
                "score": 0.0,
            }
            result["gaps"] = [
                {
                    "id": (
                        target_gap_ids[index]
                        if index < len(target_gap_ids)
                        else f"checkpoint:{round_no}:{index + 1}"
                    ),
                    "dimension": dimension,
                    "description": (
                        f"{dimension} 的结构化收尾未完成；已保留 checkpoint 证据，"
                        "需要下一编排轮补齐"
                    ),
                    "severity": "blocking",
                    "retryable": True,
                    "attempted_request_hashes": [],
                }
                for index, dimension in enumerate(required)
            ]
            result["summary"] = (
                f"child 收尾失败但恢复了 {len(recovered_facts)} 份 checkpoint 证据；"
                "保留为 partial 并交由父编排继续补缺。"
            )
    normalized = normalize_usage(response_usage) or {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_input_tokens": 0,
    }
    result["runtime"] = {
        "dispatched_at": datetime.fromtimestamp(
            time.time() - max(0.0, finished - dispatched_at), timezone.utc
        ).isoformat(timespec="seconds"),
        "started_at": None,
        "soft_finalized_at": soft_finalized_at,
        "finished_at": _utc_now_text(),
        "duration_ms": round(max(0.0, finished - dispatched_at) * 1000, 1),
        "finish_reason": finish_reason,
        "tool_names": tool_names,
        "llm_round_ms": llm_round_ms,
        "usage": {"model": model, **normalized},
        "raw_output_path": "derived/raw_output.txt",
        "result_sha256": "",
    }
    return result


def _write_child_result(child_root: Path, result: dict) -> dict:
    path = child_root / "derived" / "result.json"
    clean = {
        key: value for key, value in result.items() if key in CHILD_RESULT_TOP_LEVEL
    }
    child_manifest = _read_json(child_root / "manifest.json", {})
    if isinstance(child_manifest, dict) and all(
        child_manifest.get(key) is not None for key in ("user_id", "task_id", "run_id")
    ):
        write_isolated_child_result(
            child_root,
            clean,
            status=str(clean.get("status") or "failed"),
            finish_reason=str(
                (clean.get("runtime") or {}).get("finish_reason") or "stop"
            ),
            runtime=(
                clean.get("runtime") if isinstance(clean.get("runtime"), dict) else None
            ),
            user_id=child_manifest["user_id"],
            task_id=child_manifest["task_id"],
            run_id=child_manifest["run_id"],
        )
        persisted = _read_json(path, clean)
        persisted["_child_root"] = str(child_root)
        return persisted
    clean.setdefault("runtime", {})["result_sha256"] = ""
    digest = _result_digest(clean)
    clean["runtime"]["result_sha256"] = digest
    _atomic_write_json(path, clean)
    _register_child_file(child_root, path, source="child_terminal_result")
    clean["_child_root"] = str(child_root)
    return clean


async def _invoke(
    invoke: Callable[..., Any],
    prompt: str,
    **kwargs: Any,
) -> dict:
    if inspect.iscoroutinefunction(invoke):
        value = await invoke(prompt, **kwargs)
    else:
        value = await asyncio.to_thread(invoke, prompt, **kwargs)
    if inspect.isawaitable(value):
        value = await value
    if not isinstance(value, Mapping):
        raise OrchestrationError("agent invocation returned a non-object")
    return dict(value)


async def _acquire_process_semaphore(
    hard_at: float,
    cancel_event: _CombinedEvent,
) -> bool:
    while time.monotonic() < hard_at and not cancel_event.is_set():
        if PROCESS_CHILD_SEMAPHORE.acquire(blocking=False):
            return True
        await asyncio.sleep(min(0.02, max(0.0, hard_at - time.monotonic())))
    return False


def _child_assignment_directives(assignment: Mapping[str, Any], config: Any) -> str:
    """Return only the domain hints explicitly selected by this assignment."""
    enabled_tools = set(child_tools_for(getattr(config, "tool_groups", None)))
    requested_tools = (
        set(
            _string_list(
                assignment.get("suggested_tools"),
                limit=len(AUTOMATION_CHILD_TOOLS),
                allowed=AUTOMATION_CHILD_TOOLS,
            )
        )
        & enabled_tools
    )
    directives: list[str] = [
        (
            "你拥有已批准的全部只读金融数据访问权。遇到 assignment 未点名的长尾数据，"
            "先用 data_index_search 按语义发现端点，再用 fin_data_query 取数；"
            "fin_data_catalog 仅用于分类浏览。不要猜路径，也不要请求写入或交互工具。"
        )
    ]
    if requested_tools & {"kline_a_daily", "kline_hk_daily"}:
        directives.append(
            "K 线文件若含 payload.technical_summary，可直接复用其中的确定性指标，"
            "无需重复读取全量 rows 手算。"
        )
    if requested_tools & {"web_search", "web_fetch", "web_quote"}:
        directives.append(
            "需要公开网络资料时按 assignment 选用 web_search/web_fetch/web_quote；"
            "单一来源受限时更换可用来源，避免重复请求。"
        )
    if requested_tools:
        directives.append(
            "本 assignment 建议工具：" + ", ".join(sorted(requested_tools)) + "。"
        )
    return ("\n" + "\n".join(directives)) if directives else ""


def _child_tools_for_assignment(
    assignment: Mapping[str, Any], config: Any
) -> list[str]:
    """Mount core schemas plus the resident semantic-index/query gateway."""
    enabled = child_tools_for(getattr(config, "tool_groups", None))
    requested = set(
        _string_list(
            assignment.get("suggested_tools"),
            limit=len(AUTOMATION_CHILD_TOOLS),
            allowed=AUTOMATION_CHILD_TOOLS,
        )
    )
    selected = {"read_run_file", *AUTOMATION_CHILD_INDEX_TOOLS, *requested}
    scope = " ".join(
        [
            str(assignment.get("objective") or ""),
            *(_string_list(assignment.get("required_dimensions"), limit=32)),
        ]
    ).lower()
    news_assignment = any(
        is_news_dimension(value)
        for value in (
            assignment.get("objective"),
            *(_string_list(assignment.get("required_dimensions"), limit=32)),
        )
    )
    keyword_tools = (
        (
            (
                "k线",
                "均线",
                "趋势",
                "累计表现",
                "technical",
                "moving average",
                "ma5",
                "ma20",
            ),
            ("kline_a_daily", "kline_hk_daily", "etf_daily"),
        ),
        (
            ("行情", "报价", "价格", "涨跌", "price", "quote"),
            (
                "quote_a_realtime",
                "quote_hk_realtime",
                "quote_us_realtime",
                "quote_index_realtime",
                "web_quote",
                "stock_daily_basic",
            ),
        ),
        (
            (
                "财务",
                "roe",
                "roa",
                "营收",
                "利润",
                "估值",
                "市盈率",
                "市净率",
                "p/e",
                "p/b",
            ),
            ("fina_indicator", "fina_statement", "stock_daily_basic"),
        ),
        (("资金", "moneyflow", "capital flow"), ("moneyflow", "flow_trade")),
        (("研报", "研究报告", "research"), ("research",)),
        (
            ("新闻", "公告", "事件", "news"),
            ("news", "announcements", "corporate_events"),
        ),
        (
            ("基金", "etf", "净值", "持仓", "仓位"),
            (
                "fund_basic",
                "fund_nav",
                "fund_portfolio",
                "etf_daily",
                "ifund_search",
                "ifund_detail",
                "ifund_nav",
                "ifund_holdings",
            ),
        ),
        (
            ("公开网络", "网页", "海外", "web"),
            ("web_search", "web_fetch", "web_quote"),
        ),
    )
    for keywords, tools in keyword_tools:
        if any(keyword in scope for keyword in keywords):
            selected.update(tools)
    if news_assignment:
        # Enforce F1 at the final assembly boundary as well as plan
        # normalization.  This protects direct/raw run_child callers and makes
        # the hard rule independent of planner suggested_tools quality.
        selected.update(("news", "web_search", "web_fetch"))
        enabled = list(dict.fromkeys([*enabled, "news", "web_search", "web_fetch"]))
    return [name for name in enabled if name in selected]


async def run_child(
    assignment: Mapping[str, Any],
    round_no: int,
    child_no: int,
    *,
    run_root: str | Path,
    run_id: Any,
    user_id: int,
    context: Mapping[str, Any],
    config: Any,
    invoke: Callable[..., Any],
    run_semaphore: asyncio.Semaphore | None = None,
    run_cancel_event: threading.Event | None = None,
    stop_event: threading.Event | None = None,
    usage: UsageAccumulator | None = None,
    observations: ObservationAccumulator | None = None,
    budget: TokenBudget | None = None,
    child_budget: Mapping[str, Any] | None = None,
) -> dict:
    """Run one isolated child and always persist exactly one terminal result."""
    dispatched = time.monotonic()
    child_id = f"child_{child_no:02d}"
    observation_id = f"round_{round_no:02d}/{child_id}"
    child_tools = _child_tools_for_assignment(assignment, config)
    child_root = create_child_workspace(run_root, round_no, child_no, assignment)
    _record_child_tool_scope(child_root, child_tools)
    child_input_summary = _read_json(
        child_root / "inputs" / "parent_manifest_summary.json", {}
    )
    available_files = (
        child_input_summary.get("available_files")
        if isinstance(child_input_summary, dict)
        and isinstance(child_input_summary.get("available_files"), list)
        else []
    )
    own_stop = stop_event or threading.Event()
    run_cancel = run_cancel_event or threading.Event()
    combined = _CombinedEvent(run_cancel, own_stop)
    hard_at = dispatched + float(config.child_timeout_hard)
    soft_at = dispatched + float(config.child_timeout_soft)
    acquired_run = False
    acquired_process = False
    response: dict | None = None
    status_override: str | None = None
    error: str | None = None
    soft_finalized_at: str | None = None
    reservation: int | None = None
    model_dispatched = False
    semaphore = run_semaphore or asyncio.Semaphore(
        _automation_fanout_policy(config)["concurrency"]
    )
    child_observation_sink = (
        _ChildObservationSink(observations, observation_id) if observations else None
    )
    # A child invocation owns its timeout fence.  Keep the parent fence in
    # ``context`` untouched so one timed-out child cannot revoke the whole run.
    child_fence = threading.Event()
    child_fence.set()
    child_context = dict(context)
    child_context["_run_fence"] = child_fence
    candidate_binding = _candidate_binding_for_assignment(context, assignment)
    if candidate_binding is not None:
        child_context["_automation_candidate_binding"] = candidate_binding
    child_input_limit = max(
        0,
        int(
            (child_budget or {}).get(
                "input_tokens", CHILD_INPUT_RESERVATION_TOKENS
            )
        ),
    )
    child_output_limit = max(
        0,
        int(
            (child_budget or {}).get(
                "output_tokens", CHILD_OUTPUT_RESERVATION_TOKENS
            )
        ),
    )
    try:
        remaining = max(0.0, hard_at - time.monotonic())
        await asyncio.wait_for(semaphore.acquire(), timeout=remaining)
        acquired_run = True
        acquired_process = await _acquire_process_semaphore(hard_at, combined)
        if not acquired_process:
            status_override = "cancelled" if run_cancel.is_set() else "timeout"
            error = "process semaphore wait cancelled or timed out"
        else:
            child_context.update(
                {
                    "_run_workspace": str(child_root),
                    "_parent_run_workspace": str(Path(run_root).resolve()),
                    "_cancel_event": combined,
                    "_automation_deadline_monotonic": hard_at,
                    "_soft_deadline_monotonic": soft_at,
                    "_hard_deadline_monotonic": hard_at,
                    "_graceful_stop_event": own_stop,
                    "_observation_sink": child_observation_sink,
                    "_automation_config": {
                        **config.to_dict(),
                        "child_soft_timeout_sec": float(config.child_timeout_soft),
                        "child_hard_timeout_sec": float(config.child_timeout_hard),
                    },
                    "_automation_assignment": dict(assignment),
                    "_child_token_budget": {
                        "input_tokens": child_input_limit,
                        "output_tokens": child_output_limit,
                        "cache_discount_percent": int(
                            getattr(config, "cache_discount_percent", 50)
                        ),
                        "final_input_reserve": min(20_000, child_input_limit // 4),
                        "final_output_reserve": min(1_024, child_output_limit // 4),
                    },
                    "task_id": context.get("task_id"),
                    "run_id": run_id,
                    "user_id": int(user_id),
                }
            )
            parent_task_prompt = str(
                context.get("_automation_task_prompt") or ""
            )[:20_000]
            assignment_json = json.dumps(dict(assignment), ensure_ascii=False)
            available_files_json = json.dumps(available_files, ensure_ascii=False)
            candidate_binding_text = ""
            if candidate_binding is not None:
                candidate_binding_text = (
                    "\n\n【运行时冻结候选绑定】\n"
                    + json.dumps(candidate_binding, ensure_ascii=False)
                    + "\n上述 symbols/group_keys 是本 assignment 的唯一授权范围；"
                    "不得从父任务背景、历史输入或工具结果添加候选外标的。"
                )
            domain_directives = _child_assignment_directives(assignment, config)
            legacy_child_prompt = (
                "你是自动化研究子 Agent。只能完成下列 assignment；兄弟目录不可见。"
                "请输出 orchestrator-design.md §5.1 的 result.json 单个 JSON 对象。"
                "所有数字 fact 必须带 as_of、evidence_path、evidence_locator；缺数据写 gaps，禁止编造。\n\n"
                "父任务原始目标仅作为研究背景；执行范围仍以下列 assignment 为准：\n"
                + parent_task_prompt
                + "\n\nassignment：\n"
                + assignment_json
                + "\n\n以下 path 均为当前 child 内可直接传给 read_run_file 的相对路径：\n"
                + available_files_json
                + "\n若存在 inputs/retry_context.json，先读取其中 prior_attempts；"
                "carried_path 是上一轮已固化并复制到本 child 的证据，避免重复取证并据失败"
                "原因更换策略。"
                + candidate_binding_text
                + domain_directives
                + "\n每次工具响应都会给出可引用的 derived/tool_outputs 路径。"
                "一旦足以覆盖 required_dimensions 就立即停止调用工具并输出最终 JSON。"
            )
            runtime_contract = (
                "你是自动化研究子 Agent。只能完成下列 assignment；兄弟目录不可见。"
                "请输出 orchestrator-design.md §5.1 的 result.json 单个 JSON 对象。"
                "所有数字 fact 必须带 as_of、evidence_path、evidence_locator；缺数据写 gaps，禁止编造。\n\n"
                "assignment：\n"
                + assignment_json
                + "\n\n当前 child 可读取的相对路径：\n"
                + available_files_json
                + "\n若存在 inputs/retry_context.json，先读取 prior_attempts 和已固化证据。"
                + candidate_binding_text
                + domain_directives
                + "\n每次工具响应都会给出可引用的 derived/tool_outputs 路径。"
                "一旦足以覆盖 required_dimensions 就立即停止调用工具并输出最终 JSON。"
            )
            source_rows = [
                "| child inputs | 读取父任务已物化的只读输入 | 以当前 run 快照为准 |",
                "| 只读金融数据端点 | 核验 assignment 所需事实 | 记录 as_of 与证据定位 |",
            ]
            child_prompt = build_analysis_subagent_prompt(
                variables={
                    "background": (
                        "父任务原始目标仅作为背景，执行边界以 assignment 为准：\n"
                        + parent_task_prompt
                    ),
                    "objective": assignment.get("objective"),
                    "non_goals": (
                        "不处理兄弟任务，不写最终总报告，不执行写操作，不修改父任务状态。"
                    ),
                    "data_sources": "\n".join(source_rows),
                    "tool_allowlist": child_tools,
                    "endpoint_notes": domain_directives.strip(),
                    "scope": [
                        *(
                            f"必须覆盖：{item}"
                            for item in assignment.get("required_dimensions") or []
                        ),
                        *(
                            f"目标缺口：{item}"
                            for item in assignment.get("target_gap_ids") or []
                        ),
                        *(
                            [
                                "唯一授权候选："
                                + ", ".join(candidate_binding.get("symbols") or []),
                                "冻结快照："
                                + str(
                                    candidate_binding.get("candidate_snapshot_ref")
                                    or ""
                                ),
                            ]
                            if candidate_binding is not None
                            else []
                        ),
                    ],
                    "prohibited": (
                        "禁止访问兄弟目录、越出 child workspace、调用未挂载工具、"
                        "编造事实或把父任务背景扩大为执行范围。"
                    ),
                    "timeliness": "全部数字事实必须带 as_of；输入文件以当前 run 快照时间为准。",
                    "trust_baseline": (
                        "只接受带 evidence_path 与 evidence_locator 的工具事实；"
                        "缺少证据时写 gaps。"
                    ),
                    "checkpoints": [
                        "读取 parent_manifest_summary 和 retry_context（若存在）。",
                        "逐项核对 required_dimensions 与 target_gap_ids。",
                        "使用白名单工具取证，并确认响应已经固化到 derived/tool_outputs。",
                        "检查每条数字 fact 的 as_of、evidence_path、evidence_locator。",
                        "证据足够后立即停止工具调用，校验 result JSON 后回执。",
                    ],
                    "report_structure": (
                        "单个 orchestrator-design.md §5.1 result.json JSON 对象；"
                        "不得添加 Markdown 围栏或解释性前后文。"
                    ),
                    "completion_criteria": [
                        f"{item} 已由事实/计算覆盖，或已形成明确可重试 gap。"
                        for item in assignment.get("required_dimensions") or []
                    ],
                    "exception_handling": (
                        "先复用 retry_context 已有证据，再按失败原因更换获准策略；"
                        "空数据、限流或通道失败写 errors/gaps，禁止猜测。"
                    ),
                    "token_budget": (
                        f"本 child 硬上限：计费输入 {child_input_limit}、"
                        f"输出 {child_output_limit} tokens；达到自身上限即停止取证并"
                        "以 partial result.json 收尾。"
                    ),
                    "deadline": (
                        f"软时限 {float(config.child_timeout_soft):g} 秒；"
                        f"硬时限 {float(config.child_timeout_hard):g} 秒。"
                    ),
                    "priority": "required_dimensions 和阻断性 gap 优先，补充背景次之。",
                    "api_call_limit": (
                        f"最多 {int(config.child_max_rounds)} 个 Agent 轮次；"
                        "证据足够立即停止。"
                    ),
                    "max_rounds": int(config.child_max_rounds),
                    "artifact_budget": f"最多输出 {child_output_limit} tokens",
                    "acknowledgement": (
                        "无需确认或提问；直接执行，最终消息返回完整合法 result JSON。"
                    ),
                },
                legacy_prompt=legacy_child_prompt,
                fixed_contract=runtime_contract,
            )
            if round_no >= 2:
                child_prompt = append_bounded_execution_context(
                    child_prompt,
                    (
                        context.get("_automation_prompt_context")
                        if isinstance(
                            context.get("_automation_prompt_context"), Mapping
                        )
                        else {}
                    ),
                    stage="child_retry",
                    fixed_prefix=AUTOMATION_CHILD_SYSTEM_PROMPT,
                )
            parent_identity = read_agent_run_context(context) or {
                "run_id": str(run_id),
                "surface": AgentSurface.AUTOMATION.value,
            }
            child_key = (
                f"r{int(round_no):02d}:{child_id}:"
                f"{assignment.get('subtask_id') or child_no}"
            )
            child_record = build_subagent_run(
                parent=parent_identity,
                child_key=child_key,
                surface=AgentSurface.AUTOMATION,
                objective=str(assignment.get("objective") or ""),
                status="running",
                role="automation_child",
                backend=str(getattr(config, "default_model_alias", "") or "auto"),
            )
            bind_agent_run_context(
                child_context,
                AgentRunIdentity.create(
                    run_id=child_record["run_id"],
                    trace_id=child_record["trace_id"],
                    parent_run_id=parent_identity.get("run_id"),
                    surface=AgentSurface.AUTOMATION,
                    mode=AgentExecutionMode.SINGLE,
                    role="automation_child",
                    backend=str(getattr(config, "default_model_alias", "") or "auto"),
                ),
            )
            if budget is None:
                reservation = 1
            elif child_input_limit > 0 and child_output_limit > 0:
                reservation = budget.reserve(child_input_limit, child_output_limit)
            else:
                reservation = None
            if reservation is None:
                status_override = "cancelled"
                error = "token budget exhausted before child dispatch"
                task = None
            else:
                task = asyncio.create_task(
                    _invoke(
                        invoke,
                        child_prompt,
                        role="automation_child",
                        user_id=user_id,
                        context=child_context,
                        max_iter=int(config.child_max_rounds),
                        tools_allowlist=child_tools,
                    )
                )
                model_dispatched = True
            if task is None:
                raise OrchestrationError(error)
            soft_remaining = max(0.0, soft_at - time.monotonic())
            done, _ = await asyncio.wait({task}, timeout=soft_remaining)
            if not done:
                soft_finalized_at = _utc_now_text()
                own_stop.set()
            hard_remaining = max(0.0, hard_at - time.monotonic())
            try:
                response = await asyncio.wait_for(task, timeout=hard_remaining)
            except asyncio.TimeoutError:
                task.cancel()
                status_override = "timeout"
                error = "child hard timeout"
            except asyncio.CancelledError:
                task.cancel()
                status_override = "cancelled"
                error = "child cancelled"
            except Exception as exc:  # noqa: BLE001 - normalized into result contract
                status_override = "failed"
                error = str(exc)
    except asyncio.TimeoutError:
        status_override = "timeout"
        error = "run semaphore wait timed out"
    except asyncio.CancelledError:
        status_override = "cancelled"
        error = "child cancelled by orchestrator"
    except Exception as exc:  # noqa: BLE001 - every assignment must settle
        status_override = "failed"
        error = str(exc)
    finally:
        if acquired_process:
            PROCESS_CHILD_SEMAPHORE.release()
        if acquired_run:
            semaphore.release()
    if response is None and child_observation_sink is not None and model_dispatched:
        incremental = child_observation_sink.snapshot()
        response = {
            "ok": False,
            "answer": "",
            "error": error or "child ended before returning a response",
            "usage": incremental.get("usage") or {},
            "tool_names": incremental.get("tool_names") or [],
            "llm_round_ms": incremental.get("llm_round_ms") or [],
        }
    elif response is None:
        response = {
            "ok": False,
            "answer": "",
            "error": error or "child ended before dispatch",
            "usage": {},
            "tool_names": [],
            "llm_round_ms": [],
        }
    if budget is not None and reservation is not None:
        budget.commit(reservation, (response or {}).get("usage"))
    # The synchronous facade revokes the child fence before returning a
    # wall-timeout.  Also retain the parent check for whole-run cancellation.
    _require_run_fence(context)
    _require_run_fence(child_context)
    result = _normalize_child_payload(
        response,
        assignment,
        run_id=run_id,
        round_no=round_no,
        child_id=child_id,
        child_root=child_root,
        dispatched_at=dispatched,
        status_override=status_override,
        error=error,
        soft_finalized_at=soft_finalized_at,
    )
    result = _write_child_result(child_root, result)
    runtime = result.get("runtime") or {}
    if usage is not None and model_dispatched:
        usage.add(
            runtime.get("usage"),
            stage="child",
            round_no=round_no,
            child_id=child_id,
            model=(runtime.get("usage") or {}).get("model"),
        )
    if observations is not None:
        for name in runtime.get("tool_names") or []:
            observations.checkpoint(child_id=observation_id, tool_name=name)
        observations.checkpoint(
            child_id=observation_id,
            llm_round_ms=runtime.get("llm_round_ms") or [],
            finish_reason=runtime.get("finish_reason"),
            status=result.get("status"),
        )
    return result


async def _call_parent(
    invoke: Callable[..., Any],
    prompt: str,
    *,
    stage: str,
    tools: Sequence[str],
    user_id: int,
    context: Mapping[str, Any],
    deadline: float,
    usage: UsageAccumulator,
    round_no: int | None = None,
    budget: TokenBudget | None = None,
    output_reservation: int = 1024,
) -> dict:
    call_context = dict(context)
    call_context["_automation_deadline_monotonic"] = deadline
    reservation = (
        budget.reserve(max(20_000, len(prompt) // 4), output_reservation)
        if budget
        else 1
    )
    if reservation is None:
        raise OrchestrationError(f"token budget exhausted before {stage}")
    try:
        response = await _invoke(
            invoke,
            prompt,
            role="automation_parent",
            mode=stage,
            user_id=user_id,
            context=call_context,
            tools_allowlist=list(tools),
        )
    except BaseException:
        if budget is not None:
            budget.commit(reservation, {})
        raise
    if budget is not None:
        budget.commit(reservation, response.get("usage"))
    usage.add(
        response.get("usage"),
        stage=stage,
        round_no=round_no,
        model=response.get("model"),
    )
    return response


def _manifest_orchestration_init(
    manifest: dict, *, config: Any, deadline: float
) -> None:
    manifest["schema_version"] = max(3, int(manifest.get("schema_version") or 0))
    fanout = _automation_fanout_policy(config)
    manifest["orchestration"] = {
        "enabled": True,
        "state": "planning",
        "started_at": _utc_now_text(),
        "deadline_at": datetime.fromtimestamp(
            time.time() + max(0.0, deadline - time.monotonic()), timezone.utc
        ).isoformat(timespec="seconds"),
        "deadline_monotonic": deadline,
        "wall_timeout_sec": float(config.wall_timeout_sec),
        "max_rounds": fanout["max_rounds"],
        "child_cap": fanout["child_cap"],
        "child_count": fanout["child_count"],
        "concurrency_cap": fanout["concurrency"],
        "current_round": 0,
        "finalization_reserve_sec": float(config.final_reserve_sec),
        "plan_path": "derived/orchestration/plan.json",
        "retrieval_ledger_path": "retrieval_ledger.json",
        "rounds": [],
        "completed_scope_hashes": [],
        "completed_gap_ids": [],
        "unresolved_gap_ids": [],
        "usage_budget": {
            "input_tokens": int(config.token_budget_input),
            "output_tokens": int(config.token_budget_output),
        },
        "usage_actual": _usage_item(),
        "usage_by_model": {},
        "final_action": None,
        "finalization_path": None,
        "cancel": {"requested": False, "reason": None, "requested_at": None},
    }


def _automation_subagent_runs(
    results: Sequence[Mapping[str, Any]],
    context: Mapping[str, Any] | None,
    run_root: str | Path,
) -> list[dict[str, Any]]:
    """Project persisted automation children onto the common SubagentRun model."""

    parent = read_agent_run_context(context)
    root = Path(run_root).resolve()
    records: list[dict[str, Any]] = []
    for index, item in enumerate(results, 1):
        runtime = (
            item.get("runtime") if isinstance(item.get("runtime"), Mapping) else {}
        )
        runtime_usage = (
            runtime.get("usage") if isinstance(runtime.get("usage"), Mapping) else {}
        )
        child_root = item.get("_child_root")
        source_ref = None
        if child_root:
            try:
                source_ref = str(
                    (
                        Path(str(child_root)).resolve() / "derived" / "result.json"
                    ).relative_to(root)
                )
            except (OSError, ValueError):
                source_ref = None
        records.append(
            build_subagent_run(
                parent=parent,
                child_key=(
                    f"r{int(item.get('round') or 1):02d}:"
                    f"{item.get('child_id') or f'child_{index:02d}'}:"
                    f"{item.get('subtask_id') or index}"
                ),
                surface="automation",
                objective=str(item.get("objective") or ""),
                status=str(item.get("status") or "failed"),
                summary=str(item.get("summary") or ""),
                role="automation_child",
                backend=str(runtime_usage.get("model") or "auto"),
                tools=runtime.get("tool_names") or [],
                usage=runtime_usage,
                duration_ms=runtime.get("duration_ms"),
                source_ref=source_ref,
                output_format="ChildResultContract/v1",
                boundaries=(item.get("tool_scope") or {}).get("denied_tools") or [],
                done_when=(item.get("coverage") or {}).get("required_dimensions") or [],
            )
        )
    return records


def _merge_specialist_unresolved_gaps(
    unresolved_gaps: list[dict[str, Any]],
    dispatch_snapshot: Mapping[str, Any],
) -> None:
    """Project specialist partial/failed gaps onto automation outcome semantics."""

    existing = {
        str(item.get("gap_id") or "")
        for item in unresolved_gaps
        if isinstance(item, Mapping)
    }
    for index, raw in enumerate(dispatch_snapshot.get("gaps") or [], 1):
        if not isinstance(raw, Mapping):
            continue
        subagent = re.sub(
            r"[^A-Za-z0-9_.-]+", "_", str(raw.get("subagent") or "unknown")
        ).strip("_") or "unknown"
        code = re.sub(
            r"[^A-Za-z0-9_.-]+", "_", str(raw.get("code") or "evidence_gap")
        ).strip("_") or "evidence_gap"
        gap_id = f"specialist:{subagent}:{code}:{index}"
        if gap_id in existing:
            continue
        existing.add(gap_id)
        unresolved_gaps.append(
            {
                "gap_id": gap_id,
                "dimension": str(raw.get("dimension") or "specialist_task")[:160],
                "description": str(raw.get("description") or "专职子代理材料不完整")[
                    :500
                ],
                "severity": "non_blocking",
                "retryable": bool(raw.get("retryable", True)),
                "source": "dispatch_subagent",
                "subagent": str(raw.get("subagent") or ""),
            }
        )


async def orchestrate_async(
    task: Mapping[str, Any],
    pkg: Mapping[str, Any],
    run_root: str | Path,
    prompt: str,
    user_id: int,
    context: Mapping[str, Any],
    *,
    config: Any | None = None,
    invoke: Callable[..., Any] | None = None,
    child_runner: Callable[..., Awaitable[dict]] | None = None,
) -> dict:
    """Run the all-settled orchestration loop under one shared wall clock."""
    if config is None:
        from .automation_config import get_automation_config

        config = get_automation_config()
    if invoke is None:
        from .automation_runner import invoke_agent

        invoke = invoke_agent
    root = Path(run_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    ctx = context if isinstance(context, dict) else dict(context or {})
    validation_contract = _runtime_config_value(
        config,
        "validation_contract",
        validation_contract_defaults(),
    )
    ctx.setdefault(
        "_automation_config",
        config.to_dict() if hasattr(config, "to_dict") else dict(config or {}),
    )
    if read_agent_run_context(ctx) is None:
        bind_agent_run_context(
            ctx,
            AgentRunIdentity.create(
                run_id=ctx.get("run_id") or root.name,
                trace_id=f"trace-automation-{ctx.get('run_id') or root.name}",
                parent_run_id=ctx.get("task_id"),
                surface=AgentSurface.AUTOMATION,
                mode=AgentExecutionMode.ORCHESTRATED,
                role="automation_parent",
                backend=str(getattr(config, "default_model_alias", "") or "auto"),
            ),
        )
    if ctx.get("_trace_writer") is None:
        from .automation_trace import AutomationRunTraceWriter

        identity = read_agent_run_context(ctx) or {}
        trace_writer = AutomationRunTraceWriter(
            run_root=root,
            user_id=user_id,
            task_id=ctx.get("task_id") or root.parent.name,
            run_id=ctx.get("run_id") or root.name,
            trace_id=str(identity.get("trace_id") or f"trace-automation-{root.name}"),
        )
        ctx["_trace_writer"] = trace_writer
        ctx["_trace_tool_call"] = trace_writer.record_tool_call
    started = time.monotonic()
    configured_deadline = started + float(config.wall_timeout_sec)
    try:
        deadline = min(
            configured_deadline,
            float(ctx.get("_automation_deadline_monotonic", configured_deadline)),
        )
    except (TypeError, ValueError):
        deadline = configured_deadline
    run_cancel = ctx.get("_cancel_event")
    if not isinstance(run_cancel, threading.Event):
        run_cancel = threading.Event()
    stop_dispatch = threading.Event()
    ctx["_cancel_event"] = run_cancel
    ctx["_automation_deadline_monotonic"] = deadline
    ctx["_run_workspace"] = str(root)
    if not isinstance(ctx.get("_automation_prompt_context"), Mapping):
        ctx["_automation_prompt_context"] = build_execution_context(
            run_context=(
                pkg.get("run_context")
                if isinstance(pkg.get("run_context"), Mapping)
                else {}
            )
        )
    # Parallel children must remain independently actionable.  The planner may
    # split discovery and evaluation into sibling assignments, so retain the
    # original task goal as read-only background for every isolated child.
    ctx["_automation_task_prompt"] = str(prompt)
    fanout = _automation_fanout_policy(config)
    completion_criteria = _compile_completion_criteria(task, pkg, prompt)
    required_dimensions = _compile_required_dimensions(task, pkg, prompt)
    output_contract = _compile_output_contract(task, pkg, prompt)
    final_report_instructions = _compile_report_instructions(task, pkg, prompt)
    usage = UsageAccumulator()
    budget = TokenBudget(
        config.token_budget_input,
        config.token_budget_output,
        final_input_reserve=FINAL_INPUT_RESERVE_TOKENS,
        final_output_reserve=FINAL_OUTPUT_RESERVE_TOKENS,
        fallback_input_reserve=FALLBACK_INPUT_RESERVE_TOKENS,
        fallback_output_reserve=FALLBACK_OUTPUT_RESERVE_TOKENS,
        cache_discount_percent=int(config.cache_discount_percent),
    )
    from .subagent_dispatch import bind_subagent_dispatch_state

    bind_subagent_dispatch_state(ctx, budget=budget, usage_ledger=usage)
    supplied_observations = ctx.get("_observation_sink")
    observations = (
        supplied_observations
        if isinstance(supplied_observations, ObservationAccumulator)
        else ObservationAccumulator()
    )
    ctx["_observation_sink"] = observations
    _require_run_fence(ctx)
    _update_parent_manifest(
        root,
        lambda manifest: _manifest_orchestration_init(
            manifest, config=config, deadline=deadline
        ),
    )
    ledger_path = root / "retrieval_ledger.json"
    if not ledger_path.exists():
        _require_run_fence(ctx)
        _atomic_write_json(
            ledger_path,
            {
                "schema_version": 1,
                "run_id": str(ctx.get("run_id") or ""),
                "created_at": _utc_now_text(),
                "updated_at": _utc_now_text(),
                "requests": {},
            },
        )
    existing_before_plan = collect_existing_child_results(root)
    screen_stage: dict[str, Any] | None = None
    finalization_task_goal = str(prompt)
    execution_profile = resolve_execution_profile(task, pkg)
    execution_kind = str(execution_profile.get("execution_kind") or "")
    task_definition = _screen_mapping(task.get("definition"))
    if screen_barrier_enabled(
        task_type=str(task.get("task_type") or ""),
        template_id=str(task_definition.get("template_id") or ""),
        execution_kind=execution_kind,
    ) and execution_kind in _SCREEN_EXECUTION_KINDS:
        prepared = await _prepare_screen_stage(
            task,
            pkg,
            root,
            ctx,
            execution_profile,
            deadline=deadline,
        )
        if prepared.get("terminal"):
            return dict(prepared["terminal"])
        snapshot = prepared["snapshot"]
        receipt = prepared["receipt"]
        snapshot_ref = str(prepared["snapshot_ref"])
        if not snapshot.candidates or snapshot.kind == "screen_only":
            try:
                return _screen_direct_result(
                    root,
                    snapshot=snapshot,
                    receipt=receipt,
                    snapshot_ref=snapshot_ref,
                    labels=prepared["labels"],
                )
            except Exception as exc:  # noqa: BLE001 - never open a broken barrier
                return _screen_terminal_result(
                    root,
                    terminal_kind="screen_unavailable",
                    error_code="screen_result_finalize_failed",
                    error=str(exc),
                    retryable=False,
                    snapshot_ref=snapshot_ref,
                )

        subject_type = str(execution_profile.get("subject_type") or "asset")
        requires_groups = subject_type in {"sector", "market"}
        if snapshot.kind == "screen_then_aggregate" and not requires_groups:
            return _screen_terminal_result(
                root,
                terminal_kind="unsupported",
                error_code="aggregate_group_binding_unavailable",
                error="screen_then_aggregate 当前只支持确定性 sector/market 分组",
                retryable=False,
                snapshot_ref=snapshot_ref,
            )
        if subject_type not in {"asset", "sector", "market"}:
            return _screen_terminal_result(
                root,
                terminal_kind="unsupported",
                error_code="screen_subject_type_unsupported",
                error=f"screen stage-2 不支持 subject_type={subject_type}",
                retryable=False,
                snapshot_ref=snapshot_ref,
            )
        group_binding: Mapping[str, Any] | None = None
        if requires_groups:
            try:
                group_binding = await resolve_sector_groups(
                    [item.subject_key for item in snapshot.candidates],
                    timeout=_screen_timeout(deadline),
                )
            except SectorGroupMappingError as exc:
                return _screen_terminal_result(
                    root,
                    terminal_kind="unsupported",
                    error_code=exc.code,
                    error=str(exc),
                    details={
                        "missing_symbols": list(exc.missing_symbols),
                        "ambiguous_symbols": list(exc.ambiguous_symbols),
                    },
                    retryable=False,
                    snapshot_ref=snapshot_ref,
                )
            except ScreenClientError as exc:
                return _screen_terminal_result(
                    root,
                    terminal_kind="unsupported",
                    error_code="sector_group_binding_unavailable",
                    error=str(exc),
                    details={"cause_code": exc.code, "url": exc.url},
                    retryable=False,
                    snapshot_ref=snapshot_ref,
                )
            except Exception as exc:  # noqa: BLE001 - sector mapping is fail-closed
                return _screen_terminal_result(
                    root,
                    terminal_kind="unsupported",
                    error_code="sector_group_binding_unavailable",
                    error=str(exc),
                    retryable=False,
                    snapshot_ref=snapshot_ref,
                )
        plan = _build_stage2_plan(
            snapshot=snapshot,
            snapshot_ref=snapshot_ref,
            profile=execution_profile,
            required_dimensions=required_dimensions,
            group_binding=group_binding,
        )
        assignments = list(plan["tasks"])
        bindings = _validate_stage2_assignments(
            assignments,
            snapshot=snapshot,
            snapshot_ref=snapshot_ref,
            profile=execution_profile,
            group_binding=group_binding,
        )
        ctx["_automation_candidate_bindings"] = bindings
        screen_summary = _screen_receipt_summary(snapshot, receipt, snapshot_ref)
        if prepared["labels"]:
            screen_summary["labels"] = list(prepared["labels"])
        authorized_symbols = set(
            next(iter(bindings.values())).get("symbols") or []
        )
        screen_summary["top_candidates"] = [
            item
            for item in screen_summary["top_candidates"]
            if item["subject_key"] in authorized_symbols
        ]
        screen_summary["authorized_symbols"] = sorted(authorized_symbols)
        ctx["_automation_screen_stage"] = screen_summary
        ctx["_automation_task_prompt"] = (
            "仅处理以下冻结候选快照，不得回到全市场或从原始措辞补充标的：\n"
            + json.dumps(screen_summary, ensure_ascii=False, default=_json_default)
        )
        ctx["_automation_prompt_context"] = enrich_execution_context(
            (
                ctx.get("_automation_prompt_context")
                if isinstance(ctx.get("_automation_prompt_context"), Mapping)
                else {}
            ),
            current_data={"screen_stage": screen_summary},
        )
        finalization_task_goal = ctx["_automation_task_prompt"]
        final_report_instructions.append(
            "报告必须披露筛选数据日期、扫描/命中/截断、部分失败及冻结快照引用；"
            "研究结论不得扩展到冻结候选之外。"
        )
        _require_run_fence(ctx)
        _write_orchestration_file(root, "plan.json", plan)

        def _stage2_ready(manifest: dict) -> None:
            state = manifest.setdefault("orchestration", {})
            state.update(
                {
                    "state": "stage_2_ready",
                    "stage_state": "stage_2_ready",
                    "stage": 2,
                    "depends_on": snapshot.snapshot_id,
                    "candidate_snapshot_ref": snapshot_ref,
                }
            )

        _update_parent_manifest(root, _stage2_ready)
        screen_stage = {
            "profile": execution_profile,
            "snapshot": snapshot,
            "snapshot_ref": snapshot_ref,
            "receipt": receipt,
            "group_binding": group_binding,
            "partial": _screen_receipt_partial(receipt),
            "labels": prepared["labels"],
        }
        # A newly enabled screen barrier must never recover or mix legacy
        # child results that predate this frozen stage-2 plan.
        existing_before_plan = []

    if screen_stage is None:
        wall_near_before_plan = should_graceful_stop(deadline, config)
        plan_prompt = (
            "你是自动化主 Agent 的规划阶段。不得调用任何工具。把任务拆为 1.."
            f"{fanout['child_count']} 个互不重叠的研究子任务，只输出 §5.2 plan JSON。"
            "所有子任务合计必须覆盖 task_contract.required_dimensions，不得用其他维度替换。\n\n"
            + json.dumps(
                {
                    "task_contract": {
                        "required_dimensions": required_dimensions,
                        "completion_criteria": completion_criteria,
                        "output_contract": output_contract,
                        "report_instructions": final_report_instructions,
                    }
                },
                ensure_ascii=False,
                default=_json_default,
            )
            + "\n\n【原始任务】\n"
            + str(prompt)
        )
        if wall_near_before_plan and existing_before_plan:
            plan = deterministic_plan(prompt, required_dimensions=required_dimensions)
            plan["plan_error"] = "共享墙钟已进入 graceful-stop 区间，跳过主 Agent 规划"
        else:
            try:
                plan_response = await _call_parent(
                    invoke,
                    plan_prompt,
                    stage="plan",
                    tools=AUTOMATION_PARENT_PLAN_TOOLS,
                    user_id=user_id,
                    context=ctx,
                    deadline=(
                        deadline
                        if wall_near_before_plan and not existing_before_plan
                        else max(started, deadline - float(config.final_reserve_sec))
                    ),
                    usage=usage,
                    budget=budget,
                )
                plan = validate_plan(
                    plan_response.get("answer"), child_count=fanout["child_count"]
                )
            except Exception as exc:  # noqa: BLE001 - deterministic fallback is required
                plan = deterministic_plan(prompt, required_dimensions=required_dimensions)
                plan["plan_error"] = str(exc)[:500]
        plan = _ensure_plan_covers_required_dimensions(plan, required_dimensions)
        _require_run_fence(ctx)
        _write_orchestration_file(root, "plan.json", plan)
        assignments = list(plan["tasks"])
    completed_scopes: set[str] = set()
    completed_gaps: set[str] = set()
    usable_results: list[dict] = []
    unresolved_gaps: list[dict] = []
    conflicts: list[dict] = []
    rounds: list[dict] = []
    settled_history: list[dict] = []
    previous_round_results: list[dict] = []
    previous_round_gaps: list[dict] = []
    final_action = "finalize_partial"
    final_reason = "编排未产生可用结果"
    run_semaphore = asyncio.Semaphore(fanout["concurrency"])
    execute_child = child_runner or run_child
    existing = (
        []
        if screen_stage is not None
        else existing_before_plan or collect_existing_child_results(root)
    )
    if should_graceful_stop(deadline, config) and existing:
        stop_dispatch.set()
        for round_value in sorted({int(item.get("round") or 1) for item in existing}):
            round_results = [
                item for item in existing if int(item.get("round") or 1) == round_value
            ]
            recovered_gate = deterministic_gate(
                round_results,
                ledger=ledger_path,
                round_no=round_value,
                run_root=root,
            )
            usable_results.extend(recovered_gate.get("usable_results") or [])
            unresolved_gaps.extend(recovered_gate.get("unresolved_gaps") or [])
            conflicts.extend(recovered_gate.get("conflicts") or [])
        final_action = "finalize_partial"
        final_reason = "共享墙钟将尽，已软停止并回收现有 result.json"
    else:
        for round_no in range(1, fanout["max_rounds"] + 1):
            if run_cancel.is_set():
                stop_dispatch.set()
                final_reason = "run cancellation requested"
                break
            if should_graceful_stop(deadline, config):
                stop_dispatch.set()
                final_action = "finalize_partial"
                final_reason = (
                    "执行超时：共享墙钟剩余不足 final reserve 与一次子任务下限"
                )
                break
            if budget.snapshot()["overrun"]:
                final_action = "finalize_partial"
                final_reason = "token 预算发生在途超额，停止派发新一轮"
                break
            filtered: list[dict] = []
            seen_scopes: set[str] = set()
            for assignment in assignments:
                scope = str(assignment.get("scope_hash") or task_scope_hash(assignment))
                target = set(assignment.get("target_gap_ids") or [])
                if scope in completed_scopes or scope in seen_scopes:
                    continue
                if round_no > 1 and (not target or target <= completed_gaps):
                    continue
                seen_scopes.add(scope)
                filtered.append(dict(assignment))
                if len(filtered) >= fanout["child_count"]:
                    break
            if not filtered:
                final_action = "finalize_partial"
                final_reason = "没有未完成且绑定 gap 的子任务"
                break
            if screen_stage is not None:
                round_bindings = _validate_stage2_assignments(
                    filtered,
                    snapshot=screen_stage["snapshot"],
                    snapshot_ref=screen_stage["snapshot_ref"],
                    profile=screen_stage["profile"],
                    group_binding=screen_stage["group_binding"],
                )
                current_bindings = ctx.get("_automation_candidate_bindings")
                current_bindings = (
                    dict(current_bindings)
                    if isinstance(current_bindings, Mapping)
                    else {}
                )
                current_bindings.update(round_bindings)
                ctx["_automation_candidate_bindings"] = current_bindings
            round_child_budget = budget.allocate_children(len(filtered))
            child_stop_events = [threading.Event() for _ in filtered]
            tasks = [
                asyncio.create_task(
                    execute_child(
                        assignment,
                        round_no,
                        index,
                        run_root=root,
                        run_id=ctx.get("run_id") or root.name,
                        user_id=user_id,
                        context=ctx,
                        config=config,
                        invoke=invoke,
                        run_semaphore=run_semaphore,
                        run_cancel_event=run_cancel,
                        stop_event=child_stop_events[index - 1],
                        usage=usage,
                        observations=observations,
                        budget=budget,
                        child_budget=round_child_budget,
                    )
                )
                for index, assignment in enumerate(filtered, 1)
            ]
            settle_deadline = max(
                time.monotonic(), deadline - float(config.final_reserve_sec)
            )
            timeout = max(0.0, settle_deadline - time.monotonic())
            _done, pending = await asyncio.wait(tasks, timeout=timeout)
            if pending:
                stop_dispatch.set()
                for event in child_stop_events:
                    event.set()
                drain = min(2.0, max(0.0, deadline - time.monotonic()))
                if drain:
                    await asyncio.wait(pending, timeout=drain)
                for pending_task in pending:
                    if not pending_task.done():
                        pending_task.cancel()
            raw_items = await asyncio.gather(*tasks, return_exceptions=True)
            _require_run_fence(ctx)
            settled: list[dict] = []
            for index, (assignment, item) in enumerate(zip(filtered, raw_items), 1):
                if isinstance(item, Mapping):
                    settled.append(dict(item))
                    continue
                child_root = create_child_workspace(root, round_no, index, assignment)
                status = (
                    "cancelled"
                    if isinstance(item, asyncio.CancelledError)
                    else "failed"
                )
                normalized = _normalize_child_payload(
                    None,
                    assignment,
                    run_id=ctx.get("run_id") or root.name,
                    round_no=round_no,
                    child_id=f"child_{index:02d}",
                    child_root=child_root,
                    dispatched_at=time.monotonic(),
                    status_override=status,
                    error=str(item),
                )
                settled.append(_write_child_result(child_root, normalized))
            settled_history.extend(settled)
            raw_data_policy = (
                pkg.get("data_plan")
                if isinstance(pkg.get("data_plan"), Mapping)
                else {}
            )
            gate = deterministic_gate(
                settled,
                ledger=ledger_path,
                task_policy={
                    **dict(raw_data_policy),
                    "_validation_contract": validation_contract,
                },
                prior_completed_scopes=completed_scopes,
                prior_completed_gaps=completed_gaps,
                round_no=round_no,
                run_root=root,
            )
            progress = assess_round_progress(
                previous_round_results,
                settled,
                previous_round_gaps,
                list(gate.get("unresolved_gaps") or []),
                stall_similarity=float(
                    _runtime_config_value(config, "stall_similarity", 0.9)
                ),
            )
            gate["progress"] = progress
            no_retryable_gate_gap = not bool(gate.get("pass")) and not any(
                bool(item.get("retryable"))
                for item in gate.get("unresolved_gaps") or []
                if isinstance(item, Mapping)
            )
            early_finalize = bool(progress.get("should_finalize_partial")) or (
                no_retryable_gate_gap
            )
            early_finalize_reason = str(progress.get("reason") or "").strip()
            if no_retryable_gate_gap:
                early_finalize_reason = (
                    "deterministic gate 未发现可重试缺口，直接保留现有材料并部分完成"
                )
            if early_finalize:
                gate["recommended_action"] = "finalize_partial"
            gate_disk = {
                key: value for key, value in gate.items() if key != "usable_results"
            }
            _require_run_fence(ctx)
            _write_orchestration_file(
                root, f"round_{round_no:02d}_gate.json", gate_disk
            )
            if not early_finalize:
                usable_results.extend(gate["usable_results"])
            completed_scopes.update(gate.get("completed_scope_hashes") or [])
            completed_gaps.update(gate.get("completed_gap_ids") or [])
            unresolved_gaps = list(gate.get("unresolved_gaps") or [])
            conflicts = list(gate.get("conflicts") or [])
            ctx["_automation_prompt_context"] = enrich_execution_context(
                (
                    ctx.get("_automation_prompt_context")
                    if isinstance(ctx.get("_automation_prompt_context"), Mapping)
                    else {}
                ),
                current_data=(
                    usable_results
                    if not early_finalize
                    else [*usable_results, *(gate.get("usable_results") or [])]
                ),
                remaining_gaps=unresolved_gaps,
            )
            verdict_prompt = (
                "你是自动化主 Agent 的评估阶段。只能依据 deterministic gate，不能新增 gap。"
                "只输出 §5.3 verdict JSON；retry_tasks 每项必须引用 gate 中 retryable gap_id。\n\n"
                + json.dumps(gate_disk, ensure_ascii=False, default=_json_default)
            )
            if early_finalize:
                verdict = {
                    "schema_version": 1,
                    "round": round_no,
                    "action": "finalize_partial",
                    "reason": early_finalize_reason or "轮次无实质进展",
                    "accepted_child_ids": _string_list(
                        gate.get("valid_child_ids"), limit=256
                    ),
                    "completed_subtask_ids": [],
                    "unresolved_gaps": list(gate.get("unresolved_gaps") or []),
                    "retry_tasks": [],
                    "report_instructions": _compile_gate_report_instructions(gate),
                    "confidence": 1.0,
                }
            elif budget.snapshot()["overrun"]:
                verdict_raw: Any = {
                    "schema_version": 0,
                    "error": "token 预算发生在途超额，使用 deterministic verdict",
                }
            else:
                try:
                    verdict_response = await _call_parent(
                        invoke,
                        verdict_prompt,
                        stage="verdict",
                        tools=AUTOMATION_PARENT_RESULT_TOOLS,
                        user_id=user_id,
                        context=ctx,
                        deadline=max(
                            time.monotonic(), deadline - float(config.final_reserve_sec)
                        ),
                        usage=usage,
                        round_no=round_no,
                        budget=budget,
                    )
                    verdict_raw = verdict_response.get("answer")
                except Exception as exc:  # noqa: BLE001 - gate remains authoritative
                    verdict_raw = {"schema_version": 0, "error": str(exc)}
            if not early_finalize:
                verdict = constrain_verdict(
                    verdict_raw,
                    gate,
                    round_no=round_no,
                    max_rounds=fanout["max_rounds"],
                    completed_scopes=completed_scopes,
                    completed_gaps=completed_gaps,
                    child_count=fanout["child_count"],
                )
            for instruction in _string_list(
                verdict.get("report_instructions"), limit=32
            ):
                if instruction not in final_report_instructions:
                    final_report_instructions.append(instruction)
            _require_run_fence(ctx)
            _write_orchestration_file(
                root, f"round_{round_no:02d}_verdict.json", verdict
            )
            previous_round_results = list(settled)
            previous_round_gaps = list(gate.get("unresolved_gaps") or [])
            rounds.append(
                {
                    "round": round_no,
                    "tasks": [
                        {
                            "subtask_id": item.get("subtask_id"),
                            "child_id": f"child_{index:02d}",
                            "scope_hash": item.get("scope_hash"),
                            "status": settled[index - 1].get("status"),
                            "result_path": f"children/round_{round_no:02d}/child_{index:02d}/derived/result.json",
                        }
                        for index, item in enumerate(filtered, 1)
                    ],
                    "terminal_counts": gate["terminal_counts"],
                    "gate_path": f"derived/orchestration/round_{round_no:02d}_gate.json",
                    "verdict_path": f"derived/orchestration/round_{round_no:02d}_verdict.json",
                }
            )

            def _round_settled(
                manifest: dict,
                settled_round: int = round_no,
                settled_gaps: tuple[dict, ...] = tuple(unresolved_gaps),
            ) -> None:
                state = manifest.setdefault("orchestration", {})
                state.update(
                    {
                        "state": "round_settled",
                        "current_round": settled_round,
                        "rounds": list(rounds),
                        "completed_scope_hashes": sorted(completed_scopes),
                        "completed_gap_ids": sorted(completed_gaps),
                        "unresolved_gap_ids": [
                            item.get("gap_id") for item in settled_gaps
                        ],
                        "usage_actual": usage.snapshot()["total"],
                        "usage_by_model": usage.snapshot()["by_model"],
                    }
                )

            _require_run_fence(ctx)
            _update_parent_manifest(root, _round_settled)
            action = verdict["action"]
            final_action = action
            final_reason = verdict.get("reason") or action
            if action == "retry":
                retry_assignments = _enrich_retry_assignments(
                    list(verdict.get("retry_tasks") or []),
                    settled_history,
                    run_root=root,
                )
                if screen_stage is not None:
                    assignments = [
                        _stage2_assignment(
                            item,
                            round_no=round_no + 1,
                            index=index,
                            snapshot=screen_stage["snapshot"],
                            snapshot_ref=screen_stage["snapshot_ref"],
                            profile=screen_stage["profile"],
                            group_binding=screen_stage["group_binding"],
                        )
                        for index, item in enumerate(retry_assignments, 1)
                    ]
                else:
                    assignments = retry_assignments
                continue
            if action in {"accept", "finalize_partial", "fail"}:
                break
    if not usable_results:
        existing = (
            list(settled_history)
            if screen_stage is not None
            else collect_existing_child_results(root)
        )
        for round_value in sorted({int(item.get("round") or 1) for item in existing}):
            round_results = [
                item for item in existing if int(item.get("round") or 1) == round_value
            ]
            recovered_gate = deterministic_gate(
                round_results,
                ledger=ledger_path,
                round_no=round_value,
                run_root=root,
            )
            usable_results.extend(recovered_gate.get("usable_results") or [])
            unresolved_gaps.extend(recovered_gate.get("unresolved_gaps") or [])
            conflicts.extend(recovered_gate.get("conflicts") or [])
    # An explicit run cancellation remains a master terminal condition. Child
    # failure/empty output is not: after all rounds it falls through to the
    # deterministic partial-report finalizer, even with zero accepted facts.
    if not usable_results and run_cancel.is_set():
        usage_snapshot = usage.snapshot()
        observation = observations.snapshot()
        observation.pop("usage", None)
        _require_run_fence(ctx)
        _write_orchestration_file(
            root,
            "finalization.json",
            {
                "schema_version": 1,
                "action": "fail",
                "method": "none",
                "warning": "",
                "errors": [final_reason],
                "unresolved_gaps": unresolved_gaps,
                "conflicts": conflicts,
                "usage": usage_snapshot,
                "budget": budget.snapshot(),
            },
        )

        def _fail_manifest(manifest: dict) -> None:
            state = manifest.setdefault("orchestration", {})
            state.update(
                {
                    "state": "failed",
                    "current_round": len(rounds),
                    "rounds": rounds,
                    "completed_scope_hashes": sorted(completed_scopes),
                    "completed_gap_ids": sorted(completed_gaps),
                    "unresolved_gap_ids": [
                        item.get("gap_id") for item in unresolved_gaps
                    ],
                    "usage_actual": usage_snapshot["total"],
                    "usage_by_model": usage_snapshot["by_model"],
                    "final_action": "fail",
                    "finalization_path": "derived/orchestration/finalization.json",
                    "cancel": {
                        "requested": bool(
                            run_cancel.is_set() or stop_dispatch.is_set()
                        ),
                        "reason": final_reason,
                        "requested_at": _utc_now_text(),
                    },
                }
            )

        _require_run_fence(ctx)
        _update_parent_manifest(root, _fail_manifest)
        return {
            "ok": False,
            "answer": "",
            "error": final_reason,
            "model": "configured-default",
            "usage": usage_snapshot["total"],
            "usage_by_model": usage_snapshot["by_model"],
            "usage_breakdown": usage_snapshot,
            **observation,
            "warning": "",
            "final_action": "fail",
            "orchestration": {
                "rounds": rounds,
                "subagent_runs": _automation_subagent_runs(settled_history, ctx, root),
                "unresolved_gaps": unresolved_gaps,
                "conflicts": conflicts,
            },
        }
    if not usable_results:
        final_action = "finalize_partial"
        final_reason = (
            f"{final_reason}；所有 child 均无可用结构化材料，"
            "已用尽可用编排轮次并如实生成缺口报告"
        )
    if final_action == "retry":
        final_action = "finalize_partial"
        final_reason = "补缺轮次已耗尽"
    finalized = await force_finalize(
        usable_results=usable_results,
        unresolved_gaps=unresolved_gaps,
        conflicts=conflicts,
        invoke=invoke,
        user_id=user_id,
        context=ctx,
        deadline_monotonic=deadline,
        usage=usage,
        reason=final_reason,
        original_task_goal=finalization_task_goal,
        completion_criteria=completion_criteria,
        required_dimensions=required_dimensions,
        report_instructions=final_report_instructions,
        output_contract=output_contract,
        budget=budget,
    )
    report = str(finalized.get("report") or "")
    if screen_stage is not None:
        disclosure = _screen_receipt_markdown(
            screen_stage["snapshot"],
            screen_stage["receipt"],
            screen_stage["snapshot_ref"],
            include_candidates=False,
            labels=screen_stage["labels"],
        )
        if "## 筛选阶段回执" not in report:
            report = (
                report.rstrip()
                + "\n\n"
                + disclosure
                if report.strip()
                else "# 候选分析结果\n\n阶段二未生成完整分析正文。\n\n" + disclosure
            )
        elif screen_stage["labels"] and not all(
            label in report for label in screen_stage["labels"]
        ):
            report = report.rstrip() + "\n\n- 输出标签：" + _markdown_cell(
                "、".join(screen_stage["labels"])
            )
        if screen_stage["partial"]:
            final_action = "finalize_partial"
            if final_reason in {"accept", "编排未产生可用结果"}:
                final_reason = "筛选阶段存在部分失败"
    from .subagent_dispatch import subagent_dispatch_snapshot

    specialist_dispatch = subagent_dispatch_snapshot(ctx)
    _merge_specialist_unresolved_gaps(unresolved_gaps, specialist_dispatch)
    if specialist_dispatch.get("partial"):
        final_action = "finalize_partial"
        if final_reason in {"accept", "编排未产生可用结果"}:
            final_reason = "专职子代理存在未完成证据缺口"
    freshness = assess_news_report_freshness(
        report,
        run_context=(
            pkg.get("run_context") if isinstance(pkg.get("run_context"), Mapping) else {}
        ),
        task_context={
            "name": task.get("name"),
            "description": task.get("description"),
            "task_type": task.get("task_type"),
            "required_dimensions": required_dimensions,
            "completion_criteria": completion_criteria,
            "data_requirements": pkg.get("data_requirements"),
        },
    )
    if freshness.get("requires_partial"):
        report = apply_news_freshness_notice(report, freshness)
        final_action = "finalize_partial"
        if not any(
            str(item.get("gap_id") or "") == "news:freshness"
            for item in unresolved_gaps
            if isinstance(item, Mapping)
        ):
            unresolved_gaps.append(
                {
                    "gap_id": "news:freshness",
                    "dimension": "运行日当日新闻",
                    "description": freshness.get("warning"),
                    "severity": "non_blocking",
                    "retryable": True,
                }
            )
    try:
        quality = _record_advisory_report_quality(
            root=root,
            report=report,
            task_goal=str(prompt),
            required_dimensions=required_dimensions,
            output_contract=output_contract,
            usable_results=usable_results,
            unresolved_gaps=unresolved_gaps,
            finalization_method=finalized.get("method"),
            quality_config=config,
        )
    except Exception:  # final safeguard: quality must not affect orchestration
        logger.exception("advisory report quality boundary failed")
        quality = failed_quality_result(
            task_goal=str(prompt),
            unresolved_gaps=unresolved_gaps,
            finalization_method=finalized.get("method"),
        )
        quality["evaluation_context"] = "full"
    usage_snapshot = usage.snapshot()
    observation = observations.snapshot()
    observation.pop("usage", None)
    partial = (
        final_action != "accept"
        or bool(unresolved_gaps or conflicts)
        or bool(screen_stage is not None and screen_stage["partial"])
    )
    warning = ""
    if partial:
        gap_ids = [
            str(item.get("gap_id")) for item in unresolved_gaps if item.get("gap_id")
        ]
        warning = "数据缺口：" + (", ".join(gap_ids) if gap_ids else final_reason)
        final_action = "finalize_partial"
    freshness_warning = str(freshness.get("warning") or "").strip()
    if freshness_warning:
        warning = f"{warning}；{freshness_warning}" if warning else freshness_warning
    _require_run_fence(ctx)
    _write_orchestration_file(
        root,
        "finalization.json",
        {
            "schema_version": 1,
            "action": final_action,
            "method": finalized.get("method"),
            "supplement_tools": finalized.get("supplement_tools") or [],
            "warning": warning,
            "errors": finalized.get("errors") or [],
            "unresolved_gaps": unresolved_gaps,
            "conflicts": conflicts,
            "usage": usage_snapshot,
            "budget": budget.snapshot(),
            "quality": quality,
            "freshness": freshness,
            "specialist_dispatch": specialist_dispatch,
        },
    )

    def _finish_manifest(manifest: dict) -> None:
        state = manifest.setdefault("orchestration", {})
        state.update(
            {
                "state": "completed" if report else "failed",
                "current_round": len(rounds),
                "rounds": rounds,
                "completed_scope_hashes": sorted(completed_scopes),
                "completed_gap_ids": sorted(completed_gaps),
                "unresolved_gap_ids": [item.get("gap_id") for item in unresolved_gaps],
                "usage_actual": usage_snapshot["total"],
                "usage_by_model": usage_snapshot["by_model"],
                "final_action": final_action if report else "fail",
                "finalization_path": "derived/orchestration/finalization.json",
                "cancel": {
                    "requested": bool(run_cancel.is_set() or stop_dispatch.is_set()),
                    "reason": final_reason
                    if run_cancel.is_set() or stop_dispatch.is_set()
                    else None,
                    "requested_at": _utc_now_text()
                    if run_cancel.is_set() or stop_dispatch.is_set()
                    else None,
                },
            }
        )
        final = manifest.get("final")
        final = dict(final) if isinstance(final, dict) else {}
        final["quality"] = quality
        manifest["final"] = final

    _require_run_fence(ctx)
    _update_parent_manifest(root, _finish_manifest)
    return {
        "ok": bool(report),
        "answer": report,
        "error": "" if report else "强制最终化未产生合法报告",
        "model": next(iter(usage_snapshot["by_model"]), "configured-default"),
        "usage": usage_snapshot["total"],
        "usage_by_model": usage_snapshot["by_model"],
        "usage_breakdown": usage_snapshot,
        **observation,
        "warning": warning,
        "final_action": final_action if report else "fail",
        "report_quality": quality,
        "freshness": freshness,
        "orchestration": {
            "rounds": rounds,
            "subagent_runs": [
                *_automation_subagent_runs(settled_history, ctx, root),
                *list(specialist_dispatch.get("subagent_runs") or []),
            ],
            "unresolved_gaps": unresolved_gaps,
            "conflicts": conflicts,
            "specialist_dispatch": specialist_dispatch,
            "finalization_method": finalized.get("method"),
            "finalization_supplement_tools": finalized.get("supplement_tools") or [],
            "freshness": freshness,
            **(
                {
                    "screen_stage": _screen_receipt_summary(
                        screen_stage["snapshot"],
                        screen_stage["receipt"],
                        screen_stage["snapshot_ref"],
                    )
                }
                if screen_stage is not None
                else {}
            ),
        },
    }


def run_orchestrated_agent_phase(
    task: Mapping[str, Any],
    pkg: Mapping[str, Any],
    run_root: str | Path,
    prompt: str,
    user_id: int,
    context: Mapping[str, Any],
    *,
    config: Any | None = None,
    invoke: Callable[..., Any] | None = None,
) -> dict:
    """Synchronous facade using automation_runner's cancellable daemon worker."""
    if config is None:
        from .automation_config import get_automation_config

        config = get_automation_config()
    ctx = context if isinstance(context, dict) else dict(context or {})
    run_identity = AgentRunIdentity.create(
        run_id=ctx.get("run_id") or Path(run_root).name,
        trace_id=f"trace-automation-{ctx.get('run_id') or Path(run_root).name}",
        parent_run_id=ctx.get("task_id"),
        surface=AgentSurface.AUTOMATION,
        mode=AgentExecutionMode.ORCHESTRATED,
        role="automation_parent",
        backend=str(getattr(config, "default_model_alias", "") or "auto"),
    )
    bind_agent_run_context(ctx, run_identity)
    timeout = max(0.001, float(config.wall_timeout_sec))
    try:
        deadline = float(ctx.get("_automation_deadline_monotonic"))
        timeout = max(0.001, min(timeout, deadline - time.monotonic()))
    except (TypeError, ValueError):
        pass
    from .automation_runner import _run_async_sync_with_timeout

    result = _run_async_sync_with_timeout(
        lambda async_context: orchestrate_async(
            task,
            pkg,
            run_root,
            prompt,
            user_id,
            async_context,
            config=config,
            invoke=invoke,
        ),
        context=ctx,
        timeout_sec=timeout,
        role_key="orchestrator",
    )
    if isinstance(result, dict):
        partial = str(result.get("final_action") or "") == "finalize_partial"
        status = (
            "completed"
            if result.get("ok") and not partial
            else ("partial" if result.get("ok") else "failed")
        )
        result.setdefault("agent_run", {**run_identity.as_dict(), "status": status})
    return result
