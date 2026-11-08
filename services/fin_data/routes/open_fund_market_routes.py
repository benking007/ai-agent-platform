"""Read-only exchange-fund bars and versioned indicators; never start a worker."""
from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
import math
import re
from threading import BoundedSemaphore

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from core.db_connection import get_connection
from routes._fund_ta import VERSION, calculate

_READ_SLOTS = BoundedSemaphore(2)

router = APIRouter(prefix="/api/open-data/v1/fund-market", tags=["open-fund-market"])
GROUPS = {
    227: {"pressure", "support"},
    228: set("ma5d ma10d ma20d ma60d ma120d ma250d macdDiff macdDea macd dmiPdi dmiMdi dmiAdx dmiAdxr dmaDma dmaAma mtmMtm trixTrix trixTrma".split()),
    229: set("rateOfChange atr chaikinVolatility adtm kdjK kdjD kdjJ rsi5d rsi14d bias bias6d bias24d".split()),
    230: set("bollMid bollUpper bollLower bbibollBbi bbibollUpper bbibollLower envUpper envLower mikeWr mikeMr mikeWs mikeSr mikeMs mikeSs mfi obv pvt wvad ar br psy cr".split()),
}


def _failure(reason):
    return JSONResponse(status_code=503, content={"error": "product_window_incomplete", "reason": reason})


def _day(value):
    text = str(value)
    return text[:4]+"-"+text[4:6]+"-"+text[6:] if len(text) == 8 and text.isdigit() else text[:10]


def _masters(codes):
    conn = get_connection()
    try:
        cur = conn.cursor()
        result = []
        for code in codes:
            column = "symbol" if "." in code else "code"
            cur.execute("SELECT id,symbol,code,name FROM core_instruments WHERE "+column+"=%s "
                        "AND asset_type IN ('ETF','LOF','REIT') AND is_index=0 "
                        "AND governance_flag='active' AND currency='CNY' AND market IN ('SH','SZ','BJ') "
                        "ORDER BY symbol LIMIT 2", (code,))
            rows = cur.fetchall()
            if len(rows) != 1:
                raise HTTPException(400, "Fund code must resolve to one governed exchange-fund role")
            if any(item["id"] == rows[0]["id"] for item in result):
                raise HTTPException(400, "Fund aliases must not duplicate a canonical role")
            result.append(dict(rows[0]))
        return result
    finally:
        conn.close()


def _read(source, symbol, start, end):
    # The new independent collector retains a fixed full-history provider
    # window. Prefer it as one complete generation; do not splice it with an
    # older canonical/mirror window or silently fall back after corruption.
    from core import open_market_products as snapshots
    dataset={'etf_daily':'etf_daily','adj_factor':'etf_factor'}[source]
    conn=get_connection()
    try:
        cur=conn.cursor()
        try:
            cur.execute('SELECT start_date,end_date,captured_at FROM open_market_snapshot WHERE dataset=%s AND subject=%s ORDER BY captured_at DESC,snapshot_id DESC LIMIT 1',(dataset,symbol))
            header=cur.fetchone()
        except Exception as exc:
            if not ('no such table' in str(exc).lower() or "doesn't exist" in str(exc).lower()):raise
            header=None
        if header:
            stamp=datetime.fromisoformat(str(header['captured_at']).replace('Z','+00:00'))
            if stamp.tzinfo is None:stamp=stamp.replace(tzinfo=ZoneInfo('UTC'))
            if (datetime.now(ZoneInfo('UTC'))-stamp).total_seconds()>172800:raise ValueError('Fund source collection expired')
            if _day(header['start_date'])!='1990-01-01' or _day(header['end_date'])<end:raise ValueError('Full fixed fund history window missing')
            raw=snapshots.snapshot(dataset,symbol,_day(header['start_date']),_day(header['end_date']),connection=conn)
            if any(row.get('ts_code')!=symbol for row in raw):raise ValueError('Fund snapshot identity differs')
            days=[_day(row['trade_date']) for row in raw]
            if len(set(days))!=len(days):raise ValueError('Duplicate fund observation')
            rows=[{**row,'trade_date':_day(row['trade_date'])} for row in raw if (start is None or _day(row['trade_date'])>=start) and _day(row['trade_date'])<=end]
            if not rows:raise ValueError('Full retained fund history has no requested observation')
            return sorted(rows,key=lambda row:row['trade_date'])
    finally:conn.close()
    from data_mirror._read_source import compare_rows, query_canonical_rows, query_mirror_rows
    kwargs = dict(ts_code=symbol, start_date=start, end_date=end, limit=10001, descending=False)
    try:
        canonical = query_canonical_rows(source, **kwargs)
    except Exception as exc:
        if "no such table" not in str(exc).lower() and "doesn't exist" not in str(exc).lower():
            raise
        canonical = []
    try:
        mirror = query_mirror_rows(source, **kwargs)
    except Exception as exc:
        if "no such table" not in str(exc).lower() and "doesn't exist" not in str(exc).lower():
            raise
        mirror = []
    if len(canonical) > 10000 or len(mirror) > 10000:
        raise ValueError("Fund observation bound exceeded")
    if canonical and mirror:
        quality = compare_rows(source, mirror, canonical, limit=10001)
        if any(quality.get(key, 0) for key in ("missing_in_canonical", "value_diff", "historical_missing", "historical_value_diff")):
            raise ValueError("Unverified fund product window")
    chosen = canonical or mirror
    if not chosen:
        raise ValueError("Empty fund product window")
    days = [str(row["trade_date"]) for row in chosen]
    if days != sorted(set(days)) or any(row.get("ts_code") != symbol for row in chosen):
        raise ValueError("Ambiguous fund observation identity")
    return chosen


