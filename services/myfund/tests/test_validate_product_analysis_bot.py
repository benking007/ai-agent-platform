"""Acceptance harness tests never contact a model, provider, or user database."""
import asyncio
import copy
import json
import sqlite3
import stat
from unittest.mock import AsyncMock

import httpx
import pytest

from scripts import validate_product_analysis_bot as harness


SCHEMAS = [{"type": "function", "function": {"name": name, "description": "read only", "parameters": {"type": "object"}}}
           for name in sorted(harness.ALLOWED_TOOLS)]


def call(name="product_analysis", args=None, identifier="call_1"):
    return {"id": identifier, "type": "function", "function": {"name": name, "arguments": json.dumps(args or {"query": "600570"})}}


def response(*, calls=None, usage=None, content="", finish=None):
    return {"content": content, "tool_calls": calls, "raw_usage": usage,
            "finish_reason": finish or ("tool_calls" if calls else "stop")}


TOOL_DATA = {"status": "partial", "snapshot_id": "snapshot", "subject": {"symbol": "600570.SH"},
             "missing_modules": ["events"], "modules": {"quote": {"status": "partial", "as_of": "2026-11-03",
             "metrics": [{"key": "price", "value": 30, "unit": "currency", "currency": "CNY", "period": None, "as_of": "2026-11-03"}],
             "items": [], "missing": ["previous_close"], "limitations": ["观察时间仅精确到交易日"]}}}


def test_no_configuration_preflight_is_blocked_without_http_or_database(monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("PRODUCT_ANALYSIS_VALIDATION_MODEL_BASE_URL", raising=False)
    monkeypatch.delenv("PRODUCT_ANALYSIS_VALIDATION_MODEL_BACKEND", raising=False)
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("unexpected database access"))
    monkeypatch.setattr(harness, "live_cases", lambda *a, **k: pytest.fail("unexpected HTTP/model request"))
    assert harness.main(["--run", "--output", str(tmp_path / "result.json")]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "blocked" and result["live_requests_made"] is False
    assert result["preflight"]["usage"] is None and result["results"] == []
    assert result["preflight"]["model"]["api_key_configured"] is False
    assert json.loads((tmp_path / "result.json").read_text())["status"] == "blocked"
    assert stat.S_IMODE((tmp_path / "result.json").stat().st_mode) == 0o600


def test_configured_preflight_still_never_runs_without_explicit_flag(monkeypatch, capsys):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "never_print_this_key")
    monkeypatch.setattr(harness, "live_cases", lambda *a, **k: pytest.fail("unexpected provider call"))
    assert harness.main(["--fin-data-base-url", "http://127.0.0.1:8000"]) == 0
    text = capsys.readouterr().out
    result = json.loads(text)
    assert result["status"] == "not_run" and result["preflight"]["ready_for_run"] is True
    assert "never_print_this_key" not in text


def test_configuration_exception_still_writes_private_blocked_report(tmp_path, capsys):
    path = tmp_path / "blocked.json"
    path.write_text("stale report")
    path.chmod(0o644)
    assert harness.main(["--model", "unknown", "--output", str(path)]) == 2
    value = json.loads(path.read_text())
    assert value["status"] == "blocked" and value["usage"] is None
    assert value["live_requests_made"] is False
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(capsys.readouterr().out) == value
    assert not list(tmp_path.glob(".product-analysis-validation-*"))


@pytest.mark.parametrize("url", ["https://user:secret@example.test", "http://127.0.0.1:8000/?token=secret",
                                 "http://example.test", "file:///tmp/a"])
def test_endpoint_rejects_credentials_query_or_unsafe_transport(url):
    with pytest.raises(ValueError):
        harness._endpoint(url)


def test_fin_data_is_explicit_loopback_only():
    with pytest.raises(ValueError):
        harness._endpoint("https://example.test", local=True)


