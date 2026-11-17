"""User-supplied (BYOK) OpenAI-compatible model providers for InvstBot.

Users register a provider (base URL + API key) and one or more model names,
then choose an account default and optional per-bot overrides. Turns that run
on a BYOK model are billed by the user's provider, not in platform points.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import config
from .auth import get_current_user
from .db import get_conn
from .secret_store import decrypt_secret, encrypt_secret, encryption_enabled
from .user_llm_keys import make_byok_key, parse_byok_key

PROVIDER_KINDS = ("openai_compatible", "deepseek", "glm")
MAX_PROVIDERS_PER_USER = 20
MAX_MODELS_PER_PROVIDER = 30
DEFAULT_MAX_TOKENS = 8192
DEFAULT_CONTEXT_TOKENS = 65536
DEFAULT_TIMEOUT_SEC = 120
_PROBE_TIMEOUT_SEC = 10.0
_PROBE_LIMIT = 10
_PROBE_WINDOW_SEC = 60.0
_BLOCKED_HOST_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home.arpa")

Resolver = Callable[[str, int], Iterable[str]]


class UserModelUnavailable(Exception):
    """A BYOK key no longer maps to a usable model of its owner."""


class UnsafeProviderUrl(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _allow_private_urls() -> bool:
    return os.getenv("INVSTBOT_BYOK_ALLOW_PRIVATE_URLS", "").strip() == "1"


def _system_resolver(host: str, port: int) -> Iterable[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


_resolver: Resolver = _system_resolver


def set_resolver(resolver: Resolver | None) -> None:
    global _resolver
    _resolver = resolver or _system_resolver


def check_base_url(raw: str, *, resolve: bool = True) -> str:
    """Normalize a provider base URL and refuse anything that can reach internal hosts.

    Resolution is re-checked before every request; that narrows, but does not
    fully close, a DNS-rebinding window between the check and the connect.
    """
    url = str(raw or "").strip().rstrip("/")
    if not url or len(url) > 512:
        raise UnsafeProviderUrl("Base URL 不能为空且不超过 512 个字符")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise UnsafeProviderUrl("Base URL 格式不正确") from exc
    allow_private = _allow_private_urls()
    if parts.scheme != "https" and not (allow_private and parts.scheme == "http"):
        raise UnsafeProviderUrl("Base URL 必须使用 https")
    if parts.username or parts.password or parts.fragment or parts.query:
        raise UnsafeProviderUrl("Base URL 不能包含账号、查询参数或片段")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise UnsafeProviderUrl("Base URL 缺少主机名")
    if allow_private:
        return url
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise UnsafeProviderUrl("Base URL 不能指向本机或内网地址")
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        if not resolve:
            return url
        try:
            addresses = list(_resolver(host, port or 443))
        except OSError as exc:
            raise UnsafeProviderUrl("无法解析 Base URL 的主机名") from exc
    if not addresses:
        raise UnsafeProviderUrl("无法解析 Base URL 的主机名")
    for address in addresses:
        ip = ipaddress.ip_address(str(address).split("%", 1)[0])
        if not ip.is_global or ip.is_multicast:
            raise UnsafeProviderUrl("Base URL 不能指向本机或内网地址")
    return url


def _key_hint(api_key: str) -> str:
    return f"••••{api_key[-4:]}" if len(api_key) >= 12 else "••••"


def _decrypt_or_empty(value: str | None) -> str:
    try:
        return decrypt_secret(value) or ""
    except Exception:
        return ""


def _require_encryption() -> None:
    if not encryption_enabled() and not config.ALLOW_DEV_SECRET:
        raise HTTPException(503, "服务器未配置密钥加密，暂不能保存 API Key")


def _provider_public(row: dict, models: list[dict]) -> dict:
    api_key = _decrypt_or_empty(row.get("api_key_enc"))
    return {
        "id": int(row["id"]),
        "name": row["name"],
        "kind": row["kind"],
        "base_url": row["base_url"],
        "has_api_key": bool(api_key),
        "api_key_hint": _key_hint(api_key) if api_key else "",
        "models": models,
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _model_public(row: dict) -> dict:
    return {
        "id": int(row["id"]),
        "provider_id": int(row["provider_id"]),
        "label": row["label"],
        "model_name": row["model_name"],
        "max_tokens": int(row["max_tokens"]),
        "context_tokens": int(row["context_tokens"]),
        "timeout_sec": int(row["timeout_sec"]),
        "enabled": bool(row["enabled"]),
        "supports_vision": bool(row.get("supports_vision") or 0),
    }


def _owned_provider(conn, user_id: int, provider_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM user_llm_provider WHERE id = ? AND user_id = ?",
        (int(provider_id), int(user_id)),
    ).fetchone()
    if not row:
        raise HTTPException(404, "模型提供商不存在")
    return dict(row)


def _owned_model(conn, user_id: int, model_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM user_llm_model WHERE id = ? AND user_id = ?",
        (int(model_id), int(user_id)),
    ).fetchone()
    if not row:
        raise HTTPException(404, "模型不存在")
    return dict(row)


def _owned_bot(conn, user_id: int, bot_id: int) -> None:
    from .mybot_internal import internal_actor
    if internal_actor(conn,bot_id):raise HTTPException(404,'Bot not found')
    row = conn.execute(
        "SELECT id FROM mybot WHERE id = ? AND user_id = ?", (int(bot_id), int(user_id))
    ).fetchone()
    if not row:
        raise HTTPException(404, "Bot not found")


def _clean_text(value: str | None, field: str, limit: int) -> str:
    text = str(value or "").strip()
    if not text or len(text) > limit:
        raise HTTPException(422, f"{field} 不能为空且不超过 {limit} 个字符")
    return text


def _clean_model_name(value: str | None) -> str:
    text = _clean_text(value, "模型名", 128)
    if any(ch.isspace() for ch in text):
        raise HTTPException(422, "模型名不能包含空白字符")
    return text


def _clean_base_url(value: str | None) -> str:
    try:
        return check_base_url(str(value or ""))
    except UnsafeProviderUrl as exc:
        raise HTTPException(422, str(exc)) from exc


def _clean_api_key(value: str | None) -> str:
    text = str(value or "").strip()
    if len(text) < 8 or len(text) > 512 or any(ch.isspace() for ch in text):
        raise HTTPException(422, "API Key 长度需在 8–512 个字符之间且不含空白")
    return text


class ProviderCreate(BaseModel):
    name: str
    kind: str = "openai_compatible"
    base_url: str
    api_key: str


class ProviderUpdate(BaseModel):
    name: str | None = None
    kind: str | None = None
    base_url: str | None = None
    api_key: str | None = None


class ModelCreate(BaseModel):
    label: str
    model_name: str
    max_tokens: int = Field(DEFAULT_MAX_TOKENS, ge=256, le=200_000)
    context_tokens: int = Field(DEFAULT_CONTEXT_TOKENS, ge=4096, le=2_000_000)
    timeout_sec: int = Field(DEFAULT_TIMEOUT_SEC, ge=5, le=600)
    enabled: bool = True
    supports_vision: bool = False


class ModelUpdate(BaseModel):
    label: str | None = None
    model_name: str | None = None
    max_tokens: int | None = Field(None, ge=256, le=200_000)
    context_tokens: int | None = Field(None, ge=4096, le=2_000_000)
    timeout_sec: int | None = Field(None, ge=5, le=600)
    enabled: bool | None = None
    supports_vision: bool | None = None


class ModelChoice(BaseModel):
    model_id: int | None = None


def _clean_kind(value: str | None) -> str:
    kind = str(value or "").strip().lower()
    if kind not in PROVIDER_KINDS:
        raise HTTPException(422, f"不支持的提供商类型：{kind or '空'}")
    return kind


def list_settings(user_id: int) -> dict:
    with get_conn() as conn:
        providers = [dict(r) for r in conn.execute(
            "SELECT * FROM user_llm_provider WHERE user_id = ? ORDER BY id", (int(user_id),)
        ).fetchall()]
        models = [dict(r) for r in conn.execute(
            "SELECT * FROM user_llm_model WHERE user_id = ? ORDER BY id", (int(user_id),)
        ).fetchall()]
        pref = conn.execute(
            "SELECT default_model_id FROM user_llm_pref WHERE user_id = ?", (int(user_id),)
        ).fetchone()
        bots = [dict(r) for r in conn.execute(
            "SELECT b.bot_id, b.model_id FROM bot_llm_model b "
            "JOIN mybot m ON m.id = b.bot_id AND m.user_id = b.user_id "
            "WHERE b.user_id = ? ORDER BY b.bot_id",
            (int(user_id),),
        ).fetchall()]
    by_provider: dict[int, list[dict]] = {}
    for model in models:
        by_provider.setdefault(int(model["provider_id"]), []).append(_model_public(model))
    return {
        "kinds": list(PROVIDER_KINDS),
        "providers": [_provider_public(p, by_provider.get(int(p["id"]), [])) for p in providers],
        "default_model_id": int(pref["default_model_id"]) if pref and pref["default_model_id"] else None,
        "bots": [{"bot_id": int(b["bot_id"]), "model_id": int(b["model_id"])} for b in bots],
    }


def create_provider(user_id: int, body: ProviderCreate) -> dict:
    _require_encryption()
    name = _clean_text(body.name, "名称", 64)
    kind = _clean_kind(body.kind)
    base_url = _clean_base_url(body.base_url)
    api_key = _clean_api_key(body.api_key)
    now = _now()
    with get_conn() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM user_llm_provider WHERE user_id = ?", (int(user_id),)
        ).fetchone()
        if int(count["n"] or 0) >= MAX_PROVIDERS_PER_USER:
            raise HTTPException(409, f"最多配置 {MAX_PROVIDERS_PER_USER} 个模型提供商")
        cur = conn.execute(
            "INSERT INTO user_llm_provider (user_id, name, kind, base_url, api_key_enc, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (int(user_id), name, kind, base_url, encrypt_secret(api_key), now, now),
        )
        provider = _owned_provider(conn, user_id, int(cur.lastrowid))
    return _provider_public(provider, [])


def update_provider(user_id: int, provider_id: int, body: ProviderUpdate) -> dict:
    fields: dict[str, Any] = {}
    if body.name is not None:
        fields["name"] = _clean_text(body.name, "名称", 64)
    if body.kind is not None:
        fields["kind"] = _clean_kind(body.kind)
    if body.base_url is not None:
        fields["base_url"] = _clean_base_url(body.base_url)
    if body.api_key is not None and body.api_key.strip():
        _require_encryption()
        fields["api_key_enc"] = encrypt_secret(_clean_api_key(body.api_key))
    with get_conn() as conn:
        _owned_provider(conn, user_id, provider_id)
        if fields:
            fields["updated_at"] = _now()
            assignments = ", ".join(f"{name} = ?" for name in fields)
            conn.execute(
                f"UPDATE user_llm_provider SET {assignments} WHERE id = ? AND user_id = ?",
                (*fields.values(), int(provider_id), int(user_id)),
            )
        provider = _owned_provider(conn, user_id, provider_id)
        models = [_model_public(dict(r)) for r in conn.execute(
            "SELECT * FROM user_llm_model WHERE provider_id = ? AND user_id = ? ORDER BY id",
            (int(provider_id), int(user_id)),
        ).fetchall()]
    return _provider_public(provider, models)


def _clear_model_refs(conn, user_id: int, model_ids: list[int]) -> None:
    for model_id in model_ids:
        conn.execute(
            "UPDATE user_llm_pref SET default_model_id = NULL, updated_at = ? "
            "WHERE user_id = ? AND default_model_id = ?",
            (_now(), int(user_id), int(model_id)),
        )
        conn.execute(
            "DELETE FROM bot_llm_model WHERE user_id = ? AND model_id = ?",
            (int(user_id), int(model_id)),
        )


def delete_provider(user_id: int, provider_id: int) -> None:
    with get_conn() as conn:
        _owned_provider(conn, user_id, provider_id)
        model_ids = [int(r["id"]) for r in conn.execute(
            "SELECT id FROM user_llm_model WHERE provider_id = ? AND user_id = ?",
            (int(provider_id), int(user_id)),
        ).fetchall()]
        _clear_model_refs(conn, user_id, model_ids)
        conn.execute(
            "DELETE FROM user_llm_model WHERE provider_id = ? AND user_id = ?",
            (int(provider_id), int(user_id)),
        )
        conn.execute(
            "DELETE FROM user_llm_provider WHERE id = ? AND user_id = ?",
            (int(provider_id), int(user_id)),
        )


def create_model(user_id: int, provider_id: int, body: ModelCreate) -> dict:
    label = _clean_text(body.label, "显示名", 64)
    model_name = _clean_model_name(body.model_name)
    now = _now()
    with get_conn() as conn:
        _owned_provider(conn, user_id, provider_id)
        count = conn.execute(
            "SELECT COUNT(*) AS n FROM user_llm_model WHERE provider_id = ? AND user_id = ?",
            (int(provider_id), int(user_id)),
        ).fetchone()
        if int(count["n"] or 0) >= MAX_MODELS_PER_PROVIDER:
            raise HTTPException(409, f"每个提供商最多配置 {MAX_MODELS_PER_PROVIDER} 个模型")
        cur = conn.execute(
            "INSERT INTO user_llm_model (user_id, provider_id, label, model_name, max_tokens, "
            "context_tokens, timeout_sec, enabled, supports_vision, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(user_id), int(provider_id), label, model_name, int(body.max_tokens),
                int(body.context_tokens), int(body.timeout_sec), 1 if body.enabled else 0,
                1 if body.supports_vision else 0, now, now,
            ),
        )
        return _model_public(_owned_model(conn, user_id, int(cur.lastrowid)))


def update_model(user_id: int, model_id: int, body: ModelUpdate) -> dict:
    fields: dict[str, Any] = {}
    if body.label is not None:
        fields["label"] = _clean_text(body.label, "显示名", 64)
    if body.model_name is not None:
        fields["model_name"] = _clean_model_name(body.model_name)
    for name in ("max_tokens", "context_tokens", "timeout_sec"):
        value = getattr(body, name)
        if value is not None:
            fields[name] = int(value)
    if body.enabled is not None:
        fields["enabled"] = 1 if body.enabled else 0
    if body.supports_vision is not None:
        fields["supports_vision"] = 1 if body.supports_vision else 0
    with get_conn() as conn:
        _owned_model(conn, user_id, model_id)
        if fields:
            fields["updated_at"] = _now()
            assignments = ", ".join(f"{name} = ?" for name in fields)
            conn.execute(
                f"UPDATE user_llm_model SET {assignments} WHERE id = ? AND user_id = ?",
                (*fields.values(), int(model_id), int(user_id)),
            )
        return _model_public(_owned_model(conn, user_id, model_id))


def delete_model(user_id: int, model_id: int) -> None:
    with get_conn() as conn:
        _owned_model(conn, user_id, model_id)
        _clear_model_refs(conn, user_id, [int(model_id)])
        conn.execute(
            "DELETE FROM user_llm_model WHERE id = ? AND user_id = ?", (int(model_id), int(user_id))
        )


def set_default_model(user_id: int, model_id: int | None) -> dict:
    with get_conn() as conn:
        if model_id is not None:
            _owned_model(conn, user_id, model_id)
        conn.execute("DELETE FROM user_llm_pref WHERE user_id = ?", (int(user_id),))
        conn.execute(
            "INSERT INTO user_llm_pref (user_id, default_model_id, updated_at) VALUES (?, ?, ?)",
            (int(user_id), int(model_id) if model_id is not None else None, _now()),
        )
    return {"default_model_id": int(model_id) if model_id is not None else None}


def set_bot_model(user_id: int, bot_id: int, model_id: int | None) -> dict:
    with get_conn() as conn:
        _owned_bot(conn, user_id, bot_id)
        if model_id is not None:
            _owned_model(conn, user_id, model_id)
        conn.execute("DELETE FROM bot_llm_model WHERE bot_id = ?", (int(bot_id),))
        if model_id is not None:
            conn.execute(
                "INSERT INTO bot_llm_model (bot_id, user_id, model_id, updated_at) VALUES (?, ?, ?, ?)",
                (int(bot_id), int(user_id), int(model_id), _now()),
            )
    return {"bot_id": int(bot_id), "model_id": int(model_id) if model_id is not None else None}


def _usable_model(conn, user_id: int, model_id: int) -> dict | None:
    row = conn.execute(
        "SELECT m.id, m.user_id, m.label, m.model_name, m.max_tokens, m.context_tokens, "
        "m.timeout_sec, m.supports_vision, p.kind, p.base_url, p.api_key_enc "
        "FROM user_llm_model m JOIN user_llm_provider p "
        "ON p.id = m.provider_id AND p.user_id = m.user_id "
        "WHERE m.id = ? AND m.user_id = ? AND m.enabled = 1",
        (int(model_id), int(user_id)),
    ).fetchone()
    return dict(row) if row else None


def resolve_user_model(user_id: int | None, bot_id: int | None = None) -> dict | None:
    """Pick the bot override, then the account default; ``None`` means platform model."""
    if not user_id:
        return None
    with get_conn() as conn:
        candidates: list[int] = []
        if bot_id:
            row = conn.execute(
                "SELECT model_id FROM bot_llm_model WHERE bot_id = ? AND user_id = ?",
                (int(bot_id), int(user_id)),
            ).fetchone()
            if row:
                candidates.append(int(row["model_id"]))
        pref = conn.execute(
            "SELECT default_model_id FROM user_llm_pref WHERE user_id = ?", (int(user_id),)
        ).fetchone()
        if pref and pref["default_model_id"]:
            candidates.append(int(pref["default_model_id"]))
        for model_id in candidates:
            model = _usable_model(conn, int(user_id), model_id)
            if model:
                return _route_info(model)
    return None


def route_for_key(key: str, user_id: int | None) -> dict | None:
    """Accept an explicit BYOK key only when it is signed for ``user_id`` and still usable."""
    parsed = parse_byok_key(key)
    if not parsed or not user_id or parsed[0] != int(user_id):
        return None
    with get_conn() as conn:
        model = _usable_model(conn, parsed[0], parsed[1])
    return _route_info(model) if model else None


def _route_info(model: dict) -> dict:
    return {
        "key": make_byok_key(int(model["user_id"]), int(model["id"])),
        "label": model["label"],
        "model_name": model["model_name"],
        "context_tokens": int(model["context_tokens"]),
        "supports_vision": bool(model.get("supports_vision") or 0),
    }


def helper_model_key(
    user_id: int | None,
    bot_id: int | None = None,
    *,
    fallback: str,
    needs_vision: bool = False,
) -> str:
    """Model key for an auxiliary call (summary, draft, review…) made on behalf of a user.

    The user's BYOK choice wins exactly as for a turn; without one, or when the
    call carries images the BYOK model cannot read, ``fallback`` is used.
    """
    info = resolve_user_model(user_id, bot_id)
    if not info or (needs_vision and not info["supports_vision"]):
        return fallback
    return str(info["key"])


def load_runtime_row(key: str) -> dict:
    """Return an ``llm._load_model``-shaped row for a signed BYOK key."""
    parsed = parse_byok_key(key)
    if not parsed:
        raise UserModelUnavailable("BYOK 模型 key 无效")
    with get_conn() as conn:
        model = _usable_model(conn, parsed[0], parsed[1])
    if not model:
        raise UserModelUnavailable("自带模型已删除或已停用")
    api_key = _decrypt_or_empty(model.get("api_key_enc"))
    if not api_key:
        raise UserModelUnavailable("自带模型的 API Key 无法解密，请重新填写")
    try:
        base_url = check_base_url(model["base_url"])
    except UnsafeProviderUrl as exc:
        raise UserModelUnavailable(str(exc)) from exc
    kind = str(model["kind"])
    return {
        "key": make_byok_key(parsed[0], parsed[1]),
        "name": model["label"],
        "backend": model["model_name"],
        "provider": kind,
        "catalog": "byok",
        "base_url": base_url,
        "api_key": api_key,
        "timeout_sec": int(model["timeout_sec"]),
        "max_tokens": int(model["max_tokens"]),
        "temperature": None,
        "top_p": None,
        "seed": None,
        "extra_config": "{}",
        "thinking_level": None,
        "thinking_protocol": "deepseek" if kind == "deepseek" else "none",
        "step_reflect": 0,
        "enabled": 1,
        "is_default": 0,
        "owner_user_id": parsed[0],
    }


_probe_lock = threading.Lock()
_probe_hits: dict[int, list[float]] = {}


def _probe_allowed(user_id: int) -> bool:
    now = time.monotonic()
    with _probe_lock:
        hits = [t for t in _probe_hits.get(int(user_id), []) if now - t < _PROBE_WINDOW_SEC]
        if len(hits) >= _PROBE_LIMIT:
            _probe_hits[int(user_id)] = hits
            return False
        hits.append(now)
        _probe_hits[int(user_id)] = hits
        return True


def probe_provider(user_id: int, provider_id: int) -> dict:
    """List the provider's models with the stored key; only status and ids are returned."""
    if not _probe_allowed(user_id):
        raise HTTPException(429, "检测过于频繁，请稍后再试")
    with get_conn() as conn:
        provider = _owned_provider(conn, user_id, provider_id)
    api_key = _decrypt_or_empty(provider.get("api_key_enc"))
    if not api_key:
        return {"ok": False, "status": None, "error": "API Key 无法解密，请重新填写", "models": []}
    try:
        base_url = check_base_url(provider["base_url"])
    except UnsafeProviderUrl as exc:
        return {"ok": False, "status": None, "error": str(exc), "models": []}
    try:
        with httpx.Client(timeout=_PROBE_TIMEOUT_SEC, follow_redirects=False) as client:
            resp = client.get(f"{base_url}/models", headers={"Authorization": f"Bearer {api_key}"})
    except httpx.HTTPError:
        return {"ok": False, "status": None, "error": "无法连接到提供商", "models": []}
    if resp.status_code != 200:
        return {"ok": False, "status": resp.status_code, "error": _status_message(resp.status_code), "models": []}
    try:
        data = resp.json().get("data") or []
    except (ValueError, AttributeError):
        data = []
    ids = [str(item.get("id")) for item in data if isinstance(item, dict) and item.get("id")]
    return {"ok": True, "status": 200, "error": "", "models": ids[:200]}


