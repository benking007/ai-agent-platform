# -*- coding: utf-8 -*-
"""
Tushare 指数 API 路由：/api/v1/tushare/index/...

15 个端点 / 4 个 skill 分组（C1）：

| 路由                                | tushare api          | 描述                              |
|-------------------------------------|----------------------|-----------------------------------|
| GET  /index/basic                   | index_basic          | 指数基本信息（A 股+境外+申万+中证）|
| GET  /index/classify                | index_classify       | 申万行业分类（L1/L2/L3）          |
| GET  /index/quote/daily             | index_daily          | 指数日线                          |
| GET  /index/quote/weekly            | index_weekly         | 指数周线                          |
| GET  /index/quote/monthly           | index_monthly        | 指数月线                          |
| GET  /index/quote/realtime          | rt_idx_k             | 指数实时日 K（ts_code 必填）     |
| GET  /index/quote/factor            | idx_factor_pro       | 指数技术面因子专业版              |
| GET  /index/quote/global            | index_global         | 国际主要指数（道指/纳指/SP500等）|
| GET  /index/weight                  | index_weight         | 指数成分和权重（沪深300/中证500等）|
| GET  /index/member/sw               | index_member_all     | 申万行业成分（分级）              |
| GET  /index/member/ci               | ci_index_member      | 中信行业成分                      |
| GET  /index/sector/sw               | sw_daily             | 申万行业指数日行情                |
| GET  /index/sector/ci               | ci_daily             | 中信行业指数日行情                |
| GET  /index/sector/dc               | dc_daily             | 东财概念/行业/地域指数行情        |
| GET  /index/sector/ths              | ths_daily            | 同花顺概念/行业指数行情           |

关键差异：
* SW（申万）/ CI（中信）/ DC（东财）/ THS（同花顺）四套行业指数体系互不兼容，
  代码格式与覆盖板块不同，按需选择。
* "大盘指数每日指标"（``index_dailybasic``）已在 B1.5 的
  ``fin-data-stock-daily-basic`` skill 里，不在本 router 重复。
* ETF 跟踪基准指数（``etf_index``）已在 P2 的 ``fin-data-etf-basic`` skill。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from routes.param_desc import (
    DESC_END_DATE,
    DESC_FIELDS,
    DESC_IS_NEW,
    DESC_L1_CODE,
    DESC_L2_CODE,
    DESC_L3_CODE,
    DESC_LIMIT,
    DESC_START_DATE,
    DESC_TRADE_DATE,
)
import clients.tushare_client_pool as _pool
from core.dossier_identity import enrich_items_response
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare/index", tags=["tushare-index"])

def _need_one(*vals):
    return any(vals)

# ---------------------------------------------------------------------------
# index-basic skill: 指数列表 + 申万行业分类树
# ---------------------------------------------------------------------------

@router.get("/basic")
def index_basic(
    ts_code: Optional[str] = Query(None, description="指数代码"),
    name: Optional[str] = Query(None, description="指数简称"),
    market: Optional[str] = Query(None, description="交易所/服务商，默认 SSE"),
    publisher: Optional[str] = Query(None, description="发布商"),
    category: Optional[str] = Query(None, description="指数类别"),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=15000, description=DESC_LIMIT),
):
    """指数基本信息（index_basic）。"""
    try:
        df = _wrap(
            "index_basic",
            ts_code=ts_code, name=name, market=market,
            publisher=publisher, category=category, fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return enrich_items_response({"count": len(rows), "items": rows})

@router.get("/classify")
def index_classify(
    index_code: Optional[str] = Query(None, description="指数代码"),
    level: Optional[str] = Query(None, description="L1 / L2 / L3"),
    parent_code: Optional[str] = Query(
        None, description="父级代码（一级填 0）"
    ),
    src: Optional[str] = Query(
        None,
        description="指数来源：SW2014 申万 2014 版 / SW2021 申万 2021 版",
    ),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """申万行业分类（index_classify）。"""
    try:
        df = _wrap(
            "index_classify",
            index_code=index_code, level=level,
            parent_code=parent_code, src=src,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# index-quote skill: 日 / 周 / 月 / 实时 / 因子 / 国际指数
# ---------------------------------------------------------------------------

@router.get("/quote/daily")
def index_quote_daily(
    ts_code: Optional[str] = Query(None, description="指数代码（如 000300.SH）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """指数日线（index_daily）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "index_daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/weekly")
