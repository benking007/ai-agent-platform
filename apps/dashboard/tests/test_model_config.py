#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""大模型配置：内置供应商目录、独立 key 存取、旧格式视为未配置。"""

from __future__ import annotations

import asyncio
import json
import stat
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
if str(DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(DASHBOARD_DIR))

from api.model_config import (  # noqa: E402
    PROVIDERS,
    flatten_provider_models,
    list_agim_backends,
    load_saved_config,
    public_llm_config,
    resolve_llm_runtime,
    router,
    write_llm_config,
)


SAMPLE_BACKENDS = [
    {
        "name": "deepseek-v4-pro",
        "provider": "openai-compat",
        "baseUrl": "https://api.deepseek.com",
        "model": "deepseek-v4-pro",
        "label": "deepseek",
    },
    {
        "name": "deepseek-v4-flash",
        "provider": "openai-compat",
        "baseUrl": "https://api.deepseek.com",
        "model": "deepseek-v4-flash",
        "label": "deepseek",
    },
]


def _write_agim(tmp_path: Path, backends=None, raw: str | None = None) -> Path:
    path = tmp_path / "config.json"
    if raw is not None:
        path.write_text(raw, encoding="utf-8")
        return path
    path.write_text(json.dumps({"llmBackends": backends if backends is not None else SAMPLE_BACKENDS}), encoding="utf-8")
    return path


def _client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, backends=None) -> TestClient:
    agim = _write_agim(tmp_path, backends=backends)
    cfg = tmp_path / "llm-config.json"
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(agim))
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(cfg))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_list_backends_reads_agim_and_strips_secrets(tmp_path: Path):
    dirty = [
        {**SAMPLE_BACKENDS[0], "apiKey": "sk-should-not-leak", "secret": "x"},
        SAMPLE_BACKENDS[1],
    ]
    path = _write_agim(tmp_path, backends=dirty)
    models = list_agim_backends(path)
    assert [m["name"] for m in models] == ["deepseek-v4-pro", "deepseek-v4-flash"]
    assert models[0]["label"] == "deepseek"
    blob = json.dumps(models)
    assert "sk-should-not-leak" not in blob
    assert "apiKey" not in blob
    assert "secret" not in blob


def test_list_backends_missing_or_invalid_returns_empty(tmp_path: Path):
    missing = tmp_path / "nope.json"
    assert list_agim_backends(missing) == []
    bad = _write_agim(tmp_path, raw="{not json")
    assert list_agim_backends(bad) == []
    empty = _write_agim(tmp_path, raw='{"llmBackends": "oops"}')
    assert list_agim_backends(empty) == []


