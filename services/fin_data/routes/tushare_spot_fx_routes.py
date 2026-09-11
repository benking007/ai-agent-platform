# -*- coding: utf-8 -*-
"""
Tushare 现货黄金 + 外汇 API 路由：/api/v1/tushare/{spot,fx}/...

| 路由                    | tushare api | doc_id | 描述                                |
|-------------------------|-------------|--------|-------------------------------------|
| GET  /spot/gold/basic   | sge_basic   | 284    | 上海黄金交易所现货合约基础信息       |
| GET  /spot/gold/daily   | sge_daily   | 285    | 上海黄金现货日行情                   |
| GET  /fx/basic          | fx_obasic   | 178    | 海外外汇基础信息（FXCM）             |
| GET  /fx/daily          | fx_daily    | 179    | 外汇日线行情（GMT 时区，注意 -1 日） |

设计同 ETF / Fund 路由：实时透传 + TTL 缓存 + 错误归一为 503。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from routes.param_desc import DESC_LIMIT
import clients.tushare_client_pool as _pool
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare", tags=["tushare-spot-fx"])

# ---------------------------------------------------------------------------
# Spot gold (Shanghai Gold Exchange)
# ---------------------------------------------------------------------------

@router.get("/spot/gold/basic")
def sge_basic(
    ts_code: Optional[str] = Query(None, description="合约代码（多个用逗号分隔，留空取全部）"),
    limit: int = Query(50, ge=1, le=100, description=DESC_LIMIT),
):
    """上海黄金现货合约基础信息（sge_basic）。需 5000 积分。"""
    try:
        df = _wrap("sge_basic", ts_code=ts_code)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/spot/gold/daily")
def sge_daily(
    ts_code: Optional[str] = Query(None, description="现货合约代码 e.g. Au99.99"),
    trade_date: Optional[str] = Query(None, description="单日 YYYYMMDD"),
    start_date: Optional[str] = Query(None, description="开始日期 YYYYMMDD"),
    end_date: Optional[str] = Query(None, description="结束日期 YYYYMMDD"),
    limit: int = Query(500, ge=1, le=2000, description=DESC_LIMIT),
):
    """上海黄金现货日行情（sge_daily）。需 2000 积分。"""
    try:
        df = _wrap(
            "sge_daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# FX
# ---------------------------------------------------------------------------

@router.get("/fx/basic")
def fx_obasic(
    ts_code: Optional[str] = Query(None, description="外汇代码 e.g. USDCNH.FXCM"),
    classify: Optional[str] = Query(None, description="FX 货币对 / INDEX 指数 / METAL 金属 / COMMODITY 商品 / BOND 债券"),
    exchange: Optional[str] = Query(None, description="交易商，目前只有 FXCM"),
    limit: int = Query(200, ge=1, le=500, description=DESC_LIMIT),
):
    """海外外汇基础信息（fx_obasic）。需 2000 积分。"""
    try:
        df = _wrap("fx_obasic", ts_code=ts_code, classify=classify, exchange=exchange)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/fx/daily")
def fx_daily(
    ts_code: Optional[str] = Query(None, description="外汇代码（多个用逗号）"),
    trade_date: Optional[str] = Query(None, description="GMT 单日 YYYYMMDD（比北京时间晚一天）"),
    start_date: Optional[str] = Query(None, description="GMT 开始日"),
    end_date: Optional[str] = Query(None, description="GMT 结束日"),
    exchange: Optional[str] = Query(None, description="交易商，目前只有 FXCM"),
    limit: int = Query(500, ge=1, le=1000, description=DESC_LIMIT),
):
    """外汇日线行情（fx_daily）。需 2000 积分。**日期为 GMT 时区，与北京时间差一天**。"""
    try:
        df = _wrap(
            "fx_daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
