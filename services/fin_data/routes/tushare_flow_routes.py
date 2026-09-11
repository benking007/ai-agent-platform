# -*- coding: utf-8 -*-
"""
Tushare A 股·资金/通道 API 路由：/api/v1/tushare/flow/...

13 个端点 / 3 个 skill 分组（B3）：

| 路由                              | tushare api          | 描述                              |
|-----------------------------------|----------------------|-----------------------------------|
| GET  /flow/block-trade            | block_trade          | A 股大宗交易                       |
| GET  /flow/top-list               | top_list             | 龙虎榜每日（trade_date 必填）     |
| GET  /flow/top-inst               | top_inst             | 龙虎榜机构席位（trade_date 必填） |
| GET  /flow/hm-detail              | hm_detail            | 游资交易明细                      |
| GET  /flow/margin                 | margin               | 融资融券交易汇总                  |
| GET  /flow/margin-detail          | margin_detail        | 融资融券交易明细                  |
| GET  /flow/margin-secs            | margin_secs          | 融资融券标的（盘前）              |
| GET  /flow/slb                    | slb_len              | 转融资交易汇总                    |
| GET  /flow/hsgt/list              | stock_hsgt           | 沪深港通股票列表（type=SH/SZ/HK） |
| GET  /flow/hsgt/top10             | hsgt_top10           | 沪深股通十大成交股                |
| GET  /flow/hsgt/hold              | hk_hold              | 沪深股通持股明细 / 港股通持股     |
| GET  /flow/ccass/detail           | ccass_hold_detail    | 中央结算系统持股明细              |
| GET  /flow/ccass/stat             | ccass_hold           | 中央结算系统持股统计              |

注：reference 文档里"大宗交易"实为债券大宗（``bond_blk``）；A 股大宗用 ``block_trade``，
参数同标准日线（ts_code/trade_date/start_date/end_date）。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from routes.param_desc import (
    DESC_END_DATE,
    DESC_HK_CODE,
    DESC_LIMIT,
    DESC_START_DATE,
    DESC_TRADE_DATE,
)
import clients.tushare_client_pool as _pool
from routes.tushare.routes_util import call as _wrap, df_to_records as _df_to_records, err as _err

router = APIRouter(prefix="/api/v1/tushare/flow", tags=["tushare-flow"])

def _need_one(*vals):
    return any(vals)

def _query_block_trade_local(
    *,
    ts_code: Optional[str] = None,
    trade_date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int = 500,
):
    """读取大宗交易本地镜像；镜像不可用时由路由回退 Tushare。"""
    from crawl.crawl_block_trade import query_block_trade_local

    return query_block_trade_local(
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
    )

def _persist_block_trade_local(rows: list[dict]) -> int:
    """尽力把回退得到的上游记录补入大宗交易镜像。"""
    from crawl.crawl_block_trade import persist_block_trade_items

    return persist_block_trade_items(rows)

def _block_trade_local_response(
    *,
    ts_code: Optional[str] = None,
    trade_date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    limit: int,
):
    try:
        rows = _query_block_trade_local(
            ts_code=ts_code,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
        )
    except Exception:
        return None
    if rows:
        return {"count": len(rows), "items": rows[:limit], "source": "local"}
    return None

# ---------------------------------------------------------------------------
# flow-trade skill: 大宗 / 龙虎榜 / 游资
# ---------------------------------------------------------------------------

@router.get("/block-trade")
def flow_block_trade(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """A 股大宗交易（block_trade）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    local = _block_trade_local_response(
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
    )
    if local is not None:
        return local
    try:
        df = _wrap(
            "block_trade",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    all_rows = _df_to_records(df)
    try:
        _persist_block_trade_local(all_rows)
    except Exception:
        pass
    rows = all_rows[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/top-list")
def flow_top_list(
    trade_date: str = Query(..., description="交易日 YYYYMMDD（必填）"),
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol"),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """龙虎榜每日统计（top_list）。"""
    try:
        df = _wrap("top_list", trade_date=trade_date, ts_code=ts_code)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/top-inst")
def flow_top_inst(
    trade_date: str = Query(..., description="交易日 YYYYMMDD（必填）"),
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol"),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """龙虎榜机构席位明细（top_inst）。"""
    try:
        df = _wrap("top_inst", trade_date=trade_date, ts_code=ts_code)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/hm-detail")
def flow_hm_detail(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / hm_name / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    hm_name: Optional[str] = Query(None, description="游资名称"),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """游资交易明细（hm_detail）。"""
    if not _need_one(ts_code, trade_date, hm_name, start_date, end_date):
        return _err(
            "ts_code / trade_date / hm_name / start_date / end_date "
            "至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "hm_detail",
            ts_code=ts_code, trade_date=trade_date, hm_name=hm_name,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# flow-margin skill: 融资融券 + 转融资
# ---------------------------------------------------------------------------

@router.get("/margin")
def flow_margin(
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    exchange_id: Optional[str] = Query(
        None,
        description="SSE 上交所 / SZSE 深交所 / BSE 北交所",
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """融资融券交易汇总（margin，按交易所）。"""
    if not _need_one(trade_date, start_date, end_date):
        return _err(
            "trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "margin",
            trade_date=trade_date, start_date=start_date, end_date=end_date,
            exchange_id=exchange_id,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/margin-detail")
def flow_margin_detail(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """融资融券交易明细（margin_detail，按个股）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "margin_detail",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/margin-secs")
def flow_margin_secs(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / exchange / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    exchange: Optional[str] = Query(
        None,
        description="SSE / SZSE / BSE",
    ),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """融资融券标的列表（margin_secs，盘前更新）。"""
    if not _need_one(ts_code, trade_date, exchange, start_date, end_date):
        return _err(
            "ts_code / trade_date / exchange / start_date / end_date "
            "至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "margin_secs",
            ts_code=ts_code, trade_date=trade_date, exchange=exchange,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/slb")
def flow_slb(
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """转融资交易汇总（slb_len）。"""
    if not _need_one(trade_date, start_date, end_date):
        return _err(
            "trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "slb_len",
            trade_date=trade_date, start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# flow-hsgt skill: 沪深港通 + 中央结算
# ---------------------------------------------------------------------------

@router.get("/hsgt/list")
def flow_hsgt_list(
    type: str = Query(
        ...,
        description=(
            "必填。SH=沪股通 / SZ=深股通 / HK=港股通（大小写不敏感）。"
            "注意：Tushare 服务端不严格过滤，结果集每条记录的 `type` 字段"
            "（HK_SH / SH_HK / SZ_HK / HK_SZ）才是真正的方向。"
        ),
    ),
    ts_code: Optional[str] = Query(None, description="A股或港股TS代码（如 000001.SZ / 00700.HK）；注意参数名是 ts_code，不是 symbol"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """沪深港通股票列表（stock_hsgt）。type 必填。

    历史 bug（fixed 2026-06-06）：本路由把 type=... 透传到 Tushare，但
    stock_hsgt 实际参数名是 hs_type，导致 Tushare 静默返回空 DataFrame
    （不报错，因为接口能调通），用户看到的是 count=0 误判为"没数据"。
    本版本把 caller 端口 `type=` 不变（向后兼容），内部翻译为 `hs_type=`，
    并把大小写统一为大写以匹配 Tushare 期待的 SH/SZ/HK。

    Tushare 接口语义：hs_type 在服务端**不做严格过滤**（SH/SZ/HK 实测返回
    完全相同的混合数据）。每条结果的 `type` 字段才标识方向：
    HK_SH=北向沪股通 / SH_HK=南向（沪市港股通） / SZ_HK=南向（深市港股通） /
    HK_SZ=北向深股通。caller 如需严格过滤，应在拿到 items 后按 type 字段筛。
    """
    hs_type = (type or "").strip().upper()
    if hs_type not in ("SH", "SZ", "HK"):
        return _err(f"type 必须是 SH/SZ/HK（不分大小写），收到 {type!r}", status=400)
    try:
        df = _wrap(
            "stock_hsgt",
            hs_type=hs_type, ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/hsgt/top10")
def flow_hsgt_top10(
    ts_code: Optional[str] = Query(None, description="A股TS代码（如 000001.SZ）；注意参数名是 ts_code，不是 symbol；ts_code 与 trade_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    market_type: Optional[str] = Query(
        None,
        description="1 沪市 / 3 深市",
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """沪深股通十大成交股（hsgt_top10）。ts_code 与 trade_date 二选一。"""
    if not ts_code and not trade_date:
        return _err("ts_code 与 trade_date 至少提供一个", status=400)
    try:
        df = _wrap(
            "hsgt_top10",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            market_type=market_type,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/hsgt/hold")
def flow_hsgt_hold(
    ts_code: Optional[str] = Query(None, description="A股或港股TS代码（如 000001.SZ / 00700.HK）；注意参数名是 ts_code，不是 symbol；ts_code / trade_date / start_date / end_date / code 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    code: Optional[str] = Query(None, description="交易所代码"),
    exchange: Optional[str] = Query(
        None,
        description="SH 沪股通(北向) / SZ 深股通(北向) / HK 港股通(南向持股)",
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """沪深股通持股明细（hk_hold）。也可查南向（HK 港股通持股）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date, code):
        return _err(
            "ts_code / trade_date / start_date / end_date / code 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "hk_hold",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            code=code, exchange=exchange,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/ccass/detail")
def flow_ccass_detail(
    ts_code: Optional[str] = Query(None, description="港股TS代码（如 00700.HK）；注意参数名是 ts_code；ts_code / hk_code / trade_date / start_date / end_date 至少提供一个"),
    hk_code: Optional[str] = Query(None, description="港交所代码"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """中央结算系统（CCASS）持股明细（ccass_hold_detail）。"""
    if not _need_one(ts_code, hk_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / hk_code / trade_date / start_date / end_date "
            "至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "ccass_hold_detail",
            ts_code=ts_code, hk_code=hk_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/ccass/stat")
def flow_ccass_stat(
    ts_code: Optional[str] = Query(None, description="港股TS代码（如 00700.HK）；注意参数名是 ts_code；ts_code / hk_code / trade_date / start_date / end_date 至少提供一个"),
    hk_code: Optional[str] = Query(None, description=DESC_HK_CODE),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """中央结算系统持股统计（ccass_hold）。"""
    if not _need_one(ts_code, hk_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / hk_code / trade_date / start_date / end_date "
            "至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "ccass_hold",
            ts_code=ts_code, hk_code=hk_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
