"""Bounded product requirements and declarative, server-executed acceptance.

The model proposes a plan; only this module assigns capability status. A plan
does not grant capabilities or certify that a live external source works.
"""
from __future__ import annotations

import copy
import json
import re
from urllib.parse import urlsplit
from typing import Any

SCENARIOS = ("normal", "empty", "missing", "upstream_error", "slow")
DATA_KINDS = ("stock_quote", "stock_basic_analysis", "public_web", "admin_mcp", "fund", "gold",
              "private_data", "video_ocr", "scheduled_job", "unknown")
METHODS = ("quote", "basic_analysis", "web_read", "mcp_read")
MAX_ACCEPTANCE_CASES = 30
MAX_QUALITY_REPORT_BYTES = 80 * 1024
_ID = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")
_FIELDS = {
    "quote": {"instrument.symbol", "instrument.market", "instrument.currency", "quote.price", "quote.change_pct"},
    "basic_analysis": {"instrument.symbol", "instrument.market", "modules.fundamentals.metrics.0.value",
                       "modules.valuation.metrics.0.value"},
}
_SUPPORTED = {"stock_quote": "quote", "stock_basic_analysis": "basic_analysis", "public_web": "web_read", "admin_mcp": "mcp_read"}


def capability_catalog() -> dict:
    return {
        "schema_version": 1,
        "capabilities": [
            {"kind": "stock_quote", "method": "quote", "status": "supported", "markets": ["CN", "HK", "US"],
             "fields": sorted(_FIELDS["quote"]), "limits": "Public stock quotes only; a field can be absent."},
            {"kind": "stock_basic_analysis", "method": "basic_analysis", "status": "supported",
             "markets": ["CN", "HK", "US"], "fields": sorted(_FIELDS["basic_analysis"]),
             "limits": "Public stock analysis; metrics can be absent. No fund or gold data contract."},
            {"kind": "public_web", "method": "web_read", "status": "conditional",
             "limits": "Public HTTP(S) text only. No login, download, video/OCR, forms or live-source guarantee."},
            {"kind": "admin_mcp", "method": "mcp_read", "status": "conditional",
             "limits": "Only administrator-registered read-only servers/tools. Discover them first; no arbitrary MCP."},
        ],
        "unsupported": [kind for kind in DATA_KINDS if kind not in _SUPPORTED and kind != "unknown"],
        "authority": "The original user request is authoritative. Unknown or unsupported needs are gaps, not passed checks.",
        "verification_scope": "Deterministic browser fixtures verify UI behavior, not live data accuracy or source availability.",
    }


_ACTION_SCHEMA = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["click", "fill", "select", "press"]},
    "selector": {"type": "string", "minLength": 1, "maxLength": 200},
    "value": {"type": "string", "maxLength": 200}}, "required": ["action", "selector"], "additionalProperties": False}
_CHECK_SCHEMA = {"type": "object", "description": (
    "Closed DSL: text(selector,text_contains); visible(selector,visible); count(selector,min_count,max_count); "
    "data_value(selector,method,field,params,decimals?) binds displayed value to server fixture and an actual matching request; "
    "request(method,params,min_count) verifies bridge calls (refresh uses min_count>=2); "
    "ordered(selector,attribute,order,min_count) checks numeric row order. phase=initial checks loading before settling."),
    "properties": {"kind": {"type": "string", "enum": ["text", "visible", "count", "data_value", "request", "ordered"]},
        "selector": {"type": "string", "maxLength": 200}, "text_contains": {"type": "string", "maxLength": 200},
        "visible": {"type": "boolean"}, "method": {"type": "string", "enum": list(METHODS)},
        "field": {"type": "string", "maxLength": 100}, "params": {"type": "object"},
        "decimals": {"type": "integer", "minimum": 0, "maximum": 6},
        "min_count": {"type": "integer", "minimum": 0, "maximum": 100},
        "max_count": {"type": "integer", "minimum": 0, "maximum": 100},
        "attribute": {"type": "string", "maxLength": 80}, "order": {"type": "string", "enum": ["asc", "desc"]},
        "phase": {"type": "string", "enum": ["initial", "settled"]}}, "required": ["kind"], "additionalProperties": False}
