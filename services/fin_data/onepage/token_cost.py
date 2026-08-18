"""OnePage AI 解读：解析 OpenAI 兼容 usage，并按模型单价测算人民币费用。

DeepSeek 公开价（元 / 百万 tokens，来源 https://api-docs.deepseek.com/zh-cn/quick_start/pricing/，
2026-08 快照，仅 deepseek-v4-flash / deepseek-v4-pro 两档）：

| 项目 | v4-flash 空闲 | v4-flash 高峰 | v4-pro 空闲 | v4-pro 高峰 |
|---|---|---|---|---|
| 输入（缓存未命中） | 1.5 | 3.0 | 4.5 | 9.0 |
| 输入（缓存命中） | 0.05 | 0.10 | 0.15 | 0.30 |
| 输出 | 4.5 | 9.0 | 13.5 | 27.0 |

峰谷时段：高峰 = 北京时间 9:00–12:00、14:00–18:00；其余为空闲时段（半价）。
空闲时段价格为高峰时段价格的一半。

非 DeepSeek 端点：读环境变量 / 设置文件中的可配置单价（自定义单价不区分峰谷）；
都没有则标注「价格未配置」。
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

_BEIJING_TZ = ZoneInfo("Asia/Shanghai")

# 元 / 百万 tokens（DeepSeek v4 官方价，峰/谷两档）
DEEPSEEK_PRICES: dict[str, dict[str, float]] = {
    "deepseek-v4-flash": {
        "input_peak": 3.0,
        "input_offpeak": 1.5,
        "cache_hit_input_peak": 0.10,
        "cache_hit_input_offpeak": 0.05,
        "output_peak": 9.0,
        "output_offpeak": 4.5,
    },
    "deepseek-v4-pro": {
        "input_peak": 9.0,
        "input_offpeak": 4.5,
        "cache_hit_input_peak": 0.30,
        "cache_hit_input_offpeak": 0.15,
        "output_peak": 27.0,
        "output_offpeak": 13.5,
    },
}

# 高峰时段（北京时间，每日）：09:00–12:00、14:00–18:00
_PEAK_RANGES = ((9, 12), (14, 18))


def _as_int(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number >= 0 else 0


def _as_price(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def is_deepseek_endpoint(base_url: str | None) -> bool:
    return "deepseek" in str(base_url or "").lower()


def is_peak_hour(now: datetime | None = None) -> bool:
    """北京时间高峰时段判定：09:00–12:00、14:00–18:00（每日，含周末）。"""
    current = now.astimezone(_BEIJING_TZ) if now is not None else datetime.now(_BEIJING_TZ)
    hour = current.hour + current.minute / 60.0 + current.second / 3600.0
    return any(start <= hour < end for start, end in _PEAK_RANGES)


def peak_label(peak: bool) -> str:
    return "高峰时段" if peak else "空闲时段"


def _env_overrides() -> dict[str, float]:
    mapping = {
        "input": os.getenv("ONEPAGE_LLM_INPUT_PRICE_PER_MILLION"),
        "output": os.getenv("ONEPAGE_LLM_OUTPUT_PRICE_PER_MILLION"),
        "cache_hit_input": os.getenv("ONEPAGE_LLM_CACHE_HIT_INPUT_PRICE_PER_MILLION"),
    }
    return {key: price for key, raw in mapping.items() if (price := _as_price(raw)) is not None}


def _settings_overrides(settings: Mapping[str, Any] | None) -> dict[str, float]:
    if not isinstance(settings, Mapping):
        return {}
    mapping = {
        "input": settings.get("input_price_per_million"),
        "output": settings.get("output_price_per_million"),
        "cache_hit_input": settings.get("cache_hit_input_price_per_million"),
    }
    return {key: price for key, raw in mapping.items() if (price := _as_price(raw)) is not None}


def canonical_deepseek_model(model: str | None) -> str | None:
    """Map a deployed model name onto the built-in DeepSeek v4 price tiers."""
    name = str(model or "").strip().lower()
    if not name:
        return None
    if "v4-pro" in name or "-pro" in name or name.endswith("pro"):
        return "deepseek-v4-pro"
    if "v4-flash" in name or "-flash" in name or name.endswith("flash"):
        return "deepseek-v4-flash"
    return None


def resolve_price(
    model: str | None,
    base_url: str | None = None,
    settings: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, float | None] | None, str]:
    """Return (price_table, price_note). price_table is None when unpriced.

    DeepSeek 内置价目按当前时段（峰/谷）取档；自定义单价优先且不区分峰谷。
    """
    overrides = _env_overrides()
    overrides.update(_settings_overrides(settings))
    if "input" in overrides and "output" in overrides:
        return (
            {
                "input": overrides["input"],
                "output": overrides["output"],
                "cache_hit_input": overrides.get("cache_hit_input"),
            },
            (
                "按自定义单价测算（输入 "
                f"{overrides['input']}/百万、输出 {overrides['output']}/百万 tokens，不区分峰谷）"
            ),
        )

    deepseek_like = is_deepseek_endpoint(base_url) or "deepseek" in str(model or "").lower()
    if deepseek_like:
        canon = canonical_deepseek_model(model)
        if canon is None:
            return None, "价格未配置（DeepSeek 模型不在内置价目，请核对官方定价页）"
        peak = is_peak_hour(now)
        tier = "peak" if peak else "offpeak"
        table = DEEPSEEK_PRICES[canon]
        price = {
            "input": table[f"input_{tier}"],
            "output": table[f"output_{tier}"],
            "cache_hit_input": table[f"cache_hit_input_{tier}"],
        }
        label = peak_label(peak)
        note = (
            f"按 DeepSeek {canon} 公开价·{label}测算（输入 {price['input']}/百万、"
            f"命中 {price['cache_hit_input']}/百万、输出 {price['output']}/百万 tokens）"
        )
        if str(model or "").strip() and str(model).strip().lower() != canon:
            note += f"；当前模型 {model} 按该档估算"
        return price, note

    return None, "价格未配置"


def parse_usage(usage: Any) -> dict[str, int]:
    """Normalize an OpenAI-compatible ``usage`` object."""
    if not isinstance(usage, Mapping):
        return {"prompt": 0, "completion": 0, "total": 0, "cache_hit": 0}
    prompt = _as_int(usage.get("prompt_tokens"))
    completion = _as_int(usage.get("completion_tokens"))
    total = _as_int(usage.get("total_tokens"))
    if total <= 0:
        total = prompt + completion
    details = usage.get("prompt_tokens_details")
    cache_hit = _as_int(usage.get("prompt_cache_hit_tokens") or usage.get("cached_tokens"))
    if cache_hit <= 0 and isinstance(details, Mapping):
        cache_hit = _as_int(details.get("cached_tokens") or details.get("cache_tokens"))
    if cache_hit > prompt:
        cache_hit = prompt
    return {
        "prompt": prompt,
        "completion": completion,
        "total": total,
        "cache_hit": cache_hit,
    }


def estimate_cost_cny(
    tokens: Mapping[str, int],
    price: Mapping[str, float | None] | None,
    *,
    peak: bool | None = None,
) -> float | None:
    if not price or price.get("input") is None or price.get("output") is None:
        return None
    prompt = int(tokens.get("prompt") or 0)
    completion = int(tokens.get("completion") or 0)
    cache_hit = min(int(tokens.get("cache_hit") or 0), prompt)
    cache_miss = max(prompt - cache_hit, 0)
    cache_price = price.get("cache_hit_input")
    if cache_hit and cache_price is not None:
        input_cost = cache_miss * float(price["input"]) + cache_hit * float(cache_price)
    else:
        input_cost = prompt * float(price["input"])
    raw = (input_cost + completion * float(price["output"])) / 1_000_000.0
    return round(raw, 4)


def empty_usage(
    model: str | None = None,
    *,
    note: str,
) -> dict[str, Any]:
    return {
        "tokens": {"prompt": 0, "completion": 0, "total": 0},
        "cost_cny": 0.0,
        "model": model,
        "price_note": note,
    }


def build_usage_payload(
    usage: Any,
    *,
    model: str | None,
    base_url: str | None = None,
    settings: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the public token/cost object attached to an interpretation."""
    parsed = parse_usage(usage)
    tokens = {
        "prompt": parsed["prompt"],
        "completion": parsed["completion"],
        "total": parsed["total"],
    }
    price, price_note = resolve_price(model, base_url, settings)
    return {
        "tokens": tokens,
        "cost_cny": estimate_cost_cny(parsed, price),
        "model": model,
        "price_note": price_note,
    }


