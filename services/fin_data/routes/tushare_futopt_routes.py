# -*- coding: utf-8 -*-
"""
Tushare 期货 + 期权 API 路由：/api/v1/tushare/fut/* + /opt/*

12 个端点 / 2 个 skill 分组（C2）：

| 路由                               | tushare api          | 关键约束                        |
|------------------------------------|----------------------|---------------------------------|
| GET  /fut/basic                    | fut_basic            | **exchange 必填**               |
| GET  /fut/daily                    | fut_daily            | 任选                            |
| GET  /fut/weekly-monthly           | fut_weekly_monthly   | freq 必填（week/month）         |
| GET  /fut/limit                    | **ft_limit**         | 注意非 fut_limit                |
| GET  /fut/mapping                  | fut_mapping          | 主力与连续合约                  |
| GET  /fut/wsr                      | fut_wsr              | 仓单日报                        |
| GET  /fut/holding                  | fut_holding          | trade_date/symbol 至少一个      |
| GET  /fut/settle                   | fut_settle           | trade_date/ts_code 至少一个     |
| GET  /fut/weekly-detail            | fut_weekly_detail    | **用 week / start_week 而非 trade_date** |
| GET  /opt/basic                    | opt_basic            | 任选                            |
| GET  /opt/daily                    | opt_daily            | ts_code 与 trade_date 至少一个  |
| GET  /opt/mins                     | opt_mins             | ts_code + freq 必填，datetime 格式 |

注：南华期货指数走 ``index_daily`` 接口（ts_code 后缀 ``.NH``），可直接用
``fin-data-index-quote`` 的 ``/index/quote/daily``，本 router 不重复。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from routes.param_desc import (
    DESC_END_DATE,
    DESC_END_WEEK,
    DESC_EXCHANGE,
    DESC_EXCHANGE_OPT,
    DESC_FIELDS,
    DESC_LIMIT,
    DESC_START_DATE,
    DESC_START_WEEK,
    DESC_SYMBOL_FUT,
    DESC_TRADE_DATE,
)
import clients.tushare_client_pool as _pool
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

fut_router = APIRouter(prefix="/api/v1/tushare/fut", tags=["tushare-fut"])
opt_router = APIRouter(prefix="/api/v1/tushare/opt", tags=["tushare-opt"])

_FUT_FREQS = {"week", "month"}
_OPT_MIN_FREQS = {"1min", "5min", "15min", "30min", "60min"}

def _need_one(*vals):
    return any(vals)

# ---------------------------------------------------------------------------
# fin-data-fut skill
# ---------------------------------------------------------------------------

@fut_router.get("/basic")
def fut_basic(
    exchange: str = Query(
        ...,
        description=(
            "交易所代码（必填）：CFFEX 中金所 / DCE 大商所 / CZCE 郑商所 / "
            "SHFE 上期所 / INE 上海能源 / GFEX 广期所"
        ),
    ),
    fut_type: Optional[str] = Query(
        None, description="1 普通合约 / 2 主力与连续合约（默认全部）"
    ),
    fut_code: Optional[str] = Query(
        None, description='标准合约代码 e.g. "AG"（白银）/ "AP"（鲜苹果）'
    ),
    list_date: Optional[str] = Query(None, description="上市开始日 YYYYMMDD"),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=15000, description=DESC_LIMIT),
):
    """期货合约基础信息（fut_basic）。"""
    try:
        df = _wrap(
            "fut_basic",
            exchange=exchange, fut_type=fut_type, fut_code=fut_code,
            list_date=list_date, fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@fut_router.get("/daily")
def fut_daily(
    ts_code: Optional[str] = Query(None, description="合约代码"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    exchange: Optional[str] = Query(None, description=DESC_EXCHANGE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """期货日线（fut_daily）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date, exchange):
        return _err(
            "ts_code / trade_date / start_date / end_date / exchange 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "fut_daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@fut_router.get("/weekly-monthly")
def fut_weekly_monthly(
    freq: str = Query(..., description="频率（必填）：week / month"),
    ts_code: Optional[str] = Query(None, description="期货合约TS代码（如 CU2606.SHF）；注意参数名是 ts_code"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    exchange: Optional[str] = Query(None, description=DESC_EXCHANGE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """期货周/月线（fut_weekly_monthly）。"""
    freq = (freq or "").strip().lower()
    if freq not in _FUT_FREQS:
        return _err("invalid freq: must be week/month", status=400)
    try:
        df = _wrap(
            "fut_weekly_monthly",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            freq=freq, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@fut_router.get("/limit")
def fut_limit(
    ts_code: Optional[str] = Query(None, description="期货合约TS代码（如 CU2606.SHF）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date / cont / exchange 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    cont: Optional[str] = Query(None, description='合约代码 e.g. "CU"'),
    exchange: Optional[str] = Query(None, description=DESC_EXCHANGE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """期货合约涨跌停价格（**ft_limit**，注意非 fut_limit）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date, cont, exchange):
        return _err(
            "ts_code / trade_date / start_date / end_date / cont / exchange "
            "至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "ft_limit",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            cont=cont, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@fut_router.get("/mapping")
def fut_mapping(
    ts_code: Optional[str] = Query(None, description="期货合约TS代码（如 CU2606.SHF）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """期货主力与连续合约（fut_mapping）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "fut_mapping",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@fut_router.get("/wsr")
def fut_wsr(
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    symbol: Optional[str] = Query(None, description="产品代码"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    exchange: Optional[str] = Query(None, description=DESC_EXCHANGE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """仓单日报（fut_wsr）。"""
    if not _need_one(trade_date, symbol, start_date, end_date, exchange):
        return _err(
            "trade_date / symbol / start_date / end_date / exchange 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "fut_wsr",
            trade_date=trade_date, symbol=symbol,
            start_date=start_date, end_date=end_date, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@fut_router.get("/holding")
def fut_holding(
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    symbol: Optional[str] = Query(None, description=DESC_SYMBOL_FUT),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    exchange: Optional[str] = Query(None, description=DESC_EXCHANGE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """每日持仓排名（fut_holding）。trade_date / symbol 至少一个。"""
    if not trade_date and not symbol:
        return _err("trade_date 与 symbol 至少提供一个", status=400)
    try:
        df = _wrap(
            "fut_holding",
            trade_date=trade_date, symbol=symbol,
            start_date=start_date, end_date=end_date, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@fut_router.get("/settle")
def fut_settle(
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    ts_code: Optional[str] = Query(None, description="期货合约TS代码（如 CU2606.SHF）；注意参数名是 ts_code；trade_date 与 ts_code 至少提供一个"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    exchange: Optional[str] = Query(None, description=DESC_EXCHANGE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """每日结算参数（fut_settle）。trade_date / ts_code 至少一个。"""
    if not trade_date and not ts_code:
        return _err("trade_date 与 ts_code 至少提供一个", status=400)
    try:
        df = _wrap(
            "fut_settle",
            trade_date=trade_date, ts_code=ts_code,
            start_date=start_date, end_date=end_date, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@fut_router.get("/weekly-detail")
def fut_weekly_detail(
    week: Optional[str] = Query(
        None, description="单周 e.g. 202618（2026 第 18 周）"
    ),
    prd: Optional[str] = Query(
        None, description="期货品种，多个用逗号 e.g. CU,AL,ZN"
    ),
    start_week: Optional[str] = Query(None, description=DESC_START_WEEK),
    end_week: Optional[str] = Query(None, description=DESC_END_WEEK),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """期货主要品种交易周报（fut_weekly_detail）。**用 week 参数，非 trade_date**。"""
    if not any([week, prd, start_week, end_week]):
        return _err(
            "week / prd / start_week / end_week 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "fut_weekly_detail",
            week=week, prd=prd,
            start_week=start_week, end_week=end_week,
            fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# fin-data-opt skill
# ---------------------------------------------------------------------------

@opt_router.get("/basic")
def opt_basic(
    ts_code: Optional[str] = Query(None, description="TS 期权代码"),
    list_date: Optional[str] = Query(None, description="上市交易日"),
    opt_code: Optional[str] = Query(
        None,
        description='标准合约代码 e.g. "OPP2207.DCE"（棕榈油 2207）',
    ),
    call_put: Optional[str] = Query(None, description="期权类型 C 看涨 / P 看跌"),
    exchange: Optional[str] = Query(
        None,
        description="SSE/SZSE/CFFEX/DCE/SHFE/CZCE",
    ),
    limit: int = Query(500, ge=1, le=15000, description=DESC_LIMIT),
):
    """期权合约信息（opt_basic）。"""
    try:
        df = _wrap(
            "opt_basic",
            ts_code=ts_code, list_date=list_date,
            opt_code=opt_code, call_put=call_put, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@opt_router.get("/daily")
def opt_daily(
    ts_code: Optional[str] = Query(None, description="期权TS代码（如 10007976.SH）；注意参数名是 ts_code；ts_code 与 trade_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    exchange: Optional[str] = Query(None, description=DESC_EXCHANGE_OPT),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """期权日线（opt_daily）。ts_code 与 trade_date 至少一个。"""
    if not ts_code and not trade_date:
        return _err("ts_code 与 trade_date 至少提供一个", status=400)
    try:
        df = _wrap(
            "opt_daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@opt_router.get("/mins")
def opt_mins(
    ts_code: str = Query(..., description="期权代码（必填）e.g. 10007976.SH"),
    freq: str = Query(
        ..., description="频率（必填）：1min / 5min / 15min / 30min / 60min"
    ),
    start_date: Optional[str] = Query(
        None, description='datetime 格式 "2026-04-30 09:00:00"'
    ),
    end_date: Optional[str] = Query(
        None, description='datetime 格式 "2026-04-30 19:00:00"'
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """期权分钟（opt_mins）。datetime 格式带空格冒号。"""
    freq = (freq or "").strip().lower()
    if freq not in _OPT_MIN_FREQS:
        return _err("invalid freq: must be 1min/5min/15min/30min/60min", status=400)
    try:
        df = _wrap(
            "opt_mins",
            ts_code=ts_code, freq=freq,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
