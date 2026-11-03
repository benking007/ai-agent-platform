"""Cache-only, robot-friendly health report; never probes upstream on GET."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import time

from .registry import DATASETS, PLANNED, TAG_NAMES
from .analysis import SECTIONS, _feature, _scope_gaps, _section
from .service import TZ, calendar_date, configured_scopes, enabled
from .store import dumps

REASONS = {
    "never_collected": "该配置范围尚未采集",
    "source_disabled": "采集开关已关闭",
    "calendar_unavailable": "交易日历不可用，无法确定应到日期",
    "newer_session_missing": "缺少最新应到交易日的数据",
    "refresh_overdue": "标签配置未按期刷新",
    "page_budget_exceeded": "达到分页预算，尚未收齐本次查询",
    "pagination_overlap": "上游分页重复或重叠，未宣称采全",
    "pagination_inconsistent": "分页条数与上游总数不一致",
    "upstream_total_changed": "翻页时上游查询范围或总数发生变化",
    "request_budget_exceeded": "达到本次采集请求预算，等待后续任务",
    "tag_fields_missing": "标签表头或扩展值缺失",
    "tag_fields_misaligned": "标签扩展值与股票行无法对应",
    "tag_schema_changed": "标签表头或报告期变化，需要重新核验",
    "tag_value_invalid": "机构指标包含不可核验的非数值内容",
}


def next_action(state, reason):
    if state == "restricted":
        return "keep_anonymous_no_credentials"
    if reason == "calendar_unavailable":
        return "repair_trade_calendar"
    if state == "disabled":
        return "source_intentionally_disabled"
    if state == "failed":
        return "inspect_collector_and_evidence"
    return "collect_or_complete_scope"


def stamp(value):
    return datetime.fromtimestamp(value, TZ).isoformat() if value is not None else None


def _analysis_coverage(observations, day, now):
    """Apply the same complete research contract as the stock API.

    Configuring fewer pools must not silently reduce that contract. A complete
    page of a sample pool is not evidence that the source universe is covered.
    """
    complete_sections, missing = [], []
    for section, (_, features) in SECTIONS.items():
        section_missing = []
        for feature in sorted(features or {section}):
            candidates = [entry for entry in observations if _section(entry["dataset"], entry["scope"]) == section
                          and _feature(entry["dataset"], entry["scope"]) == feature]
            diagnostics = [{"ref": f"{entry['dataset']}/{entry['scope']}",
                            "reason_codes": _scope_gaps(entry, day, now)} for entry in candidates]
            if not any(not item["reason_codes"] for item in diagnostics):
                section_missing.append({"section": section, "feature": feature,
                                        "reason_codes": sorted({reason for item in diagnostics for reason in item["reason_codes"]})
                                        if diagnostics else ["not_configured"], "scope_diagnostics": diagnostics})
        if section_missing:
            missing.extend(section_missing)
        else:
            complete_sections.append(section)
    return {"status": "incomplete" if missing else "complete", "required_sections": list(SECTIONS),
            "complete_sections": complete_sections,
            "missing_sections": [section for section in SECTIONS if section not in complete_sections],
            "missing_reasons": missing}


def monitor(store, *, now=None, expected_date=None):
    now = time.time() if now is None else now
    expected_date = expected_date or calendar_date(store, now=datetime.fromtimestamp(now, TZ), deadline_hour=19)
    records = store.records()
    items, alerts, observations = [], [], []
    for dataset, scope in configured_scopes():
        candidates = [row for row in records if row["dataset"] == dataset and row["scope_key"] == scope]
        row = max(candidates, key=lambda r: (r["requested_date"] or "", r["last_attempt_at"])) if candidates else None
        details = json.loads(row["details_json"]) if row else {}
        reason = row["reason_code"] if row else "never_collected"
        state = row["result_state"] if row else "not_checked"
        if not enabled():
            state, reason = "disabled", "source_disabled"
        elif dataset != "tags" and expected_date is None:
            state, reason = "not_checked", "calendar_unavailable"
        elif row and dataset != "tags" and (row["requested_date"] or "") < expected_date:
            state, reason = "stale", "newer_session_missing"
        elif row and row["result_state"] in {"healthy", "partial"} and dataset == "tags":
            last_day = datetime.fromtimestamp(row["last_success_at"], TZ).date().isoformat()
            overdue = last_day < expected_date if expected_date else now - row["last_success_at"] > DATASETS[dataset].ttl
            if overdue:
                state, reason = "stale", "refresh_overdue"
        item = {"dataset": dataset, "label": f"{TAG_NAMES[scope.split(':')[1]]}标签股票" if dataset == "tag_stocks" else DATASETS[dataset].label, "scope": scope,
                "integration_status": "implemented", "status": state, "reason_code": reason,
                "reason": REASONS.get(reason) or (row["reason"] if row else None),
                "requested_date": row["requested_date"] if row else expected_date if dataset != "tags" else None,
                "data_date": details.get("data_date"), "last_attempt_at": stamp(row["last_attempt_at"]) if row else None,
                "last_success_at": stamp(row["last_success_at"]) if row else None,
                "consecutive_failures": row["consecutive_failures"] if row else 0,
                "attempts": row["attempts"] if row else 0, "successes": row["successes"] if row else 0,
                "row_count": details.get("row_count"), "upstream_total": details.get("upstream_total"),
                "is_complete": details.get("is_complete"), "latency_ms": details.get("latency_ms"),
                "evidence_ids": details.get("evidence_ids", []),
                "semantic_status": details.get("semantic_status"),
                "semantic_warnings": details.get("semantic_warnings", [])}
        if dataset == "tag_stocks":
            item.update(plate_id=scope.split(":")[0], tag_id=scope.split(":")[1])
        cached = None
        # Old valid values remain visible even after the most recent attempt failed.
        if row and row["last_success_at"] is not None:
            cached = store.snapshot(dataset, scope, row["requested_date"])
            if cached:
                item["last_good_data_date"] = cached["payload"]["data_date"]
                item["last_good_row_count"] = cached["payload"]["row_count"]
                if item["semantic_status"] is None and cached["payload"].get("semantic_status"):
                    item["semantic_status"] = cached["payload"]["semantic_status"]
                    item["semantic_warnings"] = cached["payload"].get("semantic_warnings", [])
                    item["semantic_basis"] = "last_good_snapshot"
        if dataset != "tags":
            observation = {"dataset": dataset, "scope": scope, "available": cached is not None,
                           "last_attempt_status": state, "reason_code": reason}
            if cached:
                observation.update(metadata={key: value for key, value in cached["payload"].items() if key != "items"},
                                   fetched_at=cached["fetched_at"])
            gaps = _scope_gaps(observation, expected_date, now)
            item["universe_complete"] = cached["payload"].get("universe_complete") if cached else None
            item["coverage_status"] = "certified" if not gaps else "not_certified"
            item["completeness_reasons"] = gaps
            observations.append(observation)
        else:
            item["coverage_status"] = "configuration_only"
        if state != "healthy":
            severity = "critical" if state in {"failed", "restricted"} else "warning"
            incident = hashlib.sha256(dumps([dataset, scope, state, reason]).encode()).hexdigest()[:20]
            alerts.append({"incident_key": incident, "dataset": dataset, "scope": scope, "severity": severity, "code": reason,
                           "action": next_action(state, reason)})
        if state != "disabled" and item["semantic_status"] in {"partial", "unverified"}:
            semantic_reason = "semantic_contract_incomplete"
            incident = hashlib.sha256(dumps([dataset, scope, semantic_reason, item["semantic_warnings"]]).encode()).hexdigest()[:20]
            alerts.append({"incident_key": incident, "dataset": dataset, "scope": scope, "severity": "warning",
                           "code": semantic_reason, "action": "review_field_contract", "warnings": item["semantic_warnings"]})
        items.append(item)
    counts = {state: sum(row["status"] == state for row in items) for state in ("healthy", "partial", "stale", "failed", "restricted", "not_checked", "disabled")}
    overall = "not_checked" if not items else "healthy" if counts["healthy"] == len(items) else "failed" if counts["failed"] or counts["restricted"] else "disabled" if counts["disabled"] == len(items) else "partial"
    semantic_items = [item for item in items if item["dataset"] in {"institution_ranking", "tag_stocks"}]
    verified = sum(item["semantic_status"] == "verified" for item in semantic_items)
    known = sum(item["semantic_status"] is not None for item in semantic_items)
    semantic_status = "not_configured" if not semantic_items else "verified" if verified == len(semantic_items) else "partial" if known else "not_checked"
    completeness = _analysis_coverage(observations, expected_date, now)
    coverage_complete = completeness["status"] == "complete"
    analysis_ready = overall == "healthy" and coverage_complete and expected_date is not None
    if not analysis_ready:
        incident = hashlib.sha256(dumps(["analysis_coverage_incomplete", completeness["missing_reasons"]]).encode()).hexdigest()[:20]
        alerts.append({"incident_key": incident, "dataset": "stock_deep_analysis", "scope": "required_research_contract",
                       "severity": "warning", "code": "analysis_coverage_incomplete", "action": "complete_and_verify_research_coverage",
                       "missing_sections": completeness["missing_sections"]})
    health = {"collection": {"status": overall, "ready": overall == "healthy"},
              "semantics": {"status": semantic_status, "expected_scopes": len(semantic_items),
                            "verified_scopes": verified, "known_scopes": known},
              "analysis": {"status": "ready" if analysis_ready else "not_ready",
                           "ready": analysis_ready,
                           "reason_code": None if analysis_ready else "research_coverage_incomplete" if not coverage_complete else "collection_not_ready",
                           "completeness": completeness,
                           "note": "仅在十个研究维度及必需子项具备同日、全量、字段核验和采集凭证时可分析；配置池采集成功不代表个股深度分析完整。"}}
    token_data = [[row["dataset"], row["scope"], row["status"], row["reason_code"], row["semantic_status"], row["semantic_warnings"],
                   row.get("coverage_status"), row.get("completeness_reasons")] for row in items]
    return {"schema_version": 4, "source": "kaipanla", "checked_at": stamp(now), "status": overall, "status_scope": "collection", "health": health,
            "ready": analysis_ready, "ready_for": "stock_deep_analysis", "collection_ready": overall == "healthy",
            "state_token": hashlib.sha256(dumps([token_data, completeness]).encode()).hexdigest(),
            "expected_data_date": expected_date, "calendar_status": "available" if expected_date else "unavailable",
            "coverage": {"basis": "configured_scopes", "scope_level": "verified_universe" if coverage_complete else "scoped_pools",
                         "required_scopes": len(items), "healthy_scopes": counts["healthy"],
                         "certified_scopes": sum(item.get("coverage_status") == "certified" for item in items),
                         "full_market": coverage_complete, "universe_complete": coverage_complete,
                         "missing_sections": completeness["missing_sections"]},
            "counts": counts, "datasets": items, "alerts": alerts, "unavailable_capabilities": PLANNED,
            "poll_after_seconds": 300, "notification_policy": "Notify on state_token changes, recovery or persistent failure; stay quiet for unchanged state."}