def _status_message(status: int) -> str:
    if status in (401, 403):
        return "API Key 无效或无权限"
    if status == 404:
        return "该地址不提供 /models 接口，可直接添加模型后测试"
    if status == 429:
        return "提供商限流，请稍后再试"
    if 300 <= status < 400:
        return "提供商返回了重定向，请填写最终的 Base URL"
    return f"提供商返回 HTTP {status}"


async def test_model(user_id: int, model_id: int) -> dict:
    """Send a tiny completion through the normal runtime path to prove the model works."""
    from .llm import LLMError, chat_completion

    if not _probe_allowed(user_id):
        raise HTTPException(429, "检测过于频繁，请稍后再试")
    with get_conn() as conn:
        _owned_model(conn, user_id, model_id)
    key = make_byok_key(int(user_id), int(model_id))
    started = time.monotonic()
    try:
        await chat_completion(key, [{"role": "user", "content": "ping"}], max_tokens=16)
    except LLMError as exc:
        status = getattr(exc, "status_code", None)
        message = _status_message(int(status)) if isinstance(status, int) and status >= 300 else "模型调用失败"
        return {"ok": False, "status": status, "error": message, "latency_ms": None}
    return {"ok": True, "status": 200, "error": "", "latency_ms": int((time.monotonic() - started) * 1000)}