def index_quote_weekly(
    ts_code: Optional[str] = Query(None, description="指数代码（如 000300.SH）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """指数周线（index_weekly）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "index_weekly",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/monthly")
def index_quote_monthly(
    ts_code: Optional[str] = Query(None, description="指数代码（如 000300.SH）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """指数月线（index_monthly）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "index_monthly",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/realtime")
def index_quote_realtime(
    ts_code: str = Query(
        ..., description="指数代码，支持通配符 e.g. 0*.SH / 000001.SH（必填）"
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """指数实时日 K（rt_idx_k）。"""
    try:
        df = _wrap("rt_idx_k", ts_code=ts_code)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/factor")
def index_quote_factor(
    ts_code: Optional[str] = Query(None, description="指数代码（如 000300.SH）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """指数技术面因子专业版（idx_factor_pro）。覆盖大盘 + 申万 + 中信指数。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "idx_factor_pro",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/global")
def index_quote_global(
    ts_code: Optional[str] = Query(
        None, description="国际指数代码 e.g. XIN9（富时中国）/ HSI / SPX / IXIC / DJI"
    ),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """国际主要指数（index_global）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "index_global",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# index-component skill: 指数成分股权重 + 申万 / 中信成分
# ---------------------------------------------------------------------------

@router.get("/weight")
def index_weight(
    index_code: Optional[str] = Query(None, description="指数代码"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=10000, description=DESC_LIMIT),
):
    """指数成分和权重（index_weight）。沪深300 / 中证500 / 上证50 等。"""
    if not _need_one(index_code, trade_date, start_date, end_date):
        return _err(
            "index_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "index_weight",
            index_code=index_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/member/sw")
def index_member_sw(
    l1_code: Optional[str] = Query(None, description="一级行业代码"),
    l2_code: Optional[str] = Query(None, description="二级行业代码"),
    l3_code: Optional[str] = Query(None, description="三级行业代码"),
    ts_code: Optional[str] = Query(None, description="股票代码"),
    is_new: Optional[str] = Query(None, description='Y 是 / N 否（默认 Y 最新）'),
    limit: int = Query(500, ge=1, le=10000, description=DESC_LIMIT),
):
    """申万行业成分（index_member_all，分级）。"""
    try:
        df = _wrap(
            "index_member_all",
            l1_code=l1_code, l2_code=l2_code, l3_code=l3_code,
            ts_code=ts_code, is_new=is_new,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/member/ci")
def index_member_ci(
    l1_code: Optional[str] = Query(None, description=DESC_L1_CODE),
    l2_code: Optional[str] = Query(None, description=DESC_L2_CODE),
    l3_code: Optional[str] = Query(None, description=DESC_L3_CODE),
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol"),
    is_new: Optional[str] = Query(None, description=DESC_IS_NEW),
    limit: int = Query(500, ge=1, le=10000, description=DESC_LIMIT),
):
    """中信行业成分（ci_index_member）。"""
    try:
        df = _wrap(
            "ci_index_member",
            l1_code=l1_code, l2_code=l2_code, l3_code=l3_code,
            ts_code=ts_code, is_new=is_new,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# index-sector skill: 行业指数 4 家（申万 / 中信 / 东财 / 同花顺）
# ---------------------------------------------------------------------------

def _sector_route(api_name: str, *, ts_code, trade_date, start_date, end_date,
                  extra=None, limit=500):
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    kwargs = dict(ts_code=ts_code, trade_date=trade_date,
                  start_date=start_date, end_date=end_date)
    if extra:
        kwargs.update(extra)
    try:
        df = _wrap(api_name, **kwargs)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/sector/sw")
def index_sector_sw(
    ts_code: Optional[str] = Query(None, description="申万行业代码"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    level: Optional[str] = Query(None, description="申万级别 L1/L2/L3（透传上游过滤）"),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """申万行业指数日行情（sw_daily）。

    本端点接入 data_mirror 读穿透：单 ts_code + 无 trade_date/level 时优先查
    mirror_sw_sector_daily（industry-dossier / market-dossier 热路径）。
    """
    from data_mirror import MIRROR_ENABLED, get_or_fetch
    if (MIRROR_ENABLED and ts_code and "," not in ts_code
            and trade_date is None and level is None):
        try:
            rows = get_or_fetch("sw_sector_daily", ts_code,
                                start_date=start_date,
                                end_date=end_date,
                                limit=limit,
                                path="routes.index.sector.sw")
            return {"count": len(rows), "items": rows, "_mirror": "sw_sector_daily"}
        except Exception:
            pass

    return _sector_route(
        "sw_daily",
        ts_code=ts_code, trade_date=trade_date,
        start_date=start_date, end_date=end_date,
        extra={"level": level} if level else None,
        limit=limit,
    )

@router.get("/sector/ci")
def index_sector_ci(
    ts_code: Optional[str] = Query(None, description="中信行业代码"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """中信行业指数日行情（ci_daily）。"""
    return _sector_route(
        "ci_daily",
        ts_code=ts_code, trade_date=trade_date,
        start_date=start_date, end_date=end_date, limit=limit,
    )

@router.get("/sector/dc")
def index_sector_dc(
    ts_code: Optional[str] = Query(None, description="板块代码 xxxxx.DC"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    idx_type: Optional[str] = Query(
        None, description="概念板块 / 行业板块 / 地域板块（中文）"
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """东财概念/行业/地域指数行情（dc_daily）。"""
    return _sector_route(
        "dc_daily",
        ts_code=ts_code, trade_date=trade_date,
        start_date=start_date, end_date=end_date,
        extra={"idx_type": idx_type} if idx_type else None,
        limit=limit,
    )

@router.get("/sector/ths")
def index_sector_ths(
    ts_code: Optional[str] = Query(None, description="同花顺指数代码"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """同花顺概念/行业指数行情（ths_daily）。"""
    return _sector_route(
        "ths_daily",
        ts_code=ts_code, trade_date=trade_date,
        start_date=start_date, end_date=end_date, limit=limit,
    )