_CASE_SCHEMA = {"type": "object", "properties": {
    "id": {"type": "string", "pattern": _ID.pattern}, "function_id": {"type": "string", "pattern": _ID.pattern},
    "description": {"type": "string", "minLength": 1, "maxLength": 400},
    "scenario": {"type": "string", "enum": list(SCENARIOS)},
    "actions": {"type": "array", "maxItems": 8, "items": _ACTION_SCHEMA},
    "checks": {"type": "array", "minItems": 1, "maxItems": 8, "items": _CHECK_SCHEMA}},
    "required": ["id", "function_id", "description", "scenario", "actions", "checks"], "additionalProperties": False}
REQUIREMENTS_SCHEMA = {"type": "object", "properties": {
    "schema_version": {"type": "integer", "enum": [1]},
    "goal": {"type": "string", "minLength": 1, "maxLength": 1000},
    "functions": {"type": "array", "minItems": 1, "maxItems": 12, "items": {"type": "object",
        "properties": {"id": {"type": "string", "pattern": _ID.pattern}, "description": {"type": "string", "minLength": 1, "maxLength": 400}},
        "required": ["id", "description"], "additionalProperties": False}},
    "data_needs": {"type": "array", "maxItems": 12, "items": {"type": "object", "properties": {
        "id": {"type": "string", "pattern": _ID.pattern}, "kind": {"type": "string", "enum": list(DATA_KINDS)},
        "description": {"type": "string", "minLength": 1, "maxLength": 400},
        "source": {"type": "object", "properties": {"url": {"type": "string", "maxLength": 2048},
            "server": {"type": "string", "maxLength": 80}, "tool": {"type": "string", "maxLength": 80},
            "arguments": {"type": "object"}}, "additionalProperties": False}},
        "required": ["id", "kind", "description"], "additionalProperties": False}},
    "acceptance": {"type": "array", "minItems": 1, "maxItems": MAX_ACCEPTANCE_CASES, "items": _CASE_SCHEMA}},
    "required": ["schema_version", "goal", "functions", "data_needs", "acceptance"], "additionalProperties": False}


def _text(value, limit, name):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ValueError("invalid_requirement_" + name)
    value.encode("utf-8")
    return value.strip()


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("invalid_acceptance_id")
    return value


def _integer(value, minimum=0, maximum=100):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("invalid_acceptance_integer")
    return value


def _source(kind, value):
    if not isinstance(value, dict):
        raise ValueError("invalid_requirement_source")
    if kind == "public_web":
        if set(value) != {"url"}:
            raise ValueError("invalid_requirement_source")
        url = _text(value["url"], 2048, "source_url")
        parsed = urlsplit(url)
        try:
            port = parsed.port
        except ValueError:
            raise ValueError("invalid_requirement_source") from None
        if (url != value["url"] or any(ord(char) < 33 for char in url) or "\\" in url
                or parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password
                or parsed.fragment or port not in {None, 80, 443}):
            raise ValueError("invalid_requirement_source")
        return {"url": url}
    if kind == "admin_mcp":
        if set(value) - {"server", "tool", "arguments"} or not {"server", "tool"} <= set(value):
            raise ValueError("invalid_requirement_source")
        out = {}
        for field in ("server", "tool"):
            if not isinstance(value[field], str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value[field]):
                raise ValueError("invalid_requirement_source")
            out[field] = value[field]
        if "arguments" in value:
            if not isinstance(value["arguments"], dict) or len(json.dumps(value["arguments"])) > 4000:
                raise ValueError("invalid_requirement_source")
            out["arguments"] = copy.deepcopy(value["arguments"])
        return out
    raise ValueError("invalid_requirement_source")


