"""Keep health alerts and semantic limits inside the agent's JSON output budget."""
from __future__ import annotations

import json

PREFIX = "/api/v1/kaipanla/"
PAGED_READS = {PREFIX + "tag-stocks", PREFIX + "institution-ranking", PREFIX + "stock-plates"}
DEEP_ANALYSIS = PREFIX + "stock-deep-analysis"
COVERAGE = PREFIX + "coverage"


def _json(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _completeness_summary(value):
    missing = value.get("missing_reasons", [])
    return {"status": value.get("status"), "complete_sections": value.get("complete_sections", []),
            "missing_sections": value.get("missing_sections", []),
            "missing_features": [f"{item['section']}:{item['feature']}" for item in missing],
            "reason_codes": sorted({reason for item in missing for reason in item.get("reason_codes", [])})}


def compact_kaipanla_response(path, data, params, *, max_chars=4000):
    if path not in PAGED_READS | {PREFIX + "monitor", DEEP_ANALYSIS, COVERAGE} or not isinstance(data, dict):
        return None
    is_monitor = path.endswith("/monitor")
    is_deep = path == DEEP_ANALYSIS
    is_coverage = path == COVERAGE
    keys = ("ready", "ready_for", "collection_ready", "status", "status_scope", "health", "state_token", "expected_data_date", "scoped_expected_data_date", "calendar_status", "coverage", "counts", "counts_scope", "poll_after_seconds", "market_coverage", "full_market_collection") if is_monitor else (
        "available", "dataset", "scope", "requested_date", "data_date", "fetched_at", "stale", "last_attempt_status", "last_error_code",
        "status", "reason_code", "message", "row_count", "upstream_total", "is_complete", "universe_complete", "query_mode", "ordering",
        "semantic_status", "semantic_warnings", "institution_context", "observed_at", "requested_symbol", "scope_binding")
    if is_deep:
        keys = ("analysis_name", "analysis_kind", "available", "ready", "has_evidence", "status", "reason_code", "stock", "requested_date", "data_date", "scope_note", "coverage", "warnings", "report_usage")
    elif is_coverage:
        keys = ("analysis_name", "ready", "status", "data_date", "basis", "full_market", "universe_complete", "scope_note", "universe", "coverage", "reason_codes", "support_status", "scan")
    base = {"source": path, **{key: data[key] for key in keys if key in data}}
    if is_coverage and isinstance(data.get("collection"), dict):
        base["collection"] = {key: data["collection"].get(key) for key in (
            "status", "reason_code", "stock_count", "completed_stocks", "total_tasks", "succeeded_tasks",
            "failed_tasks", "blocked_tasks", "remaining_tasks", "collection_complete", "analysis_ready")}
    if is_monitor and isinstance(base.get("health"), dict):
        base["health"] = dict(base["health"])
        analysis = dict(base["health"].get("analysis", {}))
        if isinstance(analysis.get("completeness"), dict):
            analysis["completeness"] = _completeness_summary(analysis["completeness"])
        base["health"]["analysis"] = analysis
    if is_deep and data.get("ready") is not True:
        # Diagnostic samples must not become a report merely because the tool
        # has room to display some metrics. Legacy partial payloads also fail closed.
        blocked = {**base, "available": False, "ready": False, "status": "not_ready",
                   "reason_code": data.get("reason_code") or "analysis_coverage_incomplete",
                   "completeness": _completeness_summary(data.get("completeness", {})),
                   "report_usage": "Data coverage is incomplete. Do not generate a complete stock analysis from diagnostic samples.",
                   "displayed_count": 0, "next_offset": None}
        text = _json(blocked)
        if len(text) <= max_chars:
            return text
        return _json({"source": path, "available": False, "ready": False, "status": "not_ready",
                      "reason_code": blocked["reason_code"], "completeness": blocked["completeness"],
                      "report_usage": blocked["report_usage"], "displayed_count": 0, "next_offset": None})
    row_key = "datasets" if is_monitor else "sections" if is_deep else "items"
    rows = data.get(row_key, [])
    if not isinstance(rows, list):
        return _json({"ok": False, "error": "kaipanla_response_shape_changed", "source": path})
    offset = int(data.get("offset", params.get("offset", 0)) or 0)
    total = int(data.get("total_matches", len(rows)) or 0)
    if not is_monitor and not is_deep and not is_coverage:
        base["field_schema"] = [{key: field.get(key) for key in ("key", "label", "unit", "report_period")} for field in data.get("field_schema", [])]
        base["metric_rules"] = "unit=null means unverified: do not convert ratios/amounts or infer report years."
    elif is_monitor:
        base["notification_policy"] = "Compare state_token; notify on changes, recovery or persistent failures. Read next_offset until null."
    for count in range(min(len(rows), 24), -1, -1):
        selected = rows[:count]
        result = {**base, "offset": offset, "total_matches": total, "displayed_count": count,
                  "next_offset": offset + count if offset + count < total else None}
        if is_monitor:
            columns = ["dataset", "scope", "status", "reason_code", "row_count", "data_date", "last_success_at", "consecutive_failures", "semantic_status", "semantic_warnings"]
            result["dataset_columns"] = columns
            result["datasets"] = [[row.get(key) for key in columns] for row in selected]
            scope_set = {(row.get("dataset"), row.get("scope")) for row in selected}
            alert_columns = ["incident_key", "dataset", "scope", "severity", "code", "action"]
            result["alert_columns"] = alert_columns
            result["alerts"] = [[alert.get(key) for key in alert_columns] for alert in data.get("alerts", [])
                                if (alert.get("dataset"), alert.get("scope")) in scope_set or alert.get("dataset") == "stock_deep_analysis"]
        elif is_deep:
            result["metric_columns"] = ["key", "value", "label", "unit", "report_period"]
            compact_sections = []
            for section in selected:
                evidences = []
                for item in section.get("evidence", []):
                    evidence = {key: item[key] for key in ("ref", "data_date", "is_complete", "warnings", "institution_context", "auction") if item.get(key) is not None}
                    metrics = {key: value for key, value in item.get("metrics", {}).items() if value is not None}
                    fields = {field["key"]: field for field in item.get("field_schema", [])}
                    evidence["metric_rows"] = [[key, value, fields.get(key, {}).get("label", key),
                                                fields.get(key, {}).get("unit"), fields.get(key, {}).get("report_period")]
                                               for key, value in metrics.items()]
                    evidences.append(evidence)
                compact_sections.append({"key": section["key"], "title": section["title"], "status": section["status"],
                                         "coverage": section.get("coverage"), "warnings": section.get("warnings", []), "evidence": evidences})
            result["sections"] = compact_sections
            result["metric_rules"] = "unit=null means unverified. Preserve unknown report years; unknown coverage is not evidence of absence."
        else:
            result["items"] = [{key: value for key, value in row.items() if key not in {"raw_row", "raw_tag_row"}} for row in selected]
        if count < len(rows):
            result["hint"] = "Output is paged for the agent budget; continue with next_offset using the same parameters."
        text = _json(result)
        if len(text) <= max_chars and (count or not rows):
            return text
    # Never clip JSON or discard warnings while presenting metric values.
    return _json({"ok": False, "source": path, "error": "kaipanla_summary_budget_exceeded",
                  "ready": data.get("ready"), "available": False,
                  "reason_code": data.get("reason_code"),
                  "semantic_status": data.get("semantic_status"), "semantic_warnings": data.get("semantic_warnings", []),
                  "hint": "Narrow section and plate_id for stock-deep-analysis, or inspect the read-only API directly."})
