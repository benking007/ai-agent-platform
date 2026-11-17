# -*- coding: utf-8 -*-
"""DeepSeek openai-compat 客户端：读 model 表，直连 /chat/completions。

配置全部来自 model 表（key 为调用别名，backend 为上游模型名）。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import Any

import httpx

from .agent_prompts import canonicalize_role
from .db import get_conn, table_columns
from .http_pool import LoopBoundPool
from .model_routing import resolve_default_backend, thinking_policy

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_SEC = 60.0

# extra_config 中由本模块接管的 openai 顶层键（其余原样透传）
_CONTROLLED_KEYS = frozenset(
    {
        "model",
        "messages",
        "stream",
        "tools",
        "temperature",
        "max_tokens",
        "top_p",
        "seed",
        # Server-owned capability/window metadata is never a vendor parameter.
        "supports_images",
        "context_tokens",
    }
)

# DeepSeek V4 Chat Completions（官方 api.deepseek.com/v1）思考控制。
# 实测 2026-09-01 flash：无 thinking 参数 → 默认开启（有 reasoning_content /
# reasoning_tokens）；thinking={"type":"disabled"} → 无 reasoning_content，
# completion 显著下降（生效）。与官方 OpenAI Format 文档一致。
# 不得改 agent_runtime：chat_completion 可显式传 role；未传时从 system 文案推断。
_THINKING_DISABLED: dict[str, Any] = {"type": "disabled"}
_THINKING_ENABLED: dict[str, Any] = {"type": "enabled"}
_GLM_MAX_TOKENS = 131_072
_ROLE_MARKERS: tuple[tuple[str, str], ...] = (
    ("executor", "—— 自动化执行器（硬性约束）——"),
    ("distill", "—— 产物提炼器（硬性约束）——"),
    ("creator", "转写为可直接交给执行 agent 执行的完整任务提示词"),
    ("summarize", "从给定分析报告中提炼一条中文推送摘要"),
    ("judge", "根据给定数据快照判断监控条件是否命中"),
    # executor 的 system 也含 fin-data 段，必须排在 invest 之前
    ("invest", "—— fin-data 真实数据（必须优先调用，禁止编造数字）——"),
)

_pool = LoopBoundPool(
    lambda: httpx.AsyncClient(
        timeout=httpx.Timeout(DEFAULT_TIMEOUT_SEC),
        limits=httpx.Limits(max_keepalive_connections=10, max_connections=20),
    )
)


class LLMError(Exception):
    """网络 / 4xx / 5xx / 配置错误。供上层计费与重试。"""

    def __init__(
        self,
        reason: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        error_type: str | None = None,
    ) -> None:
        self.reason = (reason or "llm error").strip()[:300]
        self.status_code = status_code
        # Preserve structured provider classification without expanding the
        # public error text or retaining a request/response payload.
        self.error_code = error_code[:128] if isinstance(error_code, str) else None
        self.error_type = error_type[:128] if isinstance(error_type, str) else None
        super().__init__(self.reason)

    def __str__(self) -> str:
        if self.status_code is not None:
            return f"LLMError {self.status_code}: {self.reason}"
        return f"LLMError: {self.reason}"


def _require_legacy_model_transport():
    """The independent Gateway uses its metered transport, never this path.

    Role-based enforcement survives new asyncio Tasks and worker threads. A
    business tool cannot spawn a second legacy model loop behind the proxy.
    """
    from .service_role import current_role,require_execution
    require_execution()
    if current_role()=="gateway":
        raise LLMError("legacy_model_transport_denied",status_code=403,error_code="LEGACY_MODEL_TRANSPORT_DENIED")


def _client() -> httpx.AsyncClient:
    return _pool.get()


def _reset_clients_for_tests() -> None:
    _pool.reset_for_tests()


async def close_http_client() -> None:
    await _pool.close()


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


def _is_glm(row: Mapping[str, Any]) -> bool:
    """判断模型是否为智谱 GLM（兼容 provider 缺失的旧调用方）。"""
    provider = str(row.get("provider") or "").strip().lower()
    base_url = str(row.get("base_url") or "").lower()
    return provider == "glm" or "bigmodel.cn" in base_url


def _apply_mybot_sampling_policy(
    body: dict[str, Any], row: Mapping[str, Any]
) -> None:
    """MyBot DeepSeek 使用官方思考模式默认采样，不改其他目录/供应商。

    temperature / penalties 在思考模式下无效；top_p 则由模型和 tools
    决定有效范围。不要把旧的 0.2 / 0.9 显示成正在生效的准确性控制。
    seed 不是当前 DeepSeek Chat Completions 文档化的参数，也不作为复现保证。
    非思考模式仍允许管理员配置有效的 temperature / top_p。
    """
    catalog = str(row.get("catalog") or "").strip().lower()
    legacy_key = str(row.get("key") or "") in {"mybot_flash", "mybot_pro"}
    if catalog != "mybot" and not (not catalog and legacy_key):
        return
    provider = str(row.get("provider") or "").strip().lower()
    backend = str(row.get("backend") or "").strip().lower()
    if provider != "deepseek" or not backend.startswith("deepseek"):
        return
    body.pop("seed", None)
    mode = body.get("thinking")
    if isinstance(mode, Mapping):
        enabled = str(mode.get("type") or "").lower() == "enabled"
    else:
        enabled = str(body.get("reasoning_effort") or "high").lower() != "none"
    if enabled:
        for key in ("temperature", "top_p", "presence_penalty", "frequency_penalty"):
            body.pop(key, None)


def infer_role_from_messages(messages: Sequence[Mapping[str, Any]]) -> str | None:
    """从 system 文案推断角色。executor 必须先于 invest（二者共享 fin-data 段）。"""
    parts: list[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if str(msg.get("role") or "") != "system":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for item in content:
                if isinstance(item, str):
                    parts.append(item)
                elif isinstance(item, dict):
                    parts.append(str(item.get("text") or item.get("content") or ""))
    blob = "\n".join(parts)
    for role, marker in _ROLE_MARKERS:
        if marker in blob:
            return role
    return None


def thinking_for_role(
    role: str | None,
    *,
    thinking_level: str | None = None,
    row: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """按角色返回应写入请求体的思考字段。空 role 视为关闭（安全默认）。"""
    glm = _is_glm(row or {})
    if not (role or "").strip():
        return {} if glm else {"thinking": dict(_THINKING_DISABLED)}
    policy = thinking_policy()
    key = canonicalize_role(role)
    enabled_roles = frozenset(str(item) for item in policy.get("enabled_roles", []))
    if key in enabled_roles:
        out: dict[str, Any] = {"thinking": dict(_THINKING_ENABLED)}
        level = (thinking_level or "").strip().lower()
        reasoning_efforts = frozenset(
            str(item) for item in policy.get("reasoning_efforts", [])
        )
        if level in reasoning_efforts:
            out["reasoning_effort"] = level
        return out
    default_mode = str(policy.get("default") or "disabled").strip().lower()
    if glm:
        return {}
    return {
        "thinking": dict(
            _THINKING_ENABLED if default_mode == "enabled" else _THINKING_DISABLED
        )
    }


def _apply_thinking(
    body: dict[str, Any],
    extra: Mapping[str, Any],
    row: Mapping[str, Any],
    messages: Sequence[Mapping[str, Any]],
    *,
    role: str | None,
    thinking: Mapping[str, Any] | None,
) -> None:
    """思考档位优先级：显式 thinking 参数 > extra_config > role / 文案推断 > 关闭。"""
    # Generic OpenAI-compatible endpoints reject the vendor-specific thinking field.
    if row.get("thinking_protocol") == "none":
        return
    if thinking is not None:
        body["thinking"] = dict(thinking)
        return
    if "thinking" in extra or "reasoning_effort" in extra:
        return
    resolved = (role or "").strip().lower() or infer_role_from_messages(messages)
    body.update(
        thinking_for_role(
            resolved,
            thinking_level=row.get("thinking_level"),
            row=row,
        )
    )


def _load_model(backend_key: str) -> dict[str, Any]:
    """按 key（别名）优先、backend 次之查找 model 行。"""
    key = (backend_key or "").strip()
    if not key:
        raise LLMError("backend_key 不能为空")
    from .user_llm_keys import is_byok_model_key

    if is_byok_model_key(key):
        from .user_llm import UserModelUnavailable, load_runtime_row

        try:
            return load_runtime_row(key)
        except UserModelUnavailable as exc:
            raise LLMError(str(exc), status_code=503) from exc
    from .model_routing import model_lookup_order_sql

    with get_conn() as conn:
        # catalog 迁移前的最小/旧模型表仍可读，绝不在请求阶段补表或写配置。
        catalog_sql = (
            "catalog"
            if "catalog" in table_columns(conn, "model")
            else "'myfund' AS catalog"
        )
        row = conn.execute(
            "SELECT key, name, backend, provider, base_url, api_key, timeout_sec, "
            "max_tokens, temperature, top_p, seed, extra_config, thinking_level, "
            f"step_reflect, enabled, is_default, {catalog_sql} "
            "FROM model WHERE key = ? OR backend = ? "
            f"{model_lookup_order_sql(conn)} LIMIT 1",
            (key, key, key),
        ).fetchone()
    if row is None:
        raise LLMError(f"模型未找到: {key}", status_code=404)
    if not int(row["enabled"] or 0):
        raise LLMError(f"模型已禁用: {row['key']}", status_code=403)
    from .secret_store import SecretDecryptError, decrypt_secret

    try:
        api_key = decrypt_secret(row["api_key"]).strip()
    except SecretDecryptError as exc:
        raise LLMError(
            f"模型 {row['key']} 的 api_key 无法解密（MYFUND_KEY_ENC_KEY 已变更？）"
            "，请在模型管理重新填写",
            status_code=503,
        ) from exc
    if not api_key:
        raise LLMError(f"模型 {row['key']} 未配置 api_key", status_code=503)
    base_url = str(row["base_url"] or "").strip().rstrip("/")
    if not base_url:
        raise LLMError(f"模型 {row['key']} 未配置 base_url", status_code=503)
    timeout = _as_float(row["timeout_sec"])
    if timeout is None or timeout <= 0:
        timeout = DEFAULT_TIMEOUT_SEC
    return {
        "key": row["key"],
        "name": row["name"],
        "backend": row["backend"],
        "provider": row["provider"],
        "catalog": row["catalog"],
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


def resolve_model_timeout_sec(backend_key: str, fallback: float = 60.0) -> float:
    """读取 model.timeout_sec，不要求 api_key 已配置，供墙钟预算校验。"""
    key = (backend_key or "").strip()
    default = max(1.0, float(fallback))
    if not key:
        return default
    try:
        from .model_routing import model_lookup_order_sql
        from .user_llm_keys import parse_byok_key

        parsed = parse_byok_key(key)
        if parsed:
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT timeout_sec FROM user_llm_model WHERE id = ? AND user_id = ? AND enabled = 1",
                    (parsed[1], parsed[0]),
                ).fetchone()
            return float(row["timeout_sec"]) if row and float(row["timeout_sec"] or 0) > 0 else default
        with get_conn() as conn:
            row = conn.execute(
                "SELECT timeout_sec FROM model "
                "WHERE enabled = 1 AND (`key` = ? OR backend = ?) "
                f"{model_lookup_order_sql(conn)} LIMIT 1",
                (key, key, key),
            ).fetchone()
        if row is not None and float(row["timeout_sec"] or 0) > 0:
            return float(row["timeout_sec"])
    except Exception:  # noqa: BLE001 - 旧库/启动迁移前回落默认值
        logger.debug("resolve model timeout failed backend=%s", key, exc_info=True)
    return default


def _build_body(
    row: Mapping[str, Any],
    messages: Sequence[Mapping[str, Any]],
    *,
    stream: bool,
    tools: list[dict[str, Any]] | None,
    temperature: float | None,
    max_tokens: int | None,
    role: str | None = None,
    thinking: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    extra = _parse_extra_config(row.get("extra_config"))
    body = {k: v for k, v in extra.items() if k not in _CONTROLLED_KEYS}
    # 受控键先从 extra_config 铺底，再按「显式 > 表字段 > extra」覆盖
    for key in ("temperature", "max_tokens", "tools", "top_p", "seed"):
        if key in extra:
            body[key] = extra[key]
    # 按角色落思考档：invest 开启；creator/executor/distill/summarize/judge 关闭。
    # extra_config 显式配置 thinking / reasoning_effort 时尊重运维设置。
    _apply_thinking(body, extra, row, messages, role=role, thinking=thinking)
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
    resolved_role = (role or "").strip().lower() or infer_role_from_messages(messages)
    if canonicalize_role(resolved_role or "invest") == "creator" and not tools:
        body.setdefault("response_format", {"type": "json_object"})
    if _is_glm(row) and "max_tokens" in body:
        configured_max = _as_int(body["max_tokens"])
        if configured_max is None:
            body.pop("max_tokens", None)
        else:
            body["max_tokens"] = min(configured_max, _GLM_MAX_TOKENS)
    _apply_mybot_sampling_policy(body, row)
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


def _extract_usage(payload: Mapping[str, Any] | None) -> dict[str, Any]:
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
    cached = _tok(
        "prompt_cache_hit_tokens",
        "cached_input_tokens",
        "cached_tokens",
    )
    details = raw.get("prompt_tokens_details")
    if cached <= 0 and isinstance(details, dict):
        try:
            detail_cached = details.get("cached_tokens")
            if not isinstance(detail_cached, bool):
                cached = max(0, int(detail_cached or 0))
        except (TypeError, ValueError, OverflowError):
            cached = 0
    cache_miss = _tok("prompt_cache_miss_tokens")
    if prompt <= 0 and (cached > 0 or cache_miss > 0):
        prompt = cached + cache_miss
    total = _tok("total_tokens", "totalTokens")
    if total <= 0:
        total = prompt + completion
    usage = dict(raw)
    usage.update(
        {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": total,
            "cached_tokens": cached,
            "cached_input_tokens": cached,
            # 兼容现有 charge_llm_result / normalize_usage
            "input_tokens": prompt,
            "output_tokens": completion,
        }
    )
    return usage


def _unify_response(
    payload: Mapping[str, Any], row: Mapping[str, Any]
) -> dict[str, Any]:
    choices = payload.get("choices") if isinstance(payload, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else {}
    if not isinstance(choice, dict):
        choice = {}
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    unified = {
        "content": _extract_content(message),
        "usage": _extract_usage(payload),
        "finish_reason": choice.get("finish_reason"),
        "tool_calls": message.get("tool_calls") or None,
        "model": row["backend"],
        "key": row["key"],
    }
    # DeepSeek thinking + tool-calling protocol requires the assistant's
    # reasoning_content to be replayed unchanged with that tool-call message.
    # Keep presence semantics (absent vs. null/empty) instead of normalizing it.
    if "reasoning_content" in message:
        unified["reasoning_content"] = message["reasoning_content"]
    return unified


def _raise_http_error(status_code: int, payload: Any, text: str) -> None:
    fallback = text.strip()[:200] or f"http {status_code}"
    error = payload.get("error") if isinstance(payload, dict) else None
    details = error if isinstance(error, dict) else payload if isinstance(payload, dict) else {}
    raise LLMError(_short_reason(payload, fallback), status_code=status_code,
                   error_code=details.get("code"), error_type=details.get("type"))


async def _post_json(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    _require_legacy_model_transport()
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
    _require_legacy_model_transport()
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


def _merge_stream_tool_calls(
    target: dict[int, dict[str, Any]], raw_calls: Any
) -> None:
    """Merge OpenAI-compatible tool-call fragments by their stream index."""

    if not isinstance(raw_calls, list):
        return
    for position, raw in enumerate(raw_calls):
        if not isinstance(raw, Mapping):
            continue
        try:
            index = int(raw.get("index", position))
        except (TypeError, ValueError, OverflowError):
            index = position
        item = target.setdefault(
            index,
            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
        )
        if raw.get("id"):
            item["id"] += str(raw["id"])
        if raw.get("type"):
            item["type"] = str(raw["type"])
        function = raw.get("function")
        if not isinstance(function, Mapping):
            continue
        if function.get("name"):
            item["function"]["name"] += str(function["name"])
        if function.get("arguments"):
            item["function"]["arguments"] += str(function["arguments"])


async def _collect_stream(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    row: Mapping[str, Any],
    on_delta: Callable[[str], Any],
    on_reasoning_delta: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Collect an SSE completion while forwarding content deltas immediately."""

    content: list[str] = []
    reasoning: list[str] = []
    tool_calls: dict[int, dict[str, Any]] = {}
    finish_reason: Any = None
    usage_payload: dict[str, Any] = {}
    saw_choice = False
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
                if not line or line.startswith(":") or not line.startswith("data:"):
                    continue
                data_s = line[5:].strip()
                if data_s == "[DONE]":
                    break
                if not data_s:
                    continue
                try:
                    chunk = json.loads(data_s)
                except ValueError:
                    continue
                if not isinstance(chunk, Mapping):
                    continue
                if isinstance(chunk.get("usage"), Mapping):
                    usage_payload = dict(chunk)
                choices = chunk.get("choices")
                choice = choices[0] if isinstance(choices, list) and choices else None
                if not isinstance(choice, Mapping):
                    continue
                saw_choice = True
                if choice.get("finish_reason") is not None:
                    finish_reason = choice.get("finish_reason")
                delta = choice.get("delta")
                if not isinstance(delta, Mapping):
                    continue
                text = delta.get("content")
                if isinstance(text, str) and text:
                    content.append(text)
                    callback_result = on_delta(text)
                    if inspect.isawaitable(callback_result):
                        await callback_result
                reasoning_text = delta.get("reasoning_content")
                if isinstance(reasoning_text, str) and reasoning_text:
                    reasoning.append(reasoning_text)
                    if on_reasoning_delta is not None:
                        callback_result = on_reasoning_delta(reasoning_text)
                        if inspect.isawaitable(callback_result):
                            await callback_result
                _merge_stream_tool_calls(tool_calls, delta.get("tool_calls"))
    except LLMError:
        raise
    except httpx.TimeoutException as exc:
        raise LLMError(f"请求超时（{timeout}s）", status_code=504) from exc
    except httpx.HTTPError as exc:
        reason = str(exc) or type(exc).__name__
        raise LLMError(f"上游不可达: {reason}", status_code=502) from exc

    if not saw_choice or finish_reason is None:
        raise LLMError("流式响应缺少完整终止标记", status_code=502)

    message: dict[str, Any] = {"content": "".join(content)}
    if reasoning:
        message["reasoning_content"] = "".join(reasoning)
    if tool_calls:
        message["tool_calls"] = [tool_calls[index] for index in sorted(tool_calls)]
    payload: dict[str, Any] = {
        "choices": [{"finish_reason": finish_reason, "message": message}],
    }
    if isinstance(usage_payload.get("usage"), Mapping):
        payload["usage"] = dict(usage_payload["usage"])
    return _unify_response(payload, row)


