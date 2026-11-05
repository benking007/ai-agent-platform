"""Product requirements are data, not authority or self-certified test evidence."""
import copy
import json

import pytest

from app.micro_research_requirements import (
    SCENARIOS, capability_catalog, merge_acceptance, normalize_requirements,
    requirement_gaps, validate_acceptance_report, validate_acceptance_suite,
    external_request_verified, request_source, validate_observed_sources,
    validate_requirement_capacity,
)


def case(identifier="display", scenario="normal", checks=None, actions=None):
    return {"id": identifier, "function_id": "panel", "description": "显示行情和状态", "scenario": scenario,
            "actions": actions or [], "checks": checks or [{"kind": "text", "selector": "h1", "text_contains": "行情"}]}


def plan(**changes):
    raw = {"schema_version": 1, "goal": "查看公开股票行情", "functions": [{"id": "panel", "description": "行情面板"}],
           "data_needs": [], "acceptance": [case()]}
    raw.update(changes)
    return raw


def normalize(raw=None):
    return normalize_requirements(raw or plan(), original_request="用户原文始终优先")


def test_catalog_has_no_invented_capabilities_and_authoritative_original():
    catalog = capability_catalog()
    assert {row["kind"] for row in catalog["capabilities"]} == {"stock_quote", "stock_basic_analysis", "public_web", "admin_mcp"}
    assert {"fund", "gold", "private_data", "video_ocr", "scheduled_job"} <= set(catalog["unsupported"])
    raw = plan(original_request="model supplied replacement", authority="model")
    normalized = normalize(raw)
    assert normalized["original_request"] == "用户原文始终优先"
    assert normalized["authority"] == "original_request"


@pytest.mark.parametrize("kind", ["fund", "gold", "private_data", "video_ocr", "scheduled_job", "unknown"])
def test_model_cannot_claim_unsupported_or_unknown_data_verified(kind):
    requirements = normalize(plan(data_needs=[{"id": "need", "kind": kind, "description": "数据需求", "status": "supported"}]))
    assert requirements["data_needs"][0]["status"] != "supported"
    assert any(row["id"] == "need" for row in requirement_gaps(requirements, merge_acceptance(None, requirements)))


def test_case_shape_requires_real_postconditions_and_validates_all_bounds():
    invalid = [
        case(checks=[{"kind": "execute_js", "selector": "h1"}]),
        case(checks=[{"kind": "text", "selector": "h1", "text_contains": ""}]),
        case(checks=[{"kind": "request", "method": "quote", "params": {"symbol": "AAPL"}, "min_count": True}]),
        case(checks=[{"kind": "data_value", "selector": "#x", "method": "quote", "field": "invented.price", "params": {"symbol": "AAPL"}}]),
        case(actions=[{"action": "press", "selector": "#x", "value": "Control+Enter"}]),
        case(actions=[{"action": "click", "selector": "#x", "value": "x"}]),
        case(checks=[{"kind": "ordered", "selector": "li", "attribute": "onclick", "order": "asc"}]),
    ]
    for row in invalid:
        with pytest.raises(ValueError):
            validate_acceptance_suite({"schema_version": 1, "cases": [row]})
    with pytest.raises(ValueError, match="without_acceptance"):
        normalize(plan(functions=[{"id": "panel", "description": "面板"}, {"id": "omitted", "description": "未验收功能"}]))


def test_suite_inherits_every_base_case_and_rejects_replacement():
    previous = merge_acceptance(None, normalize())
    next_requirements = normalize(plan(acceptance=[case("new_feature")]))
    combined = merge_acceptance(previous, next_requirements)
    assert [row["id"] for row in combined["cases"]] == ["display", "new_feature"]
    changed = normalize(plan(acceptance=[case(checks=[{"kind": "visible", "selector": "h1", "visible": True}])]))
    with pytest.raises(ValueError, match="inherited_acceptance_cannot_be_replaced"):
        merge_acceptance(previous, changed)
    with pytest.raises(ValueError, match="invalid_acceptance_suite"):
        merge_acceptance({}, next_requirements)