def _positive(value):
    if isinstance(value, bool):
        raise ValueError("Boolean is not a price")
    number = Decimal(str(value))
    if not number.is_finite() or number <= 0:
        raise ValueError("Invalid fund price or adjustment factor")
    return number


def _realtime(master):
    # This table is produced by rt_etf_sz_iopv, not an all-exchange feed.
    if not master["symbol"].endswith(".SZ"):
        raise ValueError("No verified realtime adapter for this exchange")
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT trade_time,price,fetched_at,session_date FROM rt_etf_iopv_snapshot "
                       "WHERE ts_code=%s LIMIT 2", (master["symbol"],))
        rows = cursor.fetchall()
        if len(rows)==1:
            from open_products.etf_realtime import verify
            verify(conn,master["symbol"],rows[0],now=datetime.now(ZoneInfo("Asia/Shanghai")).timestamp())
    finally:
        conn.close()
    if len(rows) != 1:
        raise ValueError("Missing realtime snapshot")
    row = rows[0]
    zone = ZoneInfo("Asia/Shanghai")
    now = datetime.now(zone)
    def timestamp(value):
        item = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
        return item.replace(tzinfo=zone) if item.tzinfo is None else item.astimezone(zone)
    fetched, observed = timestamp(row["fetched_at"]), timestamp(row["trade_time"])
    intraday_check = True
    try:
        from core import open_market_products as mp
        _, last_session, is_intraday = mp.current_exchange_clock()
        if not is_intraday and _day(row["session_date"]) >= last_session and -5 <= (now - fetched).total_seconds() <= 600:
            intraday_check = False
    except Exception:
        pass
    if intraday_check and (not -5 <= (now-fetched).total_seconds() <= 30 or not -5 <= (now-observed).total_seconds() <= 90):
        raise ValueError("Realtime snapshot expired")
    if _day(row["session_date"]) != observed.date().isoformat():
        raise ValueError("Realtime session identity mismatch")
    return {"fundCode": master["code"], "fundName": master["name"], "marketType": "sz",
            "currentPrice": float(_positive(row["price"])),
            "dataTime": observed.strftime("%Y-%m-%d %H:%M:%S"),
            "sysTime": fetched.strftime("%Y-%m-%d %H:%M:%S")}


