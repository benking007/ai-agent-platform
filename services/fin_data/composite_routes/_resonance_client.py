"""Resonance (8002) 只读客户端 — composite 层共用。

上游真源: https://github.com/OrangesHuang/Resonance
ETF 监控池由 /api/etf/list 动态返回（etfs 表镜像）；增删标的无需改 fin-data。
"""

from __future__ import annotations

import os
from typing import Any

import httpx

RESONANCE_BASE_URL = os.getenv("RESONANCE_BASE_URL", "http://127.0.0.1:8002")
RESONANCE_UPSTREAM_TIP = "351f9d58152e10efd2447c997b8ee4db66b5ac6a"

_VERDICT_MAP = {
    "机会共振": "opportunity",
    "危险共振": "danger",
}


def verdict_class(verdict: str | None) -> str:
    if not verdict:
        return "neutral"
    return _VERDICT_MAP.get(verdict, "neutral")


def lights_from_indicators(indicators: list[dict] | None) -> dict[str, dict[str, Any]]:
    lights: dict[str, dict[str, Any]] = {}
    for it in indicators or []:
        key = it.get("key")
        if not key:
            continue
        lights[str(key)] = {
            "state": it.get("state"),
            "value": it.get("value"),
            "display": it.get("display"),
            "note": it.get("note"),
        }
    return lights


def composite_fields_from_overview(
    overview: dict[str, Any],
    lights: dict[str, dict[str, Any]] | None = None,
) -> tuple[Any, Any]:
    """从 overview 提取 composite_prob / composite_signal（兼容旧顶层字段）。"""
    lights = lights or lights_from_indicators(overview.get("indicators"))
    cp = overview.get("composite_prob")
    cs = overview.get("composite_signal")
    sig = lights.get("composite_signal") or lights.get("trade_direction")
    if cp is None and sig:
        cp = sig.get("value")
    if cs is None and cp is not None:
        cs = cp
    return cp, cs


def etf_overview_row(etf: dict[str, Any], overview: dict[str, Any] | None) -> dict[str, Any]:
    """单只 ETF overview → market-strategy etf_national detail 行。"""
    base = {
        "code": etf["code"],
        "name": etf.get("name") or (overview or {}).get("name"),
        "idx": etf.get("idx"),
    }
    if not overview:
        return {
            **base,
            "verdict": None,
            "verdict_class": "unavailable",
            "error": "overview 拉取失败",
        }
    lights = lights_from_indicators(overview.get("indicators"))
    cp, cs = composite_fields_from_overview(overview, lights)
    return {
        **base,
        "verdict": overview.get("verdict"),
        "verdict_class": verdict_class(overview.get("verdict")),
        "red_count": overview.get("red_count"),
        "green_count": overview.get("green_count"),
        "composite_prob": cp,
        "composite_signal": cs,
        "lights": lights,
        "as_of": overview.get("date"),
        "safe_end": overview.get("safe_end"),
    }


def summarize_supply(raw: dict[str, Any]) -> dict[str, Any]:
    unlock = raw.get("unlock") or {}
    reduction = raw.get("reduction") or {}
    ipo = raw.get("ipo") or {}
    return {
        "today": raw.get("today"),
        "updated": raw.get("updated"),
        "unlock_horizon": unlock.get("horizon"),
        "unlock_total_forward_yi": unlock.get("total_forward_yi"),
        "unlock_top": (unlock.get("top") or [])[:5],
        "reduction_days": reduction.get("days"),
        "reduction_total_yi": reduction.get("total_yi"),
        "reduction_count": reduction.get("count"),
        "reduction_top": (reduction.get("top") or [])[:5],
        "ipo_total_funds_yi": ipo.get("total_funds_yi"),
        "ipo_months": (ipo.get("months") or [])[-6:],
        "_source": "resonance:8002/api/supply/overview",
        "_hint": "一级市场供给/退出观测：解禁=潜在卖压，减持=实际退出，IPO=融资抽血；与 ETF 国家队共振交叉验证用",
    }


async def resonance_get(
    client: httpx.AsyncClient,
    path: str,
    *,
    params: dict[str, Any] | None = None,
) -> dict[str, Any] | list[Any] | None:
    try:
        r = await client.get(path, params=params)
        r.raise_for_status()
        return r.json()
    except Exception:  # noqa: BLE001
        return None
