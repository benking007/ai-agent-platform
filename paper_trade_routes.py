#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模拟交易 API 路由。"""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from paper_trade import (
    close_due_positions,
    execute_weekly_run_and_buy,
    get_overview_metrics,
    refresh_open_positions,
)
from db import get_connection
from cron_routes import require_admin_password

# 对改状态的 3 个端点要求管理密码：
# POST /positions/refresh  POST /runs/execute  POST /runs/close-due
_AUTH = [Depends(require_admin_password)]

router = APIRouter(prefix="/api/v1/paper-trade", tags=["paper-trade"])


@router.get("/overview")
def api_paper_trade_overview():
    return get_overview_metrics()


@router.get("/positions")
def api_paper_trade_positions(
    status: str | None = Query(None),
    pool_type: str | None = Query(None),
    symbol: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    refresh: bool = Query(False),
):
    if refresh and (status in (None, "open", "pending_sell")):
        refresh_open_positions(write_snapshot=False)
    conn = get_connection()
    try:
        where = []
        params = []
        if status:
            where.append("status = ?")
            params.append(status)
        if pool_type:
            where.append("pool_type = ?")
            params.append(pool_type)
        if symbol:
            where.append("symbol = ?")
            params.append(symbol)
        where_sql = " AND ".join(where) if where else "1=1"
        total = conn.execute(
            f"SELECT COUNT(1) AS c FROM paper_positions WHERE {where_sql}", params
        ).fetchone()["c"]
        cur = conn.execute(
            f"SELECT * FROM paper_positions WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        )
        items = [dict(r) for r in cur.fetchall()]
        return {"total": total, "count": len(items), "items": items}
    finally:
        conn.close()


@router.get("/positions/{position_id}")
def api_paper_trade_position_detail(position_id: int):
    conn = get_connection()
    try:
        pos = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (position_id,)).fetchone()
        if not pos:
            return JSONResponse(status_code=404, content={"error": "position_not_found"})
        trades = conn.execute("SELECT * FROM paper_trades WHERE position_id = ? ORDER BY id ASC", (position_id,)).fetchall()
        snaps = conn.execute("SELECT * FROM paper_position_snapshots WHERE position_id = ? ORDER BY id DESC", (position_id,)).fetchall()
        signals = conn.execute("SELECT * FROM paper_position_signals WHERE position_id = ? ORDER BY id DESC", (position_id,)).fetchall()
        return {
            "position": dict(pos),
            "trades": [dict(r) for r in trades],
            "snapshots": [dict(r) for r in snaps],
            "signals": [dict(r) for r in signals],
        }
    finally:
        conn.close()


@router.post("/positions/refresh", dependencies=_AUTH)
def api_paper_trade_refresh_positions(write_snapshot: bool = False):
    return refresh_open_positions(write_snapshot=write_snapshot)


@router.get("/trades")
def api_paper_trade_trades(
    symbol: str | None = Query(None),
    side: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    conn = get_connection()
    try:
        where = []
        params = []
        if symbol:
            where.append("symbol = ?")
            params.append(symbol)
        if side:
            where.append("side = ?")
            params.append(side)
        where_sql = " AND ".join(where) if where else "1=1"
        total = conn.execute(
            f"SELECT COUNT(1) AS c FROM paper_trades WHERE {where_sql}", params
        ).fetchone()["c"]
        cur = conn.execute(
            f"SELECT * FROM paper_trades WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
        )
        items = [dict(r) for r in cur.fetchall()]
        return {"total": total, "count": len(items), "items": items}
    finally:
        conn.close()


@router.get("/runs")
def api_paper_trade_runs(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
    conn = get_connection()
    try:
        total = conn.execute("SELECT COUNT(1) AS c FROM paper_strategy_runs").fetchone()["c"]
        cur = conn.execute(
            "SELECT * FROM paper_strategy_runs ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        )
        items = [dict(r) for r in cur.fetchall()]
        return {"total": total, "count": len(items), "items": items}
    finally:
        conn.close()


@router.get("/runs/{run_id}")
def api_paper_trade_run_detail(run_id: int):
    conn = get_connection()
    try:
        row = conn.execute("SELECT * FROM paper_strategy_runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return JSONResponse(status_code=404, content={"error": "run_not_found"})
        signals = conn.execute("SELECT * FROM paper_position_signals WHERE strategy_run_id = ? ORDER BY id ASC", (run_id,)).fetchall()
        return {"run": dict(row), "signals": [dict(r) for r in signals]}
    finally:
        conn.close()


@router.post("/runs/execute", dependencies=_AUTH)
def api_paper_trade_execute_run(trade_date: str, dry_run: bool = False):
    try:
        return execute_weekly_run_and_buy(trade_date=trade_date, dry_run=dry_run)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": "run_execute_failed", "detail": str(e)})


@router.post("/runs/close-due", dependencies=_AUTH)
def api_paper_trade_close_due(trade_date: str):
    try:
        return close_due_positions(trade_date=trade_date)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": "close_due_failed", "detail": str(e)})


@router.get("/calendar")
def api_paper_trade_calendar(market: str = "ashare", year: str | None = None, month: str | None = None):
    conn = get_connection()
    try:
        where = ["market = ?"]
        params = [market]
        if year and month:
            where.append("substr(trade_date, 1, 7) = ?")
            params.append(f"{year}-{month.zfill(2)}")
        elif year:
            where.append("substr(trade_date, 1, 4) = ?")
            params.append(year)
        where_sql = " AND ".join(where)
        cur = conn.execute(
            f"SELECT * FROM market_calendar WHERE {where_sql} ORDER BY trade_date ASC",
            params,
        )
        items = [dict(r) for r in cur.fetchall()]
        return {"count": len(items), "items": items}
    finally:
        conn.close()
