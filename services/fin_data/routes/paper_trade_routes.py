#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""模拟交易 API 路由。"""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from routes.param_desc import DESC_LIMIT
from core._error_utils import safe_error

from services.paper_trade import (
    close_due_positions,
    close_external_position,
    create_strategy_run,
    execute_weekly_run_and_buy,
    get_overview_metrics,
    import_external_position,
    refresh_open_positions,
)
from core.db import get_connection
from routes.cron_routes import require_admin_password

# 对改状态的 3 个端点要求管理密码：
# POST /positions/refresh  POST /runs/execute  POST /runs/close-due
_AUTH = [Depends(require_admin_password)]

router = APIRouter(prefix="/api/v1/paper-trade", tags=["paper-trade"])

@router.get("/overview")
def api_paper_trade_overview(strategy_name: str | None = Query(None)):
    return get_overview_metrics(strategy_name=strategy_name)

@router.get("/positions")
def api_paper_trade_positions(
    status: str | None = Query(None),
    pool_type: str | None = Query(None),
    symbol: str | None = Query(None),
    strategy_name: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500, description=DESC_LIMIT),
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
        if strategy_name:
            where.append("strategy_name = ?")
            params.append(strategy_name)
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
    limit: int = Query(100, ge=1, le=500, description=DESC_LIMIT),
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
def api_paper_trade_runs(
    strategy_name: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200, description=DESC_LIMIT),
    offset: int = Query(0, ge=0),
):
    conn = get_connection()
    try:
        where = []
        params = []
        if strategy_name:
            where.append("strategy_name = ?")
            params.append(strategy_name)
        where_sql = " AND ".join(where) if where else "1=1"
        total = conn.execute(
            f"SELECT COUNT(1) AS c FROM paper_strategy_runs WHERE {where_sql}",
            params,
        ).fetchone()["c"]
        cur = conn.execute(
            f"SELECT * FROM paper_strategy_runs WHERE {where_sql} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [limit, offset],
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
        return safe_error("run_execute_failed", e)

@router.post("/runs/close-due", dependencies=_AUTH)
def api_paper_trade_close_due(trade_date: str):
    try:
        return close_due_positions(trade_date=trade_date)
    except Exception as e:
        return safe_error("close_due_failed", e)

# ── External-strategy bridge endpoints ──────────────────────────────────
# 让外部策略（stock-tracker / red-k-pick / garp …）把它们的实盘建仓 / 平仓
# 同步到 paper_trade 层。鉴权与 /runs/execute 同级（admin password）。

class ImportRunPayload(BaseModel):
    """轻量 strategy_run 写入 —— 给外部策略起一个聚合点，多笔建仓共享一个 run_id。"""
    strategy_name: str = Field(..., description="如 red-k-pick / stock-tracker / garp")
    strategy_version: str = Field(..., description="如 v1.0")
    trade_date: str = Field(..., description="YYYY-MM-DD")
    summary: dict | None = Field(default=None, description="可选 raw_result_json 内容；用于复盘")

class ImportPositionPayload(BaseModel):
    """喂入一笔外部策略的 buy 持仓。"""
    strategy_name: str
    strategy_version: str
    trade_date: str = Field(..., description="YYYY-MM-DD")
    symbol: str = Field(..., description="代码，去前缀（300552）或带后缀（300552.SZ）皆可")
    stock_name: str
    buy_price: float = Field(..., gt=0, description="买入价（不复权）")
    quantity: int = Field(..., gt=0, description="股数（caller 自己按虚拟本金 × 仓位换算）")
    pool_type: str = Field("core", description="core / watch / 其它策略自定义")
    buy_time: str | None = Field(None, description="ISO8601；不传用服务端 now")
    benchmark_code: str = Field("sh000300", description="基准代码")
    planned_hold_days: int = Field(30, ge=1, le=365)
    signal: dict | None = Field(default=None, description="raw signal payload，落 paper_position_signals.raw_signal_json")
    run_id: int | None = Field(None, description="可选：传 prior import_run 返回的 id；不传则按 (strategy, trade_date) 复用最近一条 run，或 fallback 创建占位 run")

class ClosePositionPayload(BaseModel):
    """显式平仓（外部策略决定卖出时调用）。"""
    sell_price: float = Field(..., gt=0)
    sell_time: str | None = None
    close_reason: str = Field("external close", max_length=200)
    quantity: int | None = Field(None, gt=0, description="可选：只卖出指定股数；不传则整笔平仓")

@router.post("/runs/import", dependencies=_AUTH)
def api_paper_trade_import_run(payload: ImportRunPayload):
    """创建一条外部策略的 strategy_run。返回的 id 适合作为多笔 import_position 的 run_id。"""
    try:
        run_id = create_strategy_run(
            trade_date=payload.trade_date,
            result=payload.summary or {"core": [], "watch": [], "report_path": None, "imported": True},
            strategy_name=payload.strategy_name,
            strategy_version=payload.strategy_version,
        )
        return {"ok": True, "run_id": run_id}
    except Exception as e:
        return safe_error("import_run_failed", e)

@router.post("/positions/import", dependencies=_AUTH)
def api_paper_trade_import_position(payload: ImportPositionPayload):
    """喂入外部策略的一笔买入持仓。已 open 的相同 (strategy, symbol) 会被去重并返回 created=False。"""
    try:
        result = import_external_position(
            strategy_name=payload.strategy_name,
            strategy_version=payload.strategy_version,
            trade_date=payload.trade_date,
            symbol=payload.symbol,
            stock_name=payload.stock_name,
            buy_price=payload.buy_price,
            quantity=payload.quantity,
            pool_type=payload.pool_type,
            buy_time=payload.buy_time,
            benchmark_code=payload.benchmark_code,
            planned_hold_days=payload.planned_hold_days,
            signal=payload.signal,
            run_id=payload.run_id,
        )
        return {"ok": True, **result}
    except ValueError as e:
        return JSONResponse(status_code=400, content={"ok": False, "error": str(e)})
    except Exception as e:
        return safe_error("import_position_failed", e)

@router.post("/positions/{position_id}/close", dependencies=_AUTH)
def api_paper_trade_close_position(position_id: int, payload: ClosePositionPayload):
    """外部策略决定卖出时调用。仅对 status=open 行有效。"""
    try:
        result = close_external_position(
            position_id=position_id,
            sell_price=payload.sell_price,
            sell_time=payload.sell_time,
            close_reason=payload.close_reason,
            quantity=payload.quantity,
        )
        if not result.get("closed") and not result.get("partial_closed"):
            return JSONResponse(status_code=409, content={"ok": False, **result})
        return {"ok": True, **result}
    except Exception as e:
        return safe_error("close_position_failed", e)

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
