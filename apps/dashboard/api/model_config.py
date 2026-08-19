"""大模型配置：内置供应商预设，持久化到 ~/.system-dashboard/llm-config.json。

不再读取 fin-data / 进程环境变量中的 API key。未配置（含旧格式或空 key）
时 configured=false，由前端弹出配置窗。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("dashboard.model_config")

router = APIRouter(prefix="/api/agent", tags=["agent-chat"])

DEFAULT_LLM_MODEL = "deepseek-v4-pro"
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com"
LLM_NOT_CONFIGURED_CODE = "llm_not_configured"
LLM_NOT_CONFIGURED_MSG = "未配置大模型"

AGIM_CONFIG_DEFAULT = Path("/root/.agim/config.json")
DASHBOARD_HOME_DEFAULT = Path(os.path.expanduser("~/.system-dashboard"))
LLM_CONFIG_NAME = "llm-config.json"

BACKEND_PUBLIC_KEYS = ("name", "provider", "baseUrl", "model", "label")

# 精简自 agim src/core/llm/presets.ts 的 openai-compat 预设（不含 mimo）。
PROVIDERS: list[dict[str, Any]] = [
    {
        "key": "deepseek",
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "models": ["deepseek-v4-pro", "deepseek-v4-flash"],
    },
    {
        "key": "kimi",
        "label": "Kimi",
        "base_url": "https://api.moonshot.cn/v1",
        "models": ["kimi-k3", "kimi-k2.6"],
    },
    {
        "key": "glm",
        "label": "GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-5.2", "glm-4.7-flash"],
    },
    {
        "key": "custom",
        "label": "自定义 / OpenAI 兼容",
        "base_url": "",
        "models": [],
    },
]


class SaveConfigBody(BaseModel):
    provider: str = Field(default="", max_length=64)
    model: str = Field(default="", max_length=128)
    api_key: str = Field(default="", max_length=4096)
    base_url: str | None = Field(default=None, max_length=512)


def agim_config_path() -> Path:
    raw = os.getenv("AGIM_CONFIG_FILE", "").strip()
    return Path(raw) if raw else AGIM_CONFIG_DEFAULT


def llm_config_path() -> Path:
    raw = os.getenv("DASHBOARD_LLM_CONFIG", "").strip()
    if raw:
        return Path(raw)
    home = os.getenv("DASHBOARD_HOME", "").strip()
    base = Path(home) if home else DASHBOARD_HOME_DEFAULT
    return base / LLM_CONFIG_NAME


def get_provider(key: str | None) -> dict[str, Any] | None:
    name = (key or "").strip()
    if not name:
        return None
    return next((p for p in PROVIDERS if p["key"] == name), None)


def public_providers() -> list[dict[str, Any]]:
    return [
        {
            "key": p["key"],
            "label": p["label"],
            "base_url": p["base_url"],
            "models": list(p["models"]),
        }
        for p in PROVIDERS
    ]


def flatten_provider_models() -> list[dict[str, str]]:
    """向后兼容：把供应商目录展开为扁平模型列表。新前端请用 GET /providers。"""
    out: list[dict[str, str]] = []
    for p in PROVIDERS:
        if p["key"] == "custom":
            continue
        for model in p["models"]:
            out.append({
                "name": model,
                "provider": p["key"],
                "baseUrl": p["base_url"],
                "model": model,
                "label": p["label"],
            })
    return out


def _normalize_backend(item: Any) -> dict[str, str] | None:
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or "").strip()
    model = str(item.get("model") or "").strip()
    if not name or not model:
        return None
    label = str(item.get("label") or name).strip() or name
    return {
        "name": name,
        "provider": str(item.get("provider") or "").strip(),
        "baseUrl": str(item.get("baseUrl") or "").strip().rstrip("/"),
        "model": model,
        "label": label,
    }


def list_agim_backends(config_path: Path | None = None) -> list[dict[str, str]]:
    path = config_path or agim_config_path()
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError, UnicodeError, TypeError):
        return []
    items = data.get("llmBackends") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    out: list[dict[str, str]] = []
    for item in items:
        norm = _normalize_backend(item)
        if norm:
            out.append({k: norm[k] for k in BACKEND_PUBLIC_KEYS})
    return out


def _unconfigured_runtime() -> dict[str, Any]:
    return {
        "configured": False,
        "provider": "",
        "label": "",
        "model": "",
        "base_url": "",
        "api_key": "",
        "api_key_set": False,
        "source": "",
    }


def load_saved_config(path: Path | None = None) -> dict[str, Any] | None:
    """读取新格式配置。旧 {backend_name} 或空 key 视为未配置，返回 None。"""
    dest = path or llm_config_path()
    try:
        if not dest.is_file():
            return None
        data = json.loads(dest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError, TypeError):
        logger.warning("llm-config unreadable path=%s", dest.name)
        return None
    if not isinstance(data, dict):
        return None
    if "backend_name" in data:
        return None
    provider = str(data.get("provider") or "").strip()
    model = str(data.get("model") or "").strip()
    api_key = str(data.get("api_key") or "").strip()
    if not provider or not model or not api_key:
        return None
    return {
        "provider": provider,
        "label": str(data.get("label") or "").strip(),
        "model": model,
        "base_url": str(data.get("base_url") or "").strip().rstrip("/"),
        "api_key": api_key,
    }


def write_llm_config(payload: dict[str, Any], path: Path | None = None) -> None:
    dest = path or llm_config_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        dest.parent.chmod(0o700)
    except OSError:
        pass
    tmp = dest.with_name(dest.name + ".tmp")
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp.write_text(text, encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(dest)
    try:
        dest.chmod(0o600)
    except OSError:
        pass


def delete_llm_config(path: Path | None = None) -> bool:
    dest = path or llm_config_path()
    try:
        if dest.is_file():
            dest.unlink()
            return True
    except OSError as e:
        logger.warning("llm-config delete failed err=%s", type(e).__name__)
    return False


def resolve_llm_runtime(
    *,
    saved: dict[str, Any] | None = None,
    backends: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """只从 llm-config.json 解析。backends 参数保留签名兼容，已忽略。"""
    _ = backends
    cfg = saved if saved is not None else load_saved_config()
    empty = _unconfigured_runtime()
    if not cfg:
        return empty
    provider_key = str(cfg.get("provider") or "").strip()
    preset = get_provider(provider_key)
    if preset is None:
        return empty
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    if not api_key or not model:
        return empty
    if provider_key == "custom":
        base_url = str(cfg.get("base_url") or "").strip().rstrip("/")
        if not base_url:
            return empty
    else:
        if model not in preset["models"]:
            return empty
        base_url = str(preset["base_url"]).rstrip("/")
    return {
        "configured": True,
        "provider": provider_key,
        "label": str(preset.get("label") or cfg.get("label") or provider_key),
        "model": model,
        "base_url": base_url,
        "api_key": api_key,
        "api_key_set": True,
        "source": "config",
    }


def public_llm_config(runtime: dict[str, Any] | None = None) -> dict[str, Any]:
    rt = runtime or resolve_llm_runtime()
    configured = bool(rt.get("configured"))
    return {
        "configured": configured,
        "provider": rt.get("provider") or "",
        "label": rt.get("label") or "",
        "model": rt.get("model") or "",
        "base_url": rt.get("base_url") or "",
        "api_key_set": bool(rt.get("api_key_set")) and configured,
        "source": rt.get("source") or "",
    }


def llm_model_meta(runtime: dict[str, Any] | None = None) -> dict[str, str]:
    rt = runtime or resolve_llm_runtime()
    if not rt.get("configured"):
        return {"provider": "", "model": ""}
    return {
        "provider": str(rt.get("label") or rt.get("provider") or ""),
        "model": str(rt.get("model") or ""),
    }


def llm_not_configured_body() -> dict[str, str]:
    return {"error": LLM_NOT_CONFIGURED_MSG, "code": LLM_NOT_CONFIGURED_CODE}


def _looks_like_http_url(url: str) -> bool:
    return url.startswith("http://") or url.startswith("https://")


def validate_save_body(body: SaveConfigBody) -> tuple[dict[str, Any] | None, str | None]:
    provider_key = (body.provider or "").strip()
    preset = get_provider(provider_key)
    if preset is None:
        return None, "未知的供应商，请从预设列表中选择"
    api_key = (body.api_key or "").strip()
    if not api_key:
        return None, "API key 不能为空，请填写独立密钥"
    model = (body.model or "").strip()
    if not model:
        return None, "请填写或选择模型"
    if provider_key == "custom":
        base_url = (body.base_url or "").strip().rstrip("/")
        if not base_url:
            return None, "自定义供应商必须填写 API Base URL"
        if not _looks_like_http_url(base_url):
            return None, "Base URL 必须以 http:// 或 https:// 开头"
    else:
        if model not in preset["models"]:
            return None, "该供应商不支持此模型"
        base_url = str(preset["base_url"]).rstrip("/")
    payload = {
        "provider": provider_key,
        "label": preset["label"],
        "model": model,
        "base_url": base_url,
        "api_key": api_key,
    }
    return payload, None


@router.get("/providers")
async def get_providers():
    return {"providers": public_providers()}


@router.get("/models")
async def get_models():
    """向后兼容：返回内置目录展开。新前端请用 GET /api/agent/providers。"""
    return {"models": flatten_provider_models()}


@router.get("/config")
async def get_config():
    return public_llm_config()


@router.post("/config")
async def post_config(body: SaveConfigBody):
    payload, err = validate_save_body(body)
    if err or payload is None:
        return JSONResponse({"error": err or "配置无效"}, status_code=400)
    try:
        write_llm_config(payload)
    except OSError as e:
        logger.warning("llm-config write failed err=%s", type(e).__name__)
        return JSONResponse({"error": "保存配置失败"}, status_code=500)
    logger.info(
        "llm-config saved provider=%s model=%s key_set=%s",
        payload["provider"],
        payload["model"],
        True,
    )
    return public_llm_config()


@router.delete("/config")
async def delete_config():
    delete_llm_config()
    return public_llm_config()
