#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agent_chat：prompt 组装、工具白名单、路径穿越、SSE 格式。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

from api.agent_chat import (  # noqa: E402
    ANALYST_PERSONA,
    COMPRESS_INSTRUCTION,
    CONTENT_FILTER_MSG,
    CONTEXT_BUDGET_CHARS,
    CONTEXT_COMPRESSED_HINT,
    CONTEXT_CRITICAL_RATIO,
    CONTEXT_FORCE_FINALIZE_HINT,
    CONTEXT_TRIMMED_HINT,
    EMPTY_REPLY_MSG,
    FINDATA_MANIFEST,
    CLIENT_DISCONNECTED_CODE,
    CLIENT_DISCONNECTED_NOTE,
    LENGTH_TRUNCATED_MSG,
    LLM_RETRY_TIMES,
    LLM_TIMEOUT_S,
    LLM_WATCHDOG_S,
    MAX_COMPRESS_ROUNDS,
    MAX_OUTPUT_TOKENS,
    MAX_TOOL_ROUNDS,
    RATE_LIMIT_MSG,
    ROUNDS_EXHAUSTED_HINT,
    SERVER_ERROR_CODE,
    SERVER_ERROR_MSG,
    SKILL_DESC_LIMIT,
    SSE_HEARTBEAT_S,
    TOOL_RESULT_LIMIT,
    WATCHDOG_FINALIZE_HINT,
    _parse_tool_args,
    _skill_description,
    _summarize_tool_result,
    append_within_budget,
    bind_request_id,
    build_system_prompt,
    compress_history,
    compute_backoff_s,
    configure_agent_chat_file_log,
    context_is_critical,
    fin_data_query,
    format_sse,
    format_sse_comment,
    get_llm_api_key,
    get_request_id,
    is_readonly_allowed,
    is_transient_http,
    iter_with_sse_heartbeat,
    manifest_hint_for_path,
    messages_char_count,
    missing_key_message,
    normalize_api_path,
    parse_retry_after,
    read_skill,
    run_agent_loop,
    router,
    sanitize_messages,
    stream_llm_turn,
    trim_messages_to_budget,
)


def test_prompt_contains_persona_and_manifest():
    prompt = build_system_prompt(skills=[
        {"slug": "fin-data-macro", "description": "中国宏观 GDP/社融"},
        {"slug": "gold", "description": "伦敦金价格"},
    ])
    assert "金融分析师" in prompt
    assert "禁止捏造" in prompt or "禁止捏造" in ANALYST_PERSONA
    assert "先给结论" in prompt
    assert "查不到" in prompt
    assert "/api/v1/macro/query" in prompt
    assert "/api/v1/tushare/" in FINDATA_MANIFEST
    assert "code=<6位A股代码(如300308)>" in FINDATA_MANIFEST
    assert "/api/v1/aspd/eps-forecast" in FINDATA_MANIFEST
    assert "moneyflow/minute|daily120" in FINDATA_MANIFEST
    assert "/api/v1/composite/onepage" in FINDATA_MANIFEST
    assert "ts_code=XXXX.SZ/.SH" in FINDATA_MANIFEST
    assert "codes=sz300308" in FINDATA_MANIFEST
    assert "/api/v1/tushare/us/quote/daily" in FINDATA_MANIFEST
    assert "ts_code=AAPL|SPY" in FINDATA_MANIFEST
    assert "/api/v1/tushare/index/quote/global" in FINDATA_MANIFEST
    assert "ts_code=SPX|IXIC|DJI" in FINDATA_MANIFEST
    assert "/api/v1/realtime/precious-metals" in FINDATA_MANIFEST
    assert "products=hf_XAU" in FINDATA_MANIFEST
    assert "/api/v1/tushare/spot/gold/daily" in FINDATA_MANIFEST
    assert "禁止 /api/v1/us/*" in FINDATA_MANIFEST or "禁止 /api/v1/us/quote" in FINDATA_MANIFEST
    assert MAX_TOOL_ROUNDS == 30
    assert SSE_HEARTBEAT_S == 10.0
    assert SSE_HEARTBEAT_S < LLM_WATCHDOG_S
    assert LLM_RETRY_TIMES == 1
    assert LLM_WATCHDOG_S < LLM_TIMEOUT_S
    assert TOOL_RESULT_LIMIT == 8000
    assert CONTEXT_BUDGET_CHARS == 800000
    assert CONTEXT_CRITICAL_RATIO == 0.6
    assert MAX_OUTPUT_TOKENS == 240000
    assert CLIENT_DISCONNECTED_CODE == "client_disconnected"
    assert "连接已断开" in CLIENT_DISCONNECTED_NOTE
    assert MAX_COMPRESS_ROUNDS == 2
    assert SKILL_DESC_LIMIT == 120
    assert "fin-data-macro" in prompt
    assert "gold" in prompt
    assert "read_skill" in prompt
    assert "jobs" in prompt.lower() or "禁止" in prompt


def test_whitelist_allows_readonly_get():
    ok, _ = is_readonly_allowed("GET", "/api/v1/tushare/macro/pmi")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/realtime/quotes")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/aspd/announcements")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/composite/onepage")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/kline")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/sources")
    assert ok
    ok, _ = is_readonly_allowed("POST", "/api/v1/macro/query")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/tushare/us/quote/daily")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/tushare/index/quote/global")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/realtime/precious-metals")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/tushare/spot/gold/daily")
    assert ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/composite/us-sentiment")
    assert ok
    denied, reason = is_readonly_allowed("GET", "/api/v1/us/quote")
    assert not denied
    assert "白名单" in reason


def test_whitelist_rejects_jobs_and_writes():
    ok, reason = is_readonly_allowed("GET", "/api/v1/jobs")
    assert not ok
    assert "jobs" in reason
    ok, _ = is_readonly_allowed("POST", "/api/v1/jobs/run")
    assert not ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/quality/report")
    assert not ok
    ok, _ = is_readonly_allowed("POST", "/api/v1/paper-trade/order")
    assert not ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/cron/jobs")
    assert not ok
    ok, _ = is_readonly_allowed("POST", "/api/v1/decision/run")
    assert not ok
    ok, _ = is_readonly_allowed("DELETE", "/api/v1/tushare/stock/basic")
    assert not ok


def test_whitelist_rejects_path_traversal_and_absolute_url():
    ok, _ = is_readonly_allowed("GET", "/api/v1/tushare/../jobs")
    assert not ok
    assert normalize_api_path("/api/v1/tushare/../jobs") is None
    ok, _ = is_readonly_allowed("GET", "http://evil.example/api/v1/tushare/stock/basic")
    assert not ok
    ok, _ = is_readonly_allowed("GET", "/api/v1/tushare/stock/basic?x=1")
    assert ok  # query stripped from path
    ok, _ = is_readonly_allowed("POST", "/api/v1/tushare/macro/pmi")
    assert not ok


