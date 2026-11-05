"""Strict product reads for the independent financial data gateway.

Only fixed local SELECT queries are allowed. No mirror get-or-fetch, upstream
fetching, collector startup or existing per-route cutover flag is used here.
Authentication remains the enclosing fin-data service token middleware.
"""
from __future__ import annotations

from datetime import date
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from core.db_connection import get_connection
from core.db_config import is_mysql

router = APIRouter(prefix="/api/open-data/v1", tags=["open-data-source"])
_SYMBOL = r"^[0-9]{6}(\.(SH|SZ|BJ))?$"


def _page(items, total, page, page_size, source, **metadata):
    return {"items": items, "total": total, "page": page,
            "page_size": page_size, "source": source, **metadata}


def _window(start_date: date, end_date: date):
    if start_date > end_date or (end_date - start_date).days > 3660:
        raise HTTPException(400, "Date window must be ordered and at most 3660 days")
    return start_date.isoformat(), end_date.isoformat()


def _unavailable():
    return JSONResponse(status_code=503, content={"error": "data_source_unavailable"})


def _stock_symbol(stock_code):
    conn = get_connection()
    try:
        cur = conn.cursor()
        column = "symbol" if "." in stock_code else "code"
        cur.execute("SELECT symbol FROM core_instruments WHERE " + column + "=%s "
                    "AND instrument_type='equity' AND governance_flag='active' AND is_index=0 "
                    "AND market IN ('SH','SZ','BJ') ORDER BY symbol LIMIT 2", (stock_code,))
        rows = cur.fetchall()
        if len(rows) != 1:
            raise HTTPException(400, "stock_code must resolve to one governed A-share equity")
        return rows[0]["symbol"]
    finally:
        conn.close()


@router.get("/stock/basic-info")
def stock_basic_info(stock_code: str | None = Query(None, pattern=_SYMBOL),
                     stock_codes: str | None = Query(None, max_length=200),
                     list_status: Literal["L", "D", "P"] | None = None,
                     page: int = Query(1, ge=1, le=100000), page_size: int = Query(100, ge=1, le=500)):
    """Read the governed A-share equity master, excluding indexes and quarantined rows."""
    conn = None
    try:
        if stock_code is not None and stock_codes is not None:
            raise HTTPException(400, "Provide stock_code or stock_codes, not both")
        selected = stock_codes.split(",") if stock_codes is not None else ([stock_code] if stock_code else [])
        if len(selected) > 20 or any(not re.fullmatch(_SYMBOL, item) for item in selected):
            raise HTTPException(400, "Provide at most twenty stock codes")
        symbols = sorted({_stock_symbol(item) for item in selected})
        conn = get_connection()
        conn.execute("START TRANSACTION READ ONLY" if is_mysql() else "BEGIN")
        cur = conn.cursor()
        columns = ("symbol", "code", "market", "exchange", "name", "name_en", "list_status", "list_date",
                   "delist_date", "currency", "asset_type", "list_board")
        where = "instrument_type='equity' AND governance_flag='active' AND is_index=0 AND market IN ('SH','SZ','BJ')"
        params = ()
        if symbols:
            where += " AND symbol IN (" + ",".join(["%s"] * len(symbols)) + ")"
            params = tuple(symbols)
        if list_status is not None:
            where += " AND list_status=%s"
            params = (*params, list_status)
        cur.execute("SELECT COUNT(*) AS total FROM core_instruments WHERE " + where, params)
        total = int(cur.fetchone()["total"])
        projection = ",".join(f"`{column}`" for column in columns)
        cur.execute(f"SELECT {projection} FROM core_instruments WHERE {where} ORDER BY symbol LIMIT %s OFFSET %s",
                    (*params, page_size, (page - 1) * page_size))
        rows = [dict(row) for row in cur.fetchall()]
        return jsonable_encoder(_page(rows, total, page, page_size, "core_instruments"))
    except HTTPException:
        raise
    except Exception:
        return _unavailable()
    finally:
        if conn is not None:
            conn.close()


@router.get("/calendar")
def trading_calendar(start_date: date, end_date: date,
                     market: Literal["SH", "SZ", "BJ"] = "SH",
                     page: int = Query(1, ge=1, le=100000), page_size: int = Query(100, ge=1, le=500)):
    """Read actual local calendar rows. Weekdays are never substituted for the exchange calendar."""
    start, end = _window(start_date, end_date)
    conn = None
    try:
        conn = get_connection()
        conn.execute("START TRANSACTION READ ONLY" if is_mysql() else "BEGIN")
        cur = conn.cursor()
        where = "market=%s AND trade_date>=%s AND trade_date<=%s"
        params = (market, start, end)
        cur.execute("SELECT COUNT(*) AS total FROM core_trade_calendar WHERE " + where, params)
        total = int(cur.fetchone()["total"])
        cur.execute("SELECT market,trade_date,is_trade_day,holiday_name FROM core_trade_calendar WHERE "
                    + where + " ORDER BY trade_date ASC LIMIT %s OFFSET %s",
                    (*params, page_size, (page - 1) * page_size))
        return jsonable_encoder(_page([dict(row) for row in cur.fetchall()], total, page, page_size,
                                      "core_trade_calendar"))
    except HTTPException:
        raise
    except Exception:
        return _unavailable()
    finally:
        if conn is not None:
            conn.close()


def _market_series(source, stock_code, start_date, end_date, page, page_size):
    # Reuse canonical projection and established latest-session comparison,
    # while deliberately omitting the audit writer and legacy fallback path.
    from data_mirror._read_source import compare_rows, query_canonical_rows, query_mirror_rows

    start, end = _window(start_date, end_date)
    try:
        stock_code = _stock_symbol(stock_code)
        market = query_canonical_rows(source, ts_code=stock_code, start_date=start, end_date=end,
                                      limit=None, descending=False)
        mirror = query_mirror_rows(source, ts_code=stock_code, start_date=start, end_date=end,
                                    limit=None, descending=False)
        quality = compare_rows(source, mirror, market, limit=None)
    except HTTPException:
        raise
    except Exception:
        return _unavailable()
    if quality["missing_in_canonical"] or quality["value_diff"]:
        return JSONResponse(status_code=503, content={"error": "product_window_incomplete"})
    offset = (page - 1) * page_size
    return _page(market[offset:offset + page_size], len(market), page, page_size, "market",
                 units={"vol": "100_shares", "amount": "1000_CNY", "ratios": "percent"})


@router.get("/stock/daily")
def stock_daily(stock_code: str = Query(pattern=_SYMBOL), *, start_date: date, end_date: date,
                page: int = Query(1, ge=1, le=100000), page_size: int = Query(100, ge=1, le=500)):
    """Unadjusted market OHLCV, verified against the latest comparable local session."""
    return _market_series("a_daily", stock_code, start_date, end_date, page, page_size)


@router.get("/stock/adj-factors")
def stock_adj_factors(stock_code: str = Query(pattern=_SYMBOL), *, start_date: date, end_date: date,
                      page: int = Query(1, ge=1, le=100000), page_size: int = Query(100, ge=1, le=500)):
    """Local market adjustment factors with the same completeness policy as the native product."""
    return _market_series("adj_factor", stock_code, start_date, end_date, page, page_size)


@router.get("/stock/daily-basic")
def stock_daily_basic(stock_code: str = Query(pattern=_SYMBOL), *, start_date: date, end_date: date,
                      page: int = Query(1, ge=1, le=100000), page_size: int = Query(100, ge=1, le=500)):
    """Local market daily valuation metrics with exact bounded pagination."""
    return _market_series("a_daily_basic", stock_code, start_date, end_date, page, page_size)
