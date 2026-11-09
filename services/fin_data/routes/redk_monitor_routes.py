#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Red-K short-wave strategy monitoring API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from routes.cron_routes import require_admin_password
from core.db import get_connection
from services.paper_trade import get_overview_metrics


BEIJING_TZ = timezone(timedelta(hours=8))
STRATEGY_NAME = "redk-short-wave"
STRATEGY_VERSION = os.getenv("REDK_STRATEGY_VERSION", "deepseek-v4-pro")
REDK_SOURCE_IDS = (
    "redk_weekly_buy",
    "redk_daily_check",
    "redk_friday_close",
)
REDK_TASK_IDS = (20, 21, 22)
SOURCE_LABELS = {
    "redk_weekly_buy": "红K短波-周三选股",
    "redk_daily_check": "红K短波-每日风控",
    "redk_friday_close": "红K短波-周五清仓",
}
LOG_PATH = Path(os.getenv("REDK_LOG_PATH", "/tmp/redk_strategy.log"))

router = APIRouter(prefix="/api/v1/redk-short-wave", tags=["redk-short-wave"])
_ADMIN = [Depends(require_admin_password)]


def _now_iso() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _safe_row(row: Any) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _next_run(cron_expr: str | None, enabled: bool) -> str | None:
    if not cron_expr or not enabled:
        return None
    try:
        from apscheduler.triggers.cron import CronTrigger

        tz = ZoneInfo("Asia/Shanghai")
        now = datetime.now(tz)
        trigger = CronTrigger.from_crontab(cron_expr, timezone=tz)
        fire_time = trigger.get_next_fire_time(None, now)
        if not fire_time:
            return None
        return fire_time.strftime("%Y-%m-%dT%H:%M:%S+08:00")
    except Exception:
        return None


def _classify_trade(row: dict[str, Any]) -> str:
    side = str(row.get("side") or "").lower()
    if side == "buy":
        return "pick"
    reason = str(row.get("close_reason") or row.get("remark") or "")
    if "止损" in reason:
        return "stop"
    if "止盈" in reason:
        return "take"
    if "强制" in reason or "兜底" in reason or "time_exit" in reason:
        return "close"
    return "sell"


def _position_profit(pos: dict[str, Any]) -> float:
    buy_price = _safe_float(pos.get("buy_price"))
    latest_price = _safe_float(pos.get("latest_price") or pos.get("sell_price") or buy_price)
    qty = _safe_int(pos.get("quantity"))
    if buy_price <= 0 or latest_price <= 0 or qty <= 0:
        return 0.0
    return (latest_price - buy_price) * qty


def _weekly_profit(conn: Any) -> dict[str, Any]:
    today = datetime.now(BEIJING_TZ).date()
    week_start = today - timedelta(days=today.weekday())
    week_start_s = week_start.strftime("%Y-%m-%d")

    rows = conn.execute(
        """
        SELECT *
        FROM paper_positions
        WHERE strategy_name = ?
          AND (
            buy_time >= ?
            OR sell_time >= ?
            OR updated_at >= ?
          )
        """,
        (STRATEGY_NAME, week_start_s, week_start_s, week_start_s),
    ).fetchall()
    positions = [dict(r) for r in rows]
    profit = round(sum(_position_profit(p) for p in positions), 2)
    cost = 0.0
    for pos in positions:
        cost += _safe_float(pos.get("buy_price")) * _safe_int(pos.get("quantity"))
    return {
        "weekly_profit": profit,
        "weekly_profit_rate": round(profit / cost, 6) if cost > 0 else 0.0,
        "week_start": week_start_s,
    }


def _query_cron_status(conn: Any) -> list[dict[str, Any]]:
    source_placeholders = " OR ".join(["t.source_id = ?"] * len(REDK_SOURCE_IDS))
    id_placeholders = " OR ".join(["t.id = ?"] * len(REDK_TASK_IDS))
    params: list[Any] = [*REDK_SOURCE_IDS, *REDK_TASK_IDS]
    rows = conn.execute(
        f"""
        SELECT
          t.id, t.source_id, t.label, t.cron_expr, t.enabled, t.created_at, t.updated_at,
          l.id AS last_log_id,
          l.started_at AS last_run,
          l.finished_at AS last_finished_at,
          l.status AS last_status,
          l.output AS last_output,
          l.error_msg AS last_error
        FROM cron_tasks t
        LEFT JOIN cron_logs l ON l.id = (
          SELECT l2.id FROM cron_logs l2
          WHERE l2.task_id = t.id
          ORDER BY l2.id DESC LIMIT 1
        )
        WHERE ({source_placeholders}) OR ({id_placeholders})
        ORDER BY t.id ASC
        """,
        params,
    ).fetchall()

    seen: set[int] = set()
    result: list[dict[str, Any]] = []
    for row in rows:
        d = dict(row)
        task_id = int(d.get("id") or 0)
        if task_id in seen:
            continue
        seen.add(task_id)
        source_id = str(d.get("source_id") or "")
        output = str(d.get("last_output") or "")
        error = str(d.get("last_error") or "")
        result.append(
            {
                "id": task_id,
                "source_id": source_id,
                "name": SOURCE_LABELS.get(source_id) or d.get("label") or source_id,
                "label": d.get("label") or "",
                "cron_expr": d.get("cron_expr") or "",
                "enabled": bool(d.get("enabled")),
                "last_log_id": d.get("last_log_id"),
                "last_run": d.get("last_run"),
                "last_finished_at": d.get("last_finished_at"),
                "last_status": d.get("last_status") or "never",
                "last_output_excerpt": output[-2000:] if output else "",
                "last_error": error[-800:] if error else "",
                "next_run": _next_run(d.get("cron_expr"), bool(d.get("enabled"))),
            }
        )
    return result