async def chat_completion(
    backend_key: str,
    messages: Sequence[Mapping[str, Any]],
    *,
    stream: bool = False,
    tools: list[dict[str, Any]] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    role: str | None = None,
    thinking: Mapping[str, Any] | None = None,
    on_delta: Callable[[str], Any] | None = None,
    on_reasoning_delta: Callable[[str], Any] | None = None,
) -> dict[str, Any] | AsyncIterator[str]:
    """openai-compat chat.completions。

    非流式返回统一 dict（content / usage / finish_reason）；
    流式返回 async generator，yield 文本增量；传入 on_delta 时边转发增量边
    聚合为与非流式一致的统一 dict（含可用的 usage/tool_calls/finish_reason）。
    max_tokens / temperature：显式参数 > model 表字段 > extra_config > 不发送。
    role / thinking：显式 thinking > extra_config > role（或 system 文案推断）> 关闭。
    MyBot DeepSeek 思考模式最终移除无效/由官方默认管理的采样字段；
    seed 不作为该供应商的文档化参数发送。其他目录/供应商不受此策略影响。
    """
    _require_legacy_model_transport()
    row = _load_model(backend_key)
    use_stream = stream or on_delta is not None
    body = _build_body(
        row,
        messages,
        stream=use_stream,
        tools=tools,
        temperature=temperature,
        max_tokens=max_tokens,
        role=role,
        thinking=thinking,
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
        use_stream,
    )
    if on_delta is not None:
        # OpenAI-compatible providers that support it return usage on the final
        # empty choices chunk. Providers rejecting the option are retried by the
        # runtime through the existing non-streaming terminal path.
        body.setdefault("stream_options", {"include_usage": True})
        return await _collect_stream(
            url, body, headers, timeout, row, on_delta, on_reasoning_delta
        )
    if stream:
        return _iter_stream(url, body, headers, timeout)
    payload = await _post_json(url, body, headers, timeout)
    return _unify_response(payload, row)
