"""OnePage AI 解读专用 LLM 连接配置（base_url / api_key / model）。

仅供 OnePage AI 解读使用，与全局 .env 解耦；未配置时回退到 DEEPSEEK_* 环境变量。
api_key 明文落盘（与仓库 .env 惯例一致），文件权限 0600；对外 GET 只返回掩码。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any


log = logging.getLogger("fin-data.onepage.llm_settings")

DEFAULT_SETTINGS_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "onepage_llm_settings.json"
)
SETTINGS_PATH = Path(os.getenv("ONEPAGE_LLM_SETTINGS_PATH", str(DEFAULT_SETTINGS_PATH)))

DEFAULT_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip().rstrip("/")
DEFAULT_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash").strip() or "deepseek-v4-flash"

MAX_BASE_URL_LENGTH = 500
MAX_API_KEY_LENGTH = 500
MAX_MODEL_LENGTH = 200


def _empty_settings() -> dict[str, str]:
    return {"base_url": "", "api_key": "", "model": ""}


def _read_raw() -> dict[str, str]:
    path = Path(SETTINGS_PATH)
    try:
        if not path.is_file():
            return _empty_settings()
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        log.warning("onepage llm settings read failed path=%s error=%s", path, exc)
        return _empty_settings()
    if not isinstance(payload, dict):
        return _empty_settings()
    return {
        "base_url": str(payload.get("base_url") or "").strip(),
        "api_key": str(payload.get("api_key") or "").strip(),
        "model": str(payload.get("model") or "").strip(),
        "input_price_per_million": payload.get("input_price_per_million"),
        "output_price_per_million": payload.get("output_price_per_million"),
        "cache_hit_input_price_per_million": payload.get("cache_hit_input_price_per_million"),
    }


def _write_raw(settings: dict[str, str]) -> None:
    path = Path(SETTINGS_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    stored = {
        "base_url": settings.get("base_url", ""),
        "api_key": settings.get("api_key", ""),
        "model": settings.get("model", ""),
    }
    for key in (
        "input_price_per_million",
        "output_price_per_million",
        "cache_hit_input_price_per_million",
    ):
        if settings.get(key) not in (None, ""):
            stored[key] = settings.get(key)
    payload = json.dumps(
        stored,
        ensure_ascii=False,
        indent=2,
    )
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        dir=str(path.parent),
        text=True,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_name, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def mask_api_key(api_key: str) -> str:
    value = (api_key or "").strip()
    if not value:
        return ""
    if len(value) <= 4:
        return "*" * len(value)
    return "*" * (len(value) - 4) + value[-4:]


def get_stored_settings() -> dict[str, str]:
    """Return the raw stored values (api_key may be empty)."""
    return _read_raw()


def get_effective_settings() -> dict[str, Any]:
    """Resolve OnePage LLM settings: file first, then DEEPSEEK_* env fallback."""
    stored = _read_raw()
    env_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    env_base = os.getenv("DEEPSEEK_BASE_URL", DEFAULT_BASE_URL).strip().rstrip("/")
    env_model = os.getenv("DEEPSEEK_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL

    base_url = stored["base_url"] or env_base or DEFAULT_BASE_URL
    api_key = stored["api_key"] or env_key
    model = stored["model"] or env_model or DEFAULT_MODEL
    source = "file" if (stored["base_url"] or stored["api_key"] or stored["model"]) else "env"

    return {
        "base_url": base_url.rstrip("/"),
        "api_key": api_key,
        "model": model,
        "source": source,
        "api_key_configured": bool(api_key),
        "input_price_per_million": stored.get("input_price_per_million"),
        "output_price_per_million": stored.get("output_price_per_million"),
        "cache_hit_input_price_per_million": stored.get("cache_hit_input_price_per_million"),
    }


def get_public_settings() -> dict[str, Any]:
    """Safe payload for the settings modal (api_key masked)."""
    stored = _read_raw()
    effective = get_effective_settings()
    return {
        "base_url": stored["base_url"] or effective["base_url"],
        "model": stored["model"] or effective["model"],
        "api_key_masked": mask_api_key(stored["api_key"] or effective["api_key"]),
        "api_key_configured": effective["api_key_configured"],
        "api_key_from_env": bool(os.getenv("DEEPSEEK_API_KEY", "").strip()) and not stored["api_key"],
        "source": effective["source"],
        "defaults": {
            "base_url": DEFAULT_BASE_URL,
            "model": DEFAULT_MODEL,
        },
    }


def save_settings(
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    clear_api_key: bool = False,
) -> dict[str, Any]:
    """Persist partial updates. Empty api_key with clear_api_key removes the stored key."""
    current = _read_raw()
    if base_url is not None:
        value = base_url.strip()
        if len(value) > MAX_BASE_URL_LENGTH:
            raise ValueError(f"base_url 长度不能超过 {MAX_BASE_URL_LENGTH}")
        current["base_url"] = value.rstrip("/")
    if model is not None:
        value = model.strip()
        if len(value) > MAX_MODEL_LENGTH:
            raise ValueError(f"model 长度不能超过 {MAX_MODEL_LENGTH}")
        current["model"] = value
    if clear_api_key:
        current["api_key"] = ""
    elif api_key is not None:
        value = api_key.strip()
        if len(value) > MAX_API_KEY_LENGTH:
            raise ValueError(f"api_key 长度不能超过 {MAX_API_KEY_LENGTH}")
        # 空串或掩码占位表示「保持原密钥不变」
        looks_masked = bool(value) and (
            set(value) <= {"*"}
            or (value.startswith("*") and "*" in value[:-4] if len(value) > 4 else False)
        )
        if value and not looks_masked:
            current["api_key"] = value
    _write_raw(current)
    return get_public_settings()


def reset_settings() -> dict[str, Any]:
    """Remove the settings file so env defaults take effect."""
    path = Path(SETTINGS_PATH)
    path.unlink(missing_ok=True)
    return get_public_settings()


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "SETTINGS_PATH",
    "get_effective_settings",
    "get_public_settings",
    "get_stored_settings",
    "mask_api_key",
    "reset_settings",
    "save_settings",
]
