# -*- coding: utf-8 -*-
"""产品主档只读 API。

``GET /api/v1/instruments`` 列表，``GET /api/v1/instruments/{market}/{code}`` 详情。
鉴权走 fin-data 全局中间件（``/api/`` + #31 本机旁路），本路由不再加一套。

数据源是 ``core_instruments``。卫星属性来自代码对齐的 LEFT JOIN，没有则字段为空。
默认排除 ``governance_flag='quarantine'``；要只看 active 或把隔离行算进来，必须显式传参。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Path, Query
from fastapi.responses import JSONResponse

from core._error_utils import safe_error
from core.db_connection import DatabaseUnavailableError, get_connection
from core.instrument_api import (
    DEFAULT_LIMIT,
    DETAIL_MARKETS,
    GOVERNANCE_FLAGS,
    INSTRUMENT_TYPES,
    LIST_STATUSES,
    MAX_LIMIT,
    InstrumentQueryError,
    get_instrument,
    list_instruments,
)

router = APIRouter(prefix="/api/v1/instruments", tags=["instruments"])


def _query_error(exc: InstrumentQueryError) -> JSONResponse:
    body: dict[str, object] = {"error": str(exc)}
    if exc.supported:
        body["supported"] = list(exc.supported)
    return JSONResponse(status_code=400, content=body)


def _run(fn):
    conn = None
    try:
        conn = get_connection()
        return fn(conn)
    except InstrumentQueryError as exc:
        return _query_error(exc)
    except DatabaseUnavailableError as exc:
        return safe_error("database_unavailable", exc, status=503)
    except Exception as exc:  # noqa: BLE001 - 不把 SQL 回给调用方
        return safe_error("instrument_query_failed", exc, status=500)
    finally:
        if conn is not None:
            conn.close()


@router.get("")
def list_instrument_master(
    market: Optional[str] = Query(
        None,
        description="市场过滤。A/CN 表示沪深京；也可传 SH/SZ/BJ/HK/US/SI",
    ),
    instrument_type: Optional[str] = Query(
        None,
        description="粗类：equity / etf / index / other。不传则不按类型收窄",
    ),
    governance_flag: Optional[str] = Query(
        None,
        description="active / unclassified / quarantine。显式传入时覆盖默认排除规则",
    ),
    list_status: Optional[str] = Query(
        None,
        description="L 上市 / D 退市 / P 暂停。不传则不按上市状态收窄",
    ),
    include_quarantine: bool = Query(
        False,
        description="为 true 时默认列表不再排除 quarantine。与 active_only 互斥",
    ),
    active_only: bool = Query(
        False,
        description="只返回 governance_flag=active。默认关闭，避免美股 unclassified 被掏空",
    ),
    code: Optional[str] = Query(None, description="精确代码。港股数字代码会补齐 5 位"),
    symbol: Optional[str] = Query(None, description="精确归一码，如 600000.SH / AAPL.US"),
    name: Optional[str] = Query(
        None,
        description="名称或英文名包含匹配。只过滤已入库名称，不用名称推断类型",
    ),
    limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT, description="分页大小"),
    offset: int = Query(0, ge=0, description="分页偏移，从 0 开始"),
):
    def query(conn):
        return list_instruments(
            conn,
            market=market,
            instrument_type=instrument_type,
            governance_flag=governance_flag,
            list_status=list_status,
            include_quarantine=include_quarantine,
            active_only=active_only,
            code=code,
            symbol=symbol,
            name=name,
            limit=limit,
            offset=offset,
        )

    return _run(query)


@router.get("/{market}/{code}")
def get_instrument_master(
    market: str = Path(..., description="具体市场：" + "/".join(DETAIL_MARKETS)),
    code: str = Path(..., description="代码。港股数字会补齐到 5 位；美股不区分大小写"),
):
    """详情包含 quarantine。列表默认排除，点名查看不排除。"""

    def query(conn):
        item = get_instrument(conn, market, code)
        if item is None:
            return JSONResponse(status_code=404, content={"error": "not_found"})
        return {"source": "core_instruments", "item": item}

    return _run(query)


__all__ = [
    "GOVERNANCE_FLAGS",
    "INSTRUMENT_TYPES",
    "LIST_STATUSES",
    "router",
]
