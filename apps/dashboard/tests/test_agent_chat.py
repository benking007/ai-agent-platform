#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""agent_chat：prompt 组装、工具白名单、路径穿越、SSE 格式。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

from api.agent_chat import (  # noqa: E402
    ANALYST_PERSONA,
    CONTEXT_BUDGET_CHARS,
    CONTEXT_FORCE_FINALIZE_HINT,
    FINDATA_MANIFEST,
    MAX_TOOL_ROUNDS,
    ROUNDS_EXHAUSTED_HINT,
    SKILL_DESC_LIMIT,
    TOOL_RESULT_LIMIT,
    _skill_description,
    _summarize_tool_result,
    append_within_budget,
    build_system_prompt,
    fin_data_query,
    format_sse,
    get_llm_api_key,
    is_readonly_allowed,
    manifest_hint_for_path,
    messages_char_count,
    missing_key_message,
    normalize_api_path,
    read_skill,
    run_agent_loop,
    router,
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
    assert MAX_TOOL_ROUNDS == 50
    assert TOOL_RESULT_LIMIT == 6000
    assert CONTEXT_BUDGET_CHARS == 60000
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


def test_sse_generator_emits_error_when_key_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(tmp_path / "absent-llm-config.json"))
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(tmp_path / "absent-agim.json"))
    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "")
    chunks = asyncio.run(_collect(run_agent_loop("最近一期 CPI", [])))
    blob = "".join(chunks)
    assert "event: error" in blob
    assert "密钥" in blob or "DEEPSEEK_API_KEY" in blob
    assert blob.endswith("\n\n")


def test_chat_endpoint_503_when_key_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(tmp_path / "absent-llm-config.json"))
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(tmp_path / "absent-agim.json"))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    resp = client.post("/api/agent/chat", json={"message": "最近一期 CPI"})
    assert resp.status_code == 503
    data = resp.json()
    assert "error" in data
    assert "密钥" in data["error"]
    assert missing_key_message() == data["error"]


async def _collect(agen):
    out = []
    async for item in agen:
        out.append(item)
    return out


def test_get_llm_api_key_prefers_deepseek(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(tmp_path / "absent-llm-config.json"))
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(tmp_path / "absent-agim.json"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-llm")
    assert get_llm_api_key() == "sk-test-deepseek"
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert get_llm_api_key() == "sk-test-llm"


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
        messages.append({"role": "assistant", "content": f"a{i}-" + ("y" * 1800)})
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