def test_read_skill_ok_and_truncated(tmp_path: Path):
    slug_dir = tmp_path / "fin-data-macro"
    slug_dir.mkdir()
    (slug_dir / "SKILL.md").write_text("# 宏观\n" + ("data\n" * 20), encoding="utf-8")
    result = read_skill("fin-data-macro", skills_dir=tmp_path)
    assert result["ok"] is True
    assert "宏观" in result["content"]


def test_read_skill_rejects_traversal(tmp_path: Path):
    secret = tmp_path / "secret.md"
    secret.write_text("LEAK", encoding="utf-8")
    (tmp_path / "good-skill").mkdir()
    (tmp_path / "good-skill" / "SKILL.md").write_text("ok", encoding="utf-8")

    for slug in ("../secret", "..", "good-skill/../../secret", "A/B", "foo_bar", "UPPER"):
        result = read_skill(slug, skills_dir=tmp_path)
        assert result["ok"] is False, slug
        assert "LEAK" not in json.dumps(result)

    nested = read_skill("../../etc/passwd", skills_dir=tmp_path)
    assert nested["ok"] is False


def test_sse_event_format_and_error_branch():
    delta = format_sse("delta", {"text": "结论："})
    assert delta.startswith("event: delta\n")
    assert delta.endswith("\n\n")
    assert json.loads(delta.split("data: ", 1)[1].strip())["text"] == "结论："

    tool = format_sse("tool", {"name": "fin_data_query", "status": "start", "args": {"path": "/api/v1/kline"}})
    assert "event: tool" in tool
    payload = json.loads(tool.split("data: ", 1)[1].strip())
    assert payload["name"] == "fin_data_query"

    done = format_sse("done", {"ok": True})
    assert "event: done" in done

    err = format_sse("error", {"message": "大模型请求超时，请稍后重试。", "code": "timeout"})
    assert err.startswith("event: error\n")
    body = json.loads(err.split("data: ", 1)[1].strip())
    assert "超时" in body["message"]


def test_sse_generator_emits_error_when_not_configured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(tmp_path / "absent-llm-config.json"))
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(tmp_path / "absent-agim.json"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    chunks = asyncio.run(_collect(run_agent_loop("最近一期 CPI", [])))
    blob = "".join(chunks)
    assert "event: error" in blob
    assert "未配置大模型" in blob
    assert "llm_not_configured" in blob
    assert "DEEPSEEK_API_KEY" not in blob
    assert blob.endswith("\n\n")


def test_chat_endpoint_428_when_not_configured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(tmp_path / "absent-llm-config.json"))
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(tmp_path / "absent-agim.json"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-should-not-count")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    resp = client.post("/api/agent/chat", json={"message": "最近一期 CPI"})
    assert resp.status_code == 428
    data = resp.json()
    assert data["error"] == "未配置大模型"
    assert data["code"] == "llm_not_configured"
    assert missing_key_message() == data["error"]


async def _collect(agen):
    out = []
    async for item in agen:
        out.append(item)
    return out


def test_get_llm_api_key_ignores_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(tmp_path / "absent-llm-config.json"))
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(tmp_path / "absent-agim.json"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-llm")
    assert get_llm_api_key() == ""


def test_manifest_hint_matches_eps_forecast_and_moneyflow():
    eps = manifest_hint_for_path("/api/v1/aspd/eps-forecast")
    assert "eps-forecast" in eps
    assert "code=" in eps
    assert "300308" in eps
    mf = manifest_hint_for_path("/api/v1/aspd/moneyflow")
    assert "moneyflow" in mf
    assert "code=" in mf
    onepage = manifest_hint_for_path("/api/v1/composite/onepage")
    assert "composite/onepage" in onepage
    us_daily = manifest_hint_for_path("/api/v1/tushare/us/quote/daily")
    assert "tushare/us/quote/daily" in us_daily
    assert "ts_code=" in us_daily
    gold = manifest_hint_for_path("/api/v1/realtime/precious-metals")
    assert "precious-metals" in gold
    assert "hf_XAU" in gold
    alias = manifest_hint_for_path("/api/v1/us/quote")
    assert "tushare/us/quote/daily" in alias
    assert "symbol=" in alias


def test_4xx_result_summary_includes_body_and_hint():
    class FakeResp:
        status_code = 400
        text = '{"detail":"bad_code"}'

        def json(self):
            return {"detail": "bad_code"}

    class FakeHttp:
        async def get(self, *a, **k):
            return FakeResp()

        async def aclose(self):
            pass

    result = asyncio.run(fin_data_query(
        "/api/v1/aspd/eps-forecast",
        params={"ts_code": "300308.SZ"},
        client=FakeHttp(),
    ))
    assert result["ok"] is False
    assert result["status"] == 400
    assert "hint" in result
    assert "code=" in result["hint"]
    summary = _summarize_tool_result(result, path="/api/v1/aspd/eps-forecast")
    assert "bad_code" in summary
    assert "hint:" in summary
    assert "code=" in summary
    assert "300308" in summary or "6位" in summary


def test_tool_rounds_exhausted_emits_done_not_error(monkeypatch: pytest.MonkeyPatch):
    async def fake_stream(client, messages, *, tools=None):
        if tools:
            yield {
                "type": "tool_calls",
                "tool_calls": [{
                    "id": "call_keep",
                    "type": "function",
                    "function": {
                        "name": "fin_data_query",
                        "arguments": json.dumps({
                            "path": "/api/v1/tushare/stock/basic",
                            "params": {"ts_code": "300308.SZ"},
                        }),
                    },
                }],
            }
            return
        yield {"type": "delta", "text": "中际旭创：基于已收集数据，短期景气向上。"}
        yield {"type": "stop"}

    async def fake_execute(name, arguments):
        return {"ok": True, "data": {"count": 1, "name": "中际旭创"}}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    monkeypatch.setattr("api.agent_chat.execute_tool", fake_execute)

    chunks = asyncio.run(_collect(run_agent_loop("分析下这只股票：300308", [])))
    blob = "".join(chunks)
    assert "event: done" in blob
    assert "工具调用轮次已达上限" not in blob
    assert ROUNDS_EXHAUSTED_HINT in blob
    assert "中际旭创" in blob
    assert blob.endswith("\n\n")


def test_4xx_sse_result_summary_has_hint(monkeypatch: pytest.MonkeyPatch):
    class FakeResp:
        status_code = 400
        text = '{"detail":"bad_code"}'

        def json(self):
            return {"detail": "bad_code"}

    class FakeHttp:
        async def get(self, *a, **k):
            return FakeResp()

        async def aclose(self):
            pass

    from api import agent_chat as ac

    orig_query = ac.fin_data_query

    async def wrapped(path, method="GET", params=None, json_body=None, *, client=None):
        return await orig_query(path, method, params, json_body, client=FakeHttp())

    called = {"n": 0}

    async def fake_stream(client, messages, *, tools=None):
        if tools and called["n"] == 0:
            called["n"] += 1
            yield {
                "type": "tool_calls",
                "tool_calls": [{
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "fin_data_query",
                        "arguments": json.dumps({
                            "path": "/api/v1/aspd/eps-forecast",
                            "params": {"ts_code": "300308.SZ"},
                        }),
                    },
                }],
            }
            return
        yield {"type": "delta", "text": "一致预期参数错误，已改用 code。"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.fin_data_query", wrapped)
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)

    chunks = asyncio.run(_collect(run_agent_loop("分析 300308 一致预期", [])))
    blob = "".join(chunks)
    assert "event: tool" in blob
    assert "bad_code" in blob
    assert "hint:" in blob
    assert "code=" in blob
    assert "event: done" in blob