def test_actual_provider_usage_tool_protocol_and_gaps_are_recorded():
    seen = []
    first = response(calls=[call()], usage={"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125})
    first["reasoning_content"] = "opaque-original-reasoning"
    async def model(messages, tools, maximum):
        seen.append(copy.deepcopy(messages))
        return first if len(seen) == 1 else response(content="证据有限，缺少前收盘价及事件数据。", usage={"input_tokens": 120, "output_tokens": 40})
    tool = AsyncMock(return_value=json.dumps(TOOL_DATA, ensure_ascii=False))
    result = asyncio.run(harness.run_case("600570", SCHEMAS, model, tool))
    assert result["status"] == "answered"
    assert result["usage"]["input_tokens"] == 220 and result["usage"]["output_tokens"] == 65
    assert result["usage"]["estimated_tokens"] is None
    assert result["tool_calls"][0]["name"] == "product_analysis"
    assert result["data_gaps"][0]["modules"]["quote"]["missing"] == ["previous_close"]
    assert seen[1][-2]["reasoning_content"] == "opaque-original-reasoning"
    assert "opaque-original-reasoning" not in json.dumps(result)


def test_absent_provider_usage_is_unknown_not_zero_or_character_estimation():
    model = AsyncMock(side_effect=[response(calls=[call()]), response(content="数据不足。")])
    tool = AsyncMock(return_value=json.dumps(TOOL_DATA))
    result = asyncio.run(harness.run_case("600570", SCHEMAS, model, tool))
    assert result["usage"]["input_tokens"] is None and result["usage"]["output_tokens"] is None
    assert result["usage"]["input_complete"] is False and result["usage"]["estimated_tokens"] is None
    assert result["usage"]["unknown_output_budget_reservation"] == 4096


def test_provider_usage_does_not_echo_arbitrary_secret_fields():
    value = harness.reported_usage({"prompt_tokens": 12, "api_key": "secret", "cookie": "secret",
                                    "prompt_tokens_details": {"cached_tokens": 3, "api_key": "secret"}})
    assert value["input_tokens"] == 12 and value["output_tokens"] is None
    assert "secret" not in json.dumps(value)


def test_unapproved_mixed_batch_starts_no_tool():
    model = AsyncMock(return_value=response(calls=[call(), call("send_email", identifier="call_2")], usage={"prompt_tokens": 10, "completion_tokens": 5}))
    tool = AsyncMock()
    result = asyncio.run(harness.run_case("600570", SCHEMAS, model, tool))
    assert result["status"] == "unapproved_tool_requested" and result["blocked_tool"] == "send_email"
    tool.assert_not_awaited()


def test_tool_round_limit_ends_with_tools_disabled_and_never_executes_fifth_round():
    mounted = []
    async def model(messages, tools, maximum):
        mounted.append(tools)
        return response(calls=[call(identifier=f"call_{len(mounted)}")], usage={"prompt_tokens": 10, "completion_tokens": 5})
    tool = AsyncMock(return_value=json.dumps(TOOL_DATA))
    result = asyncio.run(harness.run_case("600570", SCHEMAS, model, tool))
    assert result["status"] == "tool_budget_exhausted"
    assert len(mounted) == 5 and mounted[-1] is None and tool.await_count == 4


def test_output_budget_is_enforced_even_without_usage():
    model = AsyncMock(return_value=response(calls=[call()]))
    tool = AsyncMock()
    result = asyncio.run(harness.run_case("600570", SCHEMAS, model, tool, limits=harness.Limits(max_output_tokens=1)))
    assert result["status"] == "usage_budget_exhausted" and model.await_count == 1
    tool.assert_not_awaited()


def test_answer_without_tool_evidence_does_not_pass_acceptance():
    model = AsyncMock(return_value=response(content="一切正常。", usage={"prompt_tokens": 20, "completion_tokens": 5}))
    result = asyncio.run(harness.run_case("600570", SCHEMAS, model, AsyncMock()))
    assert result["status"] == "unverified_no_tool_evidence"


def test_failed_model_attempt_marks_usage_unknown_without_raw_error_secret():
    model = AsyncMock(side_effect=RuntimeError("Bearer secret-cookie-key"))
    result = asyncio.run(harness.run_case("600570", SCHEMAS, model, AsyncMock()))
    assert result["status"] == "model_request_failed" and result["usage"]["input_tokens"] is None
    assert "secret-cookie-key" not in json.dumps(result)


def test_explicit_sqlite_model_lookup_is_read_only(tmp_path):
    path = tmp_path / "model.sqlite"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE model (`key` TEXT, backend TEXT, base_url TEXT, api_key TEXT, enabled INTEGER)")
    conn.execute("INSERT INTO model VALUES ('custom','custom-model','https://model.example.test/v1','private-key',1)")
    conn.commit(); conn.close()
    before = path.read_bytes()
    args = harness.parser().parse_args(["--model-db", str(path), "--model", "custom"])
    report, row = harness.preflight(args)
    assert row["api_key"] == "private-key"
    assert report["model"]["credential_source"] == "explicit_readonly_model_sqlite"
    assert "private-key" not in json.dumps(report)
    assert path.read_bytes() == before


def test_limits_and_cases_cannot_be_expanded():
    with pytest.raises(ValueError): harness.Limits(max_tool_rounds=5)
    with pytest.raises(ValueError): harness.Limits(max_response_tokens=50000)
    with pytest.raises(ValueError): harness.Limits(max_output_tokens=999999)
    with pytest.raises(ValueError): asyncio.run(harness.run_case("AAPL", SCHEMAS, AsyncMock(), AsyncMock()))
    with pytest.raises(ValueError): asyncio.run(harness.run_case("600570", SCHEMAS + [call("send_email")], AsyncMock(), AsyncMock()))


def test_live_adapter_uses_real_registered_tools_and_codecs_with_only_mock_http(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "private-model-key")
    monkeypatch.setenv("FIN_DATA_TOKEN", "private-fin-data-token")
    requests, model_count = [], 0
    async def transport(request):
        nonlocal model_count
        requests.append((request.method, request.url.host, request.url.path))
        if request.url.path == harness.MONITOR_PATH:
            return httpx.Response(200, json={"schema_version": "product-analysis-v1", "status": "no_data"})
        if request.method == "POST":
            model_count += 1
            body = json.loads(request.content)
            assert {tool["function"]["name"] for tool in body["tools"]} == harness.ALLOWED_TOOLS
            message = {"content": None, "tool_calls": [call()]} if model_count == 1 else {"content": "数据缺口：前收盘价、公告。"}
            return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": "tool_calls" if model_count == 1 else "stop"}],
                                            "usage": {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50}})
        assert request.method == "GET" and request.url.path in harness.ALLOWED_PATHS
        assert request.headers.get("X-Fin-Data-Token") == "private-fin-data-token"
        return httpx.Response(200, json=TOOL_DATA)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(transport), **kwargs))
    args = harness.parser().parse_args(["--case", "600570", "--fin-data-base-url", "http://127.0.0.1:8000"])
    row = harness.model_config(args)
    results = asyncio.run(harness.live_cases(args, row))
    assert results[0]["status"] == "answered" and results[0]["usage"]["input_tokens"] == 80
    assert len(requests) == 4 and requests[0][2] == harness.MONITOR_PATH
    text = json.dumps(results)
    assert "private-model-key" not in text and "private-fin-data-token" not in text


@pytest.mark.parametrize("status", [302, 404, 503])
def test_unreachable_or_redirected_data_service_never_spends_a_model_call(monkeypatch, status):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-model-key")
    requests = []
    async def transport(request):
        requests.append(request)
        assert request.method == "GET" and request.url.path == harness.MONITOR_PATH
        return httpx.Response(status, headers={"Location": "https://must-not-follow.example.test"},
                              json={"schema_version": "product-analysis-v1", "error": "private-error-cookie"})
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(transport), **kwargs))
    # Calling the full registry renderer would schedule dynamic MCP work.
    from app import agent_tools
    monkeypatch.setattr(agent_tools, "openai_tools", lambda: pytest.fail("dynamic MCP catalogue refresh forbidden"))
    args = harness.parser().parse_args(["--fin-data-base-url", "http://127.0.0.1:8000"])
    results = asyncio.run(harness.live_cases(args, harness.model_config(args)))
    assert len(requests) == 1 and len(results) == 3
    assert all(row["status"] == "blocked" and row["usage"] is None and row["model_rounds"] == [] for row in results)
    assert "private-error-cookie" not in json.dumps(results)
