# -*- coding: utf-8 -*-
"""DeepSeek openai-compat 客户端：读 model 表，直连 /chat/completions。

P1 地基模块，不接入 chat.py。配置全部来自 model 表（key 为别名 pro/flash/vision，
backend 为上游模型名如 deepseek-v4-pro）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import weakref
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

import httpx

from .db import get_conn

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_TIMEOUT_SEC = 60.0

# extra_config 中由本模块接管的 openai 顶层键（其余原样透传）
_CONTROLLED_KEYS = frozenset(
    {"model", "messages", "stream", "tools", "temperature", "max_tokens", "top_p", "seed"}
)

# 每个 running event loop 独立 AsyncClient。httpx 客户端绑死创建时的 loop，
# 进程级单例会在 uvicorn loop 与 asyncio.run（build 线程 / run_agent_sync）
# 之间炸出 Event loop is closed / bound to a different event loop。
_clients: dict[int, httpx.AsyncClient] = {}
_loop_refs: dict[int, weakref.ref] = {}
_cache_lock = threading.Lock()


class LLMError(Exception):
    """网络 / 4xx / 5xx / 配置错误。供上层计费与重试。"""

    def __init__(
        self,
        reason: str,
        *,
        status_code: int | None = None,
    ) -> None:
        self.reason = (reason or "llm error").strip()[:300]
        self.status_code = status_code
        super().__init__(self.reason)

    def __str__(self) -> str:
        if self.status_code is not None:
            return f"LLMError {self.status_code}: {self.reason}"
        return f"LLMError: {self.reason}"


def _new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(DEFAULT_TIMEOUT_SEC),
        limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
    )


def _drop_cached(key: int) -> httpx.AsyncClient | None:
    _loop_refs.pop(key, None)
    return _clients.pop(key, None)


def _on_loop_gone(key: int) -> None:
    with _cache_lock:
        _drop_cached(key)


def _client() -> httpx.AsyncClient:
    """当前 event loop 的 AsyncClient（同 loop 复用 keepalive，跨 loop 不共享）。"""
    loop = asyncio.get_running_loop()
    key = id(loop)
    with _cache_lock:
        client = _clients.get(key)
        loop_ref = _loop_refs.get(key)
        stale = (
            client is None
            or client.is_closed
            or loop.is_closed()
            or (loop_ref is not None and loop_ref() is not loop)
        )
        if stale:
            if client is not None:
                _drop_cached(key)
            client = _new_client()
            _clients[key] = client
            _loop_refs[key] = weakref.ref(loop, lambda _ref, k=key: _on_loop_gone(k))
        return client


def _reset_clients_for_tests() -> None:
    """单测清理缓存；不 aclose（调用方应先 close_http_client）。"""
    with _cache_lock:
        _clients.clear()
        _loop_refs.clear()


async def close_http_client() -> None:
    """关闭当前 running loop 上的 client；无 running loop 时关闭全部。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        await _close_all_clients()
        return
    key = id(loop)
    with _cache_lock:
        client = _drop_cached(key)
    if client is not None and not client.is_closed:
        await client.aclose()


async def _close_all_clients() -> None:
    with _cache_lock:
        items = list(_clients.values())
        _clients.clear()
        _loop_refs.clear()
    for client in items:
        if client is not None and not client.is_closed:
            try:
                await client.aclose()
            except Exception:
                logger.debug("close cached llm client failed", exc_info=True)