def test_providers_catalog_has_four(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.get("/api/agent/providers")
    assert resp.status_code == 200
    keys = [p["key"] for p in resp.json()["providers"]]
    assert keys == ["deepseek", "kimi", "glm", "custom"]
    deepseek = resp.json()["providers"][0]
    assert deepseek["base_url"] == "https://api.deepseek.com"
    assert "deepseek-v4-pro" in deepseek["models"]
    custom = resp.json()["providers"][3]
    assert custom["base_url"] == ""
    assert custom["models"] == []
    assert [p["key"] for p in PROVIDERS] == keys


def test_models_endpoint_expands_catalog(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.get("/api/agent/models")
    assert resp.status_code == 200
    data = resp.json()
    names = [m["name"] for m in data["models"]]
    assert "deepseek-v4-pro" in names
    assert "kimi-k3" in names
    assert "glm-5.2" in names
    assert all(m["name"] != "custom" for m in data["models"])
    assert "api_key" not in json.dumps(data)
    assert data["models"] == flatten_provider_models()


def test_models_endpoint_independent_of_agim_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(tmp_path / "llm-config.json"))
    app = FastAPI()
    app.include_router(router)
    resp = TestClient(app).get("/api/agent/models")
    assert resp.status_code == 200
    assert len(resp.json()["models"]) >= 4


def test_config_save_permissions_and_redaction(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    cfg_path = tmp_path / "llm-config.json"
    resp = client.post("/api/agent/config", json={
        "provider": "deepseek",
        "model": "deepseek-v4-pro",
        "api_key": "sk-secret-test",
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is True
    assert body["provider"] == "deepseek"
    assert body["label"] == "DeepSeek"
    assert body["model"] == "deepseek-v4-pro"
    assert body["api_key_set"] is True
    assert body["source"] == "config"
    assert "api_key" not in body
    assert "sk-secret-test" not in json.dumps(body)

    mode = stat.S_IMODE(cfg_path.stat().st_mode)
    assert mode == 0o600
    dir_mode = stat.S_IMODE(cfg_path.parent.stat().st_mode)
    assert dir_mode == 0o700

    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert saved["api_key"] == "sk-secret-test"
    assert saved["provider"] == "deepseek"
    assert "backend_name" not in saved

    got = client.get("/api/agent/config")
    assert got.status_code == 200
    assert "sk-secret-test" not in json.dumps(got.json())
    assert got.json()["api_key_set"] is True
    assert got.json()["configured"] is True


def test_post_empty_key_400(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.post("/api/agent/config", json={
        "provider": "deepseek",
        "model": "deepseek-v4-flash",
        "api_key": "",
    })
    assert resp.status_code == 400
    assert "API key" in resp.json()["error"]
    assert not (tmp_path / "llm-config.json").exists()


def test_post_unknown_provider_400(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.post("/api/agent/config", json={
        "provider": "openai",
        "model": "gpt-4o",
        "api_key": "sk-x",
    })
    assert resp.status_code == 400
    assert "未知" in resp.json()["error"]
    assert not (tmp_path / "llm-config.json").exists()


def test_post_custom_missing_base_url_400(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.post("/api/agent/config", json={
        "provider": "custom",
        "model": "my-model",
        "api_key": "sk-x",
    })
    assert resp.status_code == 400
    assert "Base URL" in resp.json()["error"]


def test_post_custom_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.post("/api/agent/config", json={
        "provider": "custom",
        "model": "my-model",
        "api_key": "sk-custom",
        "base_url": "https://example.invalid/v1",
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is True
    assert body["provider"] == "custom"
    assert body["model"] == "my-model"
    assert body["base_url"] == "https://example.invalid/v1"
    assert "sk-custom" not in json.dumps(body)


def test_post_model_not_in_catalog_400(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.post("/api/agent/config", json={
        "provider": "deepseek",
        "model": "gpt-nope",
        "api_key": "sk-x",
    })
    assert resp.status_code == 400
    assert "模型" in resp.json()["error"]


def test_delete_config_unconfigured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env")
    client.post("/api/agent/config", json={
        "provider": "deepseek",
        "model": "deepseek-v4-pro",
        "api_key": "sk-file",
    })
    resp = client.delete("/api/agent/config")
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is False
    assert body["api_key_set"] is False
    assert body["source"] == ""
    assert "sk-env" not in json.dumps(body)
    assert "sk-file" not in json.dumps(body)
    assert not (tmp_path / "llm-config.json").exists()


def test_old_format_and_empty_key_unconfigured(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    cfg_path = tmp_path / "llm-config.json"
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(cfg_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-fallback")

    write_llm_config({
        "backend_name": "deepseek-v4-pro",
        "api_key": None,
    }, cfg_path)
    assert load_saved_config(cfg_path) is None
    old = resolve_llm_runtime()
    assert old["configured"] is False
    assert old["api_key"] == ""
    assert public_llm_config(old)["configured"] is False

    write_llm_config({
        "provider": "deepseek",
        "label": "DeepSeek",
        "model": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com",
        "api_key": "",
    }, cfg_path)
    assert load_saved_config(cfg_path) is None
    empty_key = resolve_llm_runtime()
    assert empty_key["configured"] is False


def test_resolve_only_from_file_ignores_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    cfg_path = tmp_path / "llm-config.json"
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(cfg_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-fallback")
    monkeypatch.setenv("LLM_API_KEY", "sk-llm-env")
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")

    env_only = resolve_llm_runtime()
    assert env_only["configured"] is False
    assert env_only["api_key"] == ""
    assert env_only["source"] == ""

    write_llm_config({
        "provider": "deepseek",
        "label": "DeepSeek",
        "model": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-from-file",
    }, cfg_path)
    cfg_first = resolve_llm_runtime()
    assert cfg_first["configured"] is True
    assert cfg_first["source"] == "config"
    assert cfg_first["model"] == "deepseek-v4-pro"
    assert cfg_first["api_key"] == "sk-from-file"
    assert cfg_first["api_key"] != "sk-env-fallback"


def test_public_config_never_includes_key():
    pub = public_llm_config({
        "configured": True,
        "provider": "deepseek",
        "label": "DeepSeek",
        "model": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-hidden",
        "api_key_set": True,
        "source": "config",
    })
    assert "api_key" not in pub
    assert pub["api_key_set"] is True
    assert pub["configured"] is True
    assert "sk-hidden" not in json.dumps(pub)


def test_get_config_unconfigured_when_missing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.get("/api/agent/config")
    assert resp.status_code == 200
    body = resp.json()
    assert body["configured"] is False
    assert body["api_key_set"] is False
    assert body["provider"] == ""


def test_agent_chat_uses_config_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from api import agent_chat as ac

    cfg_path = tmp_path / "llm-config.json"
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(cfg_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env")
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")

    write_llm_config({
        "provider": "deepseek",
        "label": "DeepSeek",
        "model": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com",
        "api_key": "sk-file-only",
    }, cfg_path)

    assert ac.get_llm_model() == "deepseek-v4-pro"
    assert ac.get_llm_base_url() == "https://api.deepseek.com"
    assert ac.get_llm_api_key() == "sk-file-only"
    meta = ac.get_llm_model_meta()
    assert meta["provider"] == "DeepSeek"
    assert meta["model"] == "deepseek-v4-pro"

    captured: dict = {}

    async def fake_stream(client, messages, *, tools=None):
        captured["model"] = ac.get_llm_model()
        captured["base"] = ac.get_llm_base_url()
        captured["key"] = ac.get_llm_api_key()
        yield {"type": "delta", "text": "结论：ok"}
        yield {"type": "stop"}

    monkeypatch.setattr(ac, "stream_llm_turn", fake_stream)
    chunks = asyncio.run(_collect(ac.run_agent_loop("测试", [])))
    blob = "".join(chunks)
    assert captured["model"] == "deepseek-v4-pro"
    assert captured["base"] == "https://api.deepseek.com"
    assert captured["key"] == "sk-file-only"
    assert "event: status" in blob
    assert '"provider":"DeepSeek"' in blob
    assert '"model":"deepseek-v4-pro"' in blob
    assert "sk-file-only" not in blob
    assert "sk-env" not in blob


def test_sidebar_mounts_model_config_ui():
    html = (DASHBOARD_DIR / "static" / "index.html").read_text(encoding="utf-8")
    js = (DASHBOARD_DIR / "static" / "agent-sidebar.js").read_text(encoding="utf-8")
    css = (DASHBOARD_DIR / "static" / "agent-sidebar.css").read_text(encoding="utf-8")
    assert 'id="agent-model-cfg-btn"' in html
    assert 'id="agent-model-modal"' in html
    assert 'id="agent-model-bar"' in html
    assert 'id="agent-model-provider"' in html
    assert 'id="agent-model-custom-wrap"' in html
    assert "aside" in html and "agent-model-modal" in html
    assert html.index('id="agent-sidebar"') < html.index('id="agent-model-modal"')
    assert "openModelModal" in js
    assert "saveModelConfig" in js
    assert "renderModelBar" in js
    assert "ensureConfigured" in js
    assert "composerPlaceholder" in js
    assert "cfg.configured === true" in js
    assert js.index("function composerPlaceholder") < js.index("请先配置大模型后再发送")
    assert "网络连接中断，请重试；已收到的回答保留在会话中" in js
    assert "正在分析，请稍候" in js
    assert "/api/agent/providers" in js
    assert ".agent-modal-backdrop" in css
    assert ".agent-model-cfg-fab" in css


async def _collect(agen):
    out = []
    async for item in agen:
        out.append(item)
    return out