def test_data_needs_require_all_scenarios_and_real_method_assertion():
    requirements = normalize(plan(data_needs=[{"id": "quotes", "kind": "stock_quote", "description": "公开股票行情"}]))
    gaps = requirement_gaps(requirements, merge_acceptance(None, requirements))
    assert {"scenario_" + value for value in SCENARIOS if value != "normal"} <= {row["id"] for row in gaps}
    assert any(row["reason"] == "normal_data_method_not_asserted" for row in gaps)


@pytest.mark.parametrize("kind,method,field", [
    ("stock_quote", "quote", "quote.price"),
    ("stock_basic_analysis", "basic_analysis", "modules.valuation.metrics.0.value"),
])
def test_stock_read_request_and_static_text_cannot_replace_a_data_binding(kind, method, field):
    params = {"symbol": "AAPL", "market": "US"}
    checks = [{"kind": "request", "method": method, "params": params},
              {"kind": "text", "selector": "#price", "text_contains": "40.10"}]
    requirements = normalize(plan(data_needs=[{"id": "stock", "kind": kind, "description": "公开股票数据"}],
                                  acceptance=[case(checks=checks)]))
    assert any(row["reason"] == "normal_data_binding_required" for row in requirement_gaps(requirements, merge_acceptance(None, requirements)))
    checks.append({"kind": "data_value", "method": method, "params": params, "selector": "#price", "field": field})
    requirements = normalize(plan(data_needs=[{"id": "stock", "kind": kind, "description": "公开股票数据"}],
                                  acceptance=[case(checks=checks)]))
    assert not any(row["reason"] == "normal_data_binding_required" for row in requirement_gaps(requirements, merge_acceptance(None, requirements)))


def test_external_source_verification_is_exact_and_cannot_expand_capability():
    requirements = normalize(plan(data_needs=[{"id": "web", "kind": "public_web", "description": "公开页面", "source": {"url": "https://example.com/report"}}],
        acceptance=[case(checks=[{"kind": "request", "method": "web_read", "params": {"url": "https://example.com/report"}}])]))
    suite = merge_acceptance(None, requirements)
    evidence = {"method": "web_read", "source": {"url": "https://example.com/report"}, "scope": "read_only_source", "result_fingerprint": "a" * 64}
    assert any(row["id"] == "web" for row in requirement_gaps(requirements, suite))
    assert not any(row["id"] == "web" for row in requirement_gaps(requirements, suite, verified_sources=[evidence]))
    wrong = {**evidence, "source": {"url": "https://example.com/other"}}
    assert any(row["id"] == "web" for row in requirement_gaps(requirements, suite, verified_sources=[wrong]))
    with pytest.raises(ValueError):
        requirement_gaps(requirements, suite, verified_sources=[{**evidence, "result_fingerprint": "model says passed"}])


@pytest.mark.parametrize("kind,method,source,wrong", [
    ("public_web", "web_read", {"url": "https://example.com/a"}, {"url": "https://example.com/b"}),
    ("admin_mcp", "mcp_read", {"server": "registered", "tool": "read", "arguments": {"symbol": "AAPL"}},
        {"server": "unregistered", "tool": "other", "arguments": {"symbol": "AAPL"}}),
])
def test_every_external_scenario_binds_the_declared_source(kind, method, source, wrong):
    cases = [case("case_" + scenario, scenario, [
        {"kind": "request", "method": method, "params": wrong},
        {"kind": "text", "selector": "#state", "text_contains": scenario,
         **({"phase": "initial"} if scenario == "slow" else {})},
    ]) for scenario in SCENARIOS]
    requirements = normalize(plan(data_needs=[{"id": "external", "kind": kind, "description": "外部来源", "source": source}], acceptance=cases))
    evidence = {"method": method, "source": source, "result_fingerprint": "a" * 64, "scope": "read_only_source"}
    gaps = requirement_gaps(requirements, merge_acceptance(None, requirements), verified_sources=[evidence])
    assert len([row for row in gaps if row["reason"] == "scenario_source_not_asserted"]) == 5
    corrected = copy.deepcopy(cases)
    for row in corrected: row["checks"][0]["params"] = source
    requirements = normalize(plan(data_needs=[{"id": "external", "kind": kind, "description": "外部来源", "source": source}], acceptance=corrected))
    assert not any(row["reason"] == "scenario_source_not_asserted" for row in requirement_gaps(
        requirements, merge_acceptance(None, requirements), verified_sources=[evidence]))