def test_trim_messages_keeps_recent_turns():
    messages: list[dict] = [{"role": "system", "content": "SYS"}]
    for i in range(12):
        messages.append({"role": "user", "content": f"u{i}-" + ("x" * 1800)})
        messages.append({
            "role": "assistant",
            "content": f"a{i}-" + ("y" * 1800),
            "tool_calls": [{
                "id": f"c{i}",
                "type": "function",
                "function": {"name": "fin_data_query", "arguments": "{}"},
            }],
        })
        messages.append({
            "role": "tool",
            "tool_call_id": f"c{i}",
            "content": f"t{i}-" + ("z" * 1800),
        })
    assert messages_char_count(messages) > 20000
    out, trimmed = trim_messages_to_budget(messages, budget=20000)
    assert trimmed is True
    assert out[0]["role"] == "system"
    assert out[0]["content"] == "SYS"
    blob = json.dumps(out, ensure_ascii=False)
    assert "u11-" in blob
    assert "t11-" in blob
    assert "u0-" not in blob
    assert "t0-" not in blob
    assert messages_char_count(out) <= 20000


def test_skill_description_truncated_to_120():
    long_desc = "甲" * 200
    assert len(_skill_description(f"description: {long_desc}")) == SKILL_DESC_LIMIT
    prompt = build_system_prompt(skills=[{"slug": "fin-data-macro", "description": long_desc}])
    assert long_desc not in prompt
    assert ("甲" * SKILL_DESC_LIMIT) in prompt
    assert ("甲" * (SKILL_DESC_LIMIT + 1)) not in prompt
    assert prompt.count("甲") == SKILL_DESC_LIMIT


def test_over_budget_tool_result_triggers_finalize(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("api.agent_chat.build_system_prompt", lambda skills=None: "分析师。")
    monkeypatch.setattr("api.agent_chat.CONTEXT_BUDGET_CHARS", 900)
    called = {"n": 0}

    async def fake_stream(client, messages, *, tools=None):
        if tools:
            called["n"] += 1
            yield {
                "type": "tool_calls",
                "tool_calls": [{
                    "id": f"call_{called['n']}",
                    "type": "function",
                    "function": {
                        "name": "fin_data_query",
                        "arguments": json.dumps({
                            "path": "/api/v1/tushare/stock/basic",
                            "params": {"ts_code": "300308.SZ"},
                        }),
                    },
                }],
            }
            return
        yield {"type": "delta", "text": "中际旭创：基于现有数据给出结论。"}
        yield {"type": "stop"}

    async def fake_execute(name, arguments):
        return {"ok": True, "data": {"blob": "W" * 20000, "name": "中际旭创"}}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    monkeypatch.setattr("api.agent_chat.execute_tool", fake_execute)

    chunks = asyncio.run(_collect(run_agent_loop("分析下这只股票：300308", [])))
    blob = "".join(chunks)
    assert CONTEXT_FORCE_FINALIZE_HINT in blob
    assert "event: done" in blob
    assert "中际旭创" in blob
    assert called["n"] == 1
    assert "event: error" not in blob


def test_stream_llm_turn_4xx_includes_body(monkeypatch: pytest.MonkeyPatch):
    class FakeResp:
        status_code = 400

        async def aread(self):
            return (
                b'{"error":{"message":"This model maximum context length is 65536 tokens"}}'
            )

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class FakeClient:
        def stream(self, *a, **k):
            return FakeResp()

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.get_llm_base_url", lambda: "http://llm.test")
    monkeypatch.setattr("api.agent_chat.get_llm_model", lambda: "deepseek-v4-flash")

    events = asyncio.run(_collect(stream_llm_turn(
        FakeClient(),
        [{"role": "user", "content": "hi"}],
        tools=None,
    )))
    assert events
    ev = events[0]
    assert ev["type"] == "error"
    assert "HTTP 400" in ev["message"]
    assert "maximum context length" in ev["message"]
    assert ev["http_status"] == 502


def test_append_within_budget_overflow_on_huge_extra():
    base = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "分析 300308"},
    ]
    extra = [
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "Z" * 8000},
    ]
    out, trimmed, overflow = append_within_budget(base, extra, budget=500)
    assert overflow is True
    assert messages_char_count(out) <= 500
    assert trimmed is True or overflow is True


def test_context_is_critical_at_ratio():
    msgs = [{"role": "user", "content": "x" * 80}]
    assert context_is_critical(msgs, budget=100, ratio=0.8) is True
    assert context_is_critical([{"role": "user", "content": "short"}], budget=100, ratio=0.8) is False


