"""Deterministic validation gate for automation child results."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .automation_orchestrator_compat import facade_dependency
from .automation_orchestrator_contracts import (
    _SUBTASK_ID_RE,
    _alias_child_status,
    _json_default,
    _reported_status_from_raw,
    _safe_int,
    _truncate_child_result,
)
from .automation_orchestrator_evidence import (
    _child_evidence_sources,
    _evidence_contains_value,
    _evidence_locator_value,
    _freshness_days,
    _gap_id,
    _ledger_requests,
    _numbers_close,
    _numeric_tolerance,
    _parse_as_of,
    _read_json,
    _registered_evidence_paths,
    _safe_relative,
    _validation_policy,
)
from .automation_policy import (
    is_news_dimension,
    news_empty_conclusion_lacks_web_evidence,
    news_lacks_dual_source_evidence,
)
from .orchestration_core import TERMINAL_CHILD_STATUSES, assess_coverage
from .orchestration_core import assignment_scope_hash as task_scope_hash
from .orchestration_core import normalize_string_list as _string_list
from .points import normalize_usage
from .validation_contracts import (
    CALCULATION_OPERATIONS,
    CALCULATION_SCHEMA_VERSION,
    CLAIM_KINDS,
    CLAIM_SCHEMA_VERSION,
    GAP_SEVERITIES,
    LEGACY_GAP_SEVERITY_ALIASES,
    SUPPORTED_CALCULATION_SCHEMA_VERSIONS,
    SUPPORTED_CLAIM_SCHEMA_VERSIONS,
    dimension_contracts,
)

logger = logging.getLogger(__name__.removesuffix("_gate"))

CHILD_RESULT_TOP_LEVEL = frozenset(
    {
        "schema_version",
        "run_id",
        "round",
        "child_id",
        "subtask_id",
        "scope_hash",
        "objective",
        "target_gap_ids",
        "status",
        "coverage",
        "facts",
        "calculations",
        "gaps",
        "errors",
        "summary",
        "runtime",
    }
)


_CHILD_ID_RE = re.compile(r"^child_[0-9]{2}$")


def _result_digest(result: Mapping[str, Any]) -> str:
    normalized = json.loads(
        json.dumps(dict(result), ensure_ascii=False, default=_json_default)
    )
    normalized.pop("_child_root", None)
    runtime = normalized.get("runtime")
    if isinstance(runtime, dict):
        runtime.pop("result_sha256", None)
    encoded = json.dumps(
        normalized,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


_ORIGINAL_RESULT_DIGEST = _result_digest


def _deterministic_gate_impl(
    settled: Sequence[Mapping[str, Any]],
    *,
    ledger: Mapping[str, Any] | str | Path | None = None,
    task_policy: Mapping[str, Any] | None = None,
    prior_completed_scopes: set[str] | None = None,
    prior_completed_gaps: set[str] | None = None,
    round_no: int | None = None,
    run_root: str | Path | None = None,
    now: datetime | None = None,
) -> dict:
    """Apply the trusted schema/freshness/provenance/conflict/ledger gate."""
    policy = dict(task_policy) if isinstance(task_policy, Mapping) else {}
    validation_policy = _validation_policy(policy)
    child_limits = validation_policy["child_result_limits"]
    target_gap_limit = max(
        1, _safe_int(child_limits.get("target_gap_ids"), 16)
    )
    completed_scope_values = (
        list(prior_completed_scopes)
        if isinstance(prior_completed_scopes, (set, frozenset, list, tuple))
        else []
    )
    completed_gap_values = (
        list(prior_completed_gaps)
        if isinstance(prior_completed_gaps, (set, frozenset, list, tuple))
        else []
    )
    completed_scopes = set(_string_list(completed_scope_values, limit=4096))
    already_completed_gaps = set(_string_list(completed_gap_values, limit=4096))
    inferred_round = settled[0].get("round") if settled else 1
    current_round = max(1, _safe_int(round_no or inferred_round or 1, 1))
    checked_now = now or datetime.now(timezone.utc)
    if checked_now.tzinfo is None:
        checked_now = checked_now.replace(tzinfo=timezone.utc)
    counts = Counter({status: 0 for status in TERMINAL_CHILD_STATUSES})
    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    unresolved: dict[str, dict[str, Any]] = {}
    valid_child_ids: list[str] = []
    usable_results: list[dict] = []
    completed_gap_ids: set[str] = set()
    facts_for_conflicts: list[tuple[str, Mapping[str, Any]]] = []
    requests = _ledger_requests(ledger)
    parent_manifest = (
        _read_json(Path(run_root).resolve() / "manifest.json", {})
        if run_root is not None
        else {}
    )
    expected_run_id = (
        str(parent_manifest.get("run_id"))
        if isinstance(parent_manifest, Mapping)
        and parent_manifest.get("run_id") is not None
        else None
    )
    expected_identities: set[tuple[int, str, str]] = set()
    for raw in settled:
        result = dict(raw)
        overflow: dict[str, dict[str, int]] = {}
        child_id = str(result.get("child_id") or "")
        persisted_status = result.get("status")
        missing_identity = [
            key
            for key, present in (
                ("status", persisted_status not in (None, "")),
                ("child_id", bool(child_id.strip())),
                ("round", result.get("round") not in (None, "")),
                ("run_id", result.get("run_id") not in (None, "")),
            )
            if not present
        ]
        if missing_identity:
            violations.append(
                {
                    "code": "missing_identity_fields",
                    "child_id": child_id,
                    "fields": missing_identity,
                }
            )
            counts["failed"] += 1
            continue
        status = _alias_child_status(persisted_status)
        if status not in TERMINAL_CHILD_STATUSES:
            status = "failed"
            violations.append({"code": "invalid_terminal_status", "child_id": child_id})
        counts[status] += 1
        subtask_id = str(result.get("subtask_id") or "")
        identity = (_safe_int(result.get("round"), 0), child_id, subtask_id)
        if identity in expected_identities:
            violations.append(
                {"code": "duplicate_child_identity", "child_id": child_id}
            )
        expected_identities.add(identity)
        schema_ok = result.get("schema_version") == 1
        missing_fields = CHILD_RESULT_TOP_LEVEL - set(result)
        if missing_fields:
            schema_ok = False
            violations.append(
                {
                    "code": "missing_result_fields",
                    "child_id": child_id,
                    "fields": sorted(missing_fields),
                }
            )
        unknown = set(result) - CHILD_RESULT_TOP_LEVEL - {"_child_root"}
        if unknown:
            schema_ok = False
            violations.append(
                {
                    "code": "unknown_result_fields",
                    "child_id": child_id,
                    "fields": sorted(unknown),
                }
            )
        if not _CHILD_ID_RE.fullmatch(child_id) or not _SUBTASK_ID_RE.fullmatch(
            subtask_id
        ):
            schema_ok = False
            violations.append({"code": "invalid_identity", "child_id": child_id})
        if _safe_int(result.get("round"), 0) != current_round:
            schema_ok = False
            violations.append({"code": "round_mismatch", "child_id": child_id})
        if expected_run_id is not None and str(result.get("run_id")) != expected_run_id:
            schema_ok = False
            violations.append({"code": "run_id_mismatch", "child_id": child_id})
        objective = result.get("objective")
        target_gap_ids = result.get("target_gap_ids")
        coverage = result.get("coverage")
        array_fields = ("facts", "calculations", "gaps", "errors")
        if (
            not isinstance(objective, str)
            or not objective.strip()
            or len(objective) > 500
        ):
            schema_ok = False
            violations.append({"code": "invalid_objective", "child_id": child_id})
        if (
            not isinstance(target_gap_ids, list)
            or not target_gap_ids
            or _string_list(target_gap_ids, limit=len(target_gap_ids))
            != target_gap_ids
        ):
            schema_ok = False
            violations.append({"code": "invalid_target_gaps", "child_id": child_id})
        if not isinstance(coverage, Mapping):
            schema_ok = False
            violations.append({"code": "invalid_coverage", "child_id": child_id})
        for field in array_fields:
            value = result.get(field)
            if not isinstance(value, list):
                schema_ok = False
                violations.append({"code": f"invalid_{field}", "child_id": child_id})
        summary = result.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            schema_ok = False
            violations.append({"code": "invalid_summary", "child_id": child_id})
        runtime = result.get("runtime")
        expected_digest = (
            str(runtime.get("result_sha256") or "")
            if isinstance(runtime, Mapping)
            else ""
        )
        result_digest = facade_dependency(
            "_result_digest",
            _result_digest,
            _ORIGINAL_RESULT_DIGEST,
        )
        if expected_digest and expected_digest != result_digest(result):
            schema_ok = False
            violations.append({"code": "result_hash_mismatch", "child_id": child_id})
        if not expected_digest:
            schema_ok = False
            violations.append({"code": "result_hash_missing", "child_id": child_id})
        if isinstance(coverage, Mapping):
            required_raw = coverage.get("required_dimensions")
            covered_raw = coverage.get("covered_dimensions")
            missing_raw = coverage.get("missing_dimensions")
            if (
                not isinstance(required_raw, list)
                or not required_raw
                or _string_list(required_raw, limit=len(required_raw)) != required_raw
                or not isinstance(covered_raw, list)
                or _string_list(covered_raw, limit=len(covered_raw)) != covered_raw
                or not isinstance(missing_raw, list)
                or _string_list(missing_raw, limit=len(missing_raw)) != missing_raw
            ):
                schema_ok = False
                violations.append(
                    {"code": "invalid_coverage_dimensions", "child_id": child_id}
                )
            else:
                required_set = {str(item) for item in required_raw}
                covered_set = {str(item) for item in covered_raw}
                missing_set = {str(item) for item in missing_raw}
                if (
                    not covered_set <= required_set
                    or missing_set != required_set - covered_set
                ):
                    schema_ok = False
                    violations.append(
                        {"code": "coverage_mismatch", "child_id": child_id}
                    )
                expected_scope = task_scope_hash(
                    {
                        "objective": objective,
                        "required_dimensions": required_raw,
                        "target_gap_ids": target_gap_ids,
                    }
                )
                if str(result.get("scope_hash") or "") != expected_scope:
                    schema_ok = False
                    violations.append(
                        {"code": "scope_hash_mismatch", "child_id": child_id}
                    )
        if schema_ok:
            result, overflow = _truncate_child_result(
                result,
                child_id=child_id,
                limits=child_limits,
            )
            if overflow:
                warnings.append(
                    {
                        "code": "child_result_truncated",
                        "child_id": child_id,
                        "overflow": overflow,
                    }
                )
        runtime_usage = runtime.get("usage") if isinstance(runtime, Mapping) else None
        if isinstance(runtime_usage, Mapping):
            normalized_runtime_usage = normalize_usage(dict(runtime_usage))
            if (
                normalized_runtime_usage is None
                or normalized_runtime_usage["cached_input_tokens"]
                > normalized_runtime_usage["input_tokens"]
            ):
                schema_ok = False
                violations.append(
                    {"code": "invalid_runtime_usage", "child_id": child_id}
                )
        if not schema_ok:
            target_ids = _string_list(
                result.get("target_gap_ids"), limit=target_gap_limit
            ) or [
                _gap_id(current_round, f"contract:{child_id or 'unknown'}")
            ]
            for gap_id in target_ids:
                if gap_id in already_completed_gaps:
                    continue
                unresolved.setdefault(
                    gap_id,
                    {
                        "gap_id": gap_id,
                        "description": (
                            f"重试契约不匹配子任务 {objective or child_id or 'unknown'}"
                        )[:500],
                        "severity": "blocking",
                        "retryable": True,
                    },
                )
            continue
        child_root_value = result.get("_child_root")
        if child_root_value:
            child_root = Path(str(child_root_value)).resolve()
        elif run_root is not None:
            child_root = (
                Path(run_root).resolve()
                / "children"
                / f"round_{current_round:02d}"
                / child_id
            )
        else:
            child_root = None
        if child_root is not None and run_root is not None:
            expected_child_root = (
                Path(run_root).resolve()
                / "children"
                / f"round_{current_round:02d}"
                / child_id
            ).resolve()
            if child_root != expected_child_root:
                violations.append({"code": "child_root_mismatch", "child_id": child_id})
                continue
        retryable_errors = [
            item
            for item in result.get("errors") or []
            if isinstance(item, Mapping) and item.get("retryable") is True
        ]
        if status in {"failed", "timeout", "cancelled"}:
            retry_message = "; ".join(
                str(item.get("message") or item.get("code") or "运行时失败")
                for item in retryable_errors
            )[:300]
            target_gaps = _string_list(
                result.get("target_gap_ids"), limit=target_gap_limit
            ) or [
                _gap_id(current_round, f"runtime:{child_id}:{status}")
            ]
            for gap_id in target_gaps:
                if gap_id in already_completed_gaps:
                    continue
                unresolved.setdefault(
                    gap_id,
                    {
                        "gap_id": gap_id,
                        "description": (
                            f"重试子任务 {result.get('objective') or child_id}"
                            + (
                                f"：{retry_message}"
                                if retry_message
                                else f"：child 终态为 {status}，没有可用结构化材料"
                            )
                        )[:500],
                        "severity": "blocking",
                        "retryable": True,
                    },
                )
        if status == "failed":
            # 历史产物：runtime 把 complete 写成 failed，但 raw_output 仍是有效分析。
            # 仅当模型自报 success/partial 时恢复；模型自报 failed 或无法提取则拒收。
            reported = _reported_status_from_raw(child_root)
            if reported in {"success", "partial"}:
                counts["failed"] -= 1
                # 历史 false-failed：按 usable partial 恢复，避免再走 success 契约误罚。
                status = "partial"
                counts["partial"] += 1
                result["status"] = status
            else:
                violations.append(
                    {"code": "failed_child_not_usable", "child_id": child_id}
                )
                continue
        registered = _registered_evidence_paths(child_root) if child_root else set()
        valid_facts: list[dict] = []
        declared_fact_ids: set[str] = set()
        valid_fact_ids: set[str] = set()
        result_blocking_gap = False
        ledger_contract_error = False
        for fact in result.get("facts") or []:
            if not isinstance(fact, Mapping):
                violations.append({"code": "invalid_fact", "child_id": child_id})
                continue
            fact_id = str(fact.get("id") or "")
            as_of = _parse_as_of(fact.get("as_of"))
            confidence = fact.get("confidence")
            kind = str(fact.get("kind") or "").strip().lower()
            claim_style = kind in CLAIM_KINDS
            if kind and not claim_style:
                violations.append(
                    {
                        "code": "invalid_claim_kind",
                        "child_id": child_id,
                        "fact_id": fact_id,
                        "value": kind,
                        "allowed_values": sorted(CLAIM_KINDS),
                        "extension_point": "app.validation_contracts.CLAIM_KINDS",
                    }
                )
                continue
            # 文档型事实：{fact 描述, value, as_of, unit, evidence_path,
            # evidence_locator}——由 §5.1 自然语言 worker 输出。自动补 id 与
            # subject/metric，不要求 confidence；数字仍须 evidence 回证。
            # 规范式缺 confidence：subject+metric 可追溯即容差通过，默认 1.0；
            # 已给出但类型/范围非法仍拒收。身份字段拒收逻辑不变。
            doc_style = not claim_style and bool(str(fact.get("fact") or "").strip())
            if claim_style:
                claim_schema_version = fact.get(
                    "schema_version", CLAIM_SCHEMA_VERSION
                )
                if (
                    isinstance(claim_schema_version, bool)
                    or not isinstance(claim_schema_version, int)
                    or claim_schema_version not in SUPPORTED_CLAIM_SCHEMA_VERSIONS
                ):
                    violations.append(
                        {
                            "code": "unsupported_claim_schema_version",
                            "child_id": child_id,
                            "fact_id": fact_id,
                            "value": claim_schema_version,
                            "supported_values": sorted(
                                SUPPORTED_CLAIM_SCHEMA_VERSIONS
                            ),
                            "extension_point": (
                                "app.validation_contracts."
                                "SUPPORTED_CLAIM_SCHEMA_VERSIONS"
                            ),
                        }
                    )
                    continue
                statement = str(fact.get("statement") or "").strip()
                if not fact_id:
                    fact_id = (
                        "cl_"
                        + hashlib.sha256(
                            f"{kind}|{statement}|{fact.get('value')}".encode()
                        ).hexdigest()[:12]
                    )
                confidence_ok = (
                    not isinstance(confidence, bool)
                    and isinstance(confidence, (int, float))
                    and 0 <= float(confidence) <= 1
                )
                if kind == "quantitative_fact":
                    metric_ok = (
                        bool(str(fact.get("subject") or "").strip())
                        and bool(str(fact.get("metric") or "").strip())
                        and isinstance(fact.get("value"), (int, float))
                        and not isinstance(fact.get("value"), bool)
                        and bool(str(fact.get("unit") or "").strip())
                    )
                elif kind == "qualitative_fact":
                    metric_ok = bool(statement)
                else:
                    reasoning = _string_list(fact.get("reasoning_chain"), limit=12)
                    metric_ok = (
                        bool(statement)
                        and bool(reasoning)
                        and reasoning == fact.get("reasoning_chain")
                        and bool(str(fact.get("would_change_if") or "").strip())
                    )
            elif doc_style:
                if not fact_id:
                    fact_id = (
                        "f_"
                        + hashlib.sha256(
                            f"{fact.get('fact')}|{fact.get('value')}".encode()
                        ).hexdigest()[:12]
                    )
                metric_ok = True
                confidence_ok = True
            else:
                metric_ok = bool(str(fact.get("subject") or "").strip()) and bool(
                    str(fact.get("metric") or "").strip()
                )
                if confidence in (None, ""):
                    confidence_ok = bool(metric_ok)
                else:
                    confidence_ok = (
                        not isinstance(confidence, bool)
                        and isinstance(confidence, (int, float))
                        and 0 <= float(confidence) <= 1
                    )
            if (
                not fact_id
                or fact_id in declared_fact_ids
                or not metric_ok
                or as_of is None
                or not confidence_ok
            ):
                violations.append(
                    {
                        "code": "fact_required_field",
                        "child_id": child_id,
                        "fact_id": fact_id,
                    }
                )
                continue
            declared_fact_ids.add(fact_id)
            freshness = _freshness_days(fact, policy)
            if (
                freshness is not None
                and (checked_now - as_of).total_seconds() > freshness * 86400
            ):
                warnings.append(
                    {"code": "stale_fact", "child_id": child_id, "fact_id": fact_id}
                )
                dimension = str(fact.get("metric") or "freshness")
                gid = _gap_id(current_round, dimension)
                unresolved[gid] = {
                    "gap_id": gid,
                    "description": f"{dimension} 数据不满足新鲜度要求",
                    "severity": "blocking",
                    "retryable": True,
                }
                result_blocking_gap = True
                continue
            evidence_rel = str(fact.get("evidence_path") or "")
            locator = str(fact.get("evidence_locator") or "")
            evidence = _safe_relative(child_root, evidence_rel) if child_root else None
            if (
                evidence is None
                or not evidence.is_file()
                or evidence_rel not in registered
                or evidence_rel.endswith("/result.json")
                or evidence_rel == "derived/result.json"
                or (claim_style and not locator)
            ):
                violations.append(
                    {
                        "code": "evidence_missing",
                        "child_id": child_id,
                        "fact_id": fact_id,
                    }
                )
                continue
            if claim_style:
                locator_ok, located = _evidence_locator_value(evidence, locator)
                if not locator_ok:
                    violations.append(
                        {
                            "code": "evidence_locator_missing",
                            "child_id": child_id,
                            "fact_id": fact_id,
                        }
                    )
                    continue
                if kind == "qualitative_fact" and str(
                    fact.get("statement") or ""
                ) not in json.dumps(located, ensure_ascii=False, default=_json_default):
                    violations.append(
                        {
                            "code": "qualitative_fact_untraceable",
                            "child_id": child_id,
                            "fact_id": fact_id,
                        }
                    )
                    continue
            value = fact.get("value")
            if (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and not _evidence_contains_value(
                    evidence,
                    locator,
                    value,
                    policy=validation_policy,
                    metric=fact.get("metric"),
                    unit=fact.get("unit"),
                )
            ):
                # 文档型缺 locator 时退回全文数值比对；规范式同样允许点分路径或容差。
                violations.append(
                    {
                        "code": "number_untraceable",
                        "child_id": child_id,
                        "fact_id": fact_id,
                    }
                )
                continue
            valid_fact = dict(fact)
            if claim_style:
                valid_fact["id"] = fact_id
                valid_fact["kind"] = kind
                valid_fact["schema_version"] = CLAIM_SCHEMA_VERSION
                if kind != "quantitative_fact":
                    valid_fact.setdefault("subject", "任务")
                    valid_fact.setdefault("metric", kind)
            elif not doc_style:
                valid_fact.setdefault("id", fact_id)
                if valid_fact.get("confidence") in (None, ""):
                    valid_fact["confidence"] = 1.0
            else:
                valid_fact.setdefault("id", fact_id)
                valid_fact.setdefault("metric", "fact:" + str(fact.get("fact"))[:80])
            valid_facts.append(valid_fact)
            valid_fact_ids.add(fact_id)
            if (claim_style and kind == "quantitative_fact") or (
                not claim_style and not doc_style
            ):
                facts_for_conflicts.append((child_id, valid_fact))
        valid_calculations: list[dict] = []
        calculation_ids: set[str] = set()
        for calculation in result.get("calculations") or []:
            if not isinstance(calculation, Mapping):
                violations.append({"code": "invalid_calculation", "child_id": child_id})
                continue
            calculation_id = str(calculation.get("id") or "")
            input_ids = calculation.get("input_fact_ids")
            evidence_paths = calculation.get("evidence_paths")
            doc_calc = bool(
                str(calculation.get("name") or "").strip()
                and str(calculation.get("result") or "").strip()
            )
            if doc_calc:
                # 文档型计算：name/method/result 描述式，不要求 DSL 字段
                if not calculation_id:
                    calculation_id = (
                        "c_"
                        + hashlib.sha256(
                            f"{calculation.get('name')}|{calculation.get('result')}".encode()
                        ).hexdigest()[:12]
                    )
                calc_ok = True
            else:
                calculation_schema_version = calculation.get(
                    "schema_version", CALCULATION_SCHEMA_VERSION
                )
                if (
                    isinstance(calculation_schema_version, bool)
                    or not isinstance(calculation_schema_version, int)
                    or
                    calculation_schema_version
                    not in SUPPORTED_CALCULATION_SCHEMA_VERSIONS
                ):
                    violations.append(
                        {
                            "code": "unsupported_calculation_schema_version",
                            "child_id": child_id,
                            "calculation_id": calculation_id,
                            "value": calculation_schema_version,
                            "supported_values": sorted(
                                SUPPORTED_CALCULATION_SCHEMA_VERSIONS
                            ),
                            "extension_point": (
                                "app.validation_contracts."
                                "SUPPORTED_CALCULATION_SCHEMA_VERSIONS"
                            ),
                        }
                    )
                    continue
                operation = str(calculation.get("operation") or "")
                if operation not in CALCULATION_OPERATIONS:
                    violations.append(
                        {
                            "code": "invalid_calculation_operation",
                            "child_id": child_id,
                            "calculation_id": calculation_id,
                            "value": operation,
                            "allowed_values": sorted(CALCULATION_OPERATIONS),
                            "extension_point": (
                                "app.validation_contracts.CALCULATION_OPERATIONS"
                            ),
                        }
                    )
                    continue
                calc_ok = (
                    bool(calculation_id)
                    and isinstance(input_ids, list)
                    and bool(input_ids)
                    and set(map(str, input_ids)) <= valid_fact_ids
                    and isinstance(evidence_paths, list)
                    and all(str(path) in registered for path in evidence_paths)
                )
            if not calc_ok or calculation_id in calculation_ids:
                violations.append(
                    {
                        "code": "invalid_calculation",
                        "child_id": child_id,
                        "calculation_id": calculation_id,
                    }
                )
                continue
            calculation_ids.add(calculation_id)
            valid_calculation = dict(calculation)
            if not doc_calc:
                valid_calculation["schema_version"] = CALCULATION_SCHEMA_VERSION
            valid_calculations.append(valid_calculation)
        gaps = result.get("gaps") or []
        required_dimension_contracts = dimension_contracts(
            (result.get("coverage") or {}).get("required_dimensions")
            if isinstance(result.get("coverage"), Mapping)
            else []
        )
        dimensions_by_id = {
            item["id"]: item for item in required_dimension_contracts
        }
        dimension_ids_by_question = {
            item["question"]: item["id"] for item in required_dimension_contracts
        }
        declared_dimensions: dict[str, dict[str, Any]] = {}
        normalized_gaps: list[dict[str, Any]] = []
        for gap in gaps:
            if not isinstance(gap, Mapping):
                violations.append({"code": "invalid_gap", "child_id": child_id})
                continue
            raw_severity = str(gap.get("severity") or "").strip().lower()
            retryable_value = gap.get("retryable")
            if raw_severity in GAP_SEVERITIES:
                severity = raw_severity
            elif raw_severity in LEGACY_GAP_SEVERITY_ALIASES:
                severity = LEGACY_GAP_SEVERITY_ALIASES[raw_severity]
                warnings.append(
                    {
                        "code": "legacy_gap_severity_normalized",
                        "child_id": child_id,
                        "value": raw_severity,
                        "normalized": severity,
                    }
                )
            elif not raw_severity:
                severity = "non_blocking"
                warnings.append(
                    {
                        "code": "legacy_gap_severity_defaulted",
                        "child_id": child_id,
                        "normalized": severity,
                    }
                )
            else:
                violations.append(
                    {
                        "code": "invalid_gap_severity",
                        "child_id": child_id,
                        "value": raw_severity,
                        "allowed_values": sorted(GAP_SEVERITIES),
                        "extension_point": (
                            "app.validation_contracts.GAP_SEVERITIES"
                        ),
                    }
                )
                continue
            if retryable_value is None:
                retryable_value = False
                warnings.append(
                    {
                        "code": "legacy_gap_retryable_defaulted",
                        "child_id": child_id,
                        "normalized": False,
                    }
                )
            elif not isinstance(retryable_value, bool):
                violations.append(
                    {
                        "code": "invalid_gap_retryable",
                        "child_id": child_id,
                        "value": retryable_value,
                        "allowed_values": [False, True],
                        "extension_point": "ChildResult.gaps[].retryable",
                    }
                )
                continue
            declared_dimension = str(gap.get("dimension") or "").strip()
            declared_description = str(gap.get("description") or "数据缺口")[:500]
            raw_dimension_id = str(gap.get("dimension_id") or "").strip()
            bound_contract = dimensions_by_id.get(raw_dimension_id)
            if bound_contract is None and not raw_dimension_id:
                legacy_id = dimension_ids_by_question.get(declared_dimension)
                bound_contract = dimensions_by_id.get(legacy_id or "")
                if bound_contract is not None:
                    raw_dimension_id = bound_contract["id"]
                    warnings.append(
                        {
                            "code": "legacy_gap_dimension_id_inferred",
                            "child_id": child_id,
                            "dimension": declared_dimension,
                            "dimension_id": raw_dimension_id,
                        }
                    )
            is_unbound = bound_contract is None
            if bound_contract is not None:
                declared_dimension = bound_contract["question"]
                dimension_identifier = bound_contract["id"]
                binding = "dimension_id"
            else:
                dimension_identifier = raw_dimension_id or _gap_id(
                    current_round,
                    "unbound:" + (declared_dimension or declared_description),
                )
                declared_dimension = declared_dimension or "unbound_gap"
                binding = "unbound_gap"
            normalized_gap = {
                **dict(gap),
                "dimension_id": dimension_identifier,
                "dimension": declared_dimension,
                "description": declared_description,
                "severity": severity,
                "retryable": retryable_value,
                "binding": binding,
                "unbound_gap": is_unbound,
            }
            normalized_gaps.append(normalized_gap)
            if not is_unbound:
                declared_dimensions[dimension_identifier] = normalized_gap
            attempted_raw = gap.get("attempted_request_hashes")
            attempted = _string_list(attempted_raw, limit=128)
            if attempted_raw not in (None, []) and (
                not isinstance(attempted_raw, list)
                or len(attempted) != len(attempted_raw)
            ):
                ledger_contract_error = True
                violations.append(
                    {
                        "code": "invalid_attempted_request_hashes",
                        "child_id": child_id,
                    }
                )
            for request_hash in attempted:
                entry = requests.get(request_hash)
                if not isinstance(entry, Mapping):
                    violations.append(
                        {
                            "code": "ledger_request_missing",
                            "child_id": child_id,
                            "request_hash": request_hash,
                        }
                    )
                else:
                    attempt_raw = entry.get("attempt_count")
                    attempt_count = _safe_int(attempt_raw, -1)
                    if attempt_count < 0:
                        ledger_contract_error = True
                        violations.append(
                            {
                                "code": "invalid_ledger_attempt_count",
                                "child_id": child_id,
                                "request_hash": request_hash,
                            }
                        )
                    elif entry.get("status") == "success" and attempt_count > 1:
                        violations.append(
                            {
                                "code": "duplicate_retrieval",
                                "child_id": child_id,
                                "request_hash": request_hash,
                            }
                        )
            gid = str(
                gap.get("id")
                or gap.get("gap_id")
                or _gap_id(current_round, str(gap.get("dimension") or "unknown"))
            )
            if gid not in already_completed_gaps:
                unresolved[gid] = {
                    "gap_id": gid,
                    "description": declared_description,
                    "severity": severity,
                    "retryable": retryable_value,
                    "dimension": declared_dimension,
                    "dimension_id": dimension_identifier,
                    "binding": binding,
                    "unbound_gap": is_unbound,
                    "required": bool(gap.get("required")),
                }
                if isinstance(gap.get("overflow"), Mapping):
                    unresolved[gid]["overflow"] = dict(gap["overflow"])
                result_blocking_gap = result_blocking_gap or severity == "blocking"
        if ledger_contract_error:
            ledger_gap_id = _gap_id(current_round, f"ledger_contract:{child_id}")
            if ledger_gap_id not in already_completed_gaps:
                unresolved[ledger_gap_id] = {
                    "gap_id": ledger_gap_id,
                    "description": (
                        f"子任务 {child_id} 的检索尝试记录契约异常，需重新核验取证账本"
                    ),
                    "severity": "blocking",
                    "retryable": True,
                    "dimension": "retrieval_ledger_contract",
                    "dimension_id": "contract:retrieval_ledger",
                    "binding": "contract",
                }
                result_blocking_gap = True
        coverage = (
            result.get("coverage")
            if isinstance(result.get("coverage"), Mapping)
            else {}
        )
        coverage_assessment = assess_coverage(
            coverage.get("required_dimensions"),
            coverage.get("covered_dimensions"),
            has_material=bool(valid_facts or valid_calculations),
        )
        required = set(coverage_assessment.required_dimensions)
        covered = set(coverage_assessment.covered_dimensions)
        missing = set(coverage_assessment.missing_dimensions)
        conclusion_text = "\n".join(
            [
                str(result.get("summary") or ""),
                *(str(item.get("statement") or item.get("fact") or "") for item in valid_facts),
                *(str(item.get("description") or "") for item in gaps if isinstance(item, Mapping)),
            ]
        )
        evidence_sources = _child_evidence_sources(child_root, valid_facts)
        if news_empty_conclusion_lacks_web_evidence(
            required,
            conclusion_text,
            evidence_sources,
        ):
            news_dimension = next(
                (item for item in sorted(required) if is_news_dimension(item)),
                "运行日当日新闻",
            )
            gid = _gap_id(current_round, "news:web_evidence")
            if gid not in already_completed_gaps:
                unresolved[gid] = {
                    "gap_id": gid,
                    "description": (
                        "结论声明无/当日无新闻，但没有任何 web_search/web 外部来源证据；"
                        "必须补查运行日外部新闻并标注来源口径"
                    ),
                    "severity": "blocking",
                    "retryable": True,
                    "required": True,
                    "dimension": news_dimension,
                    "dimension_id": dimension_ids_by_question.get(news_dimension)
                    or dimension_contracts([news_dimension])[0]["id"],
                    "binding": "dimension_id",
                }
                result_blocking_gap = True
        elif news_lacks_dual_source_evidence(
            required,
            conclusion_text,
            evidence_sources,
            covered_dimensions=covered,
        ):
            news_dimension = next(
                (item for item in sorted(required) if is_news_dimension(item)),
                "运行日当日新闻",
            )
            gid = _gap_id(current_round, "news:dual_source")
            if gid not in already_completed_gaps:
                unresolved[gid] = {
                    "gap_id": gid,
                    "description": (
                        "新闻维度缺少双源落证：需要内部新闻源与 web_search/web 外部源"
                        "至少各一条独立证据"
                    ),
                    "severity": "blocking",
                    "retryable": True,
                    "required": True,
                    "dimension": news_dimension,
                    "dimension_id": dimension_ids_by_question.get(news_dimension)
                    or dimension_contracts([news_dimension])[0]["id"],
                    "binding": "dimension_id",
                }
                result_blocking_gap = True
        for dimension in sorted(missing):
            gid = _gap_id(current_round, dimension)
            if gid not in already_completed_gaps:
                dimension_identifier = dimension_ids_by_question.get(
                    dimension
                ) or dimension_contracts([dimension])[0]["id"]
                declared = declared_dimensions.get(dimension_identifier)
                if declared is not None:
                    declared_severity = str(declared["severity"])
                    declared_retryable = bool(declared["retryable"])
                    required_gap = unresolved.setdefault(
                        gid,
                        {
                            "gap_id": gid,
                            "description": declared["description"],
                            "severity": declared_severity,
                            "retryable": declared_retryable,
                            "required": True,
                            "dimension": dimension,
                            "dimension_id": dimension_identifier,
                            "binding": "dimension_id",
                        },
                    )
                    required_gap.update(
                        {
                            "severity": declared_severity,
                            "retryable": declared_retryable,
                            "required": True,
                            "dimension": dimension,
                            "dimension_id": dimension_identifier,
                            "binding": "dimension_id",
                        }
                    )
                    result_blocking_gap = (
                        result_blocking_gap or declared_severity == "blocking"
                    )
                else:
                    required_gap = unresolved.setdefault(
                        gid,
                        {
                            "gap_id": gid,
                            "description": f"缺少必填维度 {dimension}",
                            "severity": "blocking",
                            "retryable": True,
                            "required": True,
                            "dimension": dimension,
                            "dimension_id": dimension_identifier,
                            "binding": "dimension_id",
                        },
                    )
                    required_gap.update(
                        {
                            "retryable": True,
                            "required": True,
                            "dimension": dimension,
                            "dimension_id": dimension_identifier,
                            "binding": "dimension_id",
                        }
                    )
                    result_blocking_gap = True
        result_usable = bool(valid_facts or valid_calculations) and status != "failed"
        if status == "success" and (
            missing or result_blocking_gap or overflow or not valid_facts
        ):
            synced = "partial" if result_usable else "failed"
            counts[status] -= 1
            counts[synced] += 1
            mismatch = {"code": "success_contract_mismatch", "child_id": child_id}
            if result_usable:
                # 自报 success 与覆盖不一致：同步 terminal_counts / status，
                # 不把已 usable 的 partial 再当成整包失败。
                warnings.append(mismatch)
            else:
                violations.append(mismatch)
            status = synced
        if status == "partial" and not result_usable and not gaps:
            violations.append({"code": "empty_partial", "child_id": child_id})
            status = "failed"
            empty_targets = _string_list(
                result.get("target_gap_ids"), limit=target_gap_limit
            ) or [
                _gap_id(current_round, f"empty:{child_id}")
            ]
            for gap_id in empty_targets:
                if str(gap_id) in already_completed_gaps:
                    continue
                unresolved.setdefault(
                    str(gap_id),
                    {
                        "gap_id": str(gap_id),
                        "description": (
                            f"重试空结果子任务 {result.get('objective') or child_id}"
                        )[:500],
                        "severity": "blocking",
                        "retryable": True,
                    },
                )
        if status == "failed":
            result_usable = False
            violations.append({"code": "failed_child_not_usable", "child_id": child_id})
        result["status"] = status
        result["facts"] = valid_facts
        result["calculations"] = valid_calculations
        result["gaps"] = normalized_gaps
        result["coverage"] = {
            "required_dimensions": sorted(required),
            "covered_dimensions": sorted(covered),
            "missing_dimensions": sorted(missing),
            "score": round(len(covered) / len(required), 4) if required else 0.0,
            "dimension_contracts": dimension_contracts(sorted(required)),
        }
        if result_usable:
            valid_child_ids.append(child_id)
            usable_results.append(result)
            completed_scopes.add(str(result.get("scope_hash") or ""))
            if not missing and not result_blocking_gap:
                completed_gap_ids.update(
                    str(item) for item in result.get("target_gap_ids") or []
                )
    conflict_groups: dict[
        tuple[str, str, str, str, str],
        list[tuple[str, Decimal, Mapping[str, Any]]],
    ] = {}
    for child_id, fact in facts_for_conflicts:
        value = fact.get("value")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        try:
            numeric = Decimal(str(value))
        except InvalidOperation:
            continue
        key = (
            str(fact.get("subject") or ""),
            str(fact.get("metric") or "").lower(),
            str(fact.get("operation") or "").lower(),
            str(fact.get("as_of") or ""),
            str(fact.get("unit") or ""),
        )
        conflict_groups.setdefault(key, []).append((child_id, numeric, fact))
    conflicts: list[dict[str, Any]] = []
    for key, values in conflict_groups.items():
        values_conflict = any(
            not _numbers_close(
                left[1],
                right[1],
                policy=validation_policy,
                purpose="conflict",
                metric=key[1],
                unit=key[4],
            )
            for index, left in enumerate(values)
            for right in values[index + 1 :]
        )
        if not values_conflict:
            continue
        absolute_tolerance, relative_tolerance = _numeric_tolerance(
            validation_policy,
            purpose="conflict",
            metric=key[1],
            unit=key[4],
        )
        gid = _gap_id(current_round, "conflict:" + "|".join(key))
        conflict = {
            "gap_id": gid,
            "subject": key[0],
            "metric": key[1],
            "operation": key[2],
            "as_of": key[3],
            "unit": key[4],
            "tolerance": {
                "absolute": str(absolute_tolerance),
                "relative": str(relative_tolerance),
            },
            "values": [
                {
                    "child_id": child,
                    "value": str(value),
                    "source": str(fact.get("source_type") or "child evidence"),
                    "evidence_path": str(fact.get("evidence_path") or ""),
                }
                for child, value, fact in values
            ],
        }
        conflicts.append(conflict)
        label = key[1] + (f"/{key[2]}" if key[2] else "")
        unresolved[gid] = {
            "gap_id": gid,
            "description": f"{key[0]} {label} 同口径数字矛盾",
            "severity": "blocking",
            "retryable": True,
            "dimension": label,
            "dimension_id": dimension_contracts([label])[0]["id"],
            "binding": "conflict_metric_unit",
        }
    duplicate_ledger = any(
        item.get("code") == "duplicate_retrieval" for item in violations
    )
    if not usable_results and not unresolved:
        # Even malformed/identity-mismatched results must consume the remaining
        # orchestration rounds before finalization. Keep the retry bound to a
        # deterministic gap id so the parent cannot invent scope.
        for index, raw in enumerate(settled, 1):
            target_ids = _string_list(
                raw.get("target_gap_ids"), limit=target_gap_limit
            )
            gap_id = (
                target_ids[0]
                if target_ids
                else _gap_id(current_round, f"unusable:{raw.get('child_id') or index}")
            )
            unresolved[gap_id] = {
                "gap_id": gap_id,
                "description": (
                    f"第 {current_round} 轮 child {raw.get('child_id') or index} "
                    "未留下可通过 gate 的结构化材料"
                ),
                "severity": "blocking",
                "retryable": True,
            }
    usable = bool(usable_results)
    blocking = any(item.get("severity") == "blocking" for item in unresolved.values())
    required_missing = any(bool(item.get("required")) for item in unresolved.values())
    # number_untraceable：该 fact 已剔除；有其它可用事实时不单独把整包打成不通过。
    hard_violations = [
        item
        for item in violations
        if str(item.get("code") or "") not in {"number_untraceable"}
    ]
    passed = (
        usable
        and not blocking
        and not required_missing
        and not conflicts
        and not duplicate_ledger
        and not hard_violations
    )
    retryable = any(item.get("retryable") for item in unresolved.values())
    recommended = (
        "accept"
        if passed
        else ("retry" if retryable else ("finalize_partial" if usable else "fail"))
    )
    return {
        "schema_version": 1,
        "round": current_round,
        "pass": passed,
        "usable": usable,
        "blocks_finalization": not usable,
        "recommended_action": recommended,
        "valid_child_ids": valid_child_ids,
        "terminal_counts": {
            status: int(counts.get(status, 0))
            for status in sorted(TERMINAL_CHILD_STATUSES)
        },
        "completed_scope_hashes": sorted(item for item in completed_scopes if item),
        "completed_gap_ids": sorted(completed_gap_ids),
        "unresolved_gaps": list(unresolved.values()),
        "conflicts": conflicts,
        "violations": violations,
        "warnings": warnings,
        "checked_at": checked_now.isoformat(timespec="seconds"),
        "usable_results": usable_results,
    }


_ORIGINAL_DETERMINISTIC_GATE_IMPL = _deterministic_gate_impl


def deterministic_gate(
    settled: Sequence[Mapping[str, Any]],
    *,
    ledger: Mapping[str, Any] | str | Path | None = None,
    task_policy: Mapping[str, Any] | None = None,
    prior_completed_scopes: set[str] | None = None,
    prior_completed_gaps: set[str] | None = None,
    round_no: int | None = None,
    run_root: str | Path | None = None,
    now: datetime | None = None,
) -> dict:
    """Fail-safe public gate: malformed model/ledger data is never executable code."""
    safe_round = max(1, _safe_int(round_no, 1))
    safe_settled: list[Mapping[str, Any]] = []
    values = (
        list(settled)
        if isinstance(settled, Sequence)
        and not isinstance(settled, (str, bytes, bytearray))
        else []
    )
    for index, item in enumerate(values, 1):
        if isinstance(item, Mapping):
            safe_settled.append(item)
        else:
            safe_settled.append(
                {
                    "round": safe_round,
                    "child_id": f"invalid_{index:02d}",
                    "target_gap_ids": [],
                }
            )
    inferred_round = (
        safe_settled[0].get("round") if safe_settled and round_no is None else round_no
    )
    safe_round = max(1, _safe_int(inferred_round, 1))
    try:
        gate_impl = facade_dependency(
            "_deterministic_gate_impl",
            _deterministic_gate_impl,
            _ORIGINAL_DETERMINISTIC_GATE_IMPL,
        )
        return gate_impl(
            safe_settled,
            ledger=ledger,
            task_policy=task_policy,
            prior_completed_scopes=prior_completed_scopes,
            prior_completed_gaps=prior_completed_gaps,
            round_no=safe_round,
            run_root=run_root,
            now=now,
        )
    except Exception as exc:  # noqa: BLE001 - this is the trusted final boundary
        logger.exception("deterministic gate fail-safe activated round=%s", safe_round)
        gap_id = _gap_id(safe_round, "gate_contract_failure")
        checked_now = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        if checked_now.tzinfo is None:
            checked_now = checked_now.replace(tzinfo=timezone.utc)
        return {
            "schema_version": 1,
            "round": safe_round,
            "pass": False,
            "usable": False,
            "blocks_finalization": True,
            "recommended_action": "retry",
            "valid_child_ids": [],
            "terminal_counts": {
                status: 0 for status in sorted(TERMINAL_CHILD_STATUSES)
            },
            "completed_scope_hashes": [],
            "completed_gap_ids": [],
            "unresolved_gaps": [
                {
                    "gap_id": gap_id,
                    "description": "gate 输入契约异常，需按确定性范围重试",
                    "severity": "blocking",
                    "retryable": True,
                    "required": True,
                    "dimension": "gate_contract",
                }
            ],
            "conflicts": [],
            "violations": [
                {
                    "code": "deterministic_gate_exception",
                    "error_type": type(exc).__name__,
                }
            ],
            "warnings": [],
            "checked_at": checked_now.isoformat(timespec="seconds"),
            "usable_results": [],
        }


