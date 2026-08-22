"""/api/v1/composite/fund-market-* — 基金市场看板。

读链：进程内 30min 缓存 → 当日 fund_market_snapshot → ifund 实时聚合。
聚合成功后幂等回写快照（失败仅日志）。聚合函数在 core.fund_market。
并发模型：快照/缓存命中走事件循环；实时聚合（SQLite + tushare HTTP）经
asyncio.to_thread 进线程池，避免单 worker 堵死事件循环。
异常一律 200 + {success:false, note}，不抛 500。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, Query

from core.fund_market import (
    PERIOD_MAP,
    annotate_from_snapshot,
    build_etf,
    build_flows,
    build_overview,
    build_performance,
    build_types,
    is_default_performance,
    read_snapshot,
    upsert_snapshot,
)

log = logging.getLogger("fin-data.fund-market")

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
        log.warning("fund-market snapshot write skipped endpoint=%s: %s", endpoint, exc)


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
        log.exception("fund-market endpoint fail key=%s", key)
        fail = {
            "success": False,
            "error": str(exc)[:300],
            "note": "聚合失败，未伪造数据",
        }
        _cache_put(key, fail, TTL_FAIL)
        return fail


@router.get("/fund-market-overview")
async def fund_market_overview():
    """基金市场总览：总数 / 总规模 / 类型分布 / 头部公司 / 规则摘要。"""
    return await _cached_endpoint("overview", build_overview, "overview")


@router.get("/fund-market-types")
async def fund_market_types():
    """9 大类数量 / 规模 / 平均收益与夏普。"""
    return await _cached_endpoint("types", build_types, "types")


@router.get("/fund-market-performance")
async def fund_market_performance(
    type: str | None = Query(None, description="9 大类或 fund_type 关键词"),
    period: str = Query("1y", description="1m|3m|6m|1y|3y|ytd"),
    sort: str = Query("return", description="return|drawdown|sharpe"),
    limit: int = Query(20, ge=1, le=100),
):
    """业绩/风险榜。默认参数可读当日快照。"""
    p = (period or "1y").lower()
    s = (sort or "return").lower()
    if p not in PERIOD_MAP:
        return {"success": False, "note": f"不支持 period={period}，允许 1m|3m|6m|1y|3y|ytd"}
    if s not in ("return", "drawdown", "sharpe"):
        return {"success": False, "note": f"不支持 sort={sort}，允许 return|drawdown|sharpe"}
    type_key = (type or "").strip() or None
    cache_key = f"perf:{type_key}:{p}:{s}:{int(limit)}"
    snap_ep = "performance" if is_default_performance(type_key, p, s, int(limit)) else None
    return await _cached_endpoint(
        cache_key,
        lambda: build_performance(type_key, p, s, int(limit)),
        snap_ep,
    )


@router.get("/fund-market-etf")
async def fund_market_etf():
    """ETF / 指数基金概览 + 可选份额流入/流出。"""
    return await _cached_endpoint("etf", build_etf, "etf")


@router.get("/fund-market-flows")
async def fund_market_flows():
    """新发（近 90 天）+ 可选份额申赎推算。"""
    return await _cached_endpoint("flows", build_flows, "flows")
