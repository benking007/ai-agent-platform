# -*- coding: utf-8 -*-
"""
Tushare A 股·行情辅助 API 路由：/api/v1/tushare/stock/...

15 个端点 / 4 个 skill 分组（B1.5），全部 prefix 与 B1 一致以保持
``/api/v1/tushare/stock`` 命名空间的内聚：

| 路由                                  | tushare api      | 描述                              |
|---------------------------------------|------------------|-----------------------------------|
| GET  /stock/daily-basic               | daily_basic      | 个股每日指标（PE/PB/换手等）      |
| GET  /stock/index-daily-basic         | index_dailybasic | 大盘指数每日指标                  |
| GET  /stock/premarket                 | stk_premarket    | 每日股本（盘前）                  |
| GET  /stock/suspend                   | suspend_d        | 每日停复牌信息                    |
| GET  /stock/limit/price               | stk_limit        | 每日涨跌停价格                    |
| GET  /stock/limit/list                | limit_list_d     | 涨跌停 / 炸板列表（U/D/Z）       |
| GET  /stock/limit/step                | limit_step       | 涨停连板天梯（含 nums 过滤）     |
| GET  /stock/limit/cpt                 | limit_cpt_list   | 涨停最强板块统计                  |
| GET  /stock/limit/ths                 | limit_list_ths   | 同花顺涨跌停榜单（中文 type）    |
| GET  /stock/auction/open              | stk_auction_o    | 开盘集合竞价                      |
| GET  /stock/auction/close             | stk_auction_c    | 收盘集合竞价                      |
| GET  /stock/cyq/chips                 | cyq_chips        | 每日筹码分布（ts_code 必填）     |
| GET  /stock/cyq/perf                  | cyq_perf         | 每日筹码及胜率（ts_code 必填）   |
| GET  /stock/quote/factor              | stk_factor       | 股票技术面因子                    |
| GET  /stock/quote/factor-pro          | stk_factor_pro   | 股票技术面因子（专业版，含静态前复权）|

注意 Tushare 文档里若干接口名与中文标题"反直觉"：
* 「涨停连板天梯」→ ``limit_step``（不是 limit_list_d）
* 「涨跌停和炸板」→ ``limit_list_d``（不是 limit_step）
* 「涨停最强板块」→ ``limit_cpt_list``
* 「同花顺涨跌停榜单」→ ``limit_list_ths``
* 「筹码分布」→ ``cyq_chips``
* 「筹码及胜率」→ ``cyq_perf``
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
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare/stock", tags=["tushare-stock-aux"])

# ---------------------------------------------------------------------------
# Shared helper: "at-least-one filter" guard over the standard ts/date quartet.
# ---------------------------------------------------------------------------

def _need_one(ts_code, trade_date, start_date, end_date):
    if not any([ts_code, trade_date, start_date, end_date]):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    return None

# ---------------------------------------------------------------------------
# stock-daily-basic skill
# ---------------------------------------------------------------------------

@router.get("/daily-basic")
def stock_daily_basic(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """个股每日指标（daily_basic）：PE/PB/换手/总市值等。

    单 ts_code、不传 trade_date、不传 fields 时走 data_mirror。不设置
    ``FIN_DATA_A_SHARE_DAILY_BASIC_READ`` 时读 ``market_daily_basic`` 投影，
    响应带 ``_read_source=market``。最新交易日不完整则 503，不回退上游，
    不写库。显式 ``mirror`` / ``shadow`` / ``off`` 才走 ``get_or_fetch``。
    不读 ``FIN_DATA_READ_SOURCE``。fields 非空、逗号多代码、只传 trade_date
    仍打上游。
    """
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre

    from data_mirror import MIRROR_ENABLED
    from data_mirror._route_read import read_stock_daily_basic

    routed = read_stock_daily_basic(
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
        fields=fields,
        mirror_enabled=MIRROR_ENABLED,
    )
    if routed.action == "ok":
        return routed.payload
    if routed.action == "fail":
        return JSONResponse(status_code=routed.status, content=routed.payload)

    try:
        df = _wrap(
            "daily_basic",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date, fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/index-daily-basic")
def stock_index_daily_basic(
    ts_code: Optional[str] = Query(None, description="指数代码 e.g. 000001.SH"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """大盘指数每日指标（index_dailybasic）。需 400 积分。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "index_dailybasic",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date, fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/premarket")
