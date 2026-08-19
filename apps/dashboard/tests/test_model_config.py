#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""大模型配置：agim llmBackends 读取、llm-config 存取、配置优先解析。"""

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


def test_models_endpoint_ok(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.get("/api/agent/models")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["models"]) == 2
    assert data["models"][0]["name"] == "deepseek-v4-pro"
    assert "api_key" not in json.dumps(data)


def test_models_endpoint_missing_file_200(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(tmp_path / "absent.json"))
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(tmp_path / "llm-config.json"))
    app = FastAPI()
    app.include_router(router)
    resp = TestClient(app).get("/api/agent/models")
    assert resp.status_code == 200
    assert resp.json()["models"] == []


def test_config_save_permissions_and_redaction(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    cfg_path = tmp_path / "llm-config.json"
    resp = client.post("/api/agent/config", json={
        "backend_name": "deepseek-v4-pro",
        "api_key": "sk-secret-test",
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body["backend_name"] == "deepseek-v4-pro"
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
    assert saved["backend_name"] == "deepseek-v4-pro"

    got = client.get("/api/agent/config")
    assert got.status_code == 200
    assert "sk-secret-test" not in json.dumps(got.json())
    assert got.json()["api_key_set"] is True


def test_config_empty_key_stores_none(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.post("/api/agent/config", json={
        "backend_name": "deepseek-v4-flash",
        "api_key": "",
    })
    assert resp.status_code == 200
    assert resp.json()["api_key_set"] is False
    saved = load_saved_config(tmp_path / "llm-config.json")
    assert saved is not None
    assert saved["api_key"] is None
    assert saved["model"] == "deepseek-v4-flash"


def test_post_unknown_backend_400(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    resp = client.post("/api/agent/config", json={"backend_name": "gpt-nope", "api_key": ""})
    assert resp.status_code == 400
    assert "未知" in resp.json()["error"]
    assert not (tmp_path / "llm-config.json").exists()


def test_delete_config_falls_back_to_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client = _client(monkeypatch, tmp_path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env")
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")
    client.post("/api/agent/config", json={"backend_name": "deepseek-v4-pro", "api_key": "sk-file"})
    resp = client.delete("/api/agent/config")
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == "env"
    assert body["model"] == "deepseek-chat"
    assert body["api_key_set"] is True
    assert "sk-env" not in json.dumps(body)
    assert "sk-file" not in json.dumps(body)
    assert not (tmp_path / "llm-config.json").exists()


def test_resolve_prefers_config_then_env_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    agim = _write_agim(tmp_path)
    cfg_path = tmp_path / "llm-config.json"
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(agim))
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(cfg_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-fallback")
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com")

    env_only = resolve_llm_runtime()
    assert env_only["source"] == "env"
    assert env_only["model"] == "deepseek-chat"
    assert env_only["api_key"] == "sk-env-fallback"

    write_llm_config({
        "backend_name": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-v4-pro",
        "provider": "openai-compat",
        "label": "deepseek",
        "api_key": "sk-from-file",
    }, cfg_path)
    cfg_first = resolve_llm_runtime()
    assert cfg_first["source"] == "config"
    assert cfg_first["model"] == "deepseek-v4-pro"
    assert cfg_first["api_key"] == "sk-from-file"

    write_llm_config({
        "backend_name": "deepseek-v4-flash",
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-v4-flash",
        "provider": "openai-compat",
        "label": "deepseek",
        "api_key": None,
    }, cfg_path)
    cfg_env_key = resolve_llm_runtime()
    assert cfg_env_key["source"] == "config"
    assert cfg_env_key["model"] == "deepseek-v4-flash"
    assert cfg_env_key["api_key"] == "sk-env-fallback"

    write_llm_config({
        "backend_name": "removed-backend",
        "base_url": "https://example.invalid",
        "model": "ghost",
        "provider": "x",
        "label": "x",
        "api_key": "sk-ghost",
    }, cfg_path)
    invalid = resolve_llm_runtime()
    assert invalid["source"] == "env"
    assert invalid["model"] == "deepseek-chat"
    assert invalid["api_key"] == "sk-env-fallback"


def test_public_config_never_includes_key():
    pub = public_llm_config({
        "backend_name": "deepseek-v4-pro",
        "provider": "openai-compat",
        "model": "deepseek-v4-pro",
        "base_url": "https://api.deepseek.com",
        "label": "deepseek",
        "api_key": "sk-hidden",
        "api_key_set": True,
        "source": "config",
    })
    assert "api_key" not in pub
    assert pub["api_key_set"] is True
    assert "sk-hidden" not in json.dumps(pub)


def test_agent_chat_uses_config_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from api import agent_chat as ac

    agim = _write_agim(tmp_path)
    cfg_path = tmp_path / "llm-config.json"
    monkeypatch.setenv("AGIM_CONFIG_FILE", str(agim))
    monkeypatch.setenv("DASHBOARD_LLM_CONFIG", str(cfg_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env")
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")

    write_llm_config({
        "backend_name": "deepseek-v4-pro",
        "base_url": "https://cfg.example",
        "model": "deepseek-v4-pro",
        "provider": "openai-compat",
        "label": "deepseek",
        "api_key": "",
    }, cfg_path)

    assert ac.get_llm_model() == "deepseek-v4-pro"
    assert ac.get_llm_base_url() == "https://cfg.example"
    assert ac.get_llm_api_key() == "sk-env"
    meta = ac.get_llm_model_meta()
    assert meta["provider"] == "deepseek"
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
    assert captured["base"] == "https://cfg.example"
    assert captured["key"] == "sk-env"
    assert "event: status" in blob
    assert '"provider":"deepseek"' in blob
    assert '"model":"deepseek-v4-pro"' in blob
    assert "sk-env" not in blob


def test_sidebar_mounts_model_config_ui():
    html = (DASHBOARD_DIR / "static" / "index.html").read_text(encoding="utf-8")
    js = (DASHBOARD_DIR / "static" / "agent-sidebar.js").read_text(encoding="utf-8")
    css = (DASHBOARD_DIR / "static" / "agent-sidebar.css").read_text(encoding="utf-8")
    assert 'id="agent-model-cfg-btn"' in html
    assert 'id="agent-model-modal"' in html
    assert 'id="agent-model-bar"' in html
    assert "aside" in html and "agent-model-modal" in html
    assert html.index('id="agent-sidebar"') < html.index('id="agent-model-modal"')
    assert "openModelModal" in js
    assert "saveModelConfig" in js
    assert "renderModelBar" in js
    assert ".agent-modal-backdrop" in css
    assert ".agent-model-cfg-fab" in css


async def _collect(agen):
    out = []
    async for item in agen:
        out.append(item)
    return out
