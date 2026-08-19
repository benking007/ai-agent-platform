"""Tests for direct LLM API interpretation + page cache (no Agim)."""

from __future__ import annotations

import asyncio

import onepage.interpret as interpret_module
from onepage import llm_settings, page_cache
from onepage.test_interpret import _aggregate, _valid_model_output


def _patch_common(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(page_cache, "CACHE_DIR", tmp_path / "page_cache")
    monkeypatch.setattr(llm_settings, "SETTINGS_PATH", tmp_path / "llm_settings.json")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek-key")
    monkeypatch.delenv("AGIM_TOKEN", raising=False)
    monkeypatch.delenv("AGIM_WEB_TOKEN", raising=False)
    monkeypatch.delenv("AGIM_WEB_TOKEN_FILE", raising=False)
    monkeypatch.setattr(
        interpret_module,
        "fetch_market_environment",
        lambda: asyncio.sleep(0, result={
            "sentiment_level": "中性",
            "sh000001_change_percent": 0.3,
            "sz399006_change_percent": -0.2,
        }),
    )


def test_direct_llm_success_persists_to_page_cache(monkeypatch, tmp_path) -> None:
    _patch_common(monkeypatch, tmp_path)
    calls = {"llm": 0}

    async def fake_llm(system_prompt: str | None, user_prompt: str):
        calls["llm"] += 1
        assert "【数据摘要】" in user_prompt
        return _valid_model_output(), "deepseek-v4-flash"

    monkeypatch.setattr(interpret_module, "_call_llm", fake_llm)

    first = asyncio.run(
        interpret_module.interpret_for_aggregate("600519", _aggregate(), refresh=True)
    )
    second = asyncio.run(
        interpret_module.interpret_for_aggregate("600519", _aggregate(), refresh=False)
    )

    assert first["is_fallback"] is False
    assert first["source"] == "deepseek-v4-flash"
    assert first["from_cache"] is False
    assert second["from_cache"] is True
    assert calls["llm"] == 1
    cached = page_cache.load("600519")
    assert cached is not None
    assert cached["interpret"]["conclusion"] == first["conclusion"]
    assert cached["aggregate"]["code"] == "600519"


def test_llm_http_error_returns_explicit_fallback(monkeypatch, tmp_path) -> None:
    _patch_common(monkeypatch, tmp_path)

    async def fake_llm(*_args, **_kwargs):
        raise RuntimeError("LLM API HTTP 401: unauthorized")

    monkeypatch.setattr(interpret_module, "_call_llm", fake_llm)

    result = asyncio.run(
        interpret_module.interpret_for_aggregate("600519", _aggregate(), refresh=True)
    )

    assert result["is_fallback"] is True
    assert result["reason"] == "llm_http_error"
    assert "401" in result["error_detail"]
    assert "直连 LLM API" in result["message"]


def test_refresh_bypasses_page_cache(monkeypatch, tmp_path) -> None:
    _patch_common(monkeypatch, tmp_path)
    calls = {"llm": 0}

    async def fake_llm(*_args, **_kwargs):
        calls["llm"] += 1
        return _valid_model_output(), "deepseek-v4-flash"

    monkeypatch.setattr(interpret_module, "_call_llm", fake_llm)

    asyncio.run(interpret_module.interpret_for_aggregate("600519", _aggregate(), refresh=True))
    asyncio.run(interpret_module.interpret_for_aggregate("600519", _aggregate(), refresh=True))

    assert calls["llm"] == 2


def test_llm_settings_round_trip(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(llm_settings, "SETTINGS_PATH", tmp_path / "llm_settings.json")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    saved = llm_settings.save_settings(
        base_url="https://example.com/v1",
        api_key="sk-secret-key-1234",
        model="my-model",
    )
    assert saved["api_key_configured"] is True
    assert saved["api_key_masked"].endswith("1234")
    assert "*" in saved["api_key_masked"]

    effective = llm_settings.get_effective_settings()
    assert effective["base_url"] == "https://example.com/v1"
    assert effective["api_key"] == "sk-secret-key-1234"
    assert effective["model"] == "my-model"
    assert effective["source"] == "file"

    reset = llm_settings.reset_settings()
    assert reset["api_key_configured"] is False
