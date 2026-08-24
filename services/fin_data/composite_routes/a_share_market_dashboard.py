"""/api/v1/composite/a-share-* — A 股市场看板。

读链：进程内缓存 → 当日 a_share_market_snapshot → 实时聚合。
盘中（intraday=True 且周一至五 09:15–16:15）：跳过快照、不写快照。
行情敏感（overview/indices/sentiment/flows）内存 TTL 15s；news 60s。
盘后：30min 内存缓存 → 快照优先 → 实时聚合并幂等回写。
聚合函数在 core.a_share_market。
并发模型：快照/缓存命中走事件循环；实时聚合经 asyncio.to_thread。
异常一律 200 + {success:false, note}，不抛 500。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextvars import ContextVar
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from core.a_share_market import (
    TTL_INTRADAY,
    TTL_INTRADAY_NEWS,
    annotate_from_snapshot,
    build_ai_daily_brief,
    build_ai_limit_review,
    build_ai_rotation_map,
    build_ai_sentiment_cycle,
    build_dragon_tiger,
    build_flows,
    build_indices,
    build_insights,
    build_news,
    build_overview,
    build_screener,
    build_sectors,
    build_sentiment,
    build_supply_demand,
    build_valuation_risk,
    is_default_screener,
    is_empty_sectors_payload,
    is_intraday_session,
    normalize_screener_filters,
    read_snapshot,
    sectors_snapshot_fresh,
    snapshot_usable,
    upsert_snapshot,
)

log = logging.getLogger("fin-data.a-share-market")

_PROBE_FLAG: ContextVar[bool] = ContextVar("a_share_probe_flag", default=False)

TTL_OK = 30 * 60
TTL_FAIL = 5 * 60

_cache: dict[str, dict[str, Any]] = {}


def _request_is_probe(request: Request) -> bool:
    if str(request.query_params.get("probe") or "") == "1":
        return True
    headers = request.headers
    return headers.get("X-FinProbe") == "1" or headers.get("X-Fin-Data-Probe") == "1"


async def _bind_probe_flag(request: Request) -> None:
    _PROBE_FLAG.set(_request_is_probe(request))


def _is_probe_request() -> bool:
    return bool(_PROBE_FLAG.get())


def _should_write_snapshot(ok: bool, in_session: bool, is_probe: bool | None = None) -> bool:
    """盘后成功回写：ok 且非盘中且非探针。"""
    probe = _is_probe_request() if is_probe is None else bool(is_probe)
    return bool(ok) and (not in_session) and (not probe)


router = APIRouter(dependencies=[Depends(_bind_probe_flag)])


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
    if not snapshot_usable(endpoint, payload if isinstance(payload, dict) else None):
        return None
    return annotate_from_snapshot(payload, str(snap.get("fetched_at") or ""))


def _write_snapshot(endpoint: str | None, data: dict[str, Any]) -> None:
    if not endpoint:
        return
    if endpoint == "sectors" and is_empty_sectors_payload(data):
        log.info("a-share snapshot write skipped empty sectors")
        return
    try:
        upsert_snapshot(endpoint, data)
    except Exception as exc:  # noqa: BLE001
        log.warning("a-share snapshot write skipped endpoint=%s: %s", endpoint, exc)


async def _cached_endpoint(
    key: str,
    builder,
    snapshot_endpoint: str | None = None,
    *,
    intraday: bool = False,
    ttl_intraday: float | None = None,
) -> dict[str, Any]:
    """盘中（intraday 且窗口内）：内存短 TTL 实时，跳过快照读写。
    行情敏感默认 15s，资讯 60s。盘后：快照优先 + 成功回写，内存 TTL_OK=30min。
    """
    in_session = bool(intraday) and is_intraday_session()
    hit = _cache_get(key)
    if isinstance(hit, dict):
        hit_live = hit.get("intraday") is True
        if in_session == hit_live:
            return _with_cached_flag(hit)
    if snapshot_endpoint and not in_session:
        snap = _try_snapshot(snapshot_endpoint)
        if snap is not None:
            if snapshot_endpoint == "sectors" and not sectors_snapshot_fresh(snap):
                log.info("a-share sectors snapshot stale, rebuild from tencent aggregate")
            else:
                _cache_put(key, snap, TTL_OK)
                return snap
    try:
        data = await asyncio.to_thread(builder)
        if not isinstance(data, dict):
            raise RuntimeError("empty builder result")
        ok = data.get("success", True) is not False
        if _should_write_snapshot(ok, in_session):
            await asyncio.to_thread(_write_snapshot, snapshot_endpoint, data)
        live_ttl = TTL_INTRADAY if ttl_intraday is None else float(ttl_intraday)
        ttl = (live_ttl if in_session else TTL_OK) if ok else TTL_FAIL
        _cache_put(key, data, ttl)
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
    return await _cached_endpoint("overview", build_overview, "overview", intraday=True)


@router.get("/a-share-indices")
async def a_share_indices():
    """8 宽基实时行情 + 近 3 年 PE/PB 分位 + 风险溢价。盘中跳过快照。"""
    return await _cached_endpoint("indices", build_indices, "indices", intraday=True)


@router.get("/a-share-sectors")
async def a_share_sectors():
    """申万一行业涨跌榜 + PE/PB 自身历史分位。

    涨跌幅 / 涨跌家数 / 成交额：腾讯全市场等权聚合优先（盘中实时，盘后=当日收盘聚合）。
    镜像表 mirror_sw_sector_daily 只补 PE/PB 分位。盘后若快照 sector_date 落后则重建。
    """
    return await _cached_endpoint("sectors", build_sectors, "sectors", intraday=True, ttl_intraday=60)


@router.get("/a-share-flows")
async def a_share_flows():
    """北向 / 两融 / 龙虎榜 / 大宗。主力资金市场级排行暂缺。"""
    return await _cached_endpoint("flows", build_flows, "flows", intraday=True)


@router.get("/a-share-sentiment", deprecated=True)
async def a_share_sentiment():
    """涨跌停 / 连板天梯 / 宽度新高新低 / 温度计因子。"""
    return await _cached_endpoint("sentiment", build_sentiment, "sentiment", intraday=True)


@router.get("/a-share-news")
async def a_share_news():
    """快讯 / 公告 / 研报 各最新 10 条。盘中读 ths_flash + ASPD，TTL 60s。"""
    return await _cached_endpoint(
        "news", build_news, "news", intraday=True, ttl_intraday=TTL_INTRADAY_NEWS
    )


@router.get("/a-share-screener")
async def a_share_screener(
    industry: str = Query("", description="申万一级行业名，如 有色金属"),
    min_mv: str = Query("", description="最低总市值（亿）"),
    max_mv: str = Query("", description="最高总市值（亿）"),
    min_pe: str = Query("", description="最低 PE_TTM"),
    max_pe: str = Query("", description="最高 PE_TTM"),
    min_pct: str = Query("", description="最低当日涨跌%"),
    max_pct: str = Query("", description="最高当日涨跌%"),
    min_turnover: str = Query("", description="最低换手%"),
    max_turnover: str = Query("", description="最高换手%"),
    top_n: str = Query("30", description="返回条数，默认 30，最大 100"),
    sort: str = Query("mv", description="mv=总市值降序 / pct=涨跌幅降序"),
):
    """个股筛选：daily_basic 财务 T+1 + 申万一行业；盘中/有报价时叠加实时 last/change_pct。"""
    filters = normalize_screener_filters(
        {
            "industry": industry,
            "min_mv": min_mv,
            "max_mv": max_mv,
            "min_pe": min_pe,
            "max_pe": max_pe,
            "min_pct": min_pct,
            "max_pct": max_pct,
            "min_turnover": min_turnover,
            "max_turnover": max_turnover,
            "top_n": top_n,
            "sort": sort,
        }
    )
    key = "screener:" + json.dumps(filters, sort_keys=True, ensure_ascii=False)
    snap = "screener" if is_default_screener(filters) else None
    return await _cached_endpoint(
        key, lambda: build_screener(filters), snap, intraday=True, ttl_intraday=300
    )


@router.get("/a-share-dragon-tiger", deprecated=True)
async def a_share_dragon_tiger():
    """龙虎榜聚合 + 机构净买 + 游资席位 + 近 5 日机构趋势。"""
    return await _cached_endpoint("dragon_tiger", build_dragon_tiger, "dragon_tiger")


@router.get("/a-share-valuation-risk", deprecated=True)
async def a_share_valuation_risk():
    """破净/低价 + 行业估值热力图 + 指数 PE 分位 + 股债性价比。"""
    return await _cached_endpoint("valuation_risk", build_valuation_risk, "valuation_risk")


@router.get("/a-share-supply-demand")
async def a_share_supply_demand():
    """IPO 申购日历 / 解禁 / 增减持 / 回购。"""
    return await _cached_endpoint("supply_demand", build_supply_demand, "supply_demand")


@router.get("/a-share-insights")
async def a_share_insights():
    """行业轮动 / 昨日涨停今日表现 / 情绪趋势 / 涨停复盘。盘中跳过快照。"""
    return await _cached_endpoint("insights", build_insights, "insights", intraday=True)


@router.get("/a-share-ai-daily-brief")
async def a_share_ai_daily_brief(stage: str = Query("close", pattern="^(close|preview|evening)$")):
    """AI 市场日报：6 节规则 markdown + 可选 DeepSeek 摘要（5s 超时降级）。

    stage: close（默认收盘版）/ preview（盘初预览）/ evening（盘后定稿）。
    preview/evening 读 crawler 写入的独立快照 key；未生成时回退收盘版并注明。
    """
    if stage in ("preview", "evening"):
        snap = _try_snapshot(f"ai_daily_brief_{stage}")
        if snap is not None:
            snap = dict(snap)
            snap["stage"] = stage
            return snap
        data = await _cached_endpoint("ai_daily_brief", build_ai_daily_brief, "ai_daily_brief")
        if isinstance(data, dict) and not data.get("success") is False:
            data = dict(data)
            data["stage"] = "close"
            data["note"] = f"{(data.get('note') or '')}；{stage} 版尚未生成，当前展示收盘版"
        return data
    return await _cached_endpoint("ai_daily_brief", build_ai_daily_brief, "ai_daily_brief")


@router.get("/a-share-ai-limit-review")
async def a_share_ai_limit_review():
    """涨停板复盘：涨停池 / 连板天梯 / 炸板率 / 题材 / 昨涨停今表现。"""
    return await _cached_endpoint(
        "ai_limit_review", build_ai_limit_review, "ai_limit_review",
        intraday=True, ttl_intraday=60,
    )


@router.get("/a-share-ai-rotation-map")
async def a_share_ai_rotation_map():
    """申万一近 1/5/20/60 日涨幅排名矩阵 + 流入/流出方向。"""
    return await _cached_endpoint(
        "ai_rotation_map", build_ai_rotation_map, "ai_rotation_map",
        intraday=True, ttl_intraday=60,
    )


@router.get("/a-share-ai-sentiment-cycle", deprecated=True)
async def a_share_ai_sentiment_cycle():
    """情绪周期：温度计 / 估值分位 / 宽度 / 拐点信号。"""
    return await _cached_endpoint(
        "ai_sentiment_cycle", build_ai_sentiment_cycle, "ai_sentiment_cycle",
        intraday=True, ttl_intraday=60,
    )
