"""Strict product reads for the independent financial data gateway.

Only fixed local SELECT queries are allowed. No mirror get-or-fetch, upstream
fetching, collector startup or existing per-route cutover flag is used here.
Authentication remains the enclosing fin-data service token middleware.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, DecimalException
import math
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
        cur.execute("SELECT symbol,code,market,list_status,name FROM core_instruments WHERE " + column + "=%s "
                    "AND instrument_type='equity' AND governance_flag='active' AND is_index=0 "
                    "AND market IN ('SH','SZ','BJ') AND currency='CNY' ORDER BY symbol LIMIT 5", (stock_code,))
        rows = [dict(r) for r in cur.fetchall()]
        if len(rows) > 1 and "." not in stock_code:
            from core.a_share_master import is_delisted_equity_record, is_valid_a_equity_code_for_market
            valid = [
                r for r in rows
                if is_valid_a_equity_code_for_market(r.get("code"), r.get("market"))
                and not is_delisted_equity_record(r.get("list_status"), r.get("name"))
            ]
            if len(valid) == 1:
                return valid[0]["symbol"]
            candidates = ", ".join(sorted(str(r.get("symbol") or "") for r in rows))
            raise HTTPException(400, f"Ambiguous bare stock_code {stock_code}; specify market suffix from: {candidates}")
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
        where = ("instrument_type='equity' AND governance_flag='active' AND is_index=0 "
                 "AND market IN ('SH','SZ','BJ') AND currency='CNY'")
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
        rows = []
        for raw in cur.fetchall():
            item = dict(raw)
            if not item.get("market") and "." in str(item.get("symbol") or ""):
                item["market"] = str(item["symbol"]).rsplit(".", 1)[1].upper()
            rows.append(item)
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
        # New independent deployments collect immutable complete snapshots.
        # Prefer their checked latest facts; a corrupt/insufficient new authority
        # must not silently revive older canonical rows.
        from core import open_market_products as snapshots
        dataset={'a_daily':'a_daily','a_daily_basic':'a_daily_basic','adj_factor':'a_factor'}[source]
        probe=None
        try:
            probe=get_connection();cur=probe.cursor()
            cur.execute(
                "SELECT s.snapshot_id, s.start_date, s.end_date, m.schema_version "
                "FROM open_market_snapshot s LEFT JOIN open_market_snapshot_meta m ON m.snapshot_id=s.snapshot_id "
                "WHERE s.dataset=%s AND s.subject=%s ORDER BY s.captured_at DESC, s.snapshot_id DESC",
                (dataset,stock_code),
            )
            snaps=[dict(r) for r in cur.fetchall()]
            if not snaps:
                has_new=False
            elif all(r.get('schema_version')=='market-watermark-v1' for r in snaps) and not any(str(r['start_date'])<=start and str(r['end_date'])>=end for r in snaps):
                has_new=False
            else:
                has_new=True
        except Exception as exc:
            if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():raise
            has_new=False
        finally:
            if probe is not None:probe.close()
        if has_new:
            market=snapshots.snapshot(dataset,stock_code,start,end)
            seen=set();filtered=[]
            for row in market:
                if row.get('ts_code')!=stock_code:raise ValueError('Snapshot security identity mismatch')
                when=date.fromisoformat(str(row['trade_date'])).isoformat()
                if when in seen:raise ValueError('Duplicate stock observation')
                seen.add(when)
                if not start<=when<=end:continue
                fields=('open','high','low','close','vol','amount') if source=='a_daily' else ('adj_factor',) if source=='adj_factor' else ('close',)
                if any(type(row.get(key)) is bool or not isinstance(row.get(key),(int,float,Decimal)) or not math.isfinite(float(row[key])) for key in fields):raise ValueError('Invalid actual market measurement')
                if source=='adj_factor' and row['adj_factor']<=0:raise ValueError('Nonpositive adjustment factor')
                if source in {'a_daily','a_daily_basic'} and row['close']<=0:raise ValueError('Nonpositive stock price')
                if source=='a_daily' and (min(row[key] for key in ('open','high','low'))<=0 or row['high']<max(row['open'],row['close'],row['low']) or row['low']>min(row['open'],row['close']) or min(row['vol'],row['amount'])<0):raise ValueError('Inconsistent OHLCV')
                filtered.append({**row,'trade_date':when})
            market=sorted(filtered,key=lambda row:str(row['trade_date']))
            quality={'missing_in_canonical':0,'value_diff':0}
        else:
            market = query_canonical_rows(source, ts_code=stock_code, start_date=start, end_date=end,
                                          limit=None, descending=False)
            try:
                mirror = query_mirror_rows(source, ts_code=stock_code, start_date=start, end_date=end,
                                           limit=None, descending=False)
            except Exception as exc:
                if 'no such table' not in str(exc).lower() and "doesn't exist" not in str(exc).lower():
                    raise
                mirror = []
            quality = compare_rows(source, mirror, market, limit=None)
    except HTTPException:
        raise
    except snapshots.ProductUnavailable:
        return JSONResponse(status_code=503, content={"error": "product_window_incomplete"})
    except Exception:
        return _unavailable()
    if quality["missing_in_canonical"] or quality["value_diff"]:
        return JSONResponse(status_code=503, content={"error": "product_window_incomplete"})
    offset = (page - 1) * page_size
    return _page(market[offset:offset + page_size], len(market), page, page_size, "market",
                 units={"vol": "100_shares", "amount": "1000_CNY", "ratios": "percent",
                        "market_value": "10k_CNY", "shares": "10k_shares"})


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


def _master_rows(kind, codes, page, page_size):
    """A fixed-domain master read; bare codes must resolve without guessing a venue."""
    domains = {
        "hk_equity": ("instrument_type='equity' AND is_index=0 AND market='HK'", r"^[0-9]{5}(?:\.HK)?$"),
        "cn_index": ("instrument_type='index' AND is_index=1 AND market IN ('SH','SZ','BJ')",
                     _SYMBOL),
    }
    predicate, pattern = domains[kind]
    selected = codes.split(",") if codes else []
    if not selected or len(selected) > 20 or any(not re.fullmatch(pattern, code) for code in selected):
        raise HTTPException(400, "Provide one to twenty valid product codes")
    conn = None
    try:
        conn = get_connection()
        conn.execute("START TRANSACTION READ ONLY" if is_mysql() else "BEGIN")
        cur = conn.cursor()
        predicate += " AND governance_flag='active'"
        symbols = set()
        for code in selected:
            column = "symbol" if "." in code else "code"
            cur.execute("SELECT symbol FROM core_instruments WHERE " + predicate + " AND " + column
                        + "=%s ORDER BY symbol LIMIT 2", (code,))
            matches = cur.fetchall()
            if len(matches) != 1:
                raise HTTPException(400, "Product code must resolve to one governed instrument")
            symbols.add(matches[0]["symbol"])
        symbols = sorted(symbols)
        where = predicate + " AND symbol IN (" + ",".join(["%s"] * len(symbols)) + ")"
        params = tuple(symbols)
        cur.execute("SELECT COUNT(*) AS total FROM core_instruments WHERE " + where, params)
        total = int(cur.fetchone()["total"])
        cur.execute("SELECT symbol,code,market,exchange,name,name_en,list_board,currency,list_date,delist_date "
                    "FROM core_instruments WHERE " + where + " ORDER BY symbol LIMIT %s OFFSET %s",
                    (*params, page_size, (page - 1) * page_size))
        return jsonable_encoder(_page([dict(row) for row in cur.fetchall()], total, page, page_size,
                                      "core_instruments"))
    except HTTPException:
        raise
    except Exception:
        return _unavailable()
    finally:
        if conn is not None:
            conn.close()


@router.get("/hk-stock/basic-info")
def hk_stock_basic_info(stock_codes: str = Query(max_length=200),
                        page: int = Query(1, ge=1, le=100000), page_size: int = Query(100, ge=1, le=500)):
    """Only governed HK equities; ETF/index satellites are not mixed into the result."""
    return _master_rows("hk_equity", stock_codes, page, page_size)


@router.get("/index/basic-info")
def index_basic_info(index_codes: str = Query(max_length=250),
                     page: int = Query(1, ge=1, le=100000), page_size: int = Query(100, ge=1, le=500)):
    """Only governed mainland indexes; a shared stock code never resolves to an equity."""
    return _master_rows("cn_index", index_codes, page, page_size)


def _product_incomplete():
    return JSONResponse(status_code=503, content={"error": "product_window_incomplete"})


def _verified_rows(source, symbol, start=None, end=None, *, latest=False, entire_window=False):
    from data_mirror._read_source import compare_rows, query_canonical_rows, query_mirror_rows

    kwargs = dict(ts_code=symbol, start_date=start, end_date=end,
                  limit=1 if latest else None, descending=latest)
    market = query_canonical_rows(source, **kwargs)
    try:
        mirror = query_mirror_rows(source, **kwargs)
    except Exception as exc:
        if "no such table" not in str(exc).lower() and "doesn't exist" not in str(exc).lower():
            raise
        mirror = []
    quality = compare_rows(source, mirror, market, limit=kwargs["limit"])
    if (quality["missing_in_canonical"] or quality["value_diff"]
            or (entire_window and (quality.get("historical_missing", 0)
                                   or quality.get("historical_value_diff", 0)))):
        raise ValueError("Product window is incomplete")
    return market


@router.get("/stock/valuation")
def stock_valuation(stock_code: str = Query(pattern=_SYMBOL),
                    page: int = Query(1, ge=1, le=1), page_size: int = Query(100, ge=1, le=500)):
    """The latest stored local valuation snapshot, never a live provider fallback."""
    try:
        symbol = _stock_symbol(stock_code)
        rows = _verified_rows("a_daily_basic", symbol, latest=True)
        if not rows or not any(rows[0].get(field) is not None for field in ("pe_ttm", "ps_ttm", "pb")):
            return _product_incomplete()
        snapshot = {field: rows[0].get(field) for field in ("ts_code", "trade_date", "pe_ttm", "ps_ttm", "pb")}
        for field in ("pe_ttm", "ps_ttm", "pb"):
            if snapshot[field] is not None and (isinstance(snapshot[field], bool)
                                                or not Decimal(str(snapshot[field])).is_finite()):
                raise ValueError("Invalid valuation ratio")
        return _page([snapshot], 1, page, page_size, "market",
                     as_of=rows[0].get("trade_date"), units={"valuation": "ratio"})
    except HTTPException:
        raise
    except (ValueError, DecimalException):
        return _product_incomplete()
    except Exception:
        return _unavailable()


def _positive_decimal(value):
    number = Decimal(str(value))
    if not number.is_finite() or number <= 0:
        raise ValueError("Invalid adjustment factor or price")
    return number


@router.get("/stock/adjusted-daily")
def stock_adjusted_daily(stock_code: str = Query(pattern=_SYMBOL), *, start_date: date, end_date: date,
                         page: int = Query(1, ge=1, le=100000), page_size: int = Query(100, ge=1, le=500)):
    """Forward-adjust OHLC to the final traded day at/before end_date, before pagination.

    Historical mirror differences, missing/invalid per-day factors and duplicate
    dates fail closed. Volume and amount keep their original units. We omit
    pre_close: source pre_close's ex-right convention has not been verified.
    """
    start, end = _window(start_date, end_date)
    try:
        symbol = _stock_symbol(stock_code)
        prices = _verified_rows("a_daily", symbol, start, end, entire_window=True)
        factors = _verified_rows("adj_factor", symbol, start, end, entire_window=True)
        if not prices:
            return _page([], 0, page, page_size, "market", adjustment="qfq_end_date",
                         anchor_date=None, units={"prices": "CNY_qfq_end_date", "vol": "100_shares", "amount": "1000_CNY"})
        by_date = {}
        for row in factors:
            day = row["trade_date"]
            if row.get("ts_code") != symbol or day in by_date:
                raise ValueError("Invalid or duplicate factor identity")
            by_date[day] = _positive_decimal(row["adj_factor"])
        days = [row["trade_date"] for row in prices]
        if len(set(days)) != len(days) or days != sorted(days):
            raise ValueError("Invalid or duplicate price dates")
        anchor_date = days[-1]
        anchor = by_date[anchor_date]
        adjusted = []
        for row in prices:
            if row.get("ts_code") != symbol:
                raise ValueError("Invalid price identity")
            factor = by_date[row["trade_date"]] / anchor
            item = {"ts_code": symbol, "trade_date": row["trade_date"],
                    "vol": row.get("vol"), "amount": row.get("amount")}
            for field in ("open", "high", "low", "close"):
                item[field] = float(_positive_decimal(row[field]) * factor)
                if not math.isfinite(item[field]):
                    raise ValueError("Adjusted price is not finite")
            adjusted.append(item)
        offset = (page - 1) * page_size
        return _page(adjusted[offset:offset + page_size], len(adjusted), page, page_size, "market",
                     adjustment="qfq_end_date", anchor_date=anchor_date,
                     units={"prices": "CNY_qfq_end_date", "vol": "100_shares", "amount": "1000_CNY"})
    except HTTPException:
        raise
    except (ValueError, KeyError, TypeError, DecimalException, OverflowError):
        return _product_incomplete()
    except Exception:
        return _unavailable()
