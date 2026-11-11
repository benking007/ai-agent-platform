#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
采集监控：按任务汇总 cron_tasks 与 cron_logs。只读，不写任何表。

「未按时运行」：启用的任务，按 cron 表达式（Asia/Shanghai）算出不晚于
now - MISSED_GRACE 的最近一个触发点；该点晚于任务建立/最后修改时间，上一条
日志也不是 running，却没有 started_at >= 触发点 - START_SLACK 的日志。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional
from zoneinfo import ZoneInfo

from core.db import get_connection

TZ = ZoneInfo("Asia/Shanghai")
FAILURE_STATUSES = ("failed", "abandoned", "fail", "error", "timeout")
MISSED_GRACE = timedelta(minutes=10)
START_SLACK = timedelta(minutes=1)
ERROR_LINE_LIMIT = 200
ERROR_MSG_LIMIT = 4000
OUTPUT_HEAD_LIMIT = 2000
# 逐级放大往回找触发点的窗口：高频任务在第一档就找到，每年一次的任务落到最后一档。
_LOOKBACKS = (
    timedelta(hours=2),
    timedelta(days=2),
    timedelta(days=9),
    timedelta(days=33),
    timedelta(days=367),
)


def parse_ts(value: Any) -> Optional[datetime]:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)


def fmt_ts(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.astimezone(TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")


def _trigger(cron_expr: str):
    from apscheduler.triggers.cron import CronTrigger

    return CronTrigger.from_crontab(cron_expr, timezone=TZ)


def last_fire_at_or_before(cron_expr: str, cutoff: datetime) -> Optional[datetime]:
    try:
        trigger = _trigger(cron_expr)
    except Exception:  # noqa: BLE001 - 库里的表达式坏了就不判断
        return None
    for back in _LOOKBACKS:
        last = None
        fire = trigger.get_next_fire_time(None, cutoff - back)
        while fire is not None and fire <= cutoff:
            last = fire
            fire = trigger.get_next_fire_time(fire, fire + timedelta(seconds=1))
        if last is not None:
            return last
    return None


def next_fire_after(cron_expr: str, now: datetime) -> Optional[datetime]:
    try:
        return _trigger(cron_expr).get_next_fire_time(None, now)
    except Exception:  # noqa: BLE001
        return None


def _first_line(text: Any, limit: int = ERROR_LINE_LIMIT) -> str:
    lines = str(text or "").strip().splitlines()
    line = lines[0].strip() if lines else ""
    return line if len(line) <= limit else line[:limit] + "…"


def _duration_sec(started: Optional[datetime], finished: Optional[datetime]) -> Optional[int]:
    if started is None or finished is None:
        return None
    return max(0, int((finished - started).total_seconds()))


def _status(value: Any) -> str:
    return str(value or "").strip().lower()


def _latest_log_per_task(conn: Any, columns: str, status_filter: bool) -> dict[int, dict]:
    where = ""
    params: list[Any] = []
    if status_filter:
        where = "WHERE status IN (" + ",".join("?" * len(FAILURE_STATUSES)) + ") "
        params = list(FAILURE_STATUSES)
    cur = conn.execute(
        f"SELECT {columns} FROM cron_logs l JOIN ("
        f"SELECT task_id, MAX(id) AS max_id FROM cron_logs {where}GROUP BY task_id"
        ") m ON l.id = m.max_id",
        params,
    )
    return {int(r["task_id"]): dict(r) for r in cur.fetchall()}


def _window_counts(conn: Any, since: datetime) -> dict[int, tuple[int, int]]:
    marks = ",".join("?" * len(FAILURE_STATUSES))
    cur = conn.execute(
        "SELECT task_id, COUNT(*) AS runs, "
        f"SUM(CASE WHEN status IN ({marks}) THEN 1 ELSE 0 END) AS failures "
        "FROM cron_logs WHERE started_at >= ? GROUP BY task_id",
        [*FAILURE_STATUSES, fmt_ts(since)],
    )
    return {
        int(r["task_id"]): (int(r["runs"] or 0), int(r["failures"] or 0))
        for r in cur.fetchall()
    }


def is_missed(
    task: dict,
    last: Optional[dict],
    expected: Optional[datetime],
) -> bool:
    if not int(task.get("enabled") or 0) or expected is None:
        return False
    for key in ("created_at", "updated_at"):
        changed = parse_ts(task.get(key))
        if changed is not None and changed > expected:
            return False
    if last is None:
        return True
    if _status(last.get("status")) == "running":
        return False
    started = parse_ts(last.get("started_at"))
    return started is None or started < expected - START_SLACK


def _state(enabled: bool, last_status: Optional[str], missed: bool) -> str:
    if not enabled:
        return "disabled"
    if last_status == "running":
        return "running"
    if missed:
        return "missed"
    if last_status in FAILURE_STATUSES:
        return "failed"
    if last_status is None:
        return "never"
    return "ok"


def build_monitor(
    days: int = 7,
    now: Optional[datetime] = None,
    db_path: Optional[str] = None,
) -> dict[str, Any]:
    current = (now or datetime.now(TZ)).astimezone(TZ)
    conn = get_connection(db_path)
    try:
        tasks = [
            dict(r)
            for r in conn.execute(
                "SELECT id, source_id, label, cron_expr, enabled, created_at, updated_at "
                "FROM cron_tasks ORDER BY id"
            ).fetchall()
        ]
        latest = _latest_log_per_task(
            conn, "l.id, l.task_id, l.started_at, l.finished_at, l.status", False
        )
        failures = _latest_log_per_task(
            conn, "l.id, l.task_id, l.started_at, l.finished_at, l.status, l.error_msg", True
        )
        counts = _window_counts(conn, current - timedelta(days=days))
    finally:
        conn.close()

    try:
        from cron.scheduler import task_next_run_times

        scheduled = task_next_run_times()
    except Exception:  # noqa: BLE001 - 没装 apscheduler 时按表达式算
        scheduled = None

    cutoff = current - MISSED_GRACE
    rows = []
    for task in tasks:
        task_id = int(task["id"])
        enabled = bool(int(task.get("enabled") or 0))
        cron_expr = str(task.get("cron_expr") or "")
        last = latest.get(task_id)
        last_status = _status(last.get("status")) if last else None
        started = parse_ts(last.get("started_at")) if last else None
        finished = parse_ts(last.get("finished_at")) if last else None
        expected = last_fire_at_or_before(cron_expr, cutoff) if enabled else None
        missed = is_missed(task, last, expected)

        next_run = None
        in_scheduler = None
        if enabled:
            if scheduled is not None:
                in_scheduler = task_id in scheduled
                next_run = scheduled.get(task_id)
            else:
                next_run = next_fire_after(cron_expr, current)

        fail = failures.get(task_id)
        runs, failed_count = counts.get(task_id, (0, 0))
        error_line = _first_line(fail.get("error_msg")) if fail else ""
        rows.append(
            {
                "id": task_id,
                "source_id": task.get("source_id"),
                "label": task.get("label") or "",
                "cron_expr": cron_expr,
                "enabled": enabled,
                "state": _state(enabled, last_status, missed),
                "last_log_id": last.get("id") if last else None,
                "last_started_at": fmt_ts(started),
                "last_finished_at": fmt_ts(finished),
                "last_status": last_status,
                "duration_sec": _duration_sec(started, finished),
                "running_for_sec": (
                    _duration_sec(started, current) if last_status == "running" else None
                ),
                "expected_at": fmt_ts(expected),
                "missed": missed,
                "next_run_at": fmt_ts(parse_ts(next_run)),
                "in_scheduler": in_scheduler,
                "runs_recent": runs,
                "failures_recent": failed_count,
                "last_error_at": fmt_ts(
                    parse_ts(fail.get("finished_at")) or parse_ts(fail.get("started_at"))
                ) if fail else None,
                "last_error_line": error_line,
                "last_error_memory_cap": error_line.startswith("内存上限"),
            }
        )
    return {
        "generated_at": fmt_ts(current),
        "days": days,
        "grace_minutes": int(MISSED_GRACE.total_seconds() // 60),
        "scheduler_running": scheduled is not None,
        "tasks": rows,
    }


def task_logs(task_id: int, limit: int = 30, db_path: Optional[str] = None) -> Optional[dict]:
    conn = get_connection(db_path)
    try:
        task = conn.execute(
            "SELECT id, source_id, label, cron_expr, enabled FROM cron_tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
        if not task:
            return None
        cur = conn.execute(
            "SELECT id, started_at, finished_at, status, "
            f"SUBSTR(error_msg, 1, {ERROR_MSG_LIMIT}) AS error_msg, "
            f"SUBSTR(output, 1, {OUTPUT_HEAD_LIMIT}) AS output_head "
            "FROM cron_logs WHERE task_id = ? ORDER BY id DESC LIMIT ?",
            (task_id, limit),
        )
        logs = []
        for r in cur.fetchall():
            row = dict(r)
            started = parse_ts(row.get("started_at"))
            finished = parse_ts(row.get("finished_at"))
            logs.append(
                {
                    "id": row["id"],
                    "started_at": fmt_ts(started),
                    "finished_at": fmt_ts(finished),
                    "status": _status(row.get("status")),
                    "duration_sec": _duration_sec(started, finished),
                    "error_msg": row.get("error_msg") or "",
                    "output_head": row.get("output_head") or "",
                }
            )
    finally:
        conn.close()
    task = dict(task)
    task["enabled"] = bool(int(task.get("enabled") or 0))
    return {"task": task, "logs": logs}