def _short_reason(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code") or err.get("type")
            if msg:
                return str(msg)[:300]
        for key in ("detail", "message", "error"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:300]
    return fallback[:300]


def _parse_extra_config(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise LLMError(f"extra_config 不是合法 JSON: {exc}") from exc
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise LLMError("extra_config 必须是 JSON 对象")
    return dict(parsed)


def _as_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _load_model(backend_key: str) -> dict[str, Any]:
    """按 key（别名）优先、backend 次之查找 model 行。"""
    key = (backend_key or "").strip()
    if not key:
        raise LLMError("backend_key 不能为空")
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT key, name, backend, base_url, api_key, timeout_sec,
                   max_tokens, temperature, top_p, seed, extra_config, thinking_level,
                   step_reflect, enabled, is_default
            FROM model
            WHERE key = ? OR backend = ?
            ORDER BY CASE WHEN key = ? THEN 0 ELSE 1 END, is_default DESC, id
            LIMIT 1
            """,
            (key, key, key),
        ).fetchone()
    if row is None:
        raise LLMError(f"模型未找到: {key}", status_code=404)
    if not int(row["enabled"] or 0):
        raise LLMError(f"模型已禁用: {row['key']}", status_code=403)
    api_key = str(row["api_key"] or "").strip()
    if not api_key:
        raise LLMError(f"模型 {row['key']} 未配置 api_key", status_code=503)
    base_url = str(row["base_url"] or "").strip().rstrip("/") or DEFAULT_BASE_URL
    timeout = _as_float(row["timeout_sec"])
    if timeout is None or timeout <= 0:
        timeout = DEFAULT_TIMEOUT_SEC
    return {
        "key": row["key"],
        "name": row["name"],
        "backend": row["backend"],
        "base_url": base_url,
        "api_key": api_key,
        "timeout_sec": timeout,
        "max_tokens": _as_int(row["max_tokens"]),
        "temperature": _as_float(row["temperature"]),
        "top_p": _as_float(row["top_p"]),
        "seed": _as_int(row["seed"]),
        "extra_config": row["extra_config"],
        "thinking_level": row["thinking_level"],
        "step_reflect": row["step_reflect"],
        "enabled": row["enabled"],
        "is_default": row["is_default"],
    }


def _build_body(
    row: Mapping[str, Any],
    messages: Sequence[Mapping[str, Any]],
    *,
    stream: bool,
    tools: list[dict[str, Any]] | None,
    temperature: float | None,
    max_tokens: int | None,
) -> dict[str, Any]:
    extra = _parse_extra_config(row.get("extra_config"))
    body = {k: v for k, v in extra.items() if k not in _CONTROLLED_KEYS}
    # 受控键先从 extra_config 铺底，再按「显式 > 表字段 > extra」覆盖
    for key in ("temperature", "max_tokens", "tools", "top_p", "seed"):
        if key in extra:
            body[key] = extra[key]
    # 默认关闭 thinking：带推理的模型（reasoning_content）会把 max_tokens 预算
    # 消耗在思考上，长输入（大快照/长 prompt）时 content 被截断为空
    # （finish=length + content 空 → 「无 answer」误判失败）。extra_config 显式
    # 配置 thinking 时尊重用户设置。
    if "thinking" not in body:
        body["thinking"] = {"type": "disabled"}
    body["model"] = row["backend"]
    body["messages"] = list(messages)
    if stream:
        body["stream"] = True
    table_temp = row.get("temperature")
    table_max = row.get("max_tokens")
    table_top_p = row.get("top_p")
    table_seed = row.get("seed")
    if table_temp is not None:
        body["temperature"] = table_temp
    if table_max is not None:
        body["max_tokens"] = table_max
    if table_top_p is not None:
        body["top_p"] = table_top_p
    if table_seed is not None:
        body["seed"] = table_seed
    if temperature is not None:
        body["temperature"] = temperature
    if max_tokens is not None:
        body["max_tokens"] = max_tokens
    if tools is not None:
        body["tools"] = tools
    return body


def _extract_content(message: Mapping[str, Any] | None) -> str:
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text") or item.get("content")
                if text:
                    parts.append(str(text))
        return "".join(parts)
    return str(content)


def _extract_usage(payload: Mapping[str, Any] | None) -> dict[str, int]:
    raw = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        raw = {}

    def _tok(*keys: str) -> int:
        for key in keys:
            if key not in raw or isinstance(raw[key], bool):
                continue
            try:
                value = int(raw[key])
            except (TypeError, ValueError, OverflowError):
                continue
            if value >= 0:
                return value
        return 0

    prompt = _tok("prompt_tokens", "input_tokens", "promptTokens")
    completion = _tok("completion_tokens", "output_tokens", "completionTokens")
    total = _tok("total_tokens", "totalTokens")
    if total <= 0:
        total = prompt + completion
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        # 兼容现有 charge_llm_result / normalize_usage
        "input_tokens": prompt,
        "output_tokens": completion,
    }


def _unify_response(payload: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    choices = payload.get("choices") if isinstance(payload, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else {}
    if not isinstance(choice, dict):
        choice = {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    return {
        "content": _extract_content(message),
        "usage": _extract_usage(payload),
        "finish_reason": choice.get("finish_reason"),
        "tool_calls": message.get("tool_calls") or None,
        "model": row["backend"],
        "key": row["key"],
    }


def _raise_http_error(status_code: int, payload: Any, text: str) -> None:
    fallback = text.strip()[:200] or f"http {status_code}"
    raise LLMError(_short_reason(payload, fallback), status_code=status_code)


async def _post_json(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    try:
        resp = await _client().post(url, json=body, headers=headers, timeout=timeout)
    except httpx.TimeoutException as exc:
        raise LLMError(f"请求超时（{timeout}s）", status_code=504) from exc
    except httpx.HTTPError as exc:
        reason = str(exc) or type(exc).__name__
        raise LLMError(f"上游不可达: {reason}", status_code=502) from exc
    try:
        data = resp.json()
    except ValueError:
        data = None
    if resp.status_code >= 400:
        _raise_http_error(resp.status_code, data, resp.text or "")
    if not isinstance(data, dict):
        raise LLMError("上游返回非 JSON 对象", status_code=resp.status_code)
    return data


def _delta_text(chunk: Mapping[str, Any]) -> str:
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    delta = first.get("delta")
    if not isinstance(delta, dict):
        return ""
    content = delta.get("content")
    if isinstance(content, str):
        return content
    return ""


async def _iter_stream(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> AsyncIterator[str]:
    try:
        async with _client().stream(
            "POST", url, json=body, headers=headers, timeout=timeout
        ) as resp:
            if resp.status_code >= 400:
                raw = await resp.aread()
                try:
                    data = json.loads(raw)
                except ValueError:
                    data = None
                _raise_http_error(
                    resp.status_code, data, raw.decode("utf-8", errors="replace")
                )
            async for line in resp.aiter_lines():
                if not line:
                    continue
                if line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data_s = line[5:].strip()
                if not data_s or data_s == "[DONE]":
                    if data_s == "[DONE]":
                        break
                    continue
                try:
                    chunk = json.loads(data_s)
                except ValueError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                text = _delta_text(chunk)
                if text:
                    yield text
    except LLMError:
        raise
    except httpx.TimeoutException as exc:
        raise LLMError(f"请求超时（{timeout}s）", status_code=504) from exc
    except httpx.HTTPError as exc:
        reason = str(exc) or type(exc).__name__
        raise LLMError(f"上游不可达: {reason}", status_code=502) from exc


async def chat_completion(
    backend_key: str,
    messages: Sequence[Mapping[str, Any]],
    *,
    stream: bool = False,
    tools: list[dict[str, Any]] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any] | AsyncIterator[str]:
    """openai-compat chat.completions。

    非流式返回统一 dict（content / usage / finish_reason）；
    流式返回 async generator，yield 文本增量。
    max_tokens / temperature：显式参数 > model 表字段 > extra_config > 不发送。
    """
    row = _load_model(backend_key)
    body = _build_body(
        row,
        messages,
        stream=stream,
        tools=tools,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    url = f"{row['base_url']}/chat/completions"
    headers = {
        "Authorization": f"Bearer {row['api_key']}",
        "Content-Type": "application/json",
    }
    timeout = float(row["timeout_sec"])
    logger.info(
        "llm chat_completion key=%s model=%s stream=%s",
        row["key"],
        row["backend"],
        stream,
    )
    if stream:
        return _iter_stream(url, body, headers, timeout)
    payload = await _post_json(url, body, headers, timeout)
    return _unify_response(payload, row)
