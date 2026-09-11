# -*- coding: utf-8 -*-
"""
Tushare 可转债 + 债券回购 + 柜台债券 API 路由：
/api/v1/tushare/cb/* + /api/v1/tushare/bond/*

11 个端点 / 2 个 skill 分组（C3b）：

| 路由                            | tushare api      | 关键约束                  |
|---------------------------------|------------------|---------------------------|
| GET  /cb/basic                  | cb_basic         | 任选                      |
| GET  /cb/issue                  | cb_issue         | 任选                      |
| GET  /cb/call                   | cb_call          | 任选                      |
| GET  /cb/price-chg              | cb_price_chg     | **ts_code 必填**          |
| GET  /cb/share                  | cb_share         | **ts_code + ann_date 必填** |
| GET  /cb/rate                   | cb_rate          | **ts_code 必填**          |
| GET  /cb/daily                  | cb_daily         | 任选                      |
| GET  /cb/factor                 | cb_factor_pro    | 任选                      |
| GET  /bond/repo                 | repo_daily       | 任选                      |
| GET  /bond/otc-quote            | **bc_otcqt**     | 命名非 bond_otc_quote     |
| GET  /bond/otc-best-quote       | **bc_bestotcqt** | 命名非 bond_otc_quote_best |
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from routes.param_desc import (
    DESC_ANN_DATE,
    DESC_END_DATE,
    DESC_FIELDS,
    DESC_LIMIT,
    DESC_START_DATE,
    DESC_TRADE_DATE,
)
import clients.tushare_client_pool as _pool
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

cb_router = APIRouter(prefix="/api/v1/tushare/cb", tags=["tushare-cb"])
bond_router = APIRouter(prefix="/api/v1/tushare/bond", tags=["tushare-bond"])

def _need_one(*vals):
    return any(vals)

# ---------------------------------------------------------------------------
# fin-data-cb skill: 可转债 8 端点
# ---------------------------------------------------------------------------

@cb_router.get("/basic")
def cb_basic(
    ts_code: Optional[str] = Query(None, description="转债代码"),
    list_date: Optional[str] = Query(None, description="上市日期"),
    exchange: Optional[str] = Query(None, description="上市地点 SSE/SZSE"),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=15000, description=DESC_LIMIT),
):
    """可转债基础信息（cb_basic）。"""
    try:
        df = _wrap(
            "cb_basic",
            ts_code=ts_code, list_date=list_date, exchange=exchange,
            fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@cb_router.get("/issue")
def cb_issue(
    ts_code: Optional[str] = Query(None, description="可转债TS代码（如 113008.SH）；注意参数名是 ts_code；ts_code / ann_date / start_date / end_date 至少提供一个"),
    ann_date: Optional[str] = Query(None, description="发行公告日"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """可转债发行（cb_issue）。"""
    if not _need_one(ts_code, ann_date, start_date, end_date):
        return _err(
            "ts_code / ann_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "cb_issue",
            ts_code=ts_code, ann_date=ann_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@cb_router.get("/call")
def cb_call(
    ts_code: Optional[str] = Query(None, description="支持多值"),
    ann_date: Optional[str] = Query(None, description=DESC_ANN_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """可转债赎回信息（cb_call）。"""
    if not _need_one(ts_code, ann_date, start_date, end_date):
        return _err(
            "ts_code / ann_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "cb_call",
            ts_code=ts_code, ann_date=ann_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@cb_router.get("/price-chg")
def cb_price_chg(
    ts_code: str = Query(..., description="转债代码（必填）支持多值"),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """可转债转股价变动（cb_price_chg）。"""
    try:
        df = _wrap("cb_price_chg", ts_code=ts_code)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@cb_router.get("/share")
def cb_share(
    ts_code: str = Query(..., description="转债代码（必填）"),
    ann_date: str = Query(..., description="公告日期（必填）"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """可转债转股结果（cb_share）。ts_code + ann_date 都必填。"""
    try:
        df = _wrap(
            "cb_share",
            ts_code=ts_code, ann_date=ann_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@cb_router.get("/rate")
def cb_rate(
    ts_code: str = Query(..., description="转债代码（必填）"),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """可转债票面利率（cb_rate）。"""
    try:
        df = _wrap("cb_rate", ts_code=ts_code)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@cb_router.get("/daily")
def cb_daily(
    ts_code: Optional[str] = Query(None, description="可转债TS代码（如 113008.SH）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """可转债行情（cb_daily）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "cb_daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@cb_router.get("/factor")
def cb_factor(
    ts_code: Optional[str] = Query(None, description="可转债TS代码（如 113008.SH）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """可转债技术面因子专业版（cb_factor_pro）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "cb_factor_pro",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# fin-data-bond-otc skill: 债券回购 + 柜台债券
# ---------------------------------------------------------------------------

@bond_router.get("/repo")
def bond_repo(
    ts_code: Optional[str] = Query(None, description="回购合约TS代码（如 204001.SH）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """债券回购日行情（repo_daily）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "repo_daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@bond_router.get("/otc-quote")
def bond_otc_quote(
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    ts_code: Optional[str] = Query(None, description="柜台债券TS代码；注意参数名是 ts_code；trade_date / start_date / end_date / ts_code / bank 至少提供一个"),
    bank: Optional[str] = Query(None, description="报价机构"),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """柜台流通式债券报价（**bc_otcqt**，注意非 bond_otc_quote）。"""
    if not _need_one(trade_date, start_date, end_date, ts_code, bank):
        return _err(
            "trade_date / start_date / end_date / ts_code / bank 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "bc_otcqt",
            trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            ts_code=ts_code, bank=bank,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@bond_router.get("/otc-best-quote")
def bond_otc_best_quote(
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    ts_code: Optional[str] = Query(None, description="柜台债券TS代码；注意参数名是 ts_code；trade_date / start_date / end_date / ts_code 至少提供一个"),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """柜台流通式债券最优报价（**bc_bestotcqt**，注意非 bond_otc_quote_best）。"""
    if not _need_one(trade_date, start_date, end_date, ts_code):
        return _err(
            "trade_date / start_date / end_date / ts_code 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "bc_bestotcqt",
            trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            ts_code=ts_code,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
