"""Public-fact research packages; no user profile, trades or model generation."""
from functools import lru_cache
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from .service import Service, SnapshotNotFound

router = APIRouter(prefix="/api/v1/composite/product-analysis", tags=["composite"])


@lru_cache(maxsize=1)
def get_service():
    return Service()


@router.get("/monitor", summary="产品研究聚合服务健康监控", description=(
    "仅返回共享事实缓存的汇总计数、命中率、缺项率、延迟与存储占用，不返回查询词或用户信息。"
    "internal_http_requests 为内部 HTTP 请求次数，不等于实际外源请求次数；模型 token 未测量，不估算费用。"
    "监控请求同时按七日保留期与容量上限清理缓存。"))
async def monitor():
    return get_service().monitor()


@router.get("/section", summary="按需读取产品研究模块", description=(
    "按精确快照版本读取；未加载模块按需获取并派生新 snapshot_id，旧模块与旧快照保持原版本和真实时间。"
    "metrics 在前、items 在后组成连续序列分页。快照可能过期或因容量限制被淘汰，届时返回 404。"))
async def section(snapshot_id: str = Query(..., min_length=1, max_length=128, description="精确版本快照 ID"),
                  section: Literal["quote", "fundamentals", "valuation", "events", "ownership", "technicals", "specialty"] = Query(..., description="七类研究事实模块"),
                  offset: int = Query(0, ge=0, description="连续序列起始偏移量"),
                  limit: int = Query(10, ge=1, le=100, description="本页最多事实行数，metrics 与 items 合计")):
    try:
        return await get_service().section(snapshot_id, section, offset=offset, limit=limit)
    except SnapshotNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("", summary="按研究视角获取产品分析事实包", description=(
    "先解析产品身份，再按视角规划所需模块，复用共享持久缓存；不会调用大模型或生成报告。"
    "每模块独立保留数据时间、缺项与限制，不宣称整包同一时点或完整就绪。"
    "产品身份存在歧义时返回候选，不猜测市场。"))
async def product_analysis(query: str = Query(..., min_length=1, max_length=160, description="产品代码、代码后缀或名称"),
                           market: str = Query("", max_length=16, description="可选市场，如 CN、HK、US"),
                           exchange: str = Query("", max_length=24, description="可选交易所，用于消除代码歧义"),
                           focus: Literal["overview", "fundamental", "trading", "risk"] = Query("overview", description="研究视角：概览、基本面、交易或风险")):
    return await get_service().analyze(query.strip(), market=market.strip(), exchange=exchange.strip(), focus=focus)
