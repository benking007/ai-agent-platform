"""Built-in references are bounded and opt-in executable only in QA Chromium."""
import asyncio
import json
import os
from pathlib import Path

import pytest

from app import micro_research_coding_library as library
from app import micro_research_validation as validation
from app.micro_research_requirements import (
    merge_acceptance, normalize_requirements, requirement_gaps, validate_requirement_capacity,
)


def read(identifier, sections=None):
    result = library.query_coding_library({"action": "read", "id": identifier,
        **({"sections": sections} if sections is not None else {})})
    assert result["ok"], result
    return result["resource"]


def document(resource, *, append_bridge=False, html=None):
    sections = resource["sections"]
    script = sections["javascript"] + ("\n" + sections["bridge"] if append_bridge else "")
    return '<!doctype html><html lang="zh"><head><title>微应用组件</title><style>' + sections["css"] + '</style></head><body>' + (
        html or sections["html"]) + '<script>' + script + '</script></body></html>'


def package(resource, *, append_bridge=False):
    permissions = ["quote"] if append_bridge else resource["permissions"]
    manifest = {"schema_version": 1, "title": resource["title"], "summary": resource["summary"],
                "entry": "index.html", "layout": "adaptive", "permissions": permissions}
    return validation.validate_package({"manifest.json": json.dumps(manifest), "index.html": document(resource, append_bridge=append_bridge)})


def test_list_and_search_only_return_metadata_without_loading_bodies(monkeypatch):
    monkeypatch.setattr(library, "_load_resource", lambda _id: pytest.fail("metadata operation must not read bodies"))
    result = library.query_coding_library({"action": "list"})
    assert result["ok"] and len(result["items"]) == 6
    assert result["version_id"] == library.LIBRARY_VERSION_ID
    assert all("sections" not in row and "file" not in row for row in result["items"])
    assert library.query_coding_library({"action": "search", "query": "排序"})["match_count"] >= 1
    charts = library.query_coding_library({"action": "search", "query": "chart", "kind": "component"})
    assert [row["id"] for row in charts["items"]] == ["component.readable_chart"]
    limited = library.query_coding_library({"action": "list", "limit": 1})
    assert len(limited["items"]) == 1 and limited["truncated"]
    assert library.query_coding_library({"action": "search", "query": "no-such-capability"})["items"] == []


def test_selected_read_is_versioned_bounded_and_does_not_mutate_catalog():
    resource = read("component.quote_card", ["html", "acceptance"])
    assert set(resource["sections"]) == {"html", "acceptance"}
    assert resource["version"] == "1.0.0" and len(resource["fingerprint"]) == 64
    assert "compare-filter" not in json.dumps(resource)
    resource["tags"].append("mutated")
    assert "mutated" not in read("component.quote_card")["tags"]
    for item in library.query_coding_library({"action": "list"})["items"]:
        response = library.query_coding_library({"action": "read", "id": item["id"]})
        assert response["ok"] and len(json.dumps(response, ensure_ascii=False).encode()) <= library.MAX_RESPONSE_BYTES


@pytest.mark.parametrize("arguments", [
    None, [], {}, {"action": "execute"}, {"action": "read", "id": "../../.env"},
    {"action": "read", "id": "/etc/passwd"}, {"action": "read", "id": "component.quote_card", "path": "/etc/passwd"},
    {"action": "read", "id": "component.quote_card", "sections": []},
    {"action": "read", "id": "component.quote_card", "sections": ["html", "html"]},
    {"action": "read", "id": "component.quote_card", "sections": ["unknown"]},
    {"action": "search", "query": "x" * 121}, {"action": "search", "query": "  "},
    {"action": "search", "query": "quote\nsecret"}, {"action": "list", "limit": True},
    {"action": "list", "limit": 1.0}, {"action": "list", "limit": 7},
    {"action": "list", "kind": "external"}, {"action": "list", "query": "quote"},
    {"action": "read", "id": "component.quote_card", "version_id": "old-or-user-path"},
])
def test_query_cannot_select_paths_or_expand_operations(arguments):
    result = library.query_coding_library(arguments)
    assert result["ok"] is False
    assert set(result) == {"ok", "error", "version_id"}
    assert "/etc" not in result["error"] and ".env" not in result["error"]