def _action(raw):
    if not isinstance(raw, dict) or set(raw) - {"action", "selector", "value"}:
        raise ValueError("invalid_acceptance_action")
    action = raw.get("action")
    if action not in {"click", "fill", "select", "press"}:
        raise ValueError("invalid_acceptance_action")
    out = {"action": action, "selector": _text(raw.get("selector"), 200, "selector")}
    if action == "click":
        if "value" in raw:
            raise ValueError("invalid_acceptance_action_value")
    else:
        value = raw.get("value")
        if not isinstance(value, str) or len(value) > 200 or (action == "press" and value != "Enter"):
            raise ValueError("invalid_acceptance_action_value")
        out["value"] = value
    return out


def _check(raw):
    if not isinstance(raw, dict):
        raise ValueError("invalid_acceptance_check")
    kind = raw.get("kind")
    fields = {
        "text": {"selector", "text_contains"}, "visible": {"selector", "visible"},
        "count": {"selector", "min_count", "max_count"},
        "data_value": {"selector", "method", "field", "params", "decimals"},
        "request": {"method", "params", "min_count"},
        "ordered": {"selector", "attribute", "order", "min_count"},
    }
    if kind not in fields or set(raw) - fields[kind] - {"kind", "phase"}:
        raise ValueError("invalid_acceptance_check")
    out = {"kind": kind}
    phase = raw.get("phase", "settled")
    if phase not in {"initial", "settled"}:
        raise ValueError("invalid_acceptance_phase")
    out["phase"] = phase
    if kind != "request":
        out["selector"] = _text(raw.get("selector"), 200, "selector")
    if kind == "text":
        out["text_contains"] = _text(raw.get("text_contains"), 200, "text")
    elif kind == "visible":
        if type(raw.get("visible")) is not bool:
            raise ValueError("invalid_acceptance_visibility")
        out["visible"] = raw["visible"]
    elif kind in {"count", "ordered"}:
        out["min_count"] = _integer(raw.get("min_count", 2 if kind == "ordered" else 1))
        if kind == "count":
            out["max_count"] = _integer(raw.get("max_count", 100))
            if out["min_count"] > out["max_count"]:
                raise ValueError("invalid_acceptance_count")
        else:
            attribute = _text(raw.get("attribute", "data-value"), 80, "attribute")
            if not re.fullmatch(r"data-[a-z][a-z0-9_-]*", attribute) or raw.get("order") not in {"asc", "desc"}:
                raise ValueError("invalid_acceptance_order")
            out.update(attribute=attribute, order=raw["order"])
    elif kind in {"request", "data_value"}:
        method, params = raw.get("method"), raw.get("params")
        if method not in METHODS or not isinstance(params, dict) or len(json.dumps(params)) > 4000:
            raise ValueError("invalid_acceptance_request")
        if method in {"quote", "basic_analysis"}:
            if (set(params) - {"symbol", "market"} or not isinstance(params.get("symbol"), str)
                    or not re.fullmatch(r"[A-Za-z0-9.:-]{1,32}", params["symbol"])
                    or params.get("market", "CN") not in {"CN", "HK", "US"}):
                raise ValueError("invalid_acceptance_stock_params")
            params = {"symbol": params["symbol"].upper(), "market": params.get("market", "CN")}
        out.update(method=method, params=copy.deepcopy(params))
        if kind == "request":
            out["min_count"] = _integer(raw.get("min_count", 1), 1, 30)
        else:
            if raw.get("field") not in _FIELDS.get(method, set()):
                raise ValueError("unverified_acceptance_data_field")
            out["field"] = raw["field"]
            if "decimals" in raw:
                out["decimals"] = _integer(raw["decimals"], 0, 6)
    return out