router = APIRouter(prefix="/api/user/llm", tags=["user-llm"])


def _uid(user: dict) -> int:
    return int(user["id"])


@router.get("")
def get_settings(user: dict = Depends(get_current_user)):
    return list_settings(_uid(user))


@router.post("/providers")
def post_provider(body: ProviderCreate, user: dict = Depends(get_current_user)):
    return create_provider(_uid(user), body)


@router.patch("/providers/{provider_id}")
def patch_provider(provider_id: int, body: ProviderUpdate, user: dict = Depends(get_current_user)):
    return update_provider(_uid(user), provider_id, body)


@router.delete("/providers/{provider_id}")
def remove_provider(provider_id: int, user: dict = Depends(get_current_user)):
    delete_provider(_uid(user), provider_id)
    return {"ok": True}


@router.post("/providers/{provider_id}/probe")
def post_provider_probe(provider_id: int, user: dict = Depends(get_current_user)):
    return probe_provider(_uid(user), provider_id)


@router.post("/providers/{provider_id}/models")
def post_model(provider_id: int, body: ModelCreate, user: dict = Depends(get_current_user)):
    return create_model(_uid(user), provider_id, body)


@router.patch("/models/{model_id}")
def patch_model(model_id: int, body: ModelUpdate, user: dict = Depends(get_current_user)):
    return update_model(_uid(user), model_id, body)


@router.delete("/models/{model_id}")
def remove_model(model_id: int, user: dict = Depends(get_current_user)):
    delete_model(_uid(user), model_id)
    return {"ok": True}


@router.post("/models/{model_id}/test")
async def post_model_test(model_id: int, user: dict = Depends(get_current_user)):
    return await test_model(_uid(user), model_id)


@router.put("/default")
def put_default(body: ModelChoice, user: dict = Depends(get_current_user)):
    return set_default_model(_uid(user), body.model_id)


@router.put("/bots/{bot_id}")
def put_bot_model(bot_id: int, body: ModelChoice, user: dict = Depends(get_current_user)):
    return set_bot_model(_uid(user), bot_id, body.model_id)
