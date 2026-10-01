# -*- coding: utf-8 -*-
"""
Tushare 港股 + 港股通 API 路由：/api/v1/tushare/hk/...

14 个端点 / 4 个 skill 分组（B4）：

| 路由                              | tushare api          | 描述                              |
|-----------------------------------|----------------------|-----------------------------------|
| GET  /hk/basic                    | hk_basic             | 港股基础信息                      |
| GET  /hk/trade-cal                | hk_tradecal          | 港股交易日历                      |
| GET  /hk/quote/daily              | hk_daily             | 港股日线（不复权）                |
| GET  /hk/quote/daily-adj          | hk_daily_adj         | 港股复权日线                      |
| GET  /hk/quote/adj-factor         | hk_adjfactor         | 港股复权因子                      |
| GET  /hk/quote/mins               | hk_mins              | 港股分钟（ts_code + freq 必填）  |
| GET  /hk/quote/realtime           | rt_hk_k              | 港股实时日 K（ts_code 必填）     |
| GET  /hk/fina/indicator           | hk_fina_indicator    | 港股财务指标（ts_code 必填）     |
| GET  /hk/fina/income              | hk_income            | 港股利润表（ts_code 必填）        |
| GET  /hk/fina/balancesheet        | hk_balancesheet      | 港股资产负债表（ts_code 必填）    |
| GET  /hk/fina/cashflow            | hk_cashflow          | 港股现金流量表（ts_code 必填）    |
| GET  /hk/ggt/top10                | ggt_top10            | 港股通十大成交股                  |
| GET  /hk/ggt/daily                | ggt_daily            | 港股通每日成交                    |
| GET  /hk/ggt/monthly              | ggt_monthly          | 港股通每月成交（month=YYYYMM）   |

注意点：
* ``hk_fina_indicator`` 的 ``report_type`` 是 Q1/Q2/Q3/Q4（与 A 股 income 的数字含义不同）。
* ``hk_mins`` 的日期是带时间的 datetime 字符串："2026-04-30 09:00:00"。
* ``hk_adjfactor``（不是 ``hk_factor`` 也不是 ``fund_adj``）。
* ``ggt_monthly`` 用 ``month`` / ``start_month`` / ``end_month``（YYYYMM），与其他接口的 trade_date 系列不同。
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from routes.param_desc import (
    DESC_END_DATE,
    DESC_FIELDS,
    DESC_LIMIT,
    DESC_PERIOD,
    DESC_START_DATE,
    DESC_TRADE_DATE,
)
import clients.tushare_client_pool as _pool
from core.db import get_connection
from core.dossier_identity import enrich_items_response
from routes.tushare.routes_util import (
    call as _wrap,
)
from routes.tushare.routes_util import (
    df_to_records as _df_to_records,
)
from routes.tushare.routes_util import (
    err as _err,
)

router = APIRouter(prefix="/api/v1/tushare/hk", tags=["tushare-hk"])

_LOCAL_HK_BASIC_COLUMNS = (
    "ts_code", "name", "enname", "list_date", "delist_date", "list_status",
    "list_board", "market",
)

def _local_hk_fields(fields: str | None) -> list[str] | None:
    if not fields:
        return list(_LOCAL_HK_BASIC_COLUMNS)
    requested = [field.strip() for field in fields.split(",") if field.strip()]
    if not requested or any(field not in _LOCAL_HK_BASIC_COLUMNS for field in requested):
        return None
    return requested

def _local_hk_list_status(list_status: str | None) -> str:
    """Match Tushare hk_basic: omitted or blank list_status means listed (L)."""
    status = (list_status or "").strip()
    return status or "L"


def _local_hk_basic(
    ts_code: str | None,
    list_status: str | None,
    fields: str | None,
    limit: int,
) -> list[dict] | None:
    """Read local hk_basic; None means the local table cannot serve the query.

    An empty list means the table was readable but the filter matched nothing.
    Callers must treat that as a miss and fall through to Tushare.
    """
    if ts_code and "," in ts_code:
        return None
    selected = _local_hk_fields(fields)
    if selected is None:
        return None
    where: list[str] = []
    params: list[object] = []
    if ts_code:
        where.append("ts_code = %s")
        params.append(ts_code)
    where.append("list_status = %s")
    params.append(_local_hk_list_status(list_status))
    where_sql = " AND ".join(where)
    sql = (
        f"SELECT {', '.join(selected)} FROM hk_basic WHERE {where_sql} "
        "ORDER BY ts_code LIMIT %s"
    )
    conn = None
    try:
        conn = get_connection()
        rows = conn.execute(sql, params + [limit]).fetchall()
        return _df_to_records([dict(row) for row in rows])
    except Exception:  # noqa: BLE001 - missing mirror table must fall through
        return None
    finally:
        if conn is not None:
            conn.close()

# ---------------------------------------------------------------------------
# hk-basic skill: 基础信息 + 交易日历
# ---------------------------------------------------------------------------

@router.get("/basic")
def hk_basic(
    ts_code: Optional[str] = Query(None, description="TS 代码 e.g. 00700.HK"),
    list_status: Optional[str] = Query(None, description="L 上市 / D 退市 / P 暂停（默认 L）"),
    fields: Optional[str] = Query(None, description=DESC_FIELDS),
    limit: int = Query(500, ge=1, le=15000, description=DESC_LIMIT),
):
    """港股基础信息（hk_basic）。

    未传或空白 ``list_status`` 时，本地镜像按 ``L`` 过滤，与 Tushare 省略该参数
    只返回上市一致。显式 ``L`` / ``D`` / ``P`` 按传入值过滤。过滤后没有行
    （表在，但没有该状态）不是命中，继续回退 Tushare，避免空本地挡住在线。
    """
    local_rows = _local_hk_basic(ts_code, list_status, fields, limit)
    # [] 与 None 都回退：缺表、字段超出白名单，或过滤后无行，都不能当成 source=local。
    if local_rows:
        return enrich_items_response(
            {"count": len(local_rows), "items": local_rows, "source": "local"}
        )
    # 空白状态不原样传给上游，避免把 " " 当成字面过滤；省略后由 Tushare 默认 L。
    upstream_status = (list_status or "").strip() or None
    try:
        df = _wrap(
            "hk_basic",
            ts_code=ts_code, list_status=upstream_status, fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return enrich_items_response({"count": len(rows), "items": rows})

@router.get("/trade-cal")
def hk_tradecal(
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    is_open: Optional[str] = Query(None, description="'0' 休市 / '1' 交易"),
    limit: int = Query(2000, ge=1, le=20000, description=DESC_LIMIT),
):
    """港股交易日历（hk_tradecal）。"""
    try:
        df = _wrap(
            "hk_tradecal",
            start_date=start_date, end_date=end_date, is_open=is_open,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# hk-quote skill: 日线 / 复权 / 因子 / 分钟 / 实时
# ---------------------------------------------------------------------------

def _need_one(*vals):
    return any(vals)

def _query_hsgt_local(
    record_type: str,
    *,
    ts_code: Optional[str] = None,
    trade_date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    market_type: Optional[str] = None,
    limit: int = 500,
):
    """读取南向资金本地镜像；镜像不可用时由路由回退 Tushare。"""
    from crawl.crawl_hsgt import query_hsgt_local

    return query_hsgt_local(
        record_type,
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        market_type=market_type,
        limit=limit,
    )

def _persist_hsgt_local(record_type: str, rows: list[dict]) -> int:
    """尽力把回退得到的上游记录补入南向镜像。"""
    from crawl.crawl_hsgt import persist_hsgt_items

    return persist_hsgt_items(record_type, rows)

def _hsgt_local_response(
    record_type: str,
    *,
    ts_code: Optional[str] = None,
    trade_date: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    market_type: Optional[str] = None,
    limit: int,
):
    try:
        rows = _query_hsgt_local(
            record_type,
            ts_code=ts_code,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            market_type=market_type,
            limit=limit,
        )
    except Exception:
        return None
    if rows:
        return {"count": len(rows), "items": rows[:limit], "source": "local"}
    return None

@router.get("/quote/daily")
def hk_quote_daily(
    ts_code: Optional[str] = Query(None, description="港股TS代码（如 00700.HK）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """港股日线（hk_daily，不复权）。

    本端点接入 data_mirror 读穿透：Tushare hk_daily 接口 1 次/分钟硬限频，
    单 ts_code + (start/end_date 或 limit) 模式优先查本地镜像 mirror_hk_daily，
    缺失部分自动补齐并落库。命中本地时 0 上游调用，彻底规避限频。
    """
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )

    from data_mirror import MIRROR_ENABLED, get_or_fetch
    if (MIRROR_ENABLED and ts_code and "," not in ts_code
            and trade_date is None):
        try:
            rows = get_or_fetch("hk_daily", ts_code,
                                start_date=start_date,
                                end_date=end_date,
                                limit=limit,
                                path="routes.hk.quote.daily")
            return {"count": len(rows), "items": rows, "_mirror": "hk_daily"}
        except Exception:
            pass

    try:
        df = _wrap(
            "hk_daily",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/daily-adj")
def hk_quote_daily_adj(
    ts_code: Optional[str] = Query(None, description="港股TS代码（如 00700.HK）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """港股复权日线（hk_daily_adj）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "hk_daily_adj",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/adj-factor")
