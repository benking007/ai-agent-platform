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
    FINDATA_MANIFEST,
    build_system_prompt,
    format_sse,
    get_llm_api_key,
    is_readonly_allowed,
    missing_key_message,
    normalize_api_path,
    read_skill,
    run_agent_loop,
    router,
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


def test_sse_generator_emits_error_when_key_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("api.agent_chat.get_llm_api_key", lambda: "")
    chunks = asyncio.run(_collect(run_agent_loop("最近一期 CPI", [])))
    blob = "".join(chunks)
    assert "event: error" in blob
    assert "密钥" in blob or "DEEPSEEK_API_KEY" in blob
    assert blob.endswith("\n\n")


def test_chat_endpoint_503_when_key_missing(monkeypatch: pytest.MonkeyPatch):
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


def test_get_llm_api_key_prefers_deepseek(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-deepseek")
    monkeypatch.setenv("LLM_API_KEY", "sk-test-llm")
    assert get_llm_api_key() == "sk-test-deepseek"
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    assert get_llm_api_key() == "sk-test-llm"
