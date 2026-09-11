"""/api/v1/composite/silver-factors — 银因子日频读数（读时现算，不落表）。"""

from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from silver_factors.factor_core import (
    FACTOR_KEYS,
    FACTOR_META,
    METHOD,
    TICKER,
    build_read_guide,
    compute_silver_etf_flow,
    flow_frame_from_rows,
    rows_as_of,
    to_iso,
)

router = APIRouter()
log = logging.getLogger("fin-data.silver-factors")

_DATE_RE = re.compile(r"^\d{8}$")
SOURCE = "db:global_metal_etp_flow+global_metal_etp_holdings"


def _payload(rows: list[dict[str, Any]], as_of: str) -> dict[str, Any]:
    items = []
    for row in rows:
        key = row.get("factor_key")
        items.append(
            {
                "key": key,
                "name": FACTOR_META.get(key, key),
                "value": row.get("value"),
                "percentile": row.get("percentile"),
                "state": row.get("state"),
                "note": row.get("note"),
                "as_of": row.get("date") or as_of,
                **build_read_guide(key, row),
            }
        )
    items.sort(
        key=lambda item: (
            FACTOR_KEYS.index(item["key"]) if item["key"] in FACTOR_KEYS else 99
        )
    )
    return {
        "success": True,
        "as_of": as_of,
        "source": SOURCE,
        "count": len(items),
        "items": items,
    }


def _query_slv_flow(as_of: str | None) -> list[dict[str, Any]]:
    from .metals_common import query

    date_sql = " AND as_of<=%s" if as_of else ""
    params: tuple = (TICKER, METHOD) + ((as_of,) if as_of else ())
    return query(
        "SELECT ticker,as_of,method,flow_usd,delta_tons "
        "FROM global_metal_etp_flow "
        f"WHERE ticker=%s AND method=%s{date_sql} ORDER BY as_of",
        params,
    )


def _tons_available(as_of: str | None) -> bool:
    """与 v1 报告一致：tonnage_price_proxy 的 delta_tons 有效行不足则视为缺腿。"""
    from .metals_common import query

    date_sql = " AND as_of<=%s" if as_of else ""
    params: tuple = (TICKER,) + ((as_of,) if as_of else ())
    rows = query(
        "SELECT SUM(delta_tons IS NOT NULL) AS n_delta "
        "FROM global_metal_etp_flow "
        "WHERE ticker=%s AND method='tonnage_price_proxy'" + date_sql,
        params,
    )
    if not rows:
        return False
    count = rows[0].get("n_delta")
    try:
        return int(count or 0) >= 20
    except (TypeError, ValueError):
        return False


def collect_silver_factors(
    as_of: str | None,
    factor_key: str | None = None,
    *,
    flow_rows: list[dict[str, Any]] | None = None,
    tons_available: bool | None = None,
) -> list[dict[str, Any]]:
    rows = flow_rows if flow_rows is not None else _query_slv_flow(as_of)
    tons = (
        tons_available
        if tons_available is not None
        else (_tons_available(as_of) if flow_rows is None else False)
    )
    history = compute_silver_etf_flow(flow_frame_from_rows(rows), tons_available=tons)
    return rows_as_of(history, as_of, factor_key)


@router.get("/silver-factors")
async def silver_factors(
    date: str | None = Query(None, description="交易日 YYYYMMDD；默认最新有数据日"),
    factor: str | None = Query(None, description="因子 key，如 silver_etf_flow"),
):
    """银因子第一期：SLV 5 日累计流量（份额×NAV，T-1）。读时现算。"""
    if date and not _DATE_RE.fullmatch(date):
        return JSONResponse(
            status_code=400,
            content={"error": "bad_date", "detail": "date 必须是 YYYYMMDD"},
        )
    if factor and factor not in FACTOR_META:
        return JSONResponse(
            status_code=400,
            content={
                "error": "bad_factor",
                "detail": f"factor 必须是 {', '.join(FACTOR_KEYS)} 之一",
            },
        )
    as_of = None
    if date:
        as_of = f"{date[:4]}-{date[4:6]}-{date[6:8]}"
    try:
        rows = collect_silver_factors(as_of, factor)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "silver-factors read failed date=%s factor=%s err=%s", date, factor, exc
        )
        return JSONResponse(
            status_code=200,
            content={
                "success": False,
                "degraded": True,
                "error": "db_error",
                "detail": "读取 SLV 流量失败",
                "as_of": as_of,
                "source": SOURCE,
                "count": 0,
                "items": [],
            },
        )
    if not rows:
        return JSONResponse(
            status_code=404,
            content={
                "success": False,
                "error": "not_found",
                "detail": "无该日因子数据" if date else "SLV 流量无数据",
                "date": date,
                "factor": factor,
            },
        )
    return _payload(rows, rows[0].get("date") or as_of or to_iso(as_of) or "")