def validate_acceptance_suite(suite):
    if not isinstance(suite, dict) or set(suite) != {"schema_version", "cases"} or type(suite.get("schema_version")) is not int or suite["schema_version"] != 1:
        raise ValueError("invalid_acceptance_suite")
    rows = suite.get("cases")
    if not isinstance(rows, list) or len(rows) > MAX_ACCEPTANCE_CASES:
        raise ValueError("invalid_acceptance_case_count")
    cases, ids = [], set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "function_id", "description", "scenario", "actions", "checks"}:
            raise ValueError("invalid_acceptance_case")
        identifier = _identifier(row.get("id"))
        if identifier in ids or row.get("scenario") not in SCENARIOS:
            raise ValueError("duplicate_or_invalid_acceptance_case")
        ids.add(identifier)
        actions, checks = row.get("actions"), row.get("checks")
        if not isinstance(actions, list) or len(actions) > 8 or not isinstance(checks, list) or not 1 <= len(checks) <= 8:
            raise ValueError("invalid_acceptance_steps")
        cases.append({"id": identifier, "function_id": _identifier(row.get("function_id")),
            "description": _text(row.get("description"), 400, "description"), "scenario": row["scenario"],
            "actions": [_action(item) for item in actions], "checks": [_check(item) for item in checks]})
    return {"schema_version": 1, "cases": cases}


def normalize_requirements(payload, *, original_request: str):
    allowed = {"schema_version", "goal", "functions", "data_needs", "acceptance", "original_request", "authority"}
    if (not isinstance(payload, dict) or set(payload) - allowed or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != 1):
        raise ValueError("invalid_requirement_plan")
    if len(json.dumps(payload, ensure_ascii=False, allow_nan=False)) > 90_000:
        raise ValueError("requirement_plan_too_large")
    original_request = _text(original_request, 8000, "original_request")
    functions = payload.get("functions")
    needs = payload.get("data_needs")
    if not isinstance(functions, list) or not 1 <= len(functions) <= 12 or not isinstance(needs, list) or len(needs) > 12:
        raise ValueError("invalid_requirement_items")
    normalized_functions, ids = [], set()
    for row in functions:
        if not isinstance(row, dict) or set(row) != {"id", "description"}:
            raise ValueError("invalid_requirement_function")
        identifier = _identifier(row.get("id"))
        if identifier in ids:
            raise ValueError("duplicate_requirement_function")
        ids.add(identifier)
        normalized_functions.append({"id": identifier, "description": _text(row.get("description"), 400, "function")})
    normalized_needs, need_ids = [], set()
    for row in needs:
        if not isinstance(row, dict) or set(row) - {"id", "kind", "description", "status", "reason", "method", "source"}:
            raise ValueError("invalid_requirement_data_need")
        identifier, kind = _identifier(row.get("id")), row.get("kind")
        if identifier in need_ids or kind not in DATA_KINDS:
            raise ValueError("invalid_requirement_data_need")
        need_ids.add(identifier)
        status = "supported" if kind in {"stock_quote", "stock_basic_analysis"} else (
            "unverified" if kind in {"unknown", "public_web", "admin_mcp"} else "unsupported")
        reason = ("Public stock contract; individual fields and live availability are not guaranteed." if status == "supported" else
                  "External source/tool schema and availability require separate verification." if kind in {"public_web", "admin_mcp"} else
                  "No verified data capability is available for this need.")
        normalized_needs.append({"id": identifier, "kind": kind, "description": _text(row.get("description"), 400, "data_need"),
                                 "status": status, "reason": reason, "method": _SUPPORTED.get(kind)})
        if "source" in row:
            normalized_needs[-1]["source"] = _source(kind, row["source"])
    suite = validate_acceptance_suite({"schema_version": 1, "cases": payload.get("acceptance")})
    if not suite["cases"] or any(row["function_id"] not in ids for row in suite["cases"]):
        raise ValueError("acceptance_must_reference_requirement_function")
    if ids - {row["function_id"] for row in suite["cases"]}:
        raise ValueError("requirement_function_without_acceptance")
    return {"schema_version": 1, "original_request": original_request, "authority": "original_request",
            "goal": _text(payload.get("goal"), 1000, "goal"), "functions": normalized_functions,
            "data_needs": normalized_needs, "acceptance": suite["cases"]}