def add_usage(left: Mapping[str, Any] | None, right: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Sum token counts across retries; keep the later model/note/cost."""
    if not isinstance(right, Mapping):
        return dict(left) if isinstance(left, Mapping) else None
    if not isinstance(left, Mapping):
        return dict(right)
    left_tokens = left.get("tokens") if isinstance(left.get("tokens"), Mapping) else {}
    right_tokens = right.get("tokens") if isinstance(right.get("tokens"), Mapping) else {}
    merged_tokens = {
        "prompt": int(left_tokens.get("prompt") or 0) + int(right_tokens.get("prompt") or 0),
        "completion": int(left_tokens.get("completion") or 0) + int(right_tokens.get("completion") or 0),
        "total": int(left_tokens.get("total") or 0) + int(right_tokens.get("total") or 0),
    }
    cache_hit = int(left_tokens.get("cache_hit") or 0) + int(right_tokens.get("cache_hit") or 0)
    price, price_note = resolve_price(
        str(right.get("model") or left.get("model") or ""),
        None,
        None,
    )
    # 重试合计后按同一单价重算；若无单价则沿用右侧字段
    cost = estimate_cost_cny({**merged_tokens, "cache_hit": cache_hit}, price)
    if cost is None:
        left_cost = left.get("cost_cny")
        right_cost = right.get("cost_cny")
        if left_cost is not None and right_cost is not None:
            cost = round(float(left_cost) + float(right_cost), 4)
        else:
            cost = right_cost if right_cost is not None else left_cost
    return {
        "tokens": merged_tokens,
        "cost_cny": cost,
        "model": right.get("model") or left.get("model"),
        "price_note": right.get("price_note") or price_note,
    }


def mark_cache_hit(payload: Mapping[str, Any] | None, *, model: str | None = None) -> dict[str, Any]:
    """Rewrite a stored interpretation so this request is billed as cache-free."""
    result = dict(payload or {})
    tokens = result.get("tokens") if isinstance(result.get("tokens"), Mapping) else None
    result["from_cache"] = True
    result["tokens"] = {
        "prompt": int(tokens.get("prompt") or 0) if tokens else 0,
        "completion": int(tokens.get("completion") or 0) if tokens else 0,
        "total": int(tokens.get("total") or 0) if tokens else 0,
    }
    result["cost_cny"] = 0.0
    result["model"] = model or result.get("model") or result.get("source")
    result["price_note"] = "缓存命中，费用未重复计算"
    return result


def apply_usage(
    result: dict[str, Any],
    usage_payload: Mapping[str, Any] | None,
    *,
    from_cache: bool = False,
    is_fallback: bool = False,
    model: str | None = None,
) -> dict[str, Any]:
    """Attach token/cost fields onto an interpretation payload."""
    resolved_model = model or (usage_payload or {}).get("model") or result.get("source")
    if is_fallback:
        spent = ""
        if isinstance(usage_payload, Mapping) and isinstance(usage_payload.get("tokens"), Mapping):
            total = int(usage_payload["tokens"].get("total") or 0)
            if total:
                spent = f"（本次曾消耗 total={total} tokens）"
        result.update(empty_usage(resolved_model, note=f"LLM 调用失败，未计费{spent}"))
        return result
    if from_cache:
        result.update(mark_cache_hit(result if usage_payload is None else {**result, **dict(usage_payload)}, model=resolved_model))
        return result
    if isinstance(usage_payload, Mapping):
        result["tokens"] = dict(usage_payload.get("tokens") or {"prompt": 0, "completion": 0, "total": 0})
        result["cost_cny"] = usage_payload.get("cost_cny")
        result["model"] = usage_payload.get("model") or resolved_model
        result["price_note"] = usage_payload.get("price_note") or "价格未配置"
        return result
    result["tokens"] = None
    result["cost_cny"] = None
    result["model"] = resolved_model
    result["price_note"] = "未返回 usage"
    return result


__all__ = [
    "DEEPSEEK_PRICES",
    "add_usage",
    "apply_usage",
    "build_usage_payload",
    "canonical_deepseek_model",
    "empty_usage",
    "estimate_cost_cny",
    "is_deepseek_endpoint",
    "is_peak_hour",
    "mark_cache_hit",
    "parse_usage",
    "peak_label",
    "resolve_price",
]