def test_compress_history_keeps_system_and_recent_turns(monkeypatch: pytest.MonkeyPatch):
    messages = [
        {"role": "system", "content": "SYS-KEEP"},
        {"role": "user", "content": "old-user-1 数字 3.14"},
        {"role": "assistant", "content": "old-asst-1"},
        {"role": "user", "content": "old-user-2"},
        {"role": "assistant", "content": "old-asst-2 结论：看多"},
        {"role": "user", "content": "recent-user"},
        {"role": "assistant", "content": "recent-asst"},
        {"role": "user", "content": "latest-user"},
        {"role": "assistant", "content": "latest-asst"},
    ]

    async def fake_stream(client, msgs, *, tools=None):
        assert tools is None
        assert msgs[0]["content"] == COMPRESS_INSTRUCTION
        blob = json.dumps(msgs, ensure_ascii=False)
        assert "old-user-1" in blob
        assert "3.14" in blob
        assert "latest-user" not in blob
        yield {"type": "delta", "text": "- 关键：EPS 1.23\n- 工具结论：景气向上"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    out, ok = asyncio.run(compress_history(messages, client=object()))  # type: ignore[arg-type]
    assert ok is True
    assert out[0]["role"] == "system"
    assert out[0]["content"] == "SYS-KEEP"
    assert out[1]["role"] == "user"
    assert out[1]["content"].startswith("【历史对话摘要】")
    assert "EPS 1.23" in out[1]["content"]
    blob = json.dumps(out, ensure_ascii=False)
    assert "recent-user" in blob
    assert "latest-user" in blob
    assert "latest-asst" in blob
    assert "old-user-1" not in blob
    assert "old-asst-1" not in blob
    assert "old-user-2" not in blob


def test_compress_failure_falls_back_to_trim(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("api.agent_chat.build_system_prompt", lambda skills=None: "分析师。")
    monkeypatch.setattr("api.agent_chat.CONTEXT_BUDGET_CHARS", 1800)
    monkeypatch.setattr("api.agent_chat.CONTEXT_CRITICAL_RATIO", 0.3)

    history = []
    from api.agent_chat import ChatHistoryItem
    for i in range(6):
        history.append(ChatHistoryItem(role="user", content=f"old-u{i}-" + ("x" * 220)))
        history.append(ChatHistoryItem(role="assistant", content=f"old-a{i}-" + ("y" * 220)))

    called = {"tools": 0, "compress": 0}

    async def fake_stream(client, messages, *, tools=None):
        sys0 = (messages[0].get("content") or "") if messages else ""
        if tools is None and COMPRESS_INSTRUCTION in sys0:
            called["compress"] += 1
            yield {
                "type": "error",
                "message": "大模型接口错误 HTTP 400：maximum context length",
                "http_status": 502,
            }
            return
        if tools:
            called["tools"] += 1
            yield {"type": "delta", "text": "中际旭创：压缩失败后仍正常收口。"}
            yield {"type": "stop"}
            return
        yield {"type": "delta", "text": "最终结论。"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)

    chunks = asyncio.run(_collect(run_agent_loop("分析下这只股票：300308", history)))
    blob = "".join(chunks)
    assert called["compress"] >= 1
    assert "event: done" in blob
    assert "event: error" not in blob
    assert "中际旭创" in blob
    assert CONTEXT_COMPRESSED_HINT not in blob
    assert CONTEXT_TRIMMED_HINT in blob


def test_compress_does_not_consume_tool_rounds(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("api.agent_chat.build_system_prompt", lambda skills=None: "分析师。")
    monkeypatch.setattr("api.agent_chat.MAX_TOOL_ROUNDS", 1)
    monkeypatch.setattr("api.agent_chat.context_is_critical", lambda messages, budget=None, ratio=None: True)

    from api.agent_chat import ChatHistoryItem
    history = []
    for i in range(3):
        history.append(ChatHistoryItem(role="user", content=f"old-u{i}"))
        history.append(ChatHistoryItem(role="assistant", content=f"old-a{i}"))

    counts = {"tools": 0, "compress": 0, "execute": 0}

    async def fake_stream(client, messages, *, tools=None):
        sys0 = (messages[0].get("content") or "") if messages else ""
        if tools is None and COMPRESS_INSTRUCTION in sys0:
            counts["compress"] += 1
            yield {"type": "delta", "text": "- 摘要：已收集 300308 基本面"}
            yield {"type": "stop"}
            return
        if tools:
            counts["tools"] += 1
            yield {
                "type": "tool_calls",
                "tool_calls": [{
                    "id": f"call_{counts['tools']}",
                    "type": "function",
                    "function": {
                        "name": "fin_data_query",
                        "arguments": json.dumps({
                            "path": "/api/v1/tushare/stock/basic",
                            "params": {"ts_code": "300308.SZ"},
                        }),
                    },
                }],
            }
            return
        yield {"type": "delta", "text": "中际旭创：基于已收集数据总结。"}
        yield {"type": "stop"}

    async def fake_execute(name, arguments):
        counts["execute"] += 1
        return {"ok": True, "data": {"count": 1, "name": "中际旭创"}}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    monkeypatch.setattr("api.agent_chat.execute_tool", fake_execute)

    chunks = asyncio.run(_collect(run_agent_loop("分析下这只股票：300308", history)))
    blob = "".join(chunks)
    assert counts["compress"] >= 1
    assert counts["execute"] == 1
    assert CONTEXT_COMPRESSED_HINT in blob
    assert ROUNDS_EXHAUSTED_HINT in blob
    assert "event: done" in blob
    assert "event: error" not in blob


def test_critical_triggers_compress_in_loop(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("api.agent_chat.build_system_prompt", lambda skills=None: "分析师。")
    monkeypatch.setattr("api.agent_chat.CONTEXT_BUDGET_CHARS", 2400)
    monkeypatch.setattr("api.agent_chat.CONTEXT_CRITICAL_RATIO", 0.4)

    from api.agent_chat import ChatHistoryItem
    history = []
    for i in range(5):
        history.append(ChatHistoryItem(role="user", content=f"hist-u{i}-" + ("q" * 180)))
        history.append(ChatHistoryItem(role="assistant", content=f"hist-a{i}-" + ("w" * 180)))

    seen = {"old_in_compress": False}

    async def fake_stream(client, messages, *, tools=None):
        sys0 = (messages[0].get("content") or "") if messages else ""
        if tools is None and COMPRESS_INSTRUCTION in sys0:
            blob = json.dumps(messages, ensure_ascii=False)
            if "hist-u0-" in blob:
                seen["old_in_compress"] = True
            yield {"type": "delta", "text": "- 历史要点：关注 300308"}
            yield {"type": "stop"}
            return
        if tools:
            yield {"type": "delta", "text": "结论：压缩后继续分析。"}
            yield {"type": "stop"}
            return
        yield {"type": "delta", "text": "最终。"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)

    chunks = asyncio.run(_collect(run_agent_loop("分析下这只股票：300308", history)))
    blob = "".join(chunks)
    assert seen["old_in_compress"] is True
    assert CONTEXT_COMPRESSED_HINT in blob
    assert "结论：压缩后继续分析" in blob
    assert "event: done" in blob


def _assert_llm_messages_legal(messages: list[dict]) -> None:
    """DeepSeek / OpenAI：tool 必须带 tool_call_id 且紧跟对应 assistant.tool_calls。"""
    pending: set[str] = set()
    for msg in messages:
        role = msg.get("role")
        if role == "tool":
            tid = msg.get("tool_call_id")
            assert tid, f"tool missing tool_call_id: {msg}"
            assert tid in pending, f"orphan tool_call_id={tid}"
            pending.discard(tid)
        elif role == "assistant":
            assert not pending, f"unanswered tool_calls before next assistant: {pending}"
            pending = {
                str(tc.get("id"))
                for tc in (msg.get("tool_calls") or [])
                if isinstance(tc, dict) and tc.get("id")
            }
        else:
            assert not pending, f"unanswered tool_calls before {role}: {pending}"
    assert not pending, f"unanswered tool_calls at end: {pending}"


def test_sanitize_drops_tool_without_tool_call_id():
    msgs = [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "CPI"},
        {"role": "tool", "content": "orphan-no-id"},
        {"role": "assistant", "content": "答"},
    ]
    out = sanitize_messages(msgs)
    assert not any(m.get("role") == "tool" for m in out)
    _assert_llm_messages_legal(out)


def test_sanitize_strips_unanswered_tool_calls():
    msgs = [
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "c1",
                "type": "function",
                "function": {"name": "fin_data_query", "arguments": "{}"},
            }],
        },
        {"role": "user", "content": "followup"},
    ]
    out = sanitize_messages(msgs)
    asst = next(m for m in out if m.get("role") == "assistant")
    assert not asst.get("tool_calls")
    assert asst.get("content") is not None
    _assert_llm_messages_legal(out)