def _query_positions(conn: Any) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT *
        FROM paper_positions
        WHERE strategy_name = ?
          AND (status = ? OR status = ?)
        ORDER BY buy_time DESC, id DESC
        LIMIT 50
        """,
        (STRATEGY_NAME, "open", "pending_sell"),
    ).fetchall()
    positions: list[dict[str, Any]] = []
    for row in rows:
        pos = dict(row)
        profit = _position_profit(pos)
        buy_cost = _safe_float(pos.get("buy_price")) * _safe_int(pos.get("quantity"))
        pos["unrealized_profit"] = round(profit, 2)
        pos["unrealized_profit_rate"] = round(profit / buy_cost, 6) if buy_cost > 0 else 0.0
        positions.append(pos)
    return positions


def _query_recent_ops(conn: Any) -> list[dict[str, Any]]:
    trade_rows = conn.execute(
        """
        SELECT
          t.id, t.position_id, t.side, t.symbol, t.stock_name, t.trade_time,
          t.price, t.quantity, t.amount, t.remark,
          p.close_reason, p.strategy_name
        FROM paper_trades t
        JOIN paper_positions p ON p.id = t.position_id
        WHERE p.strategy_name = ?
        ORDER BY t.trade_time DESC, t.id DESC
        LIMIT 10
        """,
        (STRATEGY_NAME,),
    ).fetchall()
    run_rows = conn.execute(
        """
        SELECT id, strategy_name, strategy_version, run_time, trade_date, status,
               core_count, watch_count, skipped_count, raw_result_json
        FROM paper_strategy_runs
        WHERE strategy_name = ?
        ORDER BY run_time DESC, id DESC
        LIMIT 5
        """,
        (STRATEGY_NAME,),
    ).fetchall()

    ops: list[dict[str, Any]] = []
    for row in trade_rows:
        d = dict(row)
        action = _classify_trade(d)
        ops.append(
            {
                "type": "trade",
                "action": action,
                "time": d.get("trade_time"),
                "code": d.get("symbol"),
                "name": d.get("stock_name"),
                "price": d.get("price"),
                "quantity": d.get("quantity"),
                "amount": d.get("amount"),
                "reason": d.get("close_reason") or d.get("remark") or "",
                "position_id": d.get("position_id"),
            }
        )
    for row in run_rows:
        d = dict(row)
        raw: dict[str, Any] = {}
        try:
            raw = json.loads(d.get("raw_result_json") or "{}")
        except (TypeError, ValueError):
            raw = {}
        import_result = raw.get("import_result") if isinstance(raw, dict) else {}
        ops.append(
            {
                "type": "run",
                "action": "pick",
                "time": d.get("run_time"),
                "trade_date": d.get("trade_date"),
                "status": d.get("status"),
                "code": "",
                "name": "选股运行",
                "quantity": import_result.get("created") if isinstance(import_result, dict) else None,
                "reason": f"候选 {d.get('core_count') or 0} / 跳过 {d.get('skipped_count') or 0}",
                "run_id": d.get("id"),
            }
        )

    ops.sort(key=lambda x: str(x.get("time") or ""), reverse=True)
    return ops[:5]


def _query_latest_kline_date(conn: Any) -> str | None:
    try:
        row = conn.execute(
            "SELECT MAX(trade_date) AS latest_date FROM `market_kline_stats`"
        ).fetchone()
        if row and row["latest_date"]:
            return str(row["latest_date"])[:10]
    except Exception:
        pass
    row = conn.execute("SELECT MAX(date) AS latest_date FROM kline_stats").fetchone()
    return row["latest_date"] if row and row["latest_date"] else None


def _read_log_tail() -> str:
    try:
        if not LOG_PATH.is_file():
            return ""
        text = LOG_PATH.read_text(encoding="utf-8", errors="replace")
        return text[-6000:]
    except OSError:
        return ""


@router.get("/status")
def api_redk_short_wave_status():
    """Aggregate RedK short-wave status for Dashboard without admin password."""
    data: dict[str, Any] = {
        "ok": True,
        "strategy_name": STRATEGY_NAME,
        "strategy_version": STRATEGY_VERSION,
        "status": "unknown",
        "cron_status": [],
        "positions": [],
        "overview": {
            "total_profit": 0.0,
            "total_profit_rate": 0.0,
            "market_value": 0.0,
            "last_run_time": None,
            "weekly_profit": 0.0,
            "weekly_profit_rate": 0.0,
        },
        "recent_ops": [],
        "kline_date": None,
        "log_tail": "",
        "errors": [],
        "updated_at": _now_iso(),
    }

    conn = get_connection()
    try:
        try:
            data["cron_status"] = _query_cron_status(conn)
            enabled_count = sum(1 for t in data["cron_status"] if t.get("enabled"))
            if enabled_count == len(data["cron_status"]) and enabled_count > 0:
                data["status"] = "running"
            elif enabled_count > 0:
                data["status"] = "partial"
            else:
                data["status"] = "paused"
        except Exception as exc:  # noqa: BLE001
            data["errors"].append(f"cron_status: {exc}")

        try:
            data["positions"] = _query_positions(conn)
        except Exception as exc:  # noqa: BLE001
            data["errors"].append(f"positions: {exc}")

        try:
            overview = get_overview_metrics(strategy_name=STRATEGY_NAME)
            overview["last_run_time"] = overview.get("latest_run_time")
            overview.update(_weekly_profit(conn))
            data["overview"] = overview
        except Exception as exc:  # noqa: BLE001
            data["errors"].append(f"overview: {exc}")

        try:
            data["recent_ops"] = _query_recent_ops(conn)
        except Exception as exc:  # noqa: BLE001
            data["errors"].append(f"recent_ops: {exc}")

        try:
            data["kline_date"] = _query_latest_kline_date(conn)
        except Exception as exc:  # noqa: BLE001
            data["errors"].append(f"kline_date: {exc}")

        data["log_tail"] = _read_log_tail()
        return data
    finally:
        conn.close()


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _run_command(cmd: list[str], timeout: int = 900) -> dict[str, Any]:
    try:
        result = subprocess.run(
            cmd,
            cwd=str(_project_root()),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        output = (result.stdout or "") + (result.stderr or "")
        return {
            "ok": result.returncode == 0,
            "returncode": result.returncode,
            "output": output[-8000:],
        }
    except subprocess.TimeoutExpired as exc:
        output = (exc.stdout or "") + (exc.stderr or "")
        return {"ok": False, "error": "timeout", "output": output[-8000:]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


def _find_task(source_id: str) -> dict[str, Any] | None:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT id, source_id, label, enabled FROM cron_tasks WHERE source_id = ? ORDER BY id DESC LIMIT 1",
            (source_id,),
        ).fetchone()
        return _safe_row(row)
    finally:
        conn.close()


def _run_cron_source(source_id: str) -> dict[str, Any]:
    task = _find_task(source_id)
    if not task:
        return {"ok": False, "error": "task_not_found", "source_id": source_id}
    try:
        from cron.cron_store import run_task_now

        log_id = run_task_now(int(task["id"]))
        return {"ok": True, "source_id": source_id, "task_id": task["id"], "log_id": log_id}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "source_id": source_id, "task_id": task.get("id")}


def _set_redk_tasks_enabled(enabled: bool) -> dict[str, Any]:
    conn = get_connection()
    try:
        source_placeholders = ", ".join("?" for _ in REDK_SOURCE_IDS)
        rows = conn.execute(
            f"""
            SELECT id, source_id, enabled
            FROM cron_tasks
            WHERE source_id IN ({source_placeholders})
            ORDER BY id ASC
            """,
            REDK_SOURCE_IDS,
        ).fetchall()
        tasks = [dict(r) for r in rows]
        now = _now_iso()
        for task in tasks:
            conn.execute(
                "UPDATE cron_tasks SET enabled = ?, updated_at = ? WHERE id = ?",
                (1 if enabled else 0, now, task["id"]),
            )
        conn.commit()
    finally:
        conn.close()
    try:
        from cron.scheduler import reschedule_task

        for task in tasks:
            reschedule_task(int(task["id"]))
    except Exception:
        pass
    return {"ok": True, "enabled": enabled, "count": len(tasks), "tasks": tasks}


@router.post("/actions/dry-run-pick", dependencies=_ADMIN)
def api_redk_dry_run_pick():
    return _run_command([sys.executable, "strategies/redk/weekly_pick_and_buy.py", "--dry-run"])


@router.post("/actions/real-pick", dependencies=_ADMIN)
def api_redk_real_pick():
    return _run_cron_source("redk_weekly_buy")


@router.post("/actions/force-close", dependencies=_ADMIN)
def api_redk_force_close():
    return _run_command([sys.executable, "strategies/redk/friday_force_close.py", "--force"])


@router.post("/actions/pause", dependencies=_ADMIN)
def api_redk_pause():
    return _set_redk_tasks_enabled(False)


@router.post("/actions/resume", dependencies=_ADMIN)
def api_redk_resume():
    return _set_redk_tasks_enabled(True)
