# -*- coding: utf-8 -*-
"""
Tushare ETF API 路由：/api/v1/tushare/etf/...

7 个端点对应 Tushare 文档的 7 个 ETF 接口（部分子项实际名与 Tushare
的"基金家族 / 股票家族"接口共用，路由层做了语义映射）：

| 路由                        | tushare api      | doc_id | 描述                                |
|-----------------------------|------------------|--------|-------------------------------------|
| GET  /etf/basic             | etf_basic        | 385    | ETF 基础信息                        |
| GET  /etf/index             | etf_index        | 386    | ETF 跟踪基准指数列表                |
| GET  /etf/share-size        | etf_share_size   | 408    | ETF 每日份额 + 规模                 |
| GET  /etf/daily             | fund_daily       | 127    | ETF 日线行情（与开放式基金共用 API）|
| GET  /etf/min               | stk_mins         | 387    | ETF 分钟行情（与个股共用 API）      |
| GET  /etf/adj               | fund_adj         | 199    | ETF 复权因子（基金家族共用 API）    |
| GET  /etf/realtime          | rt_etf_k         | 400    | ETF 实时日 K（需单独权限）          |

设计：
* 全部走 :mod:`tushare_client_pool`：缓存 + 限速 + 错误归一。
* DataFrame → list-of-dict 由 :func:`_df_to_records` 统一处理（NaN→None）。
* 上游不可用一律 503 + ``{"error": "<reason>"}``，与 fin-data 既有路由一致，
  禁止编造数据。
* basic / daily 优先读取本地镜像表；未命中时保持原实时透传 + TTL 缓存。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Query

from routes.param_desc import DESC_LIMIT
import clients.tushare_client_pool as _pool
from core.db import get_connection
from routes.tushare.routes_util import (
    call as _wrap,
)
from routes.tushare.routes_util import (
    df_to_records as _df_to_records,
)
from routes.tushare.routes_util import (
    err as _err,
)

router = APIRouter(prefix="/api/v1/tushare/etf", tags=["tushare-etf"])

_LOCAL_ETF_BASIC_COLUMNS = (
    "ts_code", "name", "track_index", "fund_type", "list_date",
    "delist_date", "unit", "status",
)
_LOCAL_ETF_DAILY_COLUMNS = (
    "ts_code", "trade_date", "open", "high", "low", "close", "pre_close",
    "change", "pct_chg", "vol", "amount",
)

def _local_fields(fields: str | None, available: tuple[str, ...]) -> list[str] | None:
    if not fields:
        return list(available)
    requested = [field.strip() for field in fields.split(",") if field.strip()]
    if not requested or any(field not in available for field in requested):
        return None
    return requested

def _local_etf_basic(
    ts_code: str | None,
    list_status: str | None,
    fields: str | None,
    *,
    index_code: str | None = None,
    exchange: str | None = None,
    mgr: str | None = None,
    limit: int = 500,
) -> list[dict] | None:
    """Read the local basic table; return None when the query is unsupported."""
    if index_code or exchange or mgr or (ts_code and "," in ts_code):
        return None
    selected = _local_fields(fields, _LOCAL_ETF_BASIC_COLUMNS)
    if selected is None:
        return None

    where: list[str] = []
    params: list[object] = []
    if ts_code:
        where.append("ts_code = %s")
        params.append(ts_code)
    if list_status:
        where.append("status = %s")
        params.append(list_status)
    where_sql = " AND ".join(where) if where else "1=1"
    sql = (
        f"SELECT {', '.join(selected)} FROM etf_basic WHERE {where_sql} "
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

def _query_etf_daily_mirror(
    ts_code: str | None,
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    selected: list[str],
    limit: int,
) -> list[dict] | None:
    """Read the legacy ``etf_daily`` table via the route-level connection.

    ``read_local_rows`` uses ``core.db_connection.get_connection`` (and may
    target canonical tables). Tests and some runtimes patch *this* module's
    ``get_connection``; a miss/error on the unified reader must still honor
    the local mirror before falling through to Tushare.
    """
    where: list[str] = []
    params: list[object] = []
    if ts_code:
        where.append("ts_code = %s")
        params.append(ts_code)
    if trade_date:
        where.append("trade_date = %s")
        params.append(trade_date)
    if start_date:
        where.append("trade_date >= %s")
        params.append(start_date)
    if end_date:
        where.append("trade_date <= %s")
        params.append(end_date)
    where_sql = " AND ".join(where) if where else "1=1"
    sql = (
        f"SELECT {', '.join(selected)} FROM etf_daily WHERE {where_sql} "
        "ORDER BY trade_date DESC, ts_code LIMIT %s"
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

def _local_etf_daily(
    ts_code: str | None,
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
    fields: str | None,
    limit: int,
) -> list[dict] | None:
    """Read local ETF daily data for one code or a date-constrained universe."""
    if ts_code and "," in ts_code:
        return None
    selected = _local_fields(fields, _LOCAL_ETF_DAILY_COLUMNS)
    if selected is None:
        return None

    rows: list[dict] | None = None
    try:
        from data_mirror._read_source import read_local_rows

        rows = read_local_rows(
            "etf_daily",
            path="routes.tushare.etf.daily",
            ts_code=ts_code,
            start_date=trade_date or start_date,
            end_date=trade_date or end_date,
            limit=limit,
            descending=True,
        )
    except Exception:  # noqa: BLE001 - missing table / wrong connection
        rows = None
    if not rows:
        rows = _query_etf_daily_mirror(
            ts_code,
            trade_date,
            start_date,
            end_date,
            selected,
            limit,
        )
    if not rows:
        return rows
    if selected == list(_LOCAL_ETF_DAILY_COLUMNS):
        return rows
    return [{field: row.get(field) for field in selected} for row in rows]

# ---------------------------------------------------------------------------
# Reference data (long TTL)
# ---------------------------------------------------------------------------

from core.dossier_identity import enrich_items_response
from core.ttl_lru import ttl_lru_cache as _ttl_lru

@_ttl_lru(ttl_seconds=3600, maxsize=2000)
def _etf_basic_cached(ts_code, index_code, list_status, exchange, mgr, fields):
    """1 小时 TTL 缓存：ETF 元信息变化极慢，dossier 高频读时不必反复打上游。"""
    df = _wrap(
        "etf_basic",
        ts_code=ts_code,
        index_code=index_code,
        list_status=list_status,
        exchange=exchange,
        mgr=mgr,
        fields=fields,
    )
    return tuple(_df_to_records(df))  # tuple 让 lru 存的是不可变

@router.get("/basic")
def etf_basic(
    ts_code: Optional[str] = Query(None, description="ETF代码，e.g. 510300.SH"),
    index_code: Optional[str] = Query(None, description="跟踪指数代码"),
    list_status: Optional[str] = Query("L", description="L上市 D退市 P待上市"),
    exchange: Optional[str] = Query(None, description="SH/SZ"),
    mgr: Optional[str] = Query(None, description="管理人简称，如 嘉实基金"),
    fields: Optional[str] = Query(None, description="逗号分隔字段，省略则返回默认字段"),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """ETF 基础信息（etf_basic）。需 8000 积分。

    内置 1 小时 TTL LRU cache：同参数复请求不打上游（dossier fund 字段直接秒回）。
    """
    local_rows = _local_etf_basic(
        ts_code,
        list_status,
        fields,
        index_code=index_code,
        exchange=exchange,
        mgr=mgr,
        limit=limit,
    )
    if local_rows:
        return enrich_items_response(
            {"count": len(local_rows), "items": local_rows, "source": "local"}
        )
    try:
        rows = list(_etf_basic_cached(ts_code, index_code, list_status,
                                       exchange, mgr, fields))[:limit]
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    return enrich_items_response(
        {"count": len(rows), "items": rows, "_cached": "etf_basic_lru1h"}
    )

@router.get("/index")
def etf_index(
    ts_code: Optional[str] = Query(None, description="指数代码"),
    pub_date: Optional[str] = Query(None, description="发布日期 YYYYMMDD"),
    base_date: Optional[str] = Query(None, description="基期 YYYYMMDD"),
    fields: Optional[str] = Query(None, description="逗号分隔字段，省略则返回默认字段"),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """ETF 跟踪基准指数列表（etf_index）。需 8000 积分。"""
    try:
        df = _wrap(
            "etf_index",
            ts_code=ts_code,
            pub_date=pub_date,
            base_date=base_date,
            fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/share-size")
def etf_share_size(
    ts_code: Optional[str] = Query(None, description="ETF代码"),
    trade_date: Optional[str] = Query(None, description="交易日 YYYYMMDD"),
    start_date: Optional[str] = Query(None, description="开始日期 YYYYMMDD"),
    end_date: Optional[str] = Query(None, description="结束日期 YYYYMMDD"),
    exchange: Optional[str] = Query(None, description="SSE/SZSE"),
    fields: Optional[str] = Query(None, description="逗号分隔字段，省略则返回默认字段"),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """ETF 每日份额与规模（etf_share_size）。需 8000 积分。19:00 后入库。"""
    try:
        df = _wrap(
            "etf_share_size",
            ts_code=ts_code,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            exchange=exchange,
            fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# Quote data
# ---------------------------------------------------------------------------

@router.get("/daily")
def etf_daily(
    ts_code: Optional[str] = Query(None, description="ETF代码"),
    trade_date: Optional[str] = Query(None, description="单日 YYYYMMDD"),
    start_date: Optional[str] = Query(None, description="开始日期 YYYYMMDD"),
    end_date: Optional[str] = Query(None, description="结束日期 YYYYMMDD"),
    fields: Optional[str] = Query(None, description="逗号分隔字段，省略则返回默认字段"),
    limit: int = Query(500, ge=1, le=2000, description=DESC_LIMIT),
):
    """ETF 日线行情（fund_daily）。需 5000 积分。"""
    if not any([ts_code, trade_date, start_date, end_date]):
        return _err("ts_code / trade_date / start_date / end_date 至少提供一个", status=422)
    local_rows = _local_etf_daily(
        ts_code,
        trade_date,
        start_date,
        end_date,
        fields,
        limit,
    )
    if local_rows:
        return {"count": len(local_rows), "items": local_rows, "source": "local"}
    try:
        df = _wrap(
            "fund_daily",
            ts_code=ts_code,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            fields=fields,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/min")
def etf_min(
    ts_code: str = Query(..., description="ETF代码，e.g. 510330.SH"),
    freq: str = Query("5min", description="1min/5min/15min/30min/60min"),
    start_date: Optional[str] = Query(None, description="YYYY-MM-DD HH:MM:SS"),
    end_date: Optional[str] = Query(None, description="YYYY-MM-DD HH:MM:SS"),
    limit: int = Query(500, ge=1, le=8000, description=DESC_LIMIT),
):
    """ETF 分钟行情（stk_mins）。"""
    if freq not in {"1min", "5min", "15min", "30min", "60min"}:
        return _err(f"invalid freq: {freq}", status=400)
    try:
        df = _wrap(
            "stk_mins",
            ts_code=ts_code,
            freq=freq,
            start_date=start_date,
            end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/adj")
def etf_adj(
    ts_code: Optional[str] = Query(None, description="ETF代码（可多只）"),
    trade_date: Optional[str] = Query(None, description="YYYYMMDD"),
    start_date: Optional[str] = Query(None, description="开始日期 YYYYMMDD"),
    end_date: Optional[str] = Query(None, description="结束日期 YYYYMMDD"),
    limit: int = Query(500, ge=1, le=2000, description=DESC_LIMIT),
):
    """ETF 复权因子（fund_adj）。需 600 积分。"""
    try:
        df = _wrap(
            "fund_adj",
            ts_code=ts_code,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
        )
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

@router.get("/realtime")
def etf_realtime(
    ts_code: str = Query(..., description="代码或通配符，如 5*.SH / 1*.SZ / 159101.SZ"),
    topic: Optional[str] = Query(None, description="上海 ETF 用 'HQ_FND_TICK'"),
    limit: int = Query(500, ge=1, le=5000, description=DESC_LIMIT),
):
    """ETF 实时日 K（rt_etf_k）。**需单独申请权限**，否则返回 503。"""
    try:
        kwargs = {"ts_code": ts_code}
        if topic:
            kwargs["topic"] = topic
        df = _pool.call("rt_etf_k", **kwargs)
    except _pool.TushareSkillUnavailable as e:
        return _err(str(e))
    rows = _df_to_records(df)[:limit]
    return {"count": len(rows), "items": rows}

# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------

@router.get("/health", deprecated=True)
def health():
    """探活：token 是否在 + stock_basic 能否回。"""
    return _pool.health()

@router.get("/cache-stats", deprecated=True)
def cache_stats():
    return _pool.cache_stats()
