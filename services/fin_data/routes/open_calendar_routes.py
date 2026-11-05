"""Bounded calendar snapshots for derived public calendar contracts."""
from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from core.db_connection import get_connection
from core.db_config import is_mysql

router = APIRouter(prefix="/api/open-data/v1", tags=["open-data-source"])


@router.get("/calendar/window")
def calendar_window(start_date: date, end_date: date, market: Literal["SH"] = "SH"):
    """Read an entire, bounded local snapshot without fetching or filling dates."""
    if start_date > end_date or (end_date - start_date).days >= 1500:
        raise HTTPException(400, "Calendar snapshot must contain at most 1500 calendar days")
    conn = None
    try:
        conn = get_connection()
        conn.execute("START TRANSACTION READ ONLY" if is_mysql() else "BEGIN")
        cursor = conn.cursor()
        cursor.execute(
            "SELECT market,trade_date,is_trade_day FROM core_trade_calendar "
            "WHERE market=%s AND trade_date>=%s AND trade_date<=%s ORDER BY trade_date LIMIT 1501",
            (market, start_date.isoformat(), end_date.isoformat()),
        )
        rows = [dict(row) for row in cursor.fetchall()]
        if len(rows) > 1500:
            return JSONResponse(status_code=503, content={"error": "product_window_incomplete"})
        return jsonable_encoder({"items": rows, "total": len(rows), "page": 1, "page_size": 1500,
                                 "source": "core_trade_calendar"})
    except HTTPException:
        raise
    except Exception:
        return JSONResponse(status_code=503, content={"error": "data_source_unavailable"})
    finally:
        if conn is not None:
            conn.close()