def merge_acceptance(base_acceptance, requirements):
    base = validate_acceptance_suite({"schema_version": 1, "cases": []} if base_acceptance is None else base_acceptance)
    additions = validate_acceptance_suite({"schema_version": 1, "cases": requirements.get("acceptance", [])})
    cases = {row["id"]: row for row in base["cases"]}
    for row in additions["cases"]:
        if row["id"] in cases and cases[row["id"]] != row:
            raise ValueError("inherited_acceptance_cannot_be_replaced:" + row["id"])
        cases[row["id"]] = row
    return validate_acceptance_suite({"schema_version": 1, "cases": list(cases.values())})


def _check_identity(check) -> str:
    return json.dumps(check, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def extend_acceptance_cases(current_suite, proposal_cases):
    """Add omitted cases, or append checks onto a case that is already accepted.

    Existing checks, actions, and the case's scenario stay. This does not
    relax ``requirement_gaps``: a slow case still needs its initial assertion,
    and empty/missing/upstream_error still need their own postconditions.
    Dropping a check is rejected.
    """
    current = validate_acceptance_suite({"schema_version": 1, "cases": []} if current_suite is None else current_suite)
    proposal = validate_acceptance_suite({"schema_version": 1, "cases": proposal_cases})
    by_id = {row["id"]: row for row in current["cases"]}
    for row in proposal["cases"]:
        previous = by_id.get(row["id"])
        if previous is None:
            by_id[row["id"]] = row
            continue
        if previous == row:
            continue
        if any(previous[key] != row[key] for key in ("function_id", "description", "scenario", "actions")):
            raise ValueError("accepted_acceptance_case_cannot_be_replaced:" + row["id"])
        old_checks = [_check_identity(item) for item in previous["checks"]]
        new_checks = [_check_identity(item) for item in row["checks"]]
        if len(new_checks) < len(old_checks) or any(item not in new_checks for item in old_checks):
            raise ValueError("accepted_acceptance_case_cannot_be_replaced:" + row["id"])
        by_id[row["id"]] = row
    return validate_acceptance_suite({"schema_version": 1, "cases": list(by_id.values())})


def validate_requirement_capacity(requirements, suite):
    """Reserve all repeated contract copies before accepting a model plan.

    Run JSON is capped at 128 KiB by storage. Keep the complete successful
    quality skeleton below 80 KiB, leaving room for DOM reports and receipts.
    The original user request is preserved in full, including 8K CJK requests.
    """
    fingerprint = "f" * 64
    sources = []
    for need in requirements["data_needs"]:
        if need["method"] in {"web_read", "mcp_read"} and need.get("source"):
            row = {"method": need["method"], "source": need["source"], "scope": "read_only_source",
                   "result_fingerprint": fingerprint}
            if row not in sources:
                sources.append(row)
    skeleton = {"status": "passed", "fingerprint": fingerprint, "requirements": requirements, "acceptance_suite": suite,
        "test": {"ok": True, "fingerprint": fingerprint, "errors": []},
        "visual_qa": {"ok": True, "fingerprint": fingerprint, "errors": []},
        "business_acceptance": {"schema_version": 1, "scope": "deterministic_browser", "status": "passed", "ok": True,
            "fingerprint": fingerprint, "suite": suite, "sources": sources,
            "observed_sources": [{"method": row["method"], "source": row["source"]} for row in sources],
            "errors": [], "unverified": [], "results": [{"id": row["id"], "description": row["description"],
                "scenario": row["scenario"], "status": "passed", "errors": []} for row in suite["cases"]]}}
    encoded = json.dumps(skeleton, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_QUALITY_REPORT_BYTES:
        raise ValueError("requirement_plan_too_large")


def validate_verified_sources(sources):
    if not isinstance(sources, list) or len(sources) > 32:
        raise ValueError("invalid_verified_sources")
    result = []
    for row in sources:
        if (not isinstance(row, dict) or set(row) != {"method", "source", "result_fingerprint", "scope"}
                or row.get("method") not in {"web_read", "mcp_read"} or row.get("scope") != "read_only_source"
                or not isinstance(row.get("result_fingerprint"), str) or not re.fullmatch("[a-f0-9]{64}", row["result_fingerprint"])):
            raise ValueError("invalid_verified_source")
        kind = "public_web" if row["method"] == "web_read" else "admin_mcp"
        source = _source(kind, row["source"])
        if kind == "admin_mcp":
            source.setdefault("arguments", {})
        result.append({**row, "source": source})
    return result


def request_source(method, params):
    """Canonical external identity; MCP list is discovery, never source proof."""
    if not isinstance(params, dict):
        raise ValueError("invalid_external_source_request")
    if method == "web_read":
        return _source("public_web", {"url": params.get("url")})
    if method == "mcp_read":
        if params.get("action", "call") == "list":
            return None
        if params.get("action", "call") != "call":
            raise ValueError("invalid_external_source_request")
        return _source("admin_mcp", {"server": params.get("server"), "tool": params.get("tool"),
                                     "arguments": params.get("arguments", {})})
    raise ValueError("invalid_external_source_method")


def source_matches(expected, actual):
    return isinstance(expected, dict) and isinstance(actual, dict) and all(_same_json(actual.get(key), value) for key, value in expected.items())


def _same_json(left, right):
    # Python considers True == 1 and 1 == 1.0; upstream JSON schemas need not.
    return json.dumps(left, sort_keys=True, ensure_ascii=False, allow_nan=False) == json.dumps(
        right, sort_keys=True, ensure_ascii=False, allow_nan=False)


def external_request_verified(method, params, verified_sources):
    source = request_source(method, params)
    if source is None:
        return True  # An administrator-filtered catalog is discovery only.
    return any(row["method"] == method and _same_json(row["source"], source) for row in validate_verified_sources(verified_sources))


def validate_observed_sources(observed, verified_sources):
    if not isinstance(observed, list) or len(observed) > 32:
        raise ValueError("invalid_observed_sources")
    verified = validate_verified_sources(verified_sources)
    normalized = []
    for row in observed:
        if not isinstance(row, dict) or set(row) != {"method", "source"} or row["method"] not in {"web_read", "mcp_read"}:
            raise ValueError("invalid_observed_source")
        source = _source("public_web" if row["method"] == "web_read" else "admin_mcp", row["source"])
        if row["method"] == "mcp_read":
            source.setdefault("arguments", {})
        if source is None or not any(item["method"] == row["method"] and _same_json(item["source"], source) for item in verified):
            raise ValueError("external_source_not_verified")
        normalized.append({"method": row["method"], "source": source})
    return normalized


def requirement_gaps(requirements, suite, *, verified_sources=None):
    if requirements is None:
        return [{"id": "requirements", "reason": "requirement_plan_missing"}]
    sources = validate_verified_sources([] if verified_sources is None else verified_sources)
    gaps = []
    for row in requirements["data_needs"]:
        if row["status"] == "supported":
            continue
        source = row.get("source")
        verified = source and any(item["method"] == row["method"] and source_matches(source, item["source"]) for item in sources)
        if not verified:
            gaps.append({"id": row["id"], "reason": row["status"] + ":" + row["reason"]})
    cases = suite["cases"]
    if requirements["data_needs"]:
        missing = set(SCENARIOS) - {row["scenario"] for row in cases}
        gaps.extend({"id": "scenario_" + name, "reason": "scenario_not_covered"} for name in sorted(missing))
        for need in requirements["data_needs"]:
            method = need["method"]
            if need["kind"] in {"stock_quote", "stock_basic_analysis"} and not any(case["scenario"] == "normal" and any(
                    check["kind"] == "data_value" and check.get("method") == method
                    for check in case["checks"]) for case in cases):
                gaps.append({"id": need["id"], "reason": "normal_data_binding_required"})
            if method and not any(case["scenario"] == "normal" and any(
                    check["kind"] in {"data_value", "request"} and check.get("method") == method
                    for check in case["checks"]) for case in cases):
                gaps.append({"id": need["id"], "reason": "normal_data_method_not_asserted"})
            if method:
                for scenario in SCENARIOS[1:]:
                    scenario_cases = [case for case in cases if case["scenario"] == scenario and any(
                        check["kind"] in {"request", "data_value"} and check.get("method") == method for check in case["checks"])]
                    if not scenario_cases:
                        gaps.append({"id": need["id"] + "_" + scenario, "reason": "scenario_data_method_not_asserted"})
            if method in {"web_read", "mcp_read"} and need.get("source"):
                for scenario in SCENARIOS:
                    matching = False
                    for case in cases:
                        if case["scenario"] != scenario:
                            continue
                        for check in case["checks"]:
                            if check["kind"] not in {"request", "data_value"} or check.get("method") != method:
                                continue
                            try:
                                actual_source = request_source(method, check.get("params"))
                            except ValueError:
                                continue
                            if source_matches(need["source"], actual_source):
                                matching = True
                    if not matching:
                        gaps.append({"id": need["id"] + "_" + scenario, "reason": "scenario_source_not_asserted"})
        normal_postconditions = [check for case in cases if case["scenario"] == "normal" for check in case["checks"]
                                 if check["kind"] != "request"]
        for case in cases:
            if case["scenario"] in {"empty", "missing", "upstream_error"} and not any(
                    check["kind"] != "request" and check not in normal_postconditions for check in case["checks"]):
                gaps.append({"id": case["id"], "reason": "scenario_specific_postcondition_required"})
            if case["scenario"] == "slow" and not any(check["phase"] == "initial" and check["kind"] in {"text", "visible"}
                                                       for check in case["checks"]):
                gaps.append({"id": case["id"], "reason": "slow_loading_assertion_required"})
    if not cases:
        gaps.append({"id": "acceptance", "reason": "acceptance_suite_empty"})
    return gaps


def validate_acceptance_report(report, *, base_acceptance=None):
    """Validate persisted server evidence before billing/saving, never client input."""
    if not isinstance(report, dict) or not isinstance(report.get("requirements"), dict):
        raise ValueError("requirement_plan_missing")
    requirements = normalize_requirements(report["requirements"], original_request=report["requirements"].get("original_request"))
    suite = validate_acceptance_suite(report.get("acceptance_suite"))
    expected = merge_acceptance(base_acceptance, requirements)
    # Extra inherited checks may be present when the caller no longer has a
    # base snapshot; every current requirement still has to be present.
    by_id = {row["id"]: row for row in suite["cases"]}
    if any(by_id.get(row["id"]) != row for row in expected["cases"]):
        raise ValueError("acceptance_suite_regression")
    business = report.get("business_acceptance")
    if (not isinstance(business, dict) or business.get("ok") is not True or business.get("status") != "passed"
            or business.get("scope") != "deterministic_browser" or business.get("suite") != suite
            or not report.get("fingerprint") or business.get("fingerprint") != report["fingerprint"]
            or business.get("unverified") or business.get("errors") or requirement_gaps(
                requirements, suite, verified_sources=business.get("sources", []))):
        raise ValueError("business_acceptance_not_green")
    observed = validate_observed_sources(business.get("observed_sources", []), business.get("sources", []))
    for need in requirements["data_needs"]:
        if need["method"] in {"web_read", "mcp_read"} and not any(row["method"] == need["method"]
                and source_matches(need.get("source"), row["source"]) for row in observed):
            raise ValueError("external_source_observation_missing")
    results = business.get("results")
    if not isinstance(results, list) or len(results) != len(suite["cases"]):
        raise ValueError("business_acceptance_incomplete")
    result_map = {row.get("id"): row for row in results if isinstance(row, dict)}
    if len(result_map) != len(results) or any(result_map.get(row["id"], {}).get("status") != "passed"
            or result_map.get(row["id"], {}).get("scenario") != row["scenario"]
            or result_map.get(row["id"], {}).get("errors") for row in suite["cases"]):
        raise ValueError("business_acceptance_incomplete")
