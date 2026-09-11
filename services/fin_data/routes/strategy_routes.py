# -*- coding: utf-8 -*-
"""
策略 API：/api/v1/strategies 下的观察池与策略列表。
"""

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse  # noqa: F401  保留供未来手写非错误响应

from routes.param_desc import DESC_LIMIT
from core._error_utils import safe_error

router = APIRouter(prefix="/api/v1/strategies", tags=["strategies"])

@router.get("")
def api_list_strategies():
    """列出已实现的策略 id、名称、说明。"""
    try:
        from strategies import list_strategies
        return {"strategies": list_strategies()}
    except Exception as e:
        return safe_error("strategy_failed", e)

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
        return safe_error("strategy_failed", e)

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
        return safe_error("strategy_failed", e)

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
        return safe_error("strategy_failed", e)

@router.get("/emo_strength")
def api_emo_strength(
    date: str = Query(..., description="日期 YYYY-MM-DD"),
    limit: int | None = Query(None, ge=1, le=500, description="最多返回 N 条"),
):
    """情绪强度：涨停池与异动解读交集。"""
    try:
        from strategies import run_emo_strength
        return run_emo_strength(date, limit=limit)
    except Exception as e:
        return safe_error("strategy_failed", e)

@router.get("/industry_leader_consensus")
def api_industry_leader_consensus(
    date: str = Query(..., description="日期 YYYY-MM-DD"),
    industry: str | None = Query(None, description="行业代码，过滤池基础"),
    listing: str | None = Query(None, description="CN/HK，过滤上市地"),
    top_org: int = Query(100, ge=1, le=500),
    top_kline: int = Query(100, ge=1, le=500),
    limit: int = Query(100, ge=1, le=500, description=DESC_LIMIT),
):
    """行业龙头多源共振：龙头池 + 机构净买 + 红K线 + 涨停池综合评分。"""
    try:
        from strategies import run_industry_leader_consensus
        return run_industry_leader_consensus(
            date, industry=industry, listing=listing,
            top_org=top_org, top_kline=top_kline, limit=limit,
        )
    except Exception as e:
        return safe_error("strategy_failed", e)

def _latest_weekday() -> str:
    from datetime import datetime, timedelta

    from core._timeutil import BJ_TZ

    d = datetime.now(BJ_TZ)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d.strftime("%Y-%m-%d")

@router.get("/industry-leaders/backtest")
def api_industry_leaders_backtest(
    pool_name: str = Query("default", description="兼容参数；当前仅支持 default"),
    start: str | None = Query(None, description="起始日期 YYYY-MM-DD，默认最近 5 个工作日"),
    end: str | None = Query(None, description="结束日期 YYYY-MM-DD，默认最近工作日"),
    industry: str | None = Query(None, description="行业代码"),
    listing: str | None = Query(None, description="CN/HK"),
    top: int = Query(20, ge=1, le=200),
    watch: str | None = Query(None, description="watch 股票代码列表，逗号分隔"),
    summary: int = Query(1, ge=0, le=1, description="1=仅返回 summary"),
):
    """兼容审计入口：策略命名空间下的行业龙头共识回测。"""
    try:
        if pool_name != "default":
            return JSONResponse(
                status_code=400,
                content={"error": "bad_pool_name", "valid": ["default"]},
            )
        end_date = end or _latest_weekday()
        start_date = start or end_date
        watch_codes = [c.strip() for c in (watch or "").split(",") if c.strip()]

        if start_date == end_date:
            from industry_leaders import store as il_store

            items = il_store.list_leaders(
                industry_code=industry,
                listing=listing,
                active=True,
                limit=top,
            )
            return {
                "pool_name": pool_name,
                "mode": "active_pool_snapshot",
                "start": end_date,
                "end": end_date,
                "trading_days_scanned": 1,
                "count": len(items),
                "items": items,
                "daily_top_size": {end_date: len(items)},
                "diff_summary": None,
            }

        from industry_leaders.backtest import run_backtest

        out = run_backtest(
            start_date,
            end_date,
            industry=industry,
            listing=listing,
            top=top,
            watch_codes=watch_codes,
        )
        out["pool_name"] = pool_name
        if summary:
            return {
                "pool_name": pool_name,
                "start": out["start"],
                "end": out["end"],
                "trading_days_scanned": out["trading_days_scanned"],
                "diff_summary": out["diff_summary"],
                "daily_top_size": {
                    d: len(v) for d, v in out["daily_top"].items()
                },
            }
        return out
    except Exception as e:
        return safe_error("strategy_backtest_failed", e)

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
        return safe_error("strategy_failed", e)
