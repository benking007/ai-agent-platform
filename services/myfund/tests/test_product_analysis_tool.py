"""Synthetic data only: typed tools, semantic budgets and lossless pagination."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from app import agent_tools as at
from app.product_analysis_tool import (
    ANALYSIS_PATH, SECTION_PATH, SECTIONS, analysis_params, section_params,
    compact_product_analysis,
)


def metric(index):
    return {"key": f"metric_{index}", "value": index + 0.125, "unit": "倍", "period": "2026Q3",
            "as_of": "2026-11-03", "currency": "CNY"}


def module(*, metrics=0, items=0):
    return {"status": "partial", "as_of": "2026-11-03", "missing": ["forward_pe"],
            "limitations": ["预测指标未核验；未命中不代表不存在"], "semantic_warnings": ["period_unverified"],
            "metrics": [metric(i) for i in range(metrics)],
            "items": [{"id": i, "title": "合成公告" + "重要事项" * 4, "as_of": "2026-11-03"} for i in range(items)]}


def overview():
    return {"subject": {"code": "600570", "market": "CN", "exchange": "SH", "name": "合成测试证券"},
            "snapshot_id": "pa_test_snapshot", "status": "partial", "missing_modules": ["ownership"],
            "available_sections": list(SECTIONS), "cache": {"hit": True, "as_of": "2026-11-03"},
            "modules": {name: module(metrics=12, items=5) for name in SECTIONS}}


def service_overview(*, partial):
    """Synthetic envelope matching real facts + Service operational metadata.

    Five planned overview modules, independently dated facts and multi-source
    provenance exercise the actual HTTP contract, rather than an empty shell.
    """
    names = ("quote", "fundamentals", "valuation", "events", "specialty")
    counts = {"quote": 6, "fundamentals": 18, "valuation": 10, "events": 0, "specialty": 2}
    modules = {}
    for name in names:
        value = module(metrics=counts[name], items=10 if name == "events" else 0)
        value.update(version_id="a" * 32, fetched_at=1793664000.0, expires_at=1793664060.0, stale=False,
                     evidence=[{"endpoint": "/api/v1/tushare/fina/indicator", "params": {"ts_code": "600570.SH", "limit": 1}}] * (3 if name == "fundamentals" else 1))
        if not partial:
            value.update(status="ok", missing=[], limitations=[], semantic_warnings=[])
        modules[name] = value
    if partial:
        modules["fundamentals"]["missing"] += ["operating_cashflow", "financial_annual_history", "revenue_growth_3y"]
        modules["fundamentals"]["limitations"] += ["报告披露日期未知；报告期不代表披露时间。", "历史财务不完整，不推断长期稳定性。"]
        modules["valuation"]["limitations"] += ["前瞻市盈率未标明预测财年，不能等同于下一财年市盈率。"]
    # Even a fully populated events response has a bounded observation scope.
    modules["events"].update(status="partial", limitations=["仅返回最近一页最多 10 条公告，空页不代表没有重大事件。"])
    return {"subject": {"id": "CN:600570.SH", "symbol": "600570.SH", "market": "CN", "exchange": "SH",
                        "name": "合成测试证券", "asset_type": "stock", "currency": "CNY"},
            "snapshot_id": "b" * 32, "status": "partial", "focus": "overview", "schema_version": "product-analysis-v1",
            "modules": modules, "missing_modules": list(names) if partial else ["events"],
            "available_sections": list(SECTIONS), "cache": {"hits": 0, "misses": 5, "shared": 0, "snapshot_immutable": True},
            "usage": {"internal_http_requests": 7, "reused_requests": 1, "failed_requests": 0, "module_loads": 5,
                      "llm_calls": 0, "model_tokens": "not_measured", "latency_ms": 1.25,
                      "accounting": "Internal HTTP work is attributed to its initiating request; shared waiters do not imply zero provider cost."}}


def decode(text, max_chars=4000):
    assert len(text) <= max_chars
    result = json.loads(text)
    if isinstance(result.get("usage"), dict) and "tool_output_bytes" in result["usage"]:
        assert result["usage"]["tool_output_bytes"] == len(text.encode("utf-8"))
    return result


def test_overview_keeps_all_module_semantics_before_numeric_evidence():
    raw = overview()
    result = decode(compact_product_analysis(raw))
    assert result["subject"] == raw["subject"]
    assert result["status"] == "partial" and result["missing_modules"] == ["ownership"]
    assert result["available_sections"] == list(SECTIONS)
    assert result["usage"]["tool_response_bytes"] == len(json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode())
    assert result["usage"]["compact_omitted"]
    for name, value in result["modules"].items():
        assert value["status"] == "partial" and value["as_of"] == "2026-11-03"
        assert value["missing"] == ["forward_pe"]
        assert value["limitations"] == raw["modules"][name]["limitations"]
        assert value["semantic_warnings"] == ["period_unverified"]
        assert value["metrics"] == raw["modules"][name]["metrics"][:len(value["metrics"])]
        assert value["omitted"]["metrics"] + len(value["metrics"]) == 12
        if any(value["omitted"].values()):
            assert value["continuation"] == {"section": name, "offset": 0}
            assert result["snapshot_id"] == raw["snapshot_id"]


def test_small_payload_keeps_units_null_and_exact_dates_without_false_complete():
    raw = overview()
    raw["modules"] = {"valuation": module(metrics=1)}
    raw["modules"]["valuation"]["metrics"][0].update(value=None, unit=None, period=None)
    result = decode(compact_product_analysis(raw))
    value = result["modules"]["valuation"]["metrics"][0]
    assert value["value"] is None and value["unit"] is None and value["period"] is None
    assert value["as_of"] == "2026-11-03"
    assert result["modules"]["valuation"]["status"] == "partial"
    assert result["usage"]["compact_omitted"] == {}
    assert "model_tokens" not in result["usage"]


@pytest.mark.parametrize("partial", [False, True])
def test_real_service_metadata_still_leaves_room_for_research_metrics(partial):
    raw = service_overview(partial=partial)
    result = decode(compact_product_analysis(raw))
    assert result["status"] == "partial" and result.get("error") is None
    assert result["usage"]["model_tokens"] == "not_measured"
    for name, source in raw["modules"].items():
        value = result["modules"][name]
        for field in ("status", "as_of", "stale", "missing", "limitations", "semantic_warnings"):
            assert value[field] == source[field]
        assert value["displayed_count"] == len(value["metrics"]) + len(value["items"])
        assert value["omitted"]["metrics"] == len(source["metrics"]) - len(value["metrics"])
        assert value["omitted"]["items"] == len(source["items"]) - len(value["items"])
        omitted_fields = next(row["fields"] for row in result["usage"]["compact_metadata_omitted"] if name in row["modules"])
        assert omitted_fields == ["evidence", "expires_at", "fetched_at", "version_id"]
        if not value["displayed_count"] and source["metrics"] + source["items"]:
            assert value["continuation"]["section"] == name
    # A rich quote cannot monopolize the envelope ahead of research metrics.
    assert result["modules"]["fundamentals"]["metrics"]
    assert result["modules"]["valuation"]["metrics"]
    assert result["usage"]["compact_omitted"]


def test_only_operational_fields_are_projected_out_of_module_metadata():
    raw = service_overview(partial=False)
    raw["modules"] = {"quote": raw["modules"]["quote"]}
    source = raw["modules"]["quote"]
    source.update(analysis_ready=False, coverage={"status": "uncertified"},
                  new_semantic_warning="future warnings must remain visible")
    result = decode(compact_product_analysis(raw))
    value = result["modules"]["quote"]
    assert value["analysis_ready"] is False and value["coverage"] == {"status": "uncertified"}
    assert value["new_semantic_warning"] == source["new_semantic_warning"]
    assert not {"evidence", "version_id", "fetched_at", "expires_at"} & value.keys()


def test_section_pagination_follows_displayed_prefix_without_skipping_rows():
    all_metrics = [metric(i) for i in range(15)]
    all_items = [{"id": i, "title": "合成证据" * 20} for i in range(12)]
    flat = [("metrics", row) for row in all_metrics] + [("items", row) for row in all_items]
    offset, observed = 0, []
    while offset is not None:
        page = flat[offset:offset + 10]
        raw_module = module()
        raw_module["metrics"] = [row for kind, row in page if kind == "metrics"]
        raw_module["items"] = [row for kind, row in page if kind == "items"]
        raw = {"subject": {"code": "600570", "market": "CN"}, "snapshot_id": "new_snapshot",
               "status": "partial", "section": "events", "offset": offset, "total": len(flat),
               "next_offset": offset + len(page) if offset + len(page) < len(flat) else None,
               "data": raw_module, "modules": {"duplicate": {"items": ["unused"] * 10000}}}
        result = decode(compact_product_analysis(raw, section=True, max_chars=1800), 1800)
        assert "modules" not in result
        assert result["snapshot_id"] == "new_snapshot"
        rows = [("metrics", row) for row in result["data"]["metrics"]] + [("items", row) for row in result["data"]["items"]]
        assert rows == flat[offset:offset + len(rows)] and rows
        assert result["displayed_count"] == len(rows)
        observed.extend(rows)
        next_offset = result["next_offset"]
        assert next_offset is None or next_offset == offset + len(rows)
        offset = next_offset
    assert observed == flat


def test_oversized_first_row_stops_instead_of_emitting_a_stuck_cursor():
    raw = {"snapshot_id": "snapshot", "status": "partial", "section": "events", "offset": 5,
           "total": 9, "next_offset": 6, "data": {**module(), "items": [{"text": "大" * 9000}]}}
    result = decode(compact_product_analysis(raw, section=True, max_chars=1200), 1200)
    assert result["error"] == "product_analysis_row_too_large"
    assert result["metrics_withheld"] is True and result["next_offset"] is None
    assert "data" not in result


def test_oversized_metadata_never_presents_metrics_without_qualifications():
    raw = overview()
    raw["modules"]["valuation"]["limitations"] = ["重要语义说明" * 1000]
    result = decode(compact_product_analysis(raw))
    assert result["status"] == "budget_exceeded" and result["metrics_withheld"] is True
    assert result["semantic_details_omitted"] is True and "modules" not in result


def test_ambiguous_identity_and_unsupported_stock_type_remain_explicit():
    raw = {"status": "ambiguous", "subject": None, "candidates": [
        {"code": "000001", "market": "CN", "exchange": "SZ", "asset_type": "stock"},
        {"code": "000001", "market": "CN", "exchange": "SH", "asset_type": "index"}],
        "limitations": ["请先确认标的"], "modules": {}}
    result = decode(compact_product_analysis(raw))
    assert result["status"] == "ambiguous" and result["candidates"] == raw["candidates"]
    unsupported = decode(compact_product_analysis({"status": "unsupported", "reason_code": "stock_only", "modules": {}}))
    assert unsupported["status"] == "unsupported" and unsupported["reason_code"] == "stock_only"


@pytest.mark.parametrize("raw", [None, [], {"modules": []}, {"modules": {"quote": None}},
                                      {"modules": {"quote": {"metrics": "bad"}}},
                                      {"modules": {"quote": {"metrics": [{"value": float("nan")}]}}}])
def test_malformed_responses_fail_with_valid_json(raw):
    result = decode(compact_product_analysis(raw))
    assert result["error"] == "product_analysis_response_invalid"


def test_fixed_handler_forwards_only_typed_public_params(monkeypatch):
    response = {"status": "ambiguous", "candidates": [], "modules": {}}
    fetch = AsyncMock(return_value=response)
    monkeypatch.setattr(at, "_fin_get", fetch)
    import asyncio
    result = json.loads(asyncio.run(at._h_product_analysis({"query": " 600570 ", "market": "cn", "exchange": "sh",
                                                          "_user_id": 123, "path": "/arbitrary"})))
    fetch.assert_awaited_once_with(ANALYSIS_PATH, {"query": "600570", "market": "CN", "exchange": "SH", "focus": "overview"})
    assert result["status"] == "ambiguous"


def test_section_handler_forwards_snapshot_and_default_page(monkeypatch):
    fetch = AsyncMock(return_value={"status": "ok", "snapshot_id": "new_snapshot", "section": "quote", "offset": 0,
                                  "total": 0, "next_offset": None, "data": module()})
    monkeypatch.setattr(at, "_fin_get", fetch)
    import asyncio
    result = json.loads(asyncio.run(at._h_product_analysis_section({"snapshot_id": "old_snapshot", "section": "quote"})))
    fetch.assert_awaited_once_with(SECTION_PATH, {"snapshot_id": "old_snapshot", "section": "quote", "offset": 0, "limit": 10})
    assert result["snapshot_id"] == "new_snapshot"


@pytest.mark.parametrize("args", [{}, {"query": ""}, {"query": "x" * 161}, {"query": "AAPL", "market": "fund"},
                                  {"query": "AAPL", "focus": "report"}])
def test_invalid_analysis_params_never_request_http(args, monkeypatch):
    fetch = AsyncMock()
    monkeypatch.setattr(at, "_fin_get", fetch)
    import asyncio
    result = json.loads(asyncio.run(at._h_product_analysis(args)))
    assert result["error"] == "product_analysis_invalid_params"
    fetch.assert_not_awaited()


@pytest.mark.parametrize("args", [{"snapshot_id": "../secret", "section": "quote"},
                                  {"snapshot_id": "snapshot", "section": "not-a-section"},
                                  {"snapshot_id": "snapshot", "section": "quote", "offset": True},
                                  {"snapshot_id": "snapshot", "section": "quote", "limit": 51}])
def test_invalid_section_params_are_rejected(args):
    with pytest.raises(ValueError):
        section_params(args)


def test_registry_contract_is_typed_read_only_and_external():
    for name in ("product_analysis", "product_analysis_section"):
        spec = at.TOOL_REGISTRY[name]
        assert spec.access == "read" and spec.external is True and spec.credential_scope is None
        props = spec.schema["parameters"]["properties"]
        assert "path" not in props and "params" not in props
    assert analysis_params({"query": "AAPL", "focus": "risk"}) == {"query": "AAPL", "focus": "risk"}


def test_normal_and_automation_runtime_can_mount_typed_tools_without_bypassing_switches():
    from app.agent_runtime import _tools_payload, default_tool_allowlist
    from app.automation_policy import AUTOMATION_TOOL_GROUPS, child_tools_for, report_writer_tools_for
    from app.mybot_local import bot_chat_tool_allowlist
    wanted = {"product_analysis", "product_analysis_section"}
    enabled = {name: True for name in AUTOMATION_TOOL_GROUPS}
    for names in (default_tool_allowlist("invest"), bot_chat_tool_allowlist(allow_task_writes=False),
                  child_tools_for(enabled), report_writer_tools_for(enabled)):
        mounted = {item["function"]["name"] for item in _tools_payload(names, role="invest")}
        assert wanted <= mounted
    disabled = {**enabled, "general_data_web": False}
    assert not wanted & set(child_tools_for(disabled))
    assert not wanted & set(report_writer_tools_for(disabled))


def test_existing_bot_authorization_still_blocks_before_http(monkeypatch):
    fetch = AsyncMock()
    monkeypatch.setattr(at, "_fin_get", fetch)
    monkeypatch.setattr("app.skill_service.authorize_tool", lambda *a, **k: False)
    import asyncio
    result = json.loads(asyncio.run(at.invoke_tool("product_analysis", {"query": "600570"}, context={"user_id": 9})))
    assert result["code"] == "context_denied"
    fetch.assert_not_awaited()


def test_automation_endpoint_policy_not_bypassed_by_fixed_tool(monkeypatch):
    fetch = AsyncMock()
    monkeypatch.setattr(at, "_fin_get", fetch)
    seen = []
    def reject(path, **kwargs):
        seen.append((path, kwargs))
        return {"ok": False, "status": 403, "error": "fin_data_automation_group_denied", "required_groups": ["general_data_web"]}
    monkeypatch.setattr(at, "_fin_data_endpoint_policy_error", reject)
    import asyncio
    result = json.loads(asyncio.run(at._h_product_analysis({"query": "600570", "_agent_role": "executor", "_automation_tool_groups": {}})))
    assert result["error"] == "fin_data_automation_group_denied"
    assert seen == [(ANALYSIS_PATH, {"automation_role": "executor", "automation_tool_groups": {}})]
    fetch.assert_not_awaited()


def test_upstream_exception_is_bounded_and_not_echoed(monkeypatch):
    monkeypatch.setattr(at, "_fin_get", AsyncMock(side_effect=RuntimeError("secret=DO_NOT_ECHO" * 1000)))
    import asyncio
    text = asyncio.run(at._h_product_analysis({"query": "600570"}))
    result = decode(text)
    assert result["error"] == "product_analysis_unavailable" and "DO_NOT_ECHO" not in text
