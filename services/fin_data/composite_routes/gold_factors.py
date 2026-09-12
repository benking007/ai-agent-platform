"""/api/v1/composite/gold-factors — 黄金六因子日频读数。"""

from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.error_contract import value_error_response
from gold_factors.factor_core import FACTOR_KEYS, FACTOR_META, build_read_guide

router = APIRouter()
log = logging.getLogger("fin-data.gold-factors")

_DATE_RE = re.compile(r"^\d{8}$")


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
        "source": "db:gold_factor_daily",
        "count": len(items),
        "items": items,
    }


@router.get("/gold-factors")
async def gold_factors(
    date: str | None = Query(None, description="交易日 YYYYMMDD；默认最新有数据日"),
    factor: str | None = Query(None, description="因子 key，如 gold_etf_entry"),
):
    """黄金六因子：进场信号 / 聪明钱 / 拥挤度 / 定价锚 / 溢价率 / 金银比。"""
    if date and not _DATE_RE.fullmatch(date):
        return JSONResponse(
            status_code=400,
            content={"error": "bad_date", "detail": "date 必须是 YYYYMMDD"},
        )
    if factor and factor not in FACTOR_META:
        detail = f"factor 必须是 {', '.join(FACTOR_KEYS)} 之一"
        return value_error_response(
            "bad_factor",
            detail,
            supported=list(FACTOR_KEYS),
            got=factor,
            hint="不带 factor 可查看全部六因子当前读数",
            extra={"detail": detail},
        )
    try:
        from core.gold_factor_db import fetch_rows, latest_date, to_iso_date

        as_of = to_iso_date(date) if date else latest_date()
        rows = fetch_rows(as_of, factor_key=factor) if as_of else []
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "gold-factors read failed date=%s factor=%s err=%s", date, factor, exc
        )
        return JSONResponse(
            status_code=500,
            content={
                "success": False,
                "error": "db_error",
                "detail": "读取 gold_factor_daily 失败",
            },
        )
    if not rows:
        return JSONResponse(
            status_code=404,
            content={
                "success": False,
                "error": "not_found",
                "detail": "无该日因子数据" if date else "gold_factor_daily 无数据",
                "date": date,
                "factor": factor,
            },
        )
    return _payload(rows, rows[0].get("date") or as_of or "")