def test_sanitize_cleans_orphan_tool_after_trim_boundary():
    leftover = [
        {"role": "system", "content": "S"},
        {"role": "tool", "tool_call_id": "c0", "content": "orphaned after cut"},
        {"role": "user", "content": "new"},
        {"role": "assistant", "content": "ok"},
    ]
    out = sanitize_messages(leftover)
    assert not any(m.get("role") == "tool" for m in out)
    _assert_llm_messages_legal(out)


def test_trim_boundary_cut_orphan_tool_is_sanitized():
    messages = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": "need-data",
            "tool_calls": [{
                "id": "c0",
                "type": "function",
                "function": {"name": "f", "arguments": "{}"},
            }],
        },
        {"role": "tool", "tool_call_id": "c0", "content": "Z" * 8000},
    ]
    out, trimmed = trim_messages_to_budget(messages, budget=400)
    assert trimmed is True
    _assert_llm_messages_legal(out)
    assert not any(m.get("role") == "tool" for m in out)


def test_history_tool_without_id_second_round_ok(monkeypatch: pytest.MonkeyPatch):
    from api.agent_chat import ChatHistoryItem

    monkeypatch.setattr("api.agent_chat.build_system_prompt", lambda skills=None: "分析师。")
    captured: list[list[dict]] = []

    async def fake_stream(client, messages, *, tools=None):
        captured.append([dict(m) for m in messages])
        _assert_llm_messages_legal(messages)
        yield {"type": "delta", "text": "第二轮正常"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)

    history = [
        ChatHistoryItem(role="user", content="最近一期CPI"),
        ChatHistoryItem(role="tool", content="cpi=0.1"),
        ChatHistoryItem(role="assistant", content="CPI 已公布"),
    ]
    chunks = asyncio.run(_collect(run_agent_loop("再展开一点", history)))
    blob = "".join(chunks)
    assert "event: done" in blob
    assert "event: error" not in blob
    assert captured
    assert not any(m.get("role") == "tool" and not m.get("tool_call_id") for m in captured[0])
    assert "第二轮正常" in blob


def test_two_round_history_with_complete_tools_legal(monkeypatch: pytest.MonkeyPatch):
    from api.agent_chat import ChatHistoryItem

    monkeypatch.setattr("api.agent_chat.build_system_prompt", lambda skills=None: "分析师。")
    captured: list[list[dict]] = []

    async def fake_stream(client, messages, *, tools=None):
        captured.append([dict(m) for m in messages])
        _assert_llm_messages_legal(messages)
        yield {"type": "delta", "text": "连贯分析"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)

    history = [
        ChatHistoryItem(role="user", content="最近一期CPI"),
        ChatHistoryItem(
            role="assistant",
            content="",
            tool_calls=[{
                "id": "call_cpi",
                "type": "function",
                "function": {
                    "name": "fin_data_query",
                    "arguments": '{"path":"/api/v1/macro/query"}',
                },
            }],
        ),
        ChatHistoryItem(
            role="tool",
            tool_call_id="call_cpi",
            name="fin_data_query",
            content="cpi=0.1",
        ),
        ChatHistoryItem(role="assistant", content="最近一期CPI为0.1"),
    ]
    chunks = asyncio.run(_collect(run_agent_loop("再对比 PPI", history)))
    blob = "".join(chunks)
    assert "event: done" in blob
    assert "event: error" not in blob
    assert captured
    assert any(
        m.get("role") == "tool" and m.get("tool_call_id") == "call_cpi"
        for m in captured[0]
    )
    assert "连贯分析" in blob


def _sse_error_payloads(chunks: list[str]) -> list[dict]:
    out: list[dict] = []
    for chunk in chunks:
        if "event: error" not in chunk:
            continue
        raw = chunk.split("data: ", 1)[1].strip()
        out.append(json.loads(raw))
    return out


def test_parse_tool_args_invalid_json_returns_empty():
    assert _parse_tool_args("{not-json") == {}
    assert _parse_tool_args("[1,2]") == {}
    assert _parse_tool_args('{"path":"/x"}') == {"path": "/x"}


def test_run_agent_loop_internal_exception_becomes_sse_error(monkeypatch: pytest.MonkeyPatch):
    def boom(raw: str):
        raise json.JSONDecodeError("bad", raw or "{}", 0)

    async def fake_stream(client, messages, *, tools=None):
        yield {
            "type": "tool_calls",
            "tool_calls": [{
                "id": "c1",
                "type": "function",
                "function": {"name": "fin_data_query", "arguments": "{not-json"},
            }],
        }

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    monkeypatch.setattr("api.agent_chat._parse_tool_args", boom)

    chunks = asyncio.run(_collect(run_agent_loop("最近一期CPI", [])))
    blob = "".join(chunks)
    errs = _sse_error_payloads(chunks)
    assert errs, blob
    assert errs[-1]["code"] == SERVER_ERROR_CODE
    assert errs[-1]["detail"] == "JSONDecodeError"
    assert SERVER_ERROR_MSG in errs[-1]["message"]
    assert "sk-test" not in blob


