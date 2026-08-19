# -*- coding: utf-8 -*-
"""
FastAPI 路由：/api/v1/industry-leaders

在 query_api.py 中：
    from industry_leaders.routes import router as industry_leaders_router
    app.include_router(industry_leaders_router)
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Body, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from . import store, importer, exporter
from .backtest import run_backtest

router = APIRouter(
    prefix="/api/v1/industry-leaders",
    tags=["industry-leaders"],
)


# ---------- Pydantic 模型 ----------

class IndustryIn(BaseModel):
    code: str
    name: str
    parent_code: Optional[str] = None
    level: int = 1
    source: str = "manual"
    description: Optional[str] = None


class LeaderIn(BaseModel):
    industry_code: str
    stock_code: str
    stock_name: str
    listing: str = "CN"  # CN=A股/北交所；HK=港股（5位代码，可写 700 或 00700.HK）
    tier: int = 3
    tag: str = "candidate"
    source: str = "manual"
    reason: Optional[str] = None
    score: float = 0.0
    start_date: Optional[str] = None
    extra: Optional[dict] = None


class LeaderUpdate(BaseModel):
    tier: Optional[int] = None
    tag: Optional[str] = None
    reason: Optional[str] = None
    score: Optional[float] = None
    extra: Optional[dict] = None


# ---------- 行业 ----------

@router.get("/categories")
def api_list_industries(
    level: Optional[int] = Query(None, ge=1, le=5),
    parent_code: Optional[str] = None,
):
    return {"industries": store.list_industries(level=level, parent_code=parent_code)}


@router.post("/categories")
def api_add_industry(body: IndustryIn):
    try:
        return store.add_industry(
            code=body.code, name=body.name,
            parent_code=body.parent_code, level=body.level,
            source=body.source, description=body.description,
        )
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.get("/categories/{code}")
def api_get_industry(
    code: str,
    recursive: int = Query(0, ge=0, le=1, description="1=递归汇总所有子行业龙头"),
    listing: Optional[str] = Query(None, description="CN 或 HK；不传则全部"),
):
    item = store.get_industry(code)
    if not item:
        return JSONResponse(status_code=404, content={"error": "not_found", "code": code})

    if recursive:
        all_inds = store.list_industries()
        children = {x["code"]: x for x in all_inds}
        # BFS 递归收子行业
        wanted = {code}
        frontier = [code]
        while frontier:
            nxt = []
            for c in frontier:
                for x in all_inds:
                    if x.get("parent_code") == c and x["code"] not in wanted:
                        wanted.add(x["code"])
                        nxt.append(x["code"])
            frontier = nxt
        leaders: list[dict] = []
        seen_keys: set[tuple] = set()
        for ic in wanted:
            for r in store.list_leaders(
                industry_code=ic, listing=listing, active=True, limit=2000,
            ):
                key = (r["industry_code"], r["stock_code"], r.get("listing") or "CN")
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                leaders.append(r)
        item["recursive"] = True
        item["industry_codes"] = sorted(wanted)
        item["leaders"] = leaders
    else:
        item["leaders"] = store.list_leaders(
            industry_code=code, listing=listing, active=True, limit=2000,
        )
    return item


# ---------- 龙头股 ----------

@router.get("/leaders")
def api_list_leaders(
    industry: Optional[str] = Query(None, description="行业代码"),
    tier: Optional[int] = Query(None, ge=1, le=3),
    tag: Optional[str] = None,
    listing: Optional[str] = Query(None, description="CN 或 HK；不传则返回全部"),
    active: int = Query(1, ge=0, le=1, description="1=仅在池, 0=含已退池"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    items = store.list_leaders(
        industry_code=industry, tier=tier, tag=tag,
        listing=listing,
        active=bool(active), limit=limit, offset=offset,
    )
    return {"count": len(items), "items": items}


@router.post("/leaders")
def api_add_leader(body: LeaderIn):
    try:
        return store.add_leader(
            industry_code=body.industry_code,
            stock_code=body.stock_code,
            stock_name=body.stock_name,
            listing=body.listing,
            tier=body.tier, tag=body.tag, source=body.source,
            reason=body.reason, score=body.score,
            start_date=body.start_date, extra=body.extra,
        )
    except Exception as e:
        return JSONResponse(status_code=400, content={"error": str(e)})


@router.patch("/leaders/{leader_id}")
def api_update_leader(leader_id: int, body: LeaderUpdate):
    item = store.update_leader(
        leader_id, tier=body.tier, tag=body.tag,
        reason=body.reason, score=body.score, extra=body.extra,
    )
    if not item:
        return JSONResponse(status_code=404, content={"error": "not_found", "id": leader_id})
    return item


@router.delete("/leaders/{leader_id}")
def api_remove_leader(leader_id: int, end_date: Optional[str] = None, note: Optional[str] = None):
    ok = store.remove_leader(leader_id, end_date=end_date, note=note)
    if not ok:
        return JSONResponse(status_code=404, content={"error": "not_found", "id": leader_id})
    return {"ok": True, "id": leader_id}


@router.get("/by-stock/{stock_code}")
def api_industries_by_stock(
    stock_code: str,
    active: int = Query(1, ge=0, le=1),
    listing: str | None = Query(None, description="CN 或 HK；不传则同时匹配 A/H"),
):
    items = store.list_industries_by_stock(
        stock_code, active_only=bool(active), listing=listing,
    )
    return {"stock_code": stock_code, "count": len(items), "items": items}


@router.get("/leaders/{leader_id}/history")
def api_leader_history(leader_id: int, limit: int = Query(100, ge=1, le=500)):
    return {"items": store.get_leader_history(leader_id=leader_id, limit=limit)}


@router.get("/auto-pool/suggest")
def api_auto_pool_suggest(
    min_score: float = Query(60.0, ge=0),
    min_events: int = Query(3, ge=1, le=100),
):
    """IND_EXT_AUTO 升格建议：列出累计共振多次的标的与可能的题材归类。"""
    return importer.suggest_promote_auto_pool(
        min_score=min_score, min_history_events=min_events,
    )


@router.get("/backtest/consensus")
def api_backtest_consensus(
    start: str = Query(..., description="起始日期 YYYY-MM-DD"),
    end: str = Query(..., description="结束日期 YYYY-MM-DD"),
    industry: Optional[str] = Query(None),
    listing: Optional[str] = Query(None, description="CN/HK"),
    top: int = Query(20, ge=1, le=200),
    watch: Optional[str] = Query(None, description="watch 股票代码列表，逗号分隔"),
    summary: int = Query(0, ge=0, le=1, description="1=仅返回 summary"),
):
    """跨日期回测 industry_leader_consensus，返回每日 top 与可选标的综合分曲线。"""
    watch_codes = [c.strip() for c in (watch or "").split(",") if c.strip()]
    out = run_backtest(
        start, end, industry=industry, listing=listing,
        top=top, watch_codes=watch_codes,
    )
    if summary:
        return {
            "start": out["start"], "end": out["end"],
            "trading_days_scanned": out["trading_days_scanned"],
            "diff_summary": out["diff_summary"],
            "daily_top_size": {d: len(v) for d, v in out["daily_top"].items()},
        }
    return out


@router.get("/leaders/diff")
def api_leaders_diff(
    from_date: str = Query(..., alias="from", description="起始日期（不含）YYYY-MM-DD"),
    to_date: str = Query(..., alias="to", description="结束日期（含）YYYY-MM-DD"),
    industry: Optional[str] = Query(None, description="按行业过滤"),
    listing: Optional[str] = Query(None, description="CN 或 HK"),
    include_silent: int = Query(1, ge=0, le=1, description="1=返回 silent 明细；0=只返回新增/退池/升降级"),
):
    """对比两个日期之间池子的变化：新增 / 退池 / 升级 / 降级 / 沉默。"""
    return store.diff_pool(
        from_date=from_date, to_date=to_date,
        industry_code=industry, listing=listing,
        include_silent=bool(include_silent),
    )


# ---------- 自动归集 / 导出 ----------

@router.post("/import")
def api_import(
    source: str = Query("all", description="all/yp_topic/org_trade/kline/xuangubao"),
    date: str = Query(..., description="日期 YYYY-MM-DD"),
):
    fn_map = {
        "yp_topic": importer.import_from_yp_topic,
        "org_trade": importer.import_from_org_trade,
        "kline": importer.import_from_kline_stats,
        "xuangubao": importer.import_from_xuangubao,
        "all": importer.import_all,
    }
    fn = fn_map.get(source)
    if not fn:
        return JSONResponse(status_code=400, content={"error": f"unknown source: {source}"})
    return fn(date)


@router.get("/export")
def api_export(
    fmt: str = Query("json", pattern="^(json|csv)$"),
    active: int = Query(1, ge=0, le=1),
):
    if fmt == "csv":
        text = exporter.export_csv(active_only=bool(active))
        return Response(content=text, media_type="text/csv; charset=utf-8")
    return exporter.export_json(active_only=bool(active))
