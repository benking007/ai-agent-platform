# -*- coding: utf-8 -*-
"""
Tushare 公募基金 API 路由：/api/v1/tushare/fund/...

10 个端点（Tushare 文档共列 11 项，``基金销售行业数据`` doc 264 是占位
"陆续上线中"，未对外开放，故剔除）：

| 路由                      | tushare api        | 描述                              |
|---------------------------|--------------------|-----------------------------------|
| GET  /fund/basic          | fund_basic         | 公募基金列表（场内 E / 场外 O）   |
| GET  /fund/company        | fund_company       | 公募基金公司                       |
| GET  /fund/manager        | fund_manager       | 基金经理简历                       |
| GET  /fund/share          | fund_share         | 基金份额变化                       |
| GET  /fund/nav            | fund_nav           | 基金净值                           |
| GET  /fund/div            | fund_div           | 基金分红                           |
| GET  /fund/portfolio      | fund_portfolio     | 基金持仓（季报）                   |
| GET  /fund/factor         | fund_factor_pro    | 基金技术面因子（专业版，场内）     |
| GET  /fund/sales-ratio    | fund_sales_ratio   | 渠道销售保有规模占比（年度）       |
| GET  /fund/sales-vol      | fund_sales_vol     | 销售机构保有规模（季度）           |

设计同 ETF 路由：实时透传 + TTL 缓存 + 错误归一为 503。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

import clients.tushare_client_pool as _pool
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare/fund", tags=["tushare-fund"])


# ---------------------------------------------------------------------------
# Reference data
# ---------------------------------------------------------------------------

@router.get("/basic")
def fund_basic(
    ts_code: Optional[str] = Query(None, description="基金代码"),
    market: Optional[str] = Query("E", description="E 场内 / O 场外（默认 E）"),
    status: Optional[str] = Query(None, description="存续状态：D 摘牌 / I 发行 / L 上市中"),
    fields: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=15000),
):
    """公募基金列表（fund_basic）。需 2000 积分。"""
    try:
        df = _wrap("fund_basic", ts_code=ts_code, market=market, status=status, fields=fields)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/company")
def fund_company(
    fields: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=20000),
):
    """公募基金管理人列表（fund_company）。需 1500 积分。"""
    try:
        df = _wrap("fund_company", fields=fields)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


from core.ttl_lru import ttl_lru_cache as _ttl_lru


@_ttl_lru(ttl_seconds=3600, maxsize=2000)
def _fund_manager_cached(ts_code, ann_date, name, offset, page_limit):
    df = _wrap("fund_manager",
               ts_code=ts_code, ann_date=ann_date, name=name,
               offset=offset, limit=page_limit)
    return tuple(_df_to_records(df))


@router.get("/manager")
def fund_manager(
    ts_code: Optional[str] = Query(None, description="基金代码（多只用逗号）"),
    ann_date: Optional[str] = Query(None, description="公告日 YYYYMMDD"),
    name: Optional[str] = Query(None, description="基金经理姓名"),
    offset: Optional[int] = Query(None, ge=0),
    page_limit: Optional[int] = Query(None, ge=1, le=5000,
                                      alias="page_limit",
                                      description="Tushare 分页 limit"),
    limit: int = Query(500, ge=1, le=5000),
):
    """基金经理（fund_manager）。需 500 积分。内置 1 小时 TTL LRU cache。"""
    try:
        rows = list(_fund_manager_cached(ts_code, ann_date, name, offset, page_limit))[:limit]
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    return {"count": len(rows), "items": rows, "_cached": "fund_manager_lru1h"}


@router.get("/share")
def fund_share(
    ts_code: Optional[str] = Query(None, description="基金代码（多只用逗号）"),
    trade_date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    market: Optional[str] = Query(None, description="SH / SZ"),
    limit: int = Query(500, ge=1, le=2000),
):
    """基金份额（fund_share）。需 2000 积分。"""
    try:
        df = _wrap(
            "fund_share",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date, market=market,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


# ---------------------------------------------------------------------------
# NAV & 分红
# ---------------------------------------------------------------------------

@router.get("/nav")
def fund_nav(
    ts_code: Optional[str] = Query(None, description="TS基金代码（与 nav_date 二选一）"),
    nav_date: Optional[str] = Query(None, description="净值日期（与 ts_code 二选一）"),
    market: Optional[str] = Query(None, description="E 场内 / O 场外"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=10000),
):
    """基金净值（fund_nav）。需 2000 积分。

    本端点接入 data_mirror 读穿透：单 ts_code + 无 nav_date/market 过滤 时
    优先查 mirror_fund_nav，缺失部分按 nav_date 范围补齐。
    """
    if not ts_code and not nav_date:
        return _err("ts_code 与 nav_date 至少提供一个", status=400)

    from data_mirror import MIRROR_ENABLED, get_or_fetch
    if (MIRROR_ENABLED and ts_code and "," not in ts_code
            and nav_date is None and market is None):
        try:
            rows = get_or_fetch("fund_nav", ts_code,
                                start_date=start_date,
                                end_date=end_date,
                                limit=limit)
            return {"count": len(rows), "items": rows, "_mirror": "fund_nav"}
        except Exception:
            pass

    try:
        df = _wrap(
            "fund_nav",
            ts_code=ts_code, nav_date=nav_date, market=market,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/div")
def fund_div(
    ts_code: Optional[str] = Query(None),
    ann_date: Optional[str] = Query(None, description="公告日"),
    ex_date: Optional[str] = Query(None, description="除息日"),
    pay_date: Optional[str] = Query(None, description="派息日"),
    limit: int = Query(500, ge=1, le=10000),
):
    """基金分红（fund_div）。需 400 积分。四个参数四选一。"""
    if not any([ts_code, ann_date, ex_date, pay_date]):
        return _err("ts_code / ann_date / ex_date / pay_date 至少提供一个", status=400)
    try:
        df = _wrap(
            "fund_div",
            ts_code=ts_code, ann_date=ann_date,
            ex_date=ex_date, pay_date=pay_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


# ---------------------------------------------------------------------------
# 持仓 & 因子
# ---------------------------------------------------------------------------

@router.get("/portfolio")
def fund_portfolio(
    ts_code: Optional[str] = Query(None, description="基金代码"),
    symbol: Optional[str] = Query(None, description="股票代码"),
    ann_date: Optional[str] = Query(None),
    period: Optional[str] = Query(None, description="季度末日 e.g. 20251231"),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=10000),
):
    """基金持仓（fund_portfolio，季度更新）。需 5000 积分。
    `ts_code`、`ann_date`、`period` 至少输入一个。内置 1 小时 TTL LRU cache。"""
    if not any([ts_code, ann_date, period]):
        return _err("ts_code / ann_date / period 至少提供一个", status=400)
    try:
        rows = list(_fund_portfolio_cached(ts_code, symbol, ann_date, period,
                                            start_date, end_date))[:limit]
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    return {"count": len(rows), "items": rows, "_cached": "fund_portfolio_lru1h"}


@_ttl_lru(ttl_seconds=3600, maxsize=2000)
def _fund_portfolio_cached(ts_code, symbol, ann_date, period, start_date, end_date):
    df = _wrap("fund_portfolio",
               ts_code=ts_code, symbol=symbol, ann_date=ann_date,
               period=period, start_date=start_date, end_date=end_date)
    return tuple(_df_to_records(df))


@router.get("/factor")
def fund_factor(
    ts_code: Optional[str] = Query(None, description="场内基金代码"),
    trade_date: Optional[str] = Query(None),
    start_date: Optional[str] = Query(None),
    end_date: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=8000),
):
    """场内基金技术面因子（fund_factor_pro，专业版）。需 5000 积分。"""
    if not any([ts_code, trade_date, start_date, end_date]):
        return _err("ts_code / trade_date / start_date / end_date 至少提供一个", status=422)
    try:
        df = _wrap(
            "fund_factor_pro",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


# ---------------------------------------------------------------------------
# 销售保有规模
# ---------------------------------------------------------------------------

@router.get("/sales-ratio")
def fund_sales_ratio(
    year: Optional[str] = Query(None, description="年份 YYYY"),
    limit: int = Query(50, ge=1, le=100),
):
    """各渠道公募基金销售保有规模占比（fund_sales_ratio，年度）。"""
    try:
        df = _wrap("fund_sales_ratio", year=year)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}


@router.get("/sales-vol")
def fund_sales_vol(
    year: Optional[str] = Query(None),
    quarter: Optional[str] = Query(None, description="季度 1/2/3/4"),
    name: Optional[str] = Query(None, description="销售机构名"),
    limit: int = Query(200, ge=1, le=500),
):
    """销售机构公募基金保有规模（fund_sales_vol，季度，2021 Q1 起）。"""
    try:
        df = _wrap("fund_sales_vol", year=year, quarter=quarter, name=name)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
