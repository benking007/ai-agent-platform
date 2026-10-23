# -*- coding: utf-8 -*-
"""
Tushare A 股·基础+行情 API 路由：/api/v1/tushare/stock/...

13 个端点 / 3 个 skill 分组（B1）：

| 路由                                | tushare api          | 描述                              |
|-------------------------------------|----------------------|-----------------------------------|
| GET  /stock/basic                   | stock_basic          | A 股股票列表                      |
| GET  /stock/namechange              | namechange           | 股票曾用名                        |
| GET  /stock/st-list                 | stock_st             | ST 股票列表（按日）              |
| GET  /stock/trade-cal               | trade_cal            | 交易日历                          |
| GET  /stock/company                 | stock_company        | 上市公司基本信息                  |
| GET  /stock/managers                | stk_managers         | 上市公司管理层                    |
| GET  /stock/anns                    | anns_d               | 上市公司全量公告（含 PDF URL）   |
| GET  /stock/quote/daily             | daily                | A 股日线（不复权）                |
| GET  /stock/quote/weekly            | stk_weekly_monthly   | 周线（不复权，freq=week）        |
| GET  /stock/quote/monthly           | stk_weekly_monthly   | 月线（不复权，freq=month）       |
| GET  /stock/quote/weekly-adj        | stk_week_month_adj   | 复权周线（freq=week）            |
| GET  /stock/quote/monthly-adj       | stk_week_month_adj   | 复权月线（freq=month）           |
| GET  /stock/quote/adj-factor        | adj_factor           | 复权因子                          |

复权日线说明：Tushare 的复权日线 ``pro_bar`` 是 SDK 端动态计算，**不支持
HTTP 调用**（官方文档 doc_id=146 有明确说明）。要日复权请：
（a）静态前复权 → B1.5 的 ``stk_factor_pro``；
（b）自行用 ``adj_factor`` × ``daily`` 计算。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from routes.param_desc import (
    DESC_END_DATE,
    DESC_FIELDS,
    DESC_LIMIT,
    DESC_START_DATE,
    DESC_TRADE_DATE,
)
import clients.tushare_client_pool as _pool
from core.dossier_identity import enrich_items_response
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare/stock", tags=["tushare-stock"])

# ---------------------------------------------------------------------------
# stock-basic skill: 股票实体存在 + 历史曾用名 + ST + 交易日历
# ---------------------------------------------------------------------------

@router.get("/basic")
def stock_basic(
    ts_code: Optional[str] = Query(None, description="TS股票代码"),
    name: Optional[str] = Query(None, description="股票名称"),
    market: Optional[str] = Query(None, description="主板/创业板/科创板/CDR/北交所"),
    list_status: Optional[str] = Query(None, description="L上市 D退市 P暂停（默认 L）"),
    exchange: Optional[str] = Query(None, description="SSE/SZSE/BSE"),
    is_hs: Optional[str] = Query(None, description="N否 H沪股通 S深股通"),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=15000, description=DESC_LIMIT),
):
    """A 股股票列表（stock_basic）。需 2000 积分。"""
    try:
        df = _wrap(
            "stock_basic",
            ts_code=ts_code, name=name, market=market,
            list_status=list_status, exchange=exchange, is_hs=is_hs,
            fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return enrich_items_response({"count": len(rows), "items": rows})

@router.get("/namechange")
def stock_namechange(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol"),
    start_date: Optional[str] = Query(None, description="公告开始日 YYYYMMDD"),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """股票曾用名（namechange）。"""
    try:
        df = _wrap(
            "namechange",
            ts_code=ts_code, start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/st-list")
def stock_st_list(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description="交易日 YYYYMMDD"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=2000, description=DESC_LIMIT),
):
    """ST 股票列表（stock_st）。需 3000 积分。20160101 起。"""
    if not any([ts_code, trade_date, start_date, end_date]):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "stock_st",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/trade-cal")
def stock_trade_cal(
    exchange: Optional[str] = Query(
        None,
        description="SSE/SZSE/CFFEX/SHFE/CZCE/DCE/INE（缺省取 SSE）",
    ),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    is_open: Optional[int] = Query(None, ge=0, le=1, description="0休市 1交易"),
    limit: int = Query(2000, ge=1, le=20000, description=DESC_LIMIT),
):
    """交易日历（trade_cal）。"""
    try:
        df = _wrap(
            "trade_cal",
            exchange=exchange, start_date=start_date,
            end_date=end_date, is_open=is_open,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# stock-company skill: 公司治理面（基本信息 / 管理层 / 公告）
# ---------------------------------------------------------------------------

@router.get("/company")
def stock_company(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol"),
    exchange: Optional[str] = Query(None, description="SSE/SZSE/BSE"),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=15000, description=DESC_LIMIT),
):
    """上市公司基本信息（stock_company）。"""
    try:
        df = _wrap(
            "stock_company",
            ts_code=ts_code, exchange=exchange, fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/managers")
def stock_managers(
    ts_code: Optional[str] = Query(None, description="支持多个股票，逗号分隔"),
    ann_date: Optional[str] = Query(None, description="公告日 YYYYMMDD"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """上市公司管理层（stk_managers）。"""
    try:
        df = _wrap(
            "stk_managers",
            ts_code=ts_code, ann_date=ann_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/anns")
def stock_anns(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / ann_date / start_date / end_date 至少提供一个"),
    ann_date: Optional[str] = Query(None, description="公告日 YYYYMMDD"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=2000, description=DESC_LIMIT),
):
    """上市公司全量公告（anns_d）。返回 PDF URL。"""
    if not any([ts_code, ann_date, start_date, end_date]):
        return _err(
            "ts_code / ann_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "anns_d",
            ts_code=ts_code, ann_date=ann_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# stock-quote skill: 行情（日/周/月、复权周月、复权因子）
# ---------------------------------------------------------------------------

@router.get("/quote/daily")
def stock_quote_daily(
    ts_code: Optional[str] = Query(None, description="多只股票用逗号分隔"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """A 股日线（daily，**不复权**）。

    单 ts_code、不传 trade_date 时走 data_mirror。默认仍是 mirror/shadow
    （``get_or_fetch``）。只有 ``FIN_DATA_A_SHARE_QUOTE_DAILY_READ=market``
    才读 ``market_daily_kline`` 投影；不完整则 503，不回退上游。
    不读 ``FIN_DATA_READ_SOURCE``。逗号多代码和只传 trade_date 仍打上游。
    """
    if not any([ts_code, trade_date, start_date, end_date]):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )

    from data_mirror import MIRROR_ENABLED
    from data_mirror._route_read import read_stock_quote_daily

    routed = read_stock_quote_daily(
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        mirror_enabled=MIRROR_ENABLED,
    )
    if routed.action == "ok":
        return routed.payload
    if routed.action == "fail":
        return JSONResponse(status_code=routed.status, content=routed.payload)

    try:
        df = _wrap(
            "daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

def _weekly_monthly(
    api_name: str,
    freq: str,
    *,
    ts_code: Optional[str],
    trade_date: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
    limit: int,
):
    if not any([ts_code, trade_date, start_date, end_date]):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            api_name,
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            freq=freq,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/weekly")
def stock_quote_weekly(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description="周最后一个交易日 YYYYMMDD"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """A 股周线（stk_weekly_monthly，不复权）。"""
    return _weekly_monthly(
        "stk_weekly_monthly", "week",
        ts_code=ts_code, trade_date=trade_date,
        start_date=start_date, end_date=end_date, limit=limit,
    )

@router.get("/quote/monthly")
def stock_quote_monthly(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description="月最后一个交易日"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """A 股月线（stk_weekly_monthly，不复权）。"""
    return _weekly_monthly(
        "stk_weekly_monthly", "month",
        ts_code=ts_code, trade_date=trade_date,
        start_date=start_date, end_date=end_date, limit=limit,
    )

@router.get("/quote/weekly-adj")
def stock_quote_weekly_adj(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """A 股复权周线（stk_week_month_adj）。"""
    return _weekly_monthly(
        "stk_week_month_adj", "week",
        ts_code=ts_code, trade_date=trade_date,
        start_date=start_date, end_date=end_date, limit=limit,
    )

@router.get("/quote/monthly-adj")
def stock_quote_monthly_adj(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """A 股复权月线（stk_week_month_adj）。"""
    return _weekly_monthly(
        "stk_week_month_adj", "month",
        ts_code=ts_code, trade_date=trade_date,
        start_date=start_date, end_date=end_date, limit=limit,
    )

@router.get("/quote/adj-factor")
def stock_quote_adj_factor(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """复权因子（adj_factor）。只覆盖 A 股这个路由。

    单 ts_code、不传 trade_date 时走 data_mirror。不设置
    ``FIN_DATA_A_SHARE_ADJ_FACTOR_READ`` 时读 ``market_adj_factor`` 投影，
    响应带 ``_read_source=market``。最新交易日不完整则 503，不回退上游，
    不写库。显式 ``mirror`` / ``shadow`` / ``off`` 才走 ``get_or_fetch``。
    不读 ``FIN_DATA_READ_SOURCE``。港股、美股复权因子不看这个开关。
    逗号多代码和只传 trade_date 仍打上游。
    """
    if not any([ts_code, trade_date, start_date, end_date]):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )

    from data_mirror import MIRROR_ENABLED
    from data_mirror._route_read import read_stock_adj_factor

    routed = read_stock_adj_factor(
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        mirror_enabled=MIRROR_ENABLED,
    )
    if routed.action == "ok":
        return routed.payload
    if routed.action == "fail":
        return JSONResponse(status_code=routed.status, content=routed.payload)

    try:
        df = _wrap(
            "adj_factor",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
