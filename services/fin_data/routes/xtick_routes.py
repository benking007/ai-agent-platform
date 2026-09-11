"""/api/v1/xtick/* — 已停采 XTick 数据的兼容查询端点。

XTick 采集自 2026-09-04 起停用。落库端点只读既有历史数据并返回停更元数据；
实时读穿端点保留兼容性，第三方源可用时仍透传，缺权限或失败时快速返回结构化降级，
不再把空数据或长时间重试伪装成可用行情。
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from routes.param_desc import DESC_LIMIT
from clients.xtick_client import XTickClient, XTickError
from core._error_utils import safe_error
from core.db import get_connection

_log = logging.getLogger("fin-data.xtick")

router = APIRouter(prefix="/api/v1/xtick", tags=["xtick"])

_client = XTickClient(request_interval=0.35, timeout=8.0, max_retries=1)

XTICK_COLLECTION_STOPPED_ON = "2026-09-04"
XTICK_COLLECTION_NOTE = "XTick collection stopped 2026-09-04; retained rows are historical"

def _live_unavailable(endpoint: str, exc: XTickError) -> JSONResponse:
    """Return an explicit, machine-readable degradation without retry storms."""
    safe_response = safe_error(
        "xtick_upstream_unavailable_or_unauthorized", exc, status=503
    )
    safe_body = json.loads(safe_response.body)
    return JSONResponse(
        status_code=503,
        content={
            "available": False,
            "degraded": True,
            "source": f"xtick/{endpoint}",
            "reason": "xtick_upstream_unavailable_or_unauthorized",
            "data_as_of": None,
            "collection_stopped_on": XTICK_COLLECTION_STOPPED_ON,
            "note": XTICK_COLLECTION_NOTE,
            "rows": [],
            **safe_body,
        },
    )

# 5 秒 TTL 缓存：五档实时查询频率低，避免同一标的连打上游
_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_DEEP_TTL = 5.0

def _normalize(symbol: str) -> tuple[int, str]:
    """把用户传入的 symbol 归一为 (xtick_type, code)。

    支持：'000001' / '600000' / '600000.SH' / 'sh600000' / '003816.SZ' /
         '00700' / '00700.HK' / 'hk00700' / '000001.SH'(指数) 等常见写法。
    XTick type：1=A股 2=指数 3=港股 4=ETF 5=可转债。
    """
    s = symbol.strip()
    up = s.upper()
    # 带市场前缀 sh/sz/bj/hk
    if up[:2] in ("SH", "SZ", "BJ", "HK"):
        market, code = up[:2], s[2:]
        if market == "HK":
            return 3, code
        # sh000001 这类指数前缀也归为指数（较武断但够用）
        if market == "SH" and code.startswith("000") and len(code) == 6:
            return 2, code
        return 1, code
    # 带点后缀
    if "." in up:
        code, suffix = up.split(".", 1)
        if suffix == "HK":
            return 3, code
        if suffix in ("SH", "SZ", "BJ"):
            if code.startswith("000") and len(code) == 6:
                return 2, code
            return 1, code
    # 裸码：5 位 → 港股；6 位 → A 股（指数请显式带 sh 前缀，如 sh000001）
    if len(up) == 5 and up.isdigit():
        return 3, up
    if len(up) == 6 and up.isdigit():
        return 1, up
    raise HTTPException(status_code=400, detail=f"无法解析 symbol: {symbol}")

@router.get("/deep")
async def deep(symbol: str = Query(..., description="如 000001 / 600000.SH / hk00700")):
    """第三方五档兼容查询；源不可用/无权限时返回结构化 503。"""
    xtype, code = _normalize(symbol)
    key = f"{xtype}:{code}"
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _DEEP_TTL:
        return {"symbol": symbol, "type": xtype, "code": code, "cached": True, "rows": hit[1]}
    try:
        payload = _client.get_json("/doc/order/deep", {"type": xtype, "code": code})
    except XTickError as exc:
        return _live_unavailable("deep", exc)
    rows = payload if isinstance(payload, list) else []
    if len(rows) > 1:
        rows = [rows[-1]]  # 只保留最新一条快照
    _cache[key] = (now, rows)
    return {"symbol": symbol, "type": xtype, "code": code, "cached": False, "rows": rows}

@router.get("/quote")
async def quote(symbol: str = Query(..., description="如 000001 / 600000.SH / hk00700")):
    """第三方日 K 快照兼容查询；源不可用/无权限时返回结构化 503。"""
    xtype, code = _normalize(symbol)
    try:
        payload = _client.get_json("/doc/order/day", {"type": xtype, "code": code})
    except XTickError as exc:
        return _live_unavailable("quote", exc)
    rows = payload if isinstance(payload, list) else []
    if len(rows) > 1:
        rows = [rows[-1]]
    return {"symbol": symbol, "type": xtype, "code": code, "rows": rows}

# ---------- 落库数据查询（只读） ----------
# 采集自 2026-09-04 起硬停；以下端点只提供历史查询，不触发采集。

_MARKET_BY_XTYPE = {1: ("SH", "SZ", "BJ"), 3: ("HK",)}

def _lookup_instrument(conn, code: str, xtype: int) -> int | None:
    markets = _MARKET_BY_XTYPE.get(xtype, ())
    if not markets:
        return None
    placeholders = ",".join(["%s"] * len(markets))
    row = conn.execute(
        f"SELECT id FROM core_instruments WHERE code=%s AND market IN ({placeholders}) "
        "AND list_status != 'D' LIMIT 1",
        (code, *markets),
    ).fetchone()
    return row["id"] if row else None

def _resolve_symbol(conn, symbol: str) -> tuple[int | None, int, str]:
    xtype, code = _normalize(symbol)  # 可能抛 400
    iid = _lookup_instrument(conn, code, xtype)
    return iid, xtype, code

@router.get("/kline-1m")
async def kline_1m(
    symbol: str = Query(..., description="如 000001 / 600000.SH"),
    date: str = Query(..., description="交易日 YYYY-MM-DD"),
    limit: int = Query(500, ge=1, le=4000, description=DESC_LIMIT),
):
    """查询已停更的 1 分钟 K 线；2026-09-04 数据可能不完整。"""
    conn = get_connection()
    try:
        iid, _xtype, _ = _resolve_symbol(conn, symbol)
        if iid is None:
            raise HTTPException(status_code=404, detail=f"标的不存在: {symbol}")
        rows = conn.execute(
            "SELECT ts, open, high, low, close, vol, amount, fq "
            "FROM market_minute_kline WHERE instrument_id=%s AND trade_date=%s "
            "ORDER BY ts ASC LIMIT %s",
            (iid, date, limit),
        ).fetchall()
        base = {
            "symbol": symbol,
            "date": date,
            "rows": rows,
            "count": len(rows),
            "available": bool(rows),
            "stale": True,
            "partial": date == XTICK_COLLECTION_STOPPED_ON,
            "data_as_of": date if rows else XTICK_COLLECTION_STOPPED_ON,
            "collection_stopped_on": XTICK_COLLECTION_STOPPED_ON,
            "note": XTICK_COLLECTION_NOTE,
        }
        if not rows:
            base["hint"] = "暂无历史数据；该数据集已停更，不会再自动补采"
        return base
    finally:
        conn.close()

@router.get("/kline-local")
async def kline_local(
    symbol: str = Query(..., description="如 002155 / 600570.SH"),
    period: str = Query("1d", description="仅支持 1d/1w/1mon（日/周/月线）"),
    fq: int = Query(1, ge=1, le=5, description="兼容字段；本地日线未复权"),
    start_date: str | None = Query(None, description="起始日期 YYYY-MM-DD"),
    end_date: str | None = Query(None, description="结束日期 YYYY-MM-DD"),
    limit: int = Query(200, ge=1, le=1000, description=DESC_LIMIT),
):
    """查询持续维护的本地 market_daily_kline；路径仅为兼容旧调用方。"""
    if period not in {"1d", "1w", "1mon"}:
        raise HTTPException(status_code=400, detail="仅支持日/周/月线（1d/1w/1mon）")

    conn = get_connection()
    try:
        iid, _xtype, _code = _resolve_symbol(conn, symbol)
        if iid is None:
            raise HTTPException(status_code=404, detail="标的未收录")

        where = ["instrument_id=%s"]
        params: list[Any] = [iid]
        if start_date and end_date:
            where.append("trade_date BETWEEN %s AND %s")
            params.extend((start_date, end_date))
        elif start_date:
            where.append("trade_date >= %s")
            params.append(start_date)
        elif end_date:
            where.append("trade_date <= %s")
            params.append(end_date)
        params.append(limit)

        rows = conn.execute(
            "SELECT trade_date, open, high, low, close, pre_close, `change`, "
            "pct_chg, vol, amount, vwap, cached_at "
            "FROM market_daily_kline WHERE " + " AND ".join(where) + " "
            "ORDER BY trade_date DESC LIMIT %s",
            tuple(params),
        ).fetchall()
        rows = [dict(row) for row in rows]
        rows.reverse()

        result = {
            "symbol": symbol,
            "period": period,
            "fq": fq,
            "start_date": start_date,
            "end_date": end_date,
            "count": len(rows),
            "complete": True,
            "available": bool(rows),
            "source": "market_daily_kline",
            "data_as_of": str(rows[-1].get("trade_date")) if rows else None,
            "rows": rows,
        }
        if not rows:
            result["hint"] = "本地 market_daily_kline 无数据"
        return result
    finally:
        conn.close()

@router.get("/amount")
async def amount(
    date: str = Query("", description="交易日 YYYY-MM-DD，如 2026-08-21；缺省取库中最新一天"),
):
    """查询已停更的全市场成交额统计；缺省返回最后一条历史记录。"""
    conn = get_connection()
    try:
        if date:
            row = conn.execute(
                "SELECT * FROM market_amount_stat WHERE trade_date=%s",
                (date,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM market_amount_stat ORDER BY trade_date DESC LIMIT 1"
            ).fetchone()
        if not row:
            return {
                "date": date,
                "found": False,
                "available": False,
                "stale": True,
                "data_as_of": XTICK_COLLECTION_STOPPED_ON,
                "collection_stopped_on": XTICK_COLLECTION_STOPPED_ON,
                "note": XTICK_COLLECTION_NOTE,
                "hint": "暂无历史数据；该数据集已停更，不会再自动采集",
            }
        payload = dict(row)
        return {
            "date": date,
            "found": True,
            "available": True,
            "stale": True,
            "data_as_of": str(payload.get("trade_date") or XTICK_COLLECTION_STOPPED_ON),
            "collection_stopped_on": XTICK_COLLECTION_STOPPED_ON,
            "note": XTICK_COLLECTION_NOTE,
            **payload,
        }
    finally:
        conn.close()

@router.get("/fundamental")
async def fundamental(
    symbol: str = Query(..., description="如 000001 / 600000.SH"),
    limit: int = Query(8, ge=1, le=40, description=DESC_LIMIT),
):
    """查询已停更的股东户数、十大股东、十大流通股东与股本历史数据。"""
    conn = get_connection()
    try:
        iid, _xtype, _ = _resolve_symbol(conn, symbol)
        if iid is None:
            raise HTTPException(status_code=404, detail=f"标的不存在: {symbol}")
        counts = conn.execute(
            "SELECT report_date, public_date, holder, holder_a, holder_b, holder_h, "
            "holder_flow, holder_other FROM fundamental_shareholder_count "
            "WHERE instrument_id=%s ORDER BY report_date DESC LIMIT %s",
            (iid, limit),
        ).fetchall()
        top_holder = conn.execute(
            "SELECT report_date, public_date, rank, holder_name, hold_num, hold_ratio, "
            "nature, reason FROM fundamental_top_holder "
            "WHERE instrument_id=%s ORDER BY report_date DESC, rank ASC LIMIT %s",
            (iid, limit * 10),
        ).fetchall()
        top_flow = conn.execute(
            "SELECT report_date, public_date, rank, holder_name, hold_num, hold_ratio, "
            "nature, reason FROM fundamental_top_flow_holder "
            "WHERE instrument_id=%s ORDER BY report_date DESC, rank ASC LIMIT %s",
            (iid, limit * 10),
        ).fetchall()
        capitals = conn.execute(
            "SELECT report_date, public_date, total_capital, flow_capital, restrict_capital "
            "FROM fundamental_share_capital "
            "WHERE instrument_id=%s ORDER BY report_date DESC LIMIT %s",
            (iid, limit),
        ).fetchall()
        date_values = [
            str(row.get("public_date") or row.get("report_date"))
            for rows in (counts, top_holder, top_flow, capitals)
            for row in rows
            if row.get("public_date") or row.get("report_date")
        ]
        return {
            "symbol": symbol,
            "shareholder_count": counts,
            "top_holder": top_holder,
            "top_flow_holder": top_flow,
            "share_capital": capitals,
            "available": bool(counts or top_holder or top_flow or capitals),
            "stale": True,
            "data_as_of": max(date_values) if date_values else None,
            "collection_stopped_on": XTICK_COLLECTION_STOPPED_ON,
            "note": XTICK_COLLECTION_NOTE,
        }
    finally:
        conn.close()

# ---------- 第三方实时读穿兼容端点（不落库；失败时显式降级） ----------

_MINUTE_KLINE_TTL = 5.0

@router.get("/minute-rt")
async def minute_rt(
    symbol: str = Query(..., description="如 000001 / 600000.SH"),
    fq: int = Query(1, ge=1, le=5, description="复权 1不复权 2前复权"),
):
    """第三方实时分钟 K；源不可用/无权限时返回结构化 503，不落库。"""
    xtype, code = _normalize(symbol)
    key = f"mrt:{xtype}:{code}:{fq}"
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < _MINUTE_KLINE_TTL:
        return {"symbol": symbol, "cached": True, "rows": hit[1]}
    try:
        payload = _client.get_json("/doc/order/minute", {"type": xtype, "code": code, "fq": fq})
    except XTickError as exc:
        return _live_unavailable("minute-rt", exc)
    rows = payload if isinstance(payload, list) else []
    _cache[key] = (now, rows)
    return {"symbol": symbol, "cached": False, "rows": rows}

@router.get("/kline-market")
async def kline_market(
    symbol: str = Query(..., description="如 000001 / 600000.SH"),
    period: str = Query("1d", description="1m/5m/15m/30m/1h/1d/1w/1mon/1q/1y"),
    fq: int = Query(1, ge=1, le=5),
    start_date: str = Query(..., description="YYYY-MM-DD"),
    end_date: str = Query(..., description="YYYY-MM-DD"),
):
    """第三方多周期 K；源不可用/无权限时返回结构化 503，不落库。"""
    xtype, code = _normalize(symbol)
    try:
        payload = _client.get_json(
            "/doc/kline/market",
            {"type": xtype, "code": code, "fq": fq, "period": period,
             "startDate": start_date, "endDate": end_date},
        )
    except XTickError as exc:
        return _live_unavailable("kline-market", exc)
    rows = payload if isinstance(payload, list) else []
    return {"symbol": symbol, "period": period, "fq": fq,
            "start_date": start_date, "end_date": end_date, "rows": rows}

@router.get("/history")
async def order_history(
    symbol: str = Query(..., description="如 000001 / 600000.SH"),
    trade_date: str = Query(..., description="交易日 YYYY-MM-DD，仅当日/最近盘后全量"),
):
    """第三方五档历史兼容查询；源不可用/无权限时返回结构化 503。"""
    xtype, code = _normalize(symbol)
    try:
        payload = _client.get_json(
            "/doc/order/history", {"type": xtype, "code": code, "tradeDate": trade_date}
        )
    except XTickError as exc:
        return _live_unavailable("history", exc)
    rows = payload if isinstance(payload, list) else []
    return {"symbol": symbol, "trade_date": trade_date, "rows": rows, "count": len(rows)}

# 指标接口白名单：固定通用字段 + optIn* 允许透传（不同指标参数名不同）
_IND_LIMIT_PARAMS = {"fq", "period", "startDate", "endDate", "inReal", "scale", "round"}

@router.get("/indicator")
async def indicator(
    request: Request,
    symbol: str = Query(..., description="如 000001 / 600000.SH"),
    name: str = Query(..., description="指标名，如 macd/rsi/ema/bbands/sma..."),
):
    """第三方服务端指标兼容查询；源不可用/无权限时返回结构化 503。"""
    xtype, code = _normalize(symbol)
    if request is None:
        raise HTTPException(status_code=400, detail="缺少查询参数")
    # 从请求对象取 query（FastAPI 注入 request 以透传任意参数）
    qp = getattr(request, "query_params", None)
    params: dict[str, Any] = {"type": xtype, "code": code}
    if qp is not None:
        for k, v in qp.items():
            if k in ("symbol", "name"):
                continue
            if k in _IND_LIMIT_PARAMS or k.startswith("optIn"):
                params[k] = v
    path = f"/doc/{name.lower().strip()}"
    try:
        payload = _client.get_json(path, params)
    except XTickError as exc:
        return _live_unavailable("indicator", exc)
    rows = payload if isinstance(payload, list) else []
    return {"symbol": symbol, "indicator": name, "rows": rows}
