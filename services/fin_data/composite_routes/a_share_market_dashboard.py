"""/api/v1/composite/a-share-* — A 股市场看板。

读链：进程内 30min 缓存 → 当日 a_share_market_snapshot → 实时聚合。
聚合成功后幂等回写快照（失败仅日志）。聚合函数在 core.a_share_market。
并发模型：快照/缓存命中走事件循环；实时聚合经 asyncio.to_thread。
异常一律 200 + {success:false, note}，不抛 500。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter

from core.a_share_market import (
    annotate_from_snapshot,
    build_flows,
    build_indices,
    build_news,
    build_overview,
    build_sectors,
    build_sentiment,
    read_snapshot,
    upsert_snapshot,
)

log = logging.getLogger("fin-data.a-share-market")

router = APIRouter()

TTL_OK = 30 * 60
TTL_FAIL = 5 * 60

_cache: dict[str, dict[str, Any]] = {}


def clear_memory_cache() -> None:
    _cache.clear()


def _cache_get(key: str) -> Any | None:
    ent = _cache.get(key)
    if not ent:
        return None
    if time.time() - float(ent["ts"]) > float(ent["ttl"]):
        return None
    return ent.get("data")


def _cache_put(key: str, data: Any, ttl: float) -> None:
    _cache[key] = {"ts": time.time(), "ttl": ttl, "data": data}


def _with_cached_flag(data: dict[str, Any]) -> dict[str, Any]:
    out = dict(data)
    out["_cached"] = True
    return out


def _try_snapshot(endpoint: str) -> dict[str, Any] | None:
    snap = read_snapshot(endpoint)
    if not snap:
        return None
    payload = snap.get("payload")
    if not isinstance(payload, dict) or payload.get("success") is False:
        return None
    return annotate_from_snapshot(payload, str(snap.get("fetched_at") or ""))


def _write_snapshot(endpoint: str | None, data: dict[str, Any]) -> None:
    if not endpoint:
        return
    try:
        upsert_snapshot(endpoint, data)
    except Exception as exc:  # noqa: BLE001
        log.warning("a-share snapshot write skipped endpoint=%s: %s", endpoint, exc)


async def _cached_endpoint(key: str, builder, snapshot_endpoint: str | None = None) -> dict[str, Any]:
    hit = _cache_get(key)
    if isinstance(hit, dict):
        return _with_cached_flag(hit)
    if snapshot_endpoint:
        snap = _try_snapshot(snapshot_endpoint)
        if snap is not None:
            _cache_put(key, snap, TTL_OK)
            return snap
    try:
        data = await asyncio.to_thread(builder)
        if not isinstance(data, dict):
            raise RuntimeError("empty builder result")
        ok = data.get("success", True) is not False
        if ok:
            await asyncio.to_thread(_write_snapshot, snapshot_endpoint, data)
        _cache_put(key, data, TTL_OK if ok else TTL_FAIL)
        return data
    except Exception as exc:  # noqa: BLE001
        log.exception("a-share endpoint fail key=%s", key)
        fail = {
            "success": False,
            "error": str(exc)[:300],
            "note": "聚合失败，未伪造数据",
        }
        _cache_put(key, fail, TTL_FAIL)
        return fail


@router.get("/a-share-overview")
async def a_share_overview():
    """市场总览：8 指数 + 涨跌家数 + 北向/两融 + 温度计 + 规则摘要。"""
    return await _cached_endpoint("overview", build_overview, "overview")


@router.get("/a-share-indices")
async def a_share_indices():
    """8 宽基实时行情 + 近 3 年 PE/PB 分位 + 风险溢价。"""
    return await _cached_endpoint("indices", build_indices, "indices")


@router.get("/a-share-sectors")
async def a_share_sectors():
    """申万一行业涨跌榜 + PE/PB 自身历史分位。"""
    return await _cached_endpoint("sectors", build_sectors, "sectors")


@router.get("/a-share-flows")
async def a_share_flows():
    """北向 / 两融 / 龙虎榜 / 大宗。主力资金市场级排行暂缺。"""
    return await _cached_endpoint("flows", build_flows, "flows")


@router.get("/a-share-sentiment")
async def a_share_sentiment():
    """涨跌停 / 连板天梯 / 宽度新高新低 / 温度计因子。"""
    return await _cached_endpoint("sentiment", build_sentiment, "sentiment")


@router.get("/a-share-news")
async def a_share_news():
    """快讯 / 公告 / 研报 各最新 10 条。"""
    return await _cached_endpoint("news", build_news, "news")
