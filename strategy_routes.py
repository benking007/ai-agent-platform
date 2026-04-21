# -*- coding: utf-8 -*-
"""
策略 API：/api/v1/strategies 下的观察池与策略列表。
"""

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/api/v1/strategies", tags=["strategies"])


@router.get("")
def api_list_strategies():
    """列出已实现的策略 id、名称、说明。"""
    try:
        from strategies import list_strategies
        return {"strategies": list_strategies()}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/org_consensus")
def api_org_consensus(
    date: str = Query(..., description="日期 YYYY-MM-DD"),
    top: int = Query(50, ge=1, le=200, description="取前 N 条"),
):
    """机构共识：机构净买入前 N。"""
    try:
        from strategies import run_org_consensus
        return run_org_consensus(date, top_n=top)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/popular_org")
def api_popular_org(
    date: str = Query(..., description="日期 YYYY-MM-DD"),
    top_popular: int = Query(50, ge=1, le=200),
    top_org: int = Query(100, ge=1, le=300),
):
    """人气+资金共振：人气 top 与机构净买交集。"""
    try:
        from strategies import run_popular_org
        return run_popular_org(date, top_popular=top_popular, top_org=top_org)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/topic_leaders")
def api_topic_leaders(
    date: str = Query(..., description="日期 YYYY-MM-DD"),
    max_topics: int = Query(30, ge=1, le=100),
    stocks_per_topic: int = Query(5, ge=1, le=20),
):
    """题材龙头：优品题材按成分股数取龙头代表。"""
    try:
        from strategies import run_topic_leaders
        return run_topic_leaders(date, max_topics=max_topics, stocks_per_topic=stocks_per_topic)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/emo_strength")
def api_emo_strength(
    date: str = Query(..., description="日期 YYYY-MM-DD"),
):
    """情绪强度：涨停池与异动解读交集。"""
    try:
        from strategies import run_emo_strength
        return run_emo_strength(date)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/industry_leader_consensus")
def api_industry_leader_consensus(
    date: str = Query(..., description="日期 YYYY-MM-DD"),
    industry: str | None = Query(None, description="行业代码，过滤池基础"),
    listing: str | None = Query(None, description="CN/HK，过滤上市地"),
    top_org: int = Query(100, ge=1, le=500),
    top_kline: int = Query(100, ge=1, le=500),
    limit: int = Query(100, ge=1, le=500),
):
    """行业龙头多源共振：龙头池 + 机构净买 + 红K线 + 涨停池综合评分。"""
    try:
        from strategies import run_industry_leader_consensus
        return run_industry_leader_consensus(
            date, industry=industry, listing=listing,
            top_org=top_org, top_kline=top_kline, limit=limit,
        )
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/flash_driven")
def api_flash_driven(
    date: str = Query(..., description="日期 YYYY-MM-DD"),
    keywords: str | None = Query(None, description="关键词，逗号分隔；不传则用默认列表"),
    max_flashes: int = Query(10, ge=1, le=50),
    max_stocks_per_topic: int = Query(10, ge=1, le=30),
):
    """快讯驱动：快讯关键词命中 + 相关题材及成分股。"""
    try:
        from strategies import run_flash_driven
        kw_list = [k.strip() for k in keywords.split(",") if k.strip()] if keywords else None
        return run_flash_driven(
            date,
            keywords=kw_list,
            max_flashes_per_keyword=max_flashes,
            max_stocks_per_topic=max_stocks_per_topic,
        )
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