def test_execute_tool_unexpected_keeps_session(monkeypatch: pytest.MonkeyPatch):
    called = {"n": 0}

    async def boom_query(*a, **k):
        raise RuntimeError("tool exploded")

    async def fake_stream(client, messages, *, tools=None):
        if tools and called["n"] == 0:
            called["n"] += 1
            yield {
                "type": "tool_calls",
                "tool_calls": [{
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "fin_data_query",
                        "arguments": json.dumps({"path": "/api/v1/macro/query"}),
                    },
                }],
            }
            return
        yield {"type": "delta", "text": "工具失败后仍继续给出结论。"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    monkeypatch.setattr("api.agent_chat.fin_data_query", boom_query)

    chunks = asyncio.run(_collect(run_agent_loop("最近一期CPI", [])))
    blob = "".join(chunks)
    assert "event: tool" in blob
    assert "工具执行异常" in blob
    assert "RuntimeError" in blob
    assert "event: done" in blob
    assert "工具失败后仍继续" in blob
    assert SERVER_ERROR_CODE not in blob


def test_event_generator_fallback_sse_error(monkeypatch: pytest.MonkeyPatch):
    async def boom_loop(*a, **k):
        raise RuntimeError("assembly boom")
        if False:  # noqa: SIM114
            yield ""

    monkeypatch.setattr("api.agent_chat.is_llm_configured", lambda: True)
    monkeypatch.setattr("api.agent_chat.run_agent_loop", boom_loop)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    resp = client.post("/api/agent/chat", json={"message": "最近一期CPI"})
    assert resp.status_code == 200
    assert "event: error" in resp.text
    payload = json.loads(resp.text.split("data: ", 1)[1].strip())
    assert payload["code"] == SERVER_ERROR_CODE
    assert payload["detail"] == "RuntimeError"
    assert SERVER_ERROR_MSG in payload["message"]


def test_agent_chat_log_omits_api_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from api import agent_chat as ac

    log_path = tmp_path / "agent-chat.log"
    assert configure_agent_chat_file_log(log_path) == log_path
    secret = "sk-super-secret-test-key-xyz"

    async def fake_stream(client, messages, *, tools=None):
        yield {"type": "delta", "text": "ok"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: secret)
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    chunks = asyncio.run(_collect(run_agent_loop("最近一期CPI", [])))
    assert "event: done" in "".join(chunks)

    def boom(raw: str):
        raise RuntimeError("log-path-boom")

    async def fake_stream_boom(client, messages, *, tools=None):
        yield {
            "type": "tool_calls",
            "tool_calls": [{
                "id": "c1",
                "type": "function",
                "function": {"name": "fin_data_query", "arguments": "{}"},
            }],
        }

    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream_boom)
    monkeypatch.setattr("api.agent_chat._parse_tool_args", boom)
    chunks2 = asyncio.run(_collect(run_agent_loop("再问一次", [])))
    assert SERVER_ERROR_CODE in "".join(chunks2)

    for h in ac.logger.handlers:
        h.flush()
    text = log_path.read_text(encoding="utf-8")
    assert secret not in text
    assert "sk-super-secret" not in text
    assert "run_agent_loop failed" in text
    assert "RuntimeError" in text
    assert "Authorization" not in text


# ─── P0/P1 稳定性：重试 / 空回复 / watchdog / request-id / fin-data 5xx ─


def test_parse_retry_after_delta_and_http_date():
    assert parse_retry_after("2") == 2.0
    assert parse_retry_after("1.5") == 1.5
    assert parse_retry_after("") is None
    assert parse_retry_after("nope") is None
    from datetime import datetime, timezone, timedelta
    from email.utils import format_datetime

    future = datetime.now(timezone.utc) + timedelta(seconds=4)
    secs = parse_retry_after(format_datetime(future, usegmt=True))
    assert secs is not None
    assert 2.0 <= secs <= 6.0


def test_compute_backoff_honors_retry_after_floor_and_cap():
    assert compute_backoff_s(1, None, jitter=1.0) == 0.25
    assert compute_backoff_s(1, 2.0, jitter=1.0) == 2.0
    assert compute_backoff_s(1, 30.0, jitter=1.0) == 5.0
    assert is_transient_http(503) is True
    assert is_transient_http(429) is True
    assert is_transient_http(400) is False
    assert is_transient_http(500) is False


class _SeqStreamClient:
    """httpx.stream 替身：按序返回若干 FakeResp。"""

    def __init__(self, factories):
        self.factories = list(factories)
        self.calls = 0

    def stream(self, *a, **k):
        self.calls += 1
        return self.factories[min(self.calls - 1, len(self.factories) - 1)]()