def stock_premarket(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """每日股本（stk_premarket，盘前更新，需单独权限）。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "stk_premarket",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/suspend")
def stock_suspend(
    ts_code: Optional[str] = Query(None, description="支持多个，逗号分隔"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    suspend_type: Optional[str] = Query(None, description="S 停牌 / R 复牌"),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """每日停复牌信息（suspend_d）。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "suspend_d",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            suspend_type=suspend_type,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# stock-limit skill (涨跌停 / 连板 / 最强板块 / 同花顺榜单)
# ---------------------------------------------------------------------------

@router.get("/limit/price")
def stock_limit_price(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """每日涨跌停价格（stk_limit）。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "stk_limit",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/limit/list")
def stock_limit_list(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit_type: Optional[str] = Query(
        None,
        description="U 涨停 / D 跌停 / Z 炸板",
    ),
    exchange: Optional[str] = Query(
        None,
        description="SH 上交所 / SZ 深交所 / BJ 北交所（注意非 SSE 三字母）",
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """涨跌停 / 炸板列表（limit_list_d）。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "limit_list_d",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            limit_type=limit_type, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/limit/step")
def stock_limit_step(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    nums: Optional[str] = Query(
        None,
        description="连板次数，支持 '2,3' 这种逗号分隔",
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """涨停连板天梯（limit_step）。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "limit_step",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date, nums=nums,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/limit/cpt")
def stock_limit_cpt(
    ts_code: Optional[str] = Query(None, description="板块代码"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """涨停最强板块统计（limit_cpt_list）。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "limit_cpt_list",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/limit/ths")
def stock_limit_ths(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit_type: Optional[str] = Query(
        None,
        description="涨停池 / 连板池 / 冲刺涨停 / 炸板池 / 跌停池（默认涨停池）",
    ),
    market: Optional[str] = Query(
        None,
        description="HS-沪深主板 GEM-创业板 STAR-科创板",
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """同花顺涨跌停榜单（limit_list_ths）。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "limit_list_ths",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            limit_type=limit_type, market=market,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# stock-auction-cyq skill (集合竞价 / 筹码)
# ---------------------------------------------------------------------------

@router.get("/auction/open")
def stock_auction_open(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """开盘集合竞价（stk_auction_o）。需股票分钟权限。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "stk_auction_o",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/auction/close")
def stock_auction_close(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """收盘集合竞价（stk_auction_c）。需股票分钟权限。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "stk_auction_c",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/cyq/chips")
def stock_cyq_chips(
    ts_code: str = Query(..., description="股票代码（必填）"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """每日筹码分布（cyq_chips）。ts_code 必填。"""
    try:
        df = _wrap(
            "cyq_chips",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/cyq/perf")
def stock_cyq_perf(
    ts_code: str = Query(..., description="股票代码（必填）"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """每日筹码及胜率（cyq_perf）。ts_code 必填。"""
    try:
        df = _wrap(
            "cyq_perf",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# stock-factor skill (技术因子标准 / 专业)
# ---------------------------------------------------------------------------

@router.get("/quote/factor")
def stock_quote_factor(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """股票技术面因子（stk_factor）。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "stk_factor",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/factor-pro")
def stock_quote_factor_pro(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """股票技术因子专业版（stk_factor_pro，含静态前复权 OHLC）。
    本接口可作为 A 股「日复权行情」的替代，因为 ``pro_bar`` 不支持 HTTP。"""
    pre = _need_one(ts_code, trade_date, start_date, end_date)
    if pre is not None:
        return pre
    try:
        df = _wrap(
            "stk_factor_pro",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
