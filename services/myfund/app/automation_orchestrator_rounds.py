"""Round progress, verdict, retry, and graceful-stop decisions."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .automation_orchestrator_contracts import (
    _compile_gate_report_instructions,
    _json_default,
    _json_object,
    _mapping_list,
    _normalize_assignment,
    _safe_int,
)
from .automation_orchestrator_evidence import (
    _gap_id,
    _read_json,
    _safe_relative,
)
from .facade_compat import resolve_facade_dependency
from .orchestration_core import TERMINAL_CHILD_STATUSES, VERDICT_ACTIONS
from .orchestration_core import (
    normalize_string_list as _string_list,
)

logger = logging.getLogger(__name__.removesuffix("_rounds"))

ROUND_CONCLUSION_SIMILARITY_THRESHOLD = 0.9


def _round_evidence_signatures(results: Sequence[Mapping[str, Any]]) -> set[str]:
    signatures: set[str] = set()
    ignored = {
        "id",
        "evidence_path",
        "evidence_locator",
        "source_type",
        "confidence",
    }
    for result in results:
        if not isinstance(result, Mapping):
            continue
        for field in ("facts", "calculations"):
            for item in result.get(field) or []:
                if not isinstance(item, Mapping):
                    continue
                stable = {key: value for key, value in item.items() if key not in ignored}
                signatures.add(
                    json.dumps(
                        stable,
                        ensure_ascii=False,
                        sort_keys=True,
                        default=_json_default,
                    )
                )
    return signatures


def _round_gap_signatures(gaps: Sequence[Mapping[str, Any]]) -> set[str]:
    signatures: set[str] = set()
    for gap in gaps:
        if not isinstance(gap, Mapping):
            continue
        dimension = str(gap.get("dimension") or "").strip().lower()
        description = re.sub(
            r"\s+", " ", str(gap.get("description") or "").strip().lower()
        )
        description = re.sub(r"第\s*\d+\s*轮", "第 n 轮", description)
        stable = {
            "dimension": dimension,
            "identity": dimension or str(gap.get("gap_id") or "").strip(),
            "description": description if dimension else "",
            "severity": str(gap.get("severity") or "").strip().lower(),
            "retryable": bool(gap.get("retryable")),
            "required": bool(gap.get("required")),
        }
        signatures.add(json.dumps(stable, ensure_ascii=False, sort_keys=True))
    return signatures


def _round_summary(results: Sequence[Mapping[str, Any]]) -> str:
    values = [
        re.sub(r"\s+", " ", str(item.get("summary") or "").strip().lower())
        for item in results
        if isinstance(item, Mapping) and str(item.get("summary") or "").strip()
    ]
    return "\n".join(sorted(values))


def assess_round_progress(
    previous_results: Sequence[Mapping[str, Any]],
    current_results: Sequence[Mapping[str, Any]],
    previous_gaps: Sequence[Mapping[str, Any]],
    current_gaps: Sequence[Mapping[str, Any]],
    *,
    stall_similarity: float = ROUND_CONCLUSION_SIMILARITY_THRESHOLD,
) -> dict[str, Any]:
    """Detect a second consecutive round that adds no substantive information."""
    previous_evidence = _round_evidence_signatures(previous_results)
    current_evidence = _round_evidence_signatures(current_results)
    previous_gap_set = _round_gap_signatures(previous_gaps)
    current_gap_set = _round_gap_signatures(current_gaps)
    new_evidence = current_evidence - previous_evidence
    new_gaps = current_gap_set - previous_gap_set
    previous_summary = _round_summary(previous_results)
    current_summary = _round_summary(current_results)
    similarity = (
        SequenceMatcher(None, previous_summary, current_summary).ratio()
        if previous_summary and current_summary
        else 0.0
    )
    all_non_blocking = bool(current_gaps) and all(
        str(item.get("severity") or "").strip().lower() == "non_blocking"
        and not bool(item.get("required"))
        for item in current_gaps
        if isinstance(item, Mapping)
    )
    comparable = bool(previous_results)
    no_new_information = comparable and not new_evidence and not new_gaps
    similarity_threshold = min(1.0, max(0.0, float(stall_similarity)))
    repeated_conclusion = (
        comparable and similarity >= similarity_threshold and no_new_information
    )
    should_finalize = no_new_information and (all_non_blocking or repeated_conclusion)
    reason = ""
    if should_finalize and all_non_blocking:
        reason = "本轮无新证据或新缺口，剩余缺口均为 non_blocking"
    elif should_finalize:
        reason = (
            "连续两轮 child 结论实质相同且无新增证据"
            f"（相似度 {similarity:.3f}）"
        )
    return {
        "new_evidence_count": len(new_evidence),
        "new_gap_count": len(new_gaps),
        "conclusion_similarity": round(similarity, 4),
        "similarity_threshold": similarity_threshold,
        "all_remaining_gaps_non_blocking": all_non_blocking,
        "no_new_information": no_new_information,
        "should_finalize_partial": should_finalize,
        "reason": reason,
    }


def _constrain_verdict_impl(
    raw: Any,
    gate: Mapping[str, Any],
    *,
    round_no: int,
    max_rounds: int,
    completed_scopes: set[str],
    completed_gaps: set[str],
    child_count: int,
) -> dict:
    """Validate a parent suggestion and bind every retry to a gate gap id."""
    parsed = _json_object(raw)
    fallback = str(gate.get("recommended_action") or "fail")
    gaps = {
        str(item.get("gap_id")): item
        for item in _mapping_list(gate.get("unresolved_gaps"), limit=256)
        if isinstance(item, Mapping) and item.get("gap_id")
    }
    retryable_gaps_pending = any(
        bool(item.get("retryable")) for item in gaps.values()
    )
    # Child failure, empty data, and child/gate contract mismatch are research
    # outcomes, not master-engine failures. They must consume every available
    # orchestration round only while a concrete retryable gap remains, then
    # finalize an honest partial report.
    if fallback == "fail":
        fallback = (
            "retry"
            if retryable_gaps_pending and round_no < max_rounds
            else "finalize_partial"
        )
    if round_no >= max_rounds and fallback == "retry":
        fallback = "finalize_partial"
    required_gaps_pending = any(bool(item.get("required")) for item in gaps.values())
    if required_gaps_pending and retryable_gaps_pending and round_no < max_rounds:
        fallback = "retry"
    elif not gate.get("pass") and not retryable_gaps_pending:
        fallback = "finalize_partial"

    def _deterministic_retry_tasks() -> list[dict]:
        tasks: list[dict] = []
        for index, (gap_id, gap) in enumerate(gaps.items(), 1):
            if gap_id in completed_gaps or not bool(gap.get("retryable")):
                continue
            task = _normalize_assignment(
                {
                    "objective": str(gap.get("description") or f"补齐 {gap_id}"),
                    "required_dimensions": [
                        str(gap.get("dimension") or "gap_evidence")
                    ],
                    "target_gap_ids": [gap_id],
                },
                round_no + 1,
                index,
            )
            if task["scope_hash"] not in completed_scopes:
                tasks.append(task)
            if len(tasks) >= min(4, int(child_count)):
                break
        if not tasks and retryable_gaps_pending and round_no < max_rounds:
            synthetic_gap = _gap_id(round_no, "unusable_child_material")
            tasks.append(
                _normalize_assignment(
                    {
                        "objective": (
                            "上一轮没有形成可用结构化材料；更换取证策略并在取得任意"
                            "证据后立即按 §5.1 输出 partial/success JSON"
                        ),
                        "required_dimensions": ["recover_usable_material"],
                        "target_gap_ids": [synthetic_gap],
                    },
                    round_no + 1,
                    1,
                )
            )
        return tasks

    if not isinstance(parsed, dict) or parsed.get("schema_version") != 1:
        fallback_tasks = _deterministic_retry_tasks() if fallback == "retry" else []
        if fallback == "retry" and not fallback_tasks:
            fallback = "finalize_partial"
        exposed_reason = (
            str(parsed.get("error") or parsed.get("reason") or "").strip()
            if isinstance(parsed, dict)
            else ""
        )
        return {
            "schema_version": 1,
            "round": round_no,
            "action": fallback,
            "reason": exposed_reason[:1000]
            or "invalid parent verdict; deterministic fallback",
            "accepted_child_ids": _string_list(gate.get("valid_child_ids"), limit=256),
            "completed_subtask_ids": [],
            "unresolved_gaps": list(gate.get("unresolved_gaps") or []),
            "retry_tasks": fallback_tasks,
            "report_instructions": _compile_gate_report_instructions(gate),
            "confidence": 0.0,
        }
    action = str(parsed.get("action") or "")
    if action not in VERDICT_ACTIONS:
        action = fallback
    # 没有任何 usable child 时，deterministic gate 标出的可重试运行故障
    # 不允许被 parent verdict 提前降为 fail；至少消耗一次剩余编排轮次。
    if fallback == "retry" and round_no < max_rounds and action != "retry":
        action = "retry"
    if required_gaps_pending and retryable_gaps_pending and round_no < max_rounds:
        action = "retry"
    elif not gate.get("pass") and not retryable_gaps_pending:
        action = "finalize_partial"
    if action == "accept" and not gate.get("pass"):
        action = fallback
    if action == "fail":
        action = (
            "retry"
            if retryable_gaps_pending and round_no < max_rounds
            else "finalize_partial"
        )
    status_sync_only = {
        str(item.get("code"))
        for item in (gate.get("warnings") or [])
        if isinstance(item, Mapping)
    } <= {"success_contract_mismatch"}
    if (
        action == "finalize_partial"
        and gate.get("pass")
        and not gate.get("unresolved_gaps")
        and (not gate.get("warnings") or status_sync_only)
        and not gate.get("conflicts")
    ):
        action = "accept"
    retry_tasks: list[dict] = []
    if action == "retry" and round_no < max_rounds:
        for index, raw_task in enumerate(
            _mapping_list(parsed.get("retry_tasks"), limit=4), 1
        ):
            target = [
                item
                for item in _string_list(raw_task.get("target_gap_ids"), limit=16)
                if item in gaps
                and item not in completed_gaps
                and bool(gaps[item].get("retryable"))
            ]
            if not target:
                continue
            candidate = dict(raw_task)
            candidate["target_gap_ids"] = list(dict.fromkeys(target))
            task = _normalize_assignment(candidate, round_no + 1, index)
            if task["scope_hash"] in completed_scopes:
                continue
            retry_tasks.append(task)
            if len(retry_tasks) >= min(4, int(child_count)):
                break
        if not retry_tasks:
            retry_tasks = _deterministic_retry_tasks()
            if not retry_tasks:
                action = "finalize_partial"
    elif action == "retry":
        action = "finalize_partial"
    # report_instructions is model-authored prose. Never forward it directly;
    # compile the report requirements from deterministic gate state instead.
    report_instructions = _compile_gate_report_instructions(gate)
    return {
        "schema_version": 1,
        "round": int(round_no),
        "action": action,
        "reason": str(parsed.get("reason") or "")[:1000],
        "accepted_child_ids": [
            item
            for item in _string_list(parsed.get("accepted_child_ids"), limit=256)
            if item in set(_string_list(gate.get("valid_child_ids"), limit=256))
        ],
        "completed_subtask_ids": _string_list(
            parsed.get("completed_subtask_ids"), limit=256
        ),
        "unresolved_gaps": list(
            _mapping_list(gate.get("unresolved_gaps"), limit=256)
        ),
        "retry_tasks": retry_tasks,
        "report_instructions": report_instructions,
        "confidence": parsed.get("confidence"),
    }


_ORIGINAL_CONSTRAIN_VERDICT_IMPL = _constrain_verdict_impl


def constrain_verdict(
    raw: Any,
    gate: Mapping[str, Any],
    *,
    round_no: int,
    max_rounds: int,
    completed_scopes: set[str],
    completed_gaps: set[str],
    child_count: int,
) -> dict:
    """Constrain an untrusted verdict, with a total deterministic fallback."""
    safe_gate = dict(gate) if isinstance(gate, Mapping) else {}
    safe_gate["unresolved_gaps"] = list(
        _mapping_list(safe_gate.get("unresolved_gaps"), limit=256)
    )
    safe_gate["valid_child_ids"] = _string_list(
        safe_gate.get("valid_child_ids"), limit=256
    )
    safe_gate["warnings"] = list(
        _mapping_list(safe_gate.get("warnings"), limit=256)
    )
    safe_gate["conflicts"] = list(
        _mapping_list(safe_gate.get("conflicts"), limit=256)
    )
    if safe_gate.get("recommended_action") not in VERDICT_ACTIONS:
        safe_gate["recommended_action"] = "fail"
    safe_round = max(1, _safe_int(round_no, 1))
    safe_max_rounds = max(safe_round, _safe_int(max_rounds, safe_round))
    safe_child_count = max(1, min(4, _safe_int(child_count, 1)))
    scope_values = (
        list(completed_scopes)
        if isinstance(completed_scopes, (set, frozenset, list, tuple))
        else []
    )
    gap_values = (
        list(completed_gaps)
        if isinstance(completed_gaps, (set, frozenset, list, tuple))
        else []
    )
    safe_scopes = set(_string_list(scope_values, limit=4096))
    safe_gaps = set(_string_list(gap_values, limit=4096))
    verdict_impl = resolve_facade_dependency(
        f"{__package__}.automation_orchestrator",
        "_constrain_verdict_impl",
        _constrain_verdict_impl,
        _ORIGINAL_CONSTRAIN_VERDICT_IMPL,
    )
    try:
        return verdict_impl(
            raw,
            safe_gate,
            round_no=safe_round,
            max_rounds=safe_max_rounds,
            completed_scopes=safe_scopes,
            completed_gaps=safe_gaps,
            child_count=safe_child_count,
        )
    except Exception as exc:  # noqa: BLE001 - parent output must never break the run
        logger.exception("parent verdict fail-safe activated round=%s", safe_round)
        try:
            return verdict_impl(
                {
                    "schema_version": 0,
                    "error": f"verdict contract error: {type(exc).__name__}",
                },
                safe_gate,
                round_no=safe_round,
                max_rounds=safe_max_rounds,
                completed_scopes=safe_scopes,
                completed_gaps=safe_gaps,
                child_count=safe_child_count,
            )
        except Exception:  # pragma: no cover - static last line of defense
            action = "retry" if safe_round < safe_max_rounds else "finalize_partial"
            return {
                "schema_version": 1,
                "round": safe_round,
                "action": action,
                "reason": "invalid parent verdict; deterministic fallback",
                "accepted_child_ids": safe_gate["valid_child_ids"],
                "completed_subtask_ids": [],
                "unresolved_gaps": safe_gate["unresolved_gaps"],
                "retry_tasks": [],
                "report_instructions": _compile_gate_report_instructions(safe_gate),
                "confidence": 0.0,
            }


def _enrich_retry_assignments(
    assignments: Sequence[Mapping[str, Any]],
    settled_history: Sequence[Mapping[str, Any]],
    *,
    run_root: str | Path,
) -> list[dict[str, Any]]:
    """Attach prior failures and checkpoint evidence to the next round."""
    root = Path(run_root).resolve()
    attempts: list[dict[str, Any]] = []
    for result in settled_history:
        child_root_value = str(result.get("_child_root") or "")
        if not child_root_value:
            continue
        child_root = Path(child_root_value).resolve()
        try:
            child_root.relative_to(root / "children")
        except ValueError:
            continue
        checkpoint = _read_json(child_root / "derived" / "checkpoint.json", {})
        evidence: list[dict[str, Any]] = []
        checkpoint_items = (
            checkpoint.get("evidence") if isinstance(checkpoint, Mapping) else None
        )
        if isinstance(checkpoint_items, list):
            for item in checkpoint_items[-16:]:
                if not isinstance(item, Mapping):
                    continue
                source = _safe_relative(child_root, str(item.get("path") or ""))
                if source is None or not source.is_file():
                    continue
                try:
                    source_path = str(source.relative_to(root))
                except ValueError:
                    continue
                evidence.append(
                    {
                        "tool": str(item.get("tool") or "unknown")[:128],
                        "preview": str(item.get("preview") or "")[:500],
                        "source_path": source_path,
                    }
                )
        errors = [
            str(item.get("message") or item.get("code") or "")[:500]
            for item in result.get("errors") or []
            if isinstance(item, Mapping)
            and str(item.get("message") or item.get("code") or "").strip()
        ][:8]
        attempts.append(
            {
                "round": int(result.get("round") or 0),
                "child_id": str(result.get("child_id") or ""),
                "status": str(result.get("status") or "failed"),
                "target_gap_ids": [
                    str(item) for item in result.get("target_gap_ids") or []
                ],
                "summary": str(result.get("summary") or "")[:1000],
                "errors": errors,
                "checkpoint_path": (
                    str((child_root / "derived" / "checkpoint.json").relative_to(root))
                    if (child_root / "derived" / "checkpoint.json").is_file()
                    else ""
                ),
                "evidence": evidence,
            }
        )
    enriched: list[dict[str, Any]] = []
    for raw in assignments:
        assignment = dict(raw)
        target_ids = {str(item) for item in assignment.get("target_gap_ids") or []}
        relevant = [
            item
            for item in attempts
            if not target_ids or target_ids.intersection(item["target_gap_ids"])
        ]
        if not relevant:
            relevant = attempts
        assignment["prior_attempts"] = relevant[-8:]
        enriched.append(assignment)
    return enriched


def should_graceful_stop(
    deadline_monotonic: float,
    config: Any,
    *,
    now_monotonic: float | None = None,
) -> bool:
    now_value = time.monotonic() if now_monotonic is None else float(now_monotonic)
    minimum_child = float(config.child_timeout_soft)
    return (
        deadline_monotonic - now_value < float(config.final_reserve_sec) + minimum_child
    )


def collect_existing_child_results(run_root: str | Path) -> list[dict]:
    results: list[dict] = []
    for path in sorted(
        Path(run_root).resolve().glob("children/round_*/child_*/derived/result.json")
    ):
        payload = _read_json(path, None)
        if (
            isinstance(payload, dict)
            and payload.get("status") in TERMINAL_CHILD_STATUSES
        ):
            payload["_child_root"] = str(path.parents[1])
            results.append(payload)
    return results
