"""/api/v1/composite/fund-market-* — 基金市场看板。

读链：进程内 30min 缓存 → 当日 fund_market_snapshot → ifund 实时聚合。
聚合成功后幂等回写快照（失败仅日志）。聚合函数在 core.fund_market。
ifund 默认只读 MySQL（库名 ifund）；实时聚合结果带 data_as_of / stale。
并发模型：快照/缓存命中走事件循环；实时聚合（ifund + tushare HTTP）经
asyncio.to_thread 进线程池，避免单 worker 堵死事件循环。
异常一律 200 + {success:false, note}，不抛 500。
AI 选基 POST 例外：空 q / 超 200 字 → 400；无快照、无 30min 缓存。
反馈 POST 例外：非法 action / 空 q → 400；写库失败 → 500 + note（不吞错）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from core.fund_market import (
    AI_PICK_FEEDBACK_ACTIONS,
    AI_PICK_Q_MAX,
    PERIOD_MAP,
    annotate_from_snapshot,
    build_ai_herding,
    build_ai_pick,
    build_ai_themes,
    build_companies,
    build_daily_brief,
    build_etf,
    build_flows,
    build_holdings,
    build_managers,
    build_overview,
    build_performance,
    build_report,
    build_style,
    build_types,
    insert_ai_pick_feedback,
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
    return annotate_from_snapshot(
        payload,
        str(snap.get("fetched_at") or ""),
        str(snap.get("snap_date") or "") or None,
    )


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


@router.get("/fund-market-companies")
async def fund_market_companies():
    """公司维度：在管只数 / 规模 / 平均收益 / CR5·CR10 / top20。"""
    return await _cached_endpoint("companies", build_companies, "companies")


@router.get("/fund-market-holdings")
async def fund_market_holdings():
    """最新完整季股票持仓：行业配置 / 重仓 top50 / 赛道热度 / 抱团度。"""
    return await _cached_endpoint("holdings", build_holdings, "holdings")


@router.get("/fund-market-style")
async def fund_market_style():
    """重仓股风格（市值×估值）+ 风格基金。tushare 不可用则空 + note。"""
    return await _cached_endpoint("style", build_style, "style")


@router.get("/fund-market-managers")
async def fund_market_managers():
    """在任经理聚合：规模 / 在管只数 / 任期 / 任期收益榜。"""
    return await _cached_endpoint("managers", build_managers, "managers")


@router.get("/fund-market-report")
async def fund_market_report():
    """基金市场周报：读快照拼装 markdown + sections，不新采集。"""
    return await _cached_endpoint("report", build_report, "report")


@router.get("/fund-market-ai-themes")
async def fund_market_ai_themes():
    """赛道押注识别（规则引擎）：押注基金 / 拥挤赛道 / 相对市场偏离。"""
    return await _cached_endpoint("ai_themes", build_ai_themes, "ai_themes")


@router.get("/fund-market-ai-herding")
async def fund_market_ai_herding():
    """抱团预警（规则引擎）：重仓抱团 / 赛道抱团指数 / 预警信号。"""
    return await _cached_endpoint("ai_herding", build_ai_herding, "ai_herding")


@router.get("/fund-market-daily-brief")
async def fund_market_daily_brief():
    """基金市场日报：读快照拼装 markdown + sections，规则引擎非 LLM。"""
    return await _cached_endpoint("daily_brief", build_daily_brief, "daily_brief")


class FundMarketAiPickIn(BaseModel):
    q: str = ""
    top_n: int | None = Field(default=10, ge=1, le=20)


@router.post("/fund-market-ai-pick")
async def fund_market_ai_pick(body: FundMarketAiPickIn):
    """自然语言选基。交互式：to_thread，无快照、无 30min 缓存。"""
    q = (body.q or "").strip()
    if not q:
        raise HTTPException(status_code=400, detail="q 不能为空")
    if len(q) > AI_PICK_Q_MAX:
        raise HTTPException(status_code=400, detail=f"q 不能超过 {AI_PICK_Q_MAX} 字")
    top_n = 10 if body.top_n is None else int(body.top_n)
    try:
        data = await asyncio.to_thread(build_ai_pick, q, top_n)
        if not isinstance(data, dict):
            raise RuntimeError("empty builder result")
        return data
    except Exception as exc:  # noqa: BLE001
        log.exception("fund-market ai-pick fail")
        return {
            "success": False,
            "error": str(exc)[:300],
            "constraints": [],
            "count": 0,
            "candidates": [],
            "explain": None,
            "note": "选基失败，未伪造数据",
        }


class FundMarketAiFeedbackIn(BaseModel):
    q: str = ""
    constraints: Any = None
    candidates_top: Any = None
    action: str = ""
    fund_code: str | None = None
    picked_at: str | None = None


@router.post("/fund-market-ai-feedback")
async def fund_market_ai_feedback(body: FundMarketAiFeedbackIn):
    """AI 选基反馈落库。写 fin-data.ai_pick_feedback，to_thread 同步提交。"""
    q = (body.q or "").strip()
    action = (body.action or "").strip().lower()
    if not q:
        raise HTTPException(status_code=400, detail="q 不能为空")
    if len(q) > AI_PICK_Q_MAX:
        raise HTTPException(status_code=400, detail=f"q 不能超过 {AI_PICK_Q_MAX} 字")
    if action not in AI_PICK_FEEDBACK_ACTIONS:
        raise HTTPException(status_code=400, detail="action 必须是 like|dislike|reshuffle")
    try:
        row_id = await asyncio.to_thread(
            insert_ai_pick_feedback,
            q,
            body.constraints,
            body.candidates_top,
            action,
            body.fund_code,
            body.picked_at,
        )
        return {"success": True, "id": row_id}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)[:300]) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("fund-market ai-feedback write fail")
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "note": f"反馈写入失败：{str(exc)[:300]}",
            },
        )