class _HttpResp:
    def __init__(self, status_code, body=b"", lines=None, headers=None):
        self.status_code = status_code
        self._body = body
        self._lines = lines or []
        self.headers = headers or {}

    async def aread(self):
        return self._body

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _ok_sse_lines(text="CPI 为 0.1"):
    return [
        f'data: {{"choices":[{{"delta":{{"content":"{text}"}},"finish_reason":null}}]}}',
        'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]


def test_llm_transient_503_retries_then_succeeds(monkeypatch: pytest.MonkeyPatch):
    client = _SeqStreamClient([
        lambda: _HttpResp(503, body=b'{"error":"unavailable"}'),
        lambda: _HttpResp(200, lines=_ok_sse_lines()),
    ])
    slept: list[float] = []

    async def fake_sleep(s, *a, **k):
        slept.append(s)

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.get_llm_base_url", lambda: "http://llm.test")
    monkeypatch.setattr("api.agent_chat.get_llm_model", lambda: "deepseek-v4-flash")
    monkeypatch.setattr("api.agent_chat.asyncio.sleep", fake_sleep)

    events = asyncio.run(_collect(stream_llm_turn(
        client,  # type: ignore[arg-type]
        [{"role": "user", "content": "hi"}],
        tools=None,
    )))
    assert client.calls == 2
    assert slept
    assert any(e.get("type") == "delta" and "CPI" in (e.get("text") or "") for e in events)
    assert events[-1].get("type") == "stop"


def test_llm_429_exhausted_no_third_retry(monkeypatch: pytest.MonkeyPatch):
    client = _SeqStreamClient([
        lambda: _HttpResp(429, body=b'{"error":"rate"}', headers={"retry-after": "0"}),
        lambda: _HttpResp(429, body=b'{"error":"rate"}', headers={"retry-after": "0"}),
        lambda: _HttpResp(200, lines=_ok_sse_lines("should-not-reach")),
    ])

    async def fake_sleep(s, *a, **k):
        return None

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.get_llm_base_url", lambda: "http://llm.test")
    monkeypatch.setattr("api.agent_chat.get_llm_model", lambda: "deepseek-v4-flash")
    monkeypatch.setattr("api.agent_chat.asyncio.sleep", fake_sleep)

    events = asyncio.run(_collect(stream_llm_turn(
        client,  # type: ignore[arg-type]
        [{"role": "user", "content": "hi"}],
        tools=None,
    )))
    assert client.calls == 2
    assert events
    ev = events[-1]
    assert ev["type"] == "error"
    assert ev["message"] == RATE_LIMIT_MSG
    assert ev.get("status") == 429


def test_llm_abort_error_never_retries(monkeypatch: pytest.MonkeyPatch):
    import httpx as _httpx

    class AbortError(_httpx.RequestError):
        def __init__(self):
            super().__init__("aborted", request=_httpx.Request("POST", "http://llm.test"))

    class Boom:
        async def __aenter__(self):
            raise AbortError()

        async def __aexit__(self, *exc):
            return False

    class FakeClient:
        def __init__(self):
            self.calls = 0

        def stream(self, *a, **k):
            self.calls += 1
            return Boom()

    client = FakeClient()
    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.get_llm_base_url", lambda: "http://llm.test")
    monkeypatch.setattr("api.agent_chat.get_llm_model", lambda: "deepseek-v4-flash")

    with pytest.raises(AbortError):
        asyncio.run(_collect(stream_llm_turn(
            client,  # type: ignore[arg-type]
            [{"role": "user", "content": "hi"}],
            tools=None,
        )))
    assert client.calls == 1


def test_empty_reply_main_loop_error(monkeypatch: pytest.MonkeyPatch):
    async def fake_stream(client, messages, *, tools=None):
        yield {"type": "delta", "text": "   \n"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    chunks = asyncio.run(_collect(run_agent_loop("最近一期CPI", [])))
    blob = "".join(chunks)
    assert "event: error" in blob
    assert EMPTY_REPLY_MSG in blob
    assert "empty_reply" in blob
    assert "event: done" not in blob


def test_finish_reason_length_and_content_filter(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.get_llm_base_url", lambda: "http://llm.test")
    monkeypatch.setattr("api.agent_chat.get_llm_model", lambda: "deepseek-v4-flash")

    def run_with(reason: str):
        client = _SeqStreamClient([
            lambda r=reason: _HttpResp(200, lines=[
                'data: {"choices":[{"delta":{"content":"部分"},"finish_reason":null}]}',
                f'data: {{"choices":[{{"delta":{{}},"finish_reason":"{r}"}}]}}',
                "data: [DONE]",
            ]),
        ])
        return asyncio.run(_collect(stream_llm_turn(
            client,  # type: ignore[arg-type]
            [{"role": "user", "content": "hi"}],
            tools=None,
        )))

    evs = run_with("length")
    assert any(e.get("code") == "length" and e.get("message") == LENGTH_TRUNCATED_MSG for e in evs)
    evs2 = run_with("content_filter")
    assert any(
        e.get("code") == "content_filter" and e.get("message") == CONTENT_FILTER_MSG
        for e in evs2
    )


def test_no_delta_watchdog_triggers_finalize(monkeypatch: pytest.MonkeyPatch):
    called = {"n": 0}

    async def fake_stream(client, messages, *, tools=None):
        called["n"] += 1
        if tools:
            yield {"type": "watchdog"}
            return
        yield {"type": "delta", "text": "基于已收集数据：先给结论。"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    chunks = asyncio.run(_collect(run_agent_loop("最近一期CPI", [])))
    blob = "".join(chunks)
    assert WATCHDOG_FINALIZE_HINT in blob
    assert "基于已收集数据" in blob
    assert "event: done" in blob
    assert "event: error" not in blob
    assert called["n"] == 2


def test_stream_llm_watchdog_on_gap_after_first_token(monkeypatch: pytest.MonkeyPatch):
    class GapResp(_HttpResp):
        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":null}]}'
            await asyncio.sleep(30)
            yield 'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}'

    monkeypatch.setattr("api.agent_chat.LLM_WATCHDOG_S", 0.05)
    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.get_llm_base_url", lambda: "http://llm.test")
    monkeypatch.setattr("api.agent_chat.get_llm_model", lambda: "deepseek-v4-flash")
    client = _SeqStreamClient([lambda: GapResp(200)])
    events = asyncio.run(_collect(stream_llm_turn(
        client,  # type: ignore[arg-type]
        [{"role": "user", "content": "hi"}],
        tools=None,
    )))
    assert any(e.get("type") == "delta" and e.get("text") == "hi" for e in events)
    assert any(e.get("type") == "watchdog" for e in events)


def test_sse_heartbeat_emits_comment_while_idle():
    async def slow():
        await asyncio.sleep(0.12)
        yield format_sse("status", {"state": "thinking"})
        yield format_sse("done", {"ok": True})

    chunks = asyncio.run(_collect(iter_with_sse_heartbeat(slow(), interval=0.04)))
    blob = "".join(chunks)
    assert ": keepalive" in blob
    assert "event: done" in blob
    assert format_sse_comment() in blob


def test_us_alias_path_rejected_with_hint():
    result = asyncio.run(fin_data_query("/api/v1/us/quote", params={"symbol": "SPY"}))
    assert result["ok"] is False
    assert "白名单" in result["error"]
    assert "tushare/us/quote/daily" in result.get("hint", "")


def test_stream_llm_watchdog_on_hang(monkeypatch: pytest.MonkeyPatch):
    class HangResp(_HttpResp):
        async def aiter_lines(self):
            await asyncio.sleep(30)
            if False:
                yield ""

    monkeypatch.setattr("api.agent_chat.LLM_WATCHDOG_S", 0.05)
    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.get_llm_base_url", lambda: "http://llm.test")
    monkeypatch.setattr("api.agent_chat.get_llm_model", lambda: "deepseek-v4-flash")
    client = _SeqStreamClient([lambda: HangResp(200)])
    events = asyncio.run(_collect(stream_llm_turn(
        client,  # type: ignore[arg-type]
        [{"role": "user", "content": "hi"}],
        tools=None,
    )))
    assert any(e.get("type") == "watchdog" for e in events)


def test_request_id_on_every_log_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import re as _re
    from api import agent_chat as ac

    log_path = tmp_path / "agent-chat.log"
    assert configure_agent_chat_file_log(log_path) == log_path

    async def fake_stream(client, messages, *, tools=None):
        yield {"type": "delta", "text": "ok"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.is_llm_configured", lambda: True)
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    resp = client.post("/api/agent/chat", json={"message": "最近一期CPI"})
    assert resp.status_code == 200
    assert "event: done" in resp.text

    for h in ac.logger.handlers:
        h.flush()
    text = log_path.read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    assert lines
    rid_re = _re.compile(r" rid=([0-9a-f]{8}) ")
    rids = []
    for ln in lines:
        m = rid_re.search(ln)
        assert m, ln
        rids.append(m.group(1))
    assert len(set(rids)) == 1
    assert "chat start" in text
    assert "chat done" in text
    assert "loop start" in text


def test_event_generator_logs_client_disconnect(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from api import agent_chat as ac
    from starlette.requests import Request as StarletteRequest

    log_path = tmp_path / "agent-chat.log"
    configure_agent_chat_file_log(log_path)

    async def fake_stream(client, messages, *, tools=None):
        yield {"type": "delta", "text": "部分"}
        yield {"type": "stop"}

    async def always_disconnected(self):
        return True

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.is_llm_configured", lambda: True)
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)
    monkeypatch.setattr(StarletteRequest, "is_disconnected", always_disconnected)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    resp = client.post("/api/agent/chat", json={"message": "最近一期CPI"})
    assert resp.status_code == 200
    assert "event: done" in resp.text
    assert CLIENT_DISCONNECTED_NOTE in resp.text
    assert CLIENT_DISCONNECTED_CODE in resp.text
    assert (resp.headers.get("connection") or "").lower() != "keep-alive"
    for h in ac.logger.handlers:
        h.flush()
    text = log_path.read_text(encoding="utf-8")
    assert "client disconnected" in text
    assert '"ok":false' in resp.text.replace(" ", "")
    assert _re_rid(text)


def test_run_agent_loop_cancelled_sends_done(monkeypatch: pytest.MonkeyPatch):
    async def boom_cancel(client, messages, *, tools=None):
        yield {"type": "delta", "text": "部分"}
        raise asyncio.CancelledError()

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", boom_cancel)
    chunks = asyncio.run(_collect(run_agent_loop("最近一期CPI", [])))
    blob = "".join(chunks)
    assert "event: done" in blob
    assert CLIENT_DISCONNECTED_CODE in blob
    assert CLIENT_DISCONNECTED_NOTE in blob
    assert '"ok":false' in blob.replace(" ", "")


def test_event_generator_cancelled_sends_done(monkeypatch: pytest.MonkeyPatch):
    async def boom_cancel(*a, **k):
        yield format_sse("delta", {"text": "x"})
        raise asyncio.CancelledError()

    monkeypatch.setattr("api.agent_chat.is_llm_configured", lambda: True)
    monkeypatch.setattr("api.agent_chat.run_agent_loop", boom_cancel)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    resp = client.post("/api/agent/chat", json={"message": "最近一期CPI"})
    assert resp.status_code == 200
    compact = resp.text.replace(" ", "")
    assert "event: done" in resp.text
    assert CLIENT_DISCONNECTED_CODE in resp.text
    assert '"ok":false' in compact


def _re_rid(text: str) -> bool:
    import re as _re
    return bool(_re.search(r" rid=[0-9a-f]{8} ", text))


def test_fin_data_5xx_retries_once():
    calls = {"n": 0}

    class R503:
        status_code = 503
        text = "down"

        def json(self):
            raise ValueError("no json")

    class R200:
        status_code = 200
        text = '{"ok":true}'

        def json(self):
            return {"ok": True, "count": 1}

    class FakeHttp:
        async def get(self, *a, **k):
            calls["n"] += 1
            return R503() if calls["n"] == 1 else R200()

        async def aclose(self):
            pass

    result = asyncio.run(fin_data_query("/api/v1/kline", client=FakeHttp()))
    assert calls["n"] == 2
    assert result["ok"] is True


def test_fin_data_4xx_does_not_retry():
    calls = {"n": 0}

    class R400:
        status_code = 400
        text = '{"detail":"bad"}'

        def json(self):
            return {"detail": "bad"}

    class FakeHttp:
        async def get(self, *a, **k):
            calls["n"] += 1
            return R400()

        async def aclose(self):
            pass

    result = asyncio.run(fin_data_query(
        "/api/v1/aspd/eps-forecast",
        params={"ts_code": "300308.SZ"},
        client=FakeHttp(),
    ))
    assert calls["n"] == 1
    assert result["ok"] is False
    assert result["status"] == 400


def test_bind_request_id_roundtrip():
    rid = bind_request_id("deadbeef")
    assert rid == "deadbeef"
    assert get_request_id() == "deadbeef"
    bind_request_id()
    assert get_request_id() != "deadbeef"
    assert len(get_request_id()) == 8


def test_stream_llm_watchdog_covers_first_byte(monkeypatch: pytest.MonkeyPatch):
    """client.stream 挂起（连响应头都未到）也必须被 watchdog 收口。"""

    class HangEnter:
        async def __aenter__(self):
            await asyncio.sleep(30)
            raise AssertionError("should have been cancelled by wait_for")

        async def __aexit__(self, *exc):
            return False

    class FakeClient:
        def stream(self, *a, **k):
            return HangEnter()

    monkeypatch.setattr("api.agent_chat.LLM_WATCHDOG_S", 0.05)
    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.get_llm_base_url", lambda: "http://llm.test")
    monkeypatch.setattr("api.agent_chat.get_llm_model", lambda: "deepseek-v4-flash")
    events = asyncio.run(_collect(stream_llm_turn(
        FakeClient(),  # type: ignore[arg-type]
        [{"role": "user", "content": "hi"}],
        tools=None,
    )))
    assert any(e.get("type") == "watchdog" for e in events)


def test_stream_llm_turn_sends_max_tokens(monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, Any] = {}

    class CaptureResp(_HttpResp):
        pass

    class FakeClient:
        def stream(self, *a, **k):
            captured["payload"] = k.get("json") or {}
            return CaptureResp(200, lines=_ok_sse_lines("ok"))

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.get_llm_base_url", lambda: "http://llm.test")
    monkeypatch.setattr("api.agent_chat.get_llm_model", lambda: "deepseek-v4-flash")
    events = asyncio.run(_collect(stream_llm_turn(
        FakeClient(),  # type: ignore[arg-type]
        [{"role": "user", "content": "hi"}],
        tools=None,
    )))
    assert captured["payload"].get("max_tokens") == MAX_OUTPUT_TOKENS
    assert any(e.get("type") == "stop" for e in events)


def test_frontend_connection_lifecycle_guards():
    """前端无法单测的连接生命周期：用源码断言钉死。"""
    js = (DASHBOARD_DIR / "static" / "agent-sidebar.js").read_text(encoding="utf-8")
    send_fn = js.split("async function sendMessage", 1)[1]
    sending_idx = send_fn.find("state.sending = true")
    ensure_idx = send_fn.find("ensureConfigured")
    assert 0 <= sending_idx < ensure_idx, "state.sending 必须前置到 ensureConfigured 之前"
    assert "reader.cancel" in send_fn
    assert "ctrl.abort()" in send_fn
    assert "pagehide" in js
    assert "visibilitychange" in js
    vis = js.split("visibilitychange", 1)[1][:500]
    assert "abortInFlight" not in vis
    assert ".abort(" not in vis
    assert "userAbort" in js
    assert "已中断" in js
    assert "abortInFlight('user')" in js
    assert "停止" in js
    assert "console.error" in send_fn
    assert "replace(/\\r\\n/g" in js
    done_slice = send_fn[send_fn.find("event === 'done'"):]
    assert "streamClosed = true" in done_slice
    assert "if (!err) return !!fromFetch" in js or "if (!err) return !!fromFetch;" in js
    assert "keep-alive" not in js.lower() or "Connection" not in js


def test_chat_response_omits_connection_keepalive(monkeypatch: pytest.MonkeyPatch):
    async def fake_stream(client, messages, *, tools=None):
        yield {"type": "delta", "text": "ok"}
        yield {"type": "stop"}

    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "sk-test")
    monkeypatch.setattr("api.agent_chat.is_llm_configured", lambda: True)
    monkeypatch.setattr("api.agent_chat.stream_llm_turn", fake_stream)

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    resp = client.post("/api/agent/chat", json={"message": "最近一期CPI"})
    assert resp.status_code == 200
    assert resp.headers.get("x-accel-buffering") == "no"
    assert (resp.headers.get("connection") or "").lower() != "keep-alive"