def test_missing_oversized_and_symlink_resources_fail_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "_RESOURCE_ROOT", tmp_path)
    result = library.query_coding_library({"action": "read", "id": "component.quote_card"})
    assert not result["ok"]
    path = tmp_path / "quote-card.json"
    path.write_bytes(b"x" * (library.MAX_RESOURCE_BYTES + 1))
    assert not library.query_coding_library({"action": "read", "id": "component.quote_card"})["ok"]
    path.unlink()
    secret = tmp_path / "private.txt"
    secret.write_text("server-secret")
    path.symlink_to(secret)
    result = library.query_coding_library({"action": "read", "id": "component.quote_card"})
    assert not result["ok"] and "server-secret" not in json.dumps(result)


@pytest.mark.parametrize("identifier,kind", [
    ("component.quote_card", "stock_quote"), ("component.compare_table", "stock_quote"),
    ("component.readable_chart", "stock_basic_analysis"), ("component.state_feedback", "stock_quote"),
])
def test_data_component_acceptance_templates_match_the_p1_contract(identifier, kind):
    resource = read(identifier)
    cases = resource["sections"]["acceptance"]
    plan = normalize_requirements({"schema_version": 1, "goal": resource["title"],
        "functions": [{"id": cases[0]["function_id"], "description": resource["summary"]}],
        "data_needs": [{"id": "public_data", "kind": kind, "description": "平台公开数据"}], "acceptance": cases},
        original_request="按选中组件实现真实公开数据面板")
    suite = merge_acceptance(None, plan)
    assert not requirement_gaps(plan, suite)
    validate_requirement_capacity(plan, suite)
    package(resource, append_bridge=identifier == "component.state_feedback")


def require_browser():
    if os.getenv("MICRO_BROWSER_INTEGRATION") != "1":
        pytest.skip("opt-in real sandboxed Chromium integration")


@pytest.mark.parametrize("identifier", [
    "component.quote_card", "component.compare_table", "component.readable_chart", "component.state_feedback", "component.responsive_layout",
])
def test_real_component_visual_smoke_and_recommended_business_cases(identifier):
    require_browser()
    resource = read(identifier)
    compiled = package(resource, append_bridge=identifier == "component.state_feedback")
    html, permissions = compiled["html"], compiled["manifest"]["permissions"]
    visual = asyncio.run(validation.run_browser_check(html, mode="visual_qa", permissions=permissions))
    assert visual["ok"], (identifier, visual)
    assert [row["viewport"] for row in visual["checks"]] == [960, 360]
    suite = {"schema_version": 1, "cases": resource["sections"]["acceptance"]}
    business = asyncio.run(validation.run_business_acceptance(html, suite=suite, permissions=permissions))
    assert business["ok"], (identifier, business)


def test_real_formatting_preserves_zero_and_missing_and_uses_two_four_digits():
    require_browser()
    resource = read("skill.research_panel")
    sections = resource["sections"]
    html = '<!doctype html><html><head><title>显示精度</title></head><body><main><h1>显示精度</h1>' + (
        '<p id="price"></p><p id="nav"></p><p id="zero"></p><p id="missing"></p><p id="boolean"></p></main><script>') + sections["javascript"] + (
        "document.querySelector('#price').textContent=microFormat(40.1);"
        "document.querySelector('#nav').textContent=microFormat(1.23456,'nav');"
        "document.querySelector('#zero').textContent=microFormat(0);"
        "document.querySelector('#missing').textContent=microFormat(null);"
        "document.querySelector('#boolean').textContent=microFormat(false);</script></body></html>")
    result = asyncio.run(validation.run_browser_check(html, mode="test", permissions=[], assertions=[
        {"selector": "#price", "text_contains": "40.10"}, {"selector": "#nav", "text_contains": "1.2346"},
        {"selector": "#zero", "text_contains": "0.00"}, {"selector": "#missing", "text_contains": "—"},
        {"selector": "#boolean", "text_contains": "—"},
    ]))
    assert result["ok"], result
