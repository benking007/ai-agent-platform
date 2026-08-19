"""大模型配置：读取 agim llmBackends，持久化到 ~/.system-dashboard/llm-config.json。"""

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

DEFAULT_LLM_MODEL = "deepseek-v4-flash"
DEFAULT_LLM_BASE_URL = "https://api.deepseek.com"

AGIM_CONFIG_DEFAULT = Path("/root/.agim/config.json")
DASHBOARD_HOME_DEFAULT = Path(os.path.expanduser("~/.system-dashboard"))
LLM_CONFIG_NAME = "llm-config.json"

BACKEND_PUBLIC_KEYS = ("name", "provider", "baseUrl", "model", "label")


class SaveConfigBody(BaseModel):
    backend_name: str = Field(..., min_length=1, max_length=128)
    api_key: str | None = None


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


def env_llm_api_key() -> str:
    return (
        os.getenv("DEEPSEEK_API_KEY", "").strip()
        or os.getenv("LLM_API_KEY", "").strip()
    )


def env_llm_model() -> str:
    return os.getenv("LLM_MODEL", DEFAULT_LLM_MODEL).strip() or DEFAULT_LLM_MODEL


def env_llm_base_url() -> str:
    return (
        os.getenv("LLM_BASE_URL", DEFAULT_LLM_BASE_URL).strip().rstrip("/")
        or DEFAULT_LLM_BASE_URL
    )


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


def load_saved_config(path: Path | None = None) -> dict[str, Any] | None:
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
    backend_name = str(data.get("backend_name") or "").strip()
    if not backend_name:
        return None
    api_key = data.get("api_key")
    if api_key is not None:
        api_key = str(api_key).strip() or None
    return {
        "backend_name": backend_name,
        "base_url": str(data.get("base_url") or "").strip().rstrip("/"),
        "model": str(data.get("model") or "").strip(),
        "provider": str(data.get("provider") or "").strip(),
        "label": str(data.get("label") or "").strip(),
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
    env_key = env_llm_api_key()
    env_model = env_llm_model()
    env_base = env_llm_base_url()
    catalog = backends if backends is not None else list_agim_backends()
    by_name = {b["name"]: b for b in catalog}
    cfg = saved if saved is not None else load_saved_config()
    backend_name = (cfg or {}).get("backend_name") if cfg else None
    if cfg and backend_name in by_name:
        backend = by_name[backend_name]
        cfg_key = str(cfg.get("api_key") or "").strip()
        key = cfg_key or env_key
        return {
            "backend_name": backend_name,
            "provider": (cfg.get("provider") or backend.get("provider") or "").strip(),
            "model": (cfg.get("model") or backend.get("model") or env_model).strip() or env_model,
            "base_url": (
                (cfg.get("base_url") or backend.get("baseUrl") or env_base).strip().rstrip("/")
                or env_base
            ),
            "label": (cfg.get("label") or backend.get("label") or backend_name).strip() or backend_name,
            "api_key": key,
            "api_key_set": bool(key),
            "source": "config",
        }
    return {
        "backend_name": None,
        "provider": "env",
        "model": env_model,
        "base_url": env_base,
        "label": "环境变量",
        "api_key": env_key,
        "api_key_set": bool(env_key),
        "source": "env",
    }


def public_llm_config(runtime: dict[str, Any] | None = None) -> dict[str, Any]:
    rt = runtime or resolve_llm_runtime()
    return {
        "backend_name": rt.get("backend_name"),
        "provider": rt.get("provider") or "",
        "model": rt.get("model") or DEFAULT_LLM_MODEL,
        "base_url": rt.get("base_url") or DEFAULT_LLM_BASE_URL,
        "api_key_set": bool(rt.get("api_key_set")),
        "source": rt.get("source") or "env",
        "label": rt.get("label") or "环境变量",
    }


def llm_model_meta(runtime: dict[str, Any] | None = None) -> dict[str, str]:
    rt = runtime or resolve_llm_runtime()
    return {
        "provider": str(rt.get("label") or "环境变量"),
        "model": str(rt.get("model") or DEFAULT_LLM_MODEL),
    }


@router.get("/models")
async def get_models():
    return {"models": list_agim_backends()}


@router.get("/config")
async def get_config():
    return public_llm_config()


@router.post("/config")
async def post_config(body: SaveConfigBody):
    backends = list_agim_backends()
    match = next((b for b in backends if b["name"] == body.backend_name.strip()), None)
    if match is None:
        return JSONResponse({"error": "未知的大模型 backend_name，请从预设列表中选择"}, status_code=400)
    api_key = (body.api_key or "").strip() or None
    payload = {
        "backend_name": match["name"],
        "base_url": match["baseUrl"],
        "model": match["model"],
        "provider": match["provider"],
        "label": match["label"],
        "api_key": api_key,
    }
    try:
        write_llm_config(payload)
    except OSError as e:
        logger.warning("llm-config write failed err=%s", type(e).__name__)
        return JSONResponse({"error": "保存配置失败"}, status_code=500)
    logger.info("llm-config saved backend=%s key_set=%s", match["name"], bool(api_key))
    return public_llm_config()


@router.delete("/config")
async def delete_config():
    delete_llm_config()
    return public_llm_config()