def test_observed_mcp_arguments_require_the_exact_probe_and_list_is_not_proof():
    evidence = {"method": "mcp_read", "source": {"server": "approved", "tool": "read", "arguments": {"symbol": "AAPL"}},
                "scope": "read_only_source", "result_fingerprint": "a" * 64}
    assert external_request_verified("mcp_read", evidence["source"], [evidence])
    assert not external_request_verified("mcp_read", {**evidence["source"], "arguments": {"symbol": "MSFT"}}, [evidence])
    assert request_source("mcp_read", {"action": "list"}) is None
    assert external_request_verified("mcp_read", {"action": "list"}, [])
    with pytest.raises(ValueError, match="external_source_not_verified"):
        validate_observed_sources([{"method": "mcp_read", "source": {**evidence["source"], "tool": "other"}}], [evidence])
    numeric = {**evidence, "source": {**evidence["source"], "arguments": {"count": 1}}}
    assert not external_request_verified("mcp_read", {**numeric["source"], "arguments": {"count": True}}, [numeric])
    with pytest.raises(ValueError, match="invalid_requirement_source"):
        request_source("web_read", {"url": " https://example.com/report "})


def green_report(requirements=None):
    requirements = requirements or normalize()
    suite = merge_acceptance(None, requirements)
    return {"status": "passed", "fingerprint": "b" * 64, "requirements": requirements, "acceptance_suite": suite,
            "business_acceptance": {"schema_version": 1, "fingerprint": "b" * 64, "suite": suite, "scope": "deterministic_browser",
                "status": "passed", "ok": True, "sources": [], "unverified": [], "errors": [],
                "results": [{"id": row["id"], "scenario": row["scenario"], "status": "passed", "errors": []} for row in suite["cases"]]}}


def test_persisted_report_rejects_tampered_fingerprint_results_and_inheritance():
    report = green_report()
    validate_acceptance_report(report)
    for key, value in (("fingerprint", "c" * 64), ("results", []), ("status", "unverified"), ("unverified", [{"id": "gap"}])):
        tampered = copy.deepcopy(report)
        tampered["business_acceptance"][key] = value
        with pytest.raises(ValueError):
            validate_acceptance_report(tampered)
    old = merge_acceptance(None, normalize(plan(acceptance=[case("old_feature")])))
    with pytest.raises(ValueError, match="regression"):
        validate_acceptance_report(report, base_acceptance=old)


def test_external_source_probe_alone_does_not_certify_artifact_source_usage():
    source = {"url": "https://example.com/approved"}
    cases = [case("source_" + scenario, scenario, [
        {"kind": "request", "method": "web_read", "params": source},
        {"kind": "text", "selector": "#state", "text_contains": scenario,
         **({"phase": "initial"} if scenario == "slow" else {})},
    ]) for scenario in SCENARIOS]
    requirements = normalize(plan(data_needs=[{"id": "web", "kind": "public_web", "description": "来源", "source": source}], acceptance=cases))
    report = green_report(requirements)
    report["business_acceptance"]["sources"] = [{"method": "web_read", "source": source, "result_fingerprint": "a" * 64, "scope": "read_only_source"}]
    with pytest.raises(ValueError, match="external_source_observation_missing"):
        validate_acceptance_report(report)
    report["business_acceptance"]["observed_sources"] = [{"method": "web_read", "source": source}]
    validate_acceptance_report(report)


def test_quality_capacity_keeps_full_8k_unicode_request_and_counts_three_suite_copies():
    requirements = normalize_requirements(plan(), original_request="需" * 8000)
    validate_requirement_capacity(requirements, merge_acceptance(None, requirements))
    assert requirements["original_request"] == "需" * 8000
    large_checks = [{"kind": "request", "method": "mcp_read", "params": {
        "server": "approved", "tool": "read", "arguments": {"query": "x" * 3400}}} for _ in range(8)]
    large = normalize(plan(acceptance=[case("one", checks=large_checks), case("two", checks=large_checks)]))
    with pytest.raises(ValueError, match="requirement_plan_too_large"):
        validate_requirement_capacity(large, merge_acceptance(None, large))