def hk_quote_adj_factor(
    ts_code: Optional[str] = Query(None, description="港股TS代码（如 00700.HK）；注意参数名是 ts_code；ts_code / trade_date / start_date / end_date 至少提供一个"),
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """港股复权因子（hk_adjfactor）。"""
    if not _need_one(ts_code, trade_date, start_date, end_date):
        return _err(
            "ts_code / trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    try:
        df = _wrap(
            "hk_adjfactor",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/mins")
def hk_quote_mins(
    ts_code: str = Query(..., description="股票代码 e.g. 00001.HK（必填）"),
    freq: str = Query(
        ...,
        description="分钟频度（必填）：1min / 5min / 15min / 30min / 60min",
    ),
    start_date: Optional[str] = Query(
        None,
        description='datetime 格式 "2026-04-30 09:00:00"',
    ),
    end_date: Optional[str] = Query(
        None,
        description='datetime 格式 "2026-04-30 19:00:00"',
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """港股分钟行情（hk_mins）。日期格式带空格 + 冒号。"""
    try:
        df = _wrap(
            "hk_mins",
            ts_code=ts_code, freq=freq,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/quote/realtime")
def hk_quote_realtime(
    ts_code: str = Query(
        ...,
        description="支持通配符，e.g. 00001.HK / 02*.HK（必填）",
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """港股实时日 K（rt_hk_k）。"""
    try:
        df = _wrap("rt_hk_k", ts_code=ts_code)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# hk-fina skill: 财务四件套（指标 + 三表）
# ---------------------------------------------------------------------------

@router.get("/fina/indicator")
def hk_fina_indicator(
    ts_code: str = Query(..., description="股票代码（必填）"),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    report_type: Optional[str] = Query(
        None,
        description="Q1 一季报 / Q2 半年报 / Q3 三季报 / Q4 年报（与 A 股不同）",
    ),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """港股财务指标（hk_fina_indicator）。

    本端点接入 data_mirror 读穿透：单 ts_code + 无 period/report_type 时优先查
    mirror_hk_fina_indicator（精简 16 字段，end_date 主键）。
    """
    from data_mirror import MIRROR_ENABLED, get_or_fetch
    if (MIRROR_ENABLED and ts_code and "," not in ts_code
            and not period and not report_type):
        try:
            rows = get_or_fetch("hk_fina_indicator", ts_code,
                                start_date=start_date,
                                end_date=end_date,
                                limit=limit,
                                path="routes.hk.fina.indicator")
            return {"count": len(rows), "items": rows, "_mirror": "hk_fina_indicator"}
        except Exception:
            pass

    try:
        df = _wrap(
            "hk_fina_indicator",
            ts_code=ts_code, period=period, report_type=report_type,
            start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

def _hk_fina_statement(api_name: str, **kwargs):
    try:
        df = _wrap(api_name, **kwargs)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    return df

@router.get("/fina/income")
def hk_income(
    ts_code: str = Query(..., description="股票代码（必填）"),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    ind_name: Optional[str] = Query(
        None,
        description='港股财报独有：按指标名筛选 e.g. "营业额"',
    ),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """港股利润表（hk_income）。"""
    df = _hk_fina_statement(
        "hk_income",
        ts_code=ts_code, period=period, ind_name=ind_name,
        start_date=start_date, end_date=end_date,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/fina/balancesheet")
def hk_balancesheet(
    ts_code: str = Query(..., description="股票代码（必填）"),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    ind_name: Optional[str] = Query(
        None,
        description='港股财报独有：按指标名筛选 e.g. "应收帐款"',
    ),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """港股资产负债表（hk_balancesheet）。"""
    df = _hk_fina_statement(
        "hk_balancesheet",
        ts_code=ts_code, period=period, ind_name=ind_name,
        start_date=start_date, end_date=end_date,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/fina/cashflow")
def hk_cashflow(
    ts_code: str = Query(..., description="股票代码（必填）"),
    period: Optional[str] = Query(None, description=DESC_PERIOD),
    ind_name: Optional[str] = Query(
        None,
        description='港股财报独有：按指标名筛选 e.g. "新增贷款"',
    ),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """港股现金流量表（hk_cashflow）。"""
    df = _hk_fina_statement(
        "hk_cashflow",
        ts_code=ts_code, period=period, ind_name=ind_name,
        start_date=start_date, end_date=end_date,
    )
    if hasattr(df, "status_code"):
        return df
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# hk-ggt skill: 港股通（南向）
# ---------------------------------------------------------------------------

@router.get("/ggt/top10")
def hk_ggt_top10(
    ts_code: Optional[str] = Query(
        None,
        description=(
            "港股TS代码（如 00700.HK）；注意参数名是 ts_code；"
            "ts_code / trade_date 至少传一个"
        ),
    ),
    trade_date: Optional[str] = Query(
        None,
        description=f"{DESC_TRADE_DATE}；ts_code / trade_date 至少传一个",
    ),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    market_type: Optional[str] = Query(
        None,
        description="2 港股通(沪) / 4 港股通(深)",
    ),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """港股通十大成交股（ggt_top10）。ts_code / trade_date 至少传一个。"""
    if not ts_code and not trade_date:
        return _err("ts_code 与 trade_date 至少提供一个", status=400)
    local = _hsgt_local_response(
        "top10",
        ts_code=ts_code,
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        market_type=market_type,
        limit=limit,
    )
    if local is not None:
        return local
    try:
        df = _wrap(
            "ggt_top10",
            ts_code=ts_code, trade_date=trade_date,
            start_date=start_date, end_date=end_date,
            market_type=market_type,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    all_rows = _df_to_records(df)
    try:
        _persist_hsgt_local("top10", all_rows)
    except Exception:
        pass
    rows = all_rows[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/ggt/daily")
def hk_ggt_daily(
    trade_date: Optional[str] = Query(None, description=DESC_TRADE_DATE),
    start_date: Optional[str] = Query(None, description=DESC_START_DATE),
    end_date: Optional[str] = Query(None, description=DESC_END_DATE),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """港股通每日成交统计（ggt_daily）。"""
    if not _need_one(trade_date, start_date, end_date):
        return _err(
            "trade_date / start_date / end_date 至少提供一个",
            status=400,
        )
    local = _hsgt_local_response(
        "daily",
        trade_date=trade_date,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
    )
    if local is not None:
        return local
    try:
        df = _wrap(
            "ggt_daily",
            trade_date=trade_date, start_date=start_date, end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    all_rows = _df_to_records(df)
    try:
        _persist_hsgt_local("daily", all_rows)
    except Exception:
        pass
    rows = all_rows[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/ggt/monthly")
def hk_ggt_monthly(
    month: Optional[str] = Query(None, description="单月 YYYYMM，支持多个用逗号"),
    start_month: Optional[str] = Query(None, description="开始月度 YYYYMM"),
    end_month: Optional[str] = Query(None, description="结束月度 YYYYMM"),
    limit: int = Query(500, ge=1, le=6000, description=DESC_LIMIT),
):
    """港股通每月成交统计（ggt_monthly）。**注意参数是 month 不是 trade_date**。"""
    if not _need_one(month, start_month, end_month):
        return _err(
            "month / start_month / end_month 至少提供一个（YYYYMM 格式）",
            status=400,
        )
    try:
        df = _wrap(
            "ggt_monthly",
            month=month, start_month=start_month, end_month=end_month,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}