@router.get("/{product}")
def fund_market(request: Request, product: int, fund_code: str | None = None, fund_codes: str | None = None,
                start_date: date | None = None, end_date: date | None = None,
                page: int = Query(1, ge=1, le=100000), page_size: int = Query(100, ge=1, le=500)):
    """Read bounded bars; compute before slicing, with a fixed historical seed."""
    allowed = {"fund_code", "fund_codes", "start_date", "end_date", "page", "page_size"}
    if set(request.query_params)-allowed or any(len(request.query_params.getlist(key)) != 1 for key in request.query_params):
        raise HTTPException(400, "Unknown or repeated fund query parameter")
    if product not in {224, 225, 226, *GROUPS}:
        raise HTTPException(404, "Unsupported exchange-fund product")
    if product == 226 and (start_date is not None or end_date is not None):
        raise HTTPException(400, "Realtime snapshots do not provide historical date queries")
    if (fund_code is None) == (fund_codes is None):
        raise HTTPException(400, "Provide fund_code or fund_codes")
    codes = fund_codes.split(",") if fund_codes is not None else [fund_code]
    if not 1 <= len(codes) <= 20 or len(set(codes)) != len(codes) or any(
            not re.fullmatch(r"[0-9]{6}(?:\.(?:SH|SZ|BJ))?", code) for code in codes):
        raise HTTPException(400, "Invalid exchange-fund selector")
    end = end_date.isoformat() if end_date else date.today().isoformat()
    start = start_date.isoformat() if start_date else None
    if start and (start > end or (date.fromisoformat(end)-start_date).days > 3660):
        raise HTTPException(400, "Date window must be ordered and at most3660 days")
    if not _READ_SLOTS.acquire(blocking=False):
        return JSONResponse(status_code=503, content={"error": "source_busy"})
    try:
        output, anchors, observations = [], {}, 0
        for master in _masters(codes):
            symbol = master["symbol"]
            if product == 226:
                output.append(_realtime(master))
                continue
            # Full retained history is the fixed OBV/PVT seed. A moving warmup
            # window would change a historic value when beginDate changes.
            bars = _read("etf_daily", symbol, None if product in GROUPS or product == 225 else start, end)
            observations += len(bars)
            if observations > 20000:
                raise ValueError("Combined fund observation budget exceeded")
            anchors[symbol] = _day(bars[0]["trade_date"]) if bars else None
            factors = {}
            if product == 225 and bars:
                factors = {row["trade_date"]: _positive(row["adj_factor"])
                           for row in _read("adj_factor", symbol, None, end)}
                anchor = factors[bars[-1]["trade_date"]]
            normalized = []
            for bar in bars:
                item = {"date": _day(bar["trade_date"]), "fundCode": master["code"], "fundName": master["name"]}
                factor = factors[bar["trade_date"]]/anchor if product == 225 else Decimal(1)
                for private, public in (("open", "openPrice"), ("high", "highPrice"), ("low", "lowPrice"), ("close", "closePrice")):
                    item[public] = float(_positive(bar[private])*factor)
                for private, public, scale in (("vol", "volume", 100), ("amount", "amount", 1000)):
                    value = bar.get(private)
                    if isinstance(value, bool) or value is None or not math.isfinite(float(value)) or float(value) < 0:
                        raise ValueError("Invalid fund volume or turnover")
                    item[public] = float(Decimal(str(value))*scale)
                if product == 224 and bar.get("pre_close") is not None:
                    item["prevClose"] = float(_positive(bar["pre_close"]))
                elif product == 225 and normalized:
                    item["prevClosePrice"] = normalized[-1]["closePrice"]
                normalized.append(item)
            indicators = calculate([{key: bar[field] for key, field in
                                      (("open", "openPrice"), ("high", "highPrice"), ("low", "lowPrice"),
                                       ("close", "closePrice"), ("volume", "volume"))} for bar in normalized]) if product in GROUPS else []
            selected_bars = computed_rows = 0
            for index, bar in enumerate(normalized):
                if start and bar["date"] < start:
                    continue
                selected_bars += 1
                if product in GROUPS:
                    values = {key: value for key, value in indicators[index].items() if key in GROUPS[product]}
                    if not values:
                        continue
                    bar = {key: bar[key] for key in ("date", "fundCode", "fundName")}
                    bar.update(values)
                output.append(bar)
                computed_rows += 1
            if product in GROUPS and selected_bars and not computed_rows:
                raise ValueError("Indicator warmup is incomplete")
        output.sort(key=lambda row: (row.get("date", ""), row["fundCode"]))
        offset = (page-1)*page_size
        return {"items": output[offset:offset+page_size], "total": len(output), "page": page, "page_size": page_size,
                "source": "market", "method_version": "sz-etf-trade-snapshot-v1" if product == 226 else VERSION if product in GROUPS else "qfq-request-end-v1" if product == 225 else "raw-ohlcv-v1",
                "history_anchor": anchors, "units": {"volume": "shares", "amount": "CNY"}}
    except HTTPException:
        raise
    except (ValueError, KeyError, TypeError, ArithmeticError):
        return _failure("fund_market_window_unverified")
    except Exception:
        return JSONResponse(status_code=503, content={"error": "data_source_unavailable"})
    finally:
        _READ_SLOTS.release()
