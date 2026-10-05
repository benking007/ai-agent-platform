#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ops.jobs CRUD + 状态机 + 断点 cursor + 心跳 + 日志/阶段。

状态机：
  create → pending → running ⇄ paused → done / failed / cancelled
  failed + retry → pending（retry_count+1）
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional

from core.db_connection import get_connection

BEIJING_TZ = timezone(timedelta(hours=8))

JOB_TYPES = ("full_build", "incremental", "backfill", "refresh")
JOB_STATUSES = ("pending", "running", "paused", "failed", "done", "cancelled")

# type 别名 → (type, scope)，兼容注册表里的任务名
TYPE_ALIASES = {
    "backfill_daily_kline": ("backfill", "daily_kline"),
    "incremental_daily": ("incremental", "daily_kline"),
    "refresh_snapshot": ("refresh", "snapshot"),
}

TRANSITIONS: dict[str, set[str]] = {
    "pending": {"running", "paused", "cancelled"},
    "running": {"paused", "done", "failed", "cancelled"},
    "paused": {"pending", "cancelled"},
    "failed": {"pending"},
    "done": set(),
    "cancelled": set(),
}

_JOB_COLS = (
    "id", "type", "scope", "status", "progress", "total", "done", "error",
    "last_cursor", "processed_key", "retry_count", "max_retry", "priority",
    "depends_on", "cron_expr", "params", "started_at", "finished_at",
    "heartbeat_at", "log", "created_at", "updated_at",
)


def _now() -> datetime:
    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def _dumps(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, str):
        return val
    return json.dumps(val, ensure_ascii=False, default=str)


def _loads(val: Any) -> Any:
    if val is None or val == "":
        return None
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, (bytes, bytearray)):
        val = val.decode("utf-8")
    try:
        return json.loads(val)
    except (TypeError, ValueError):
        return val


def _jsonable(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, date):
        return val.isoformat()
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", errors="replace")
    return val


def _row_to_job(row: Any) -> dict[str, Any]:
    if row is None:
        return {}
    data = dict(row) if not isinstance(row, dict) else dict(row)
    out: dict[str, Any] = {}
    for k in _JOB_COLS:
        if k not in data:
            continue
        v = data[k]
        if k in ("last_cursor", "depends_on", "params"):
            out[k] = _loads(v)
        else:
            out[k] = _jsonable(v)
    return out


def _conn():
    return get_connection()


def normalize_type_scope(job_type: str, scope: Optional[str]) -> tuple[str, str]:
    raw = (job_type or "").strip()
    if raw in TYPE_ALIASES:
        aliased_type, aliased_scope = TYPE_ALIASES[raw]
        return aliased_type, (scope or aliased_scope)
    if raw not in JOB_TYPES:
        raise ValueError(f"非法 type: {job_type!r}，允许 {JOB_TYPES} 或 {tuple(TYPE_ALIASES)}")
    sc = (scope or "").strip()
    if not sc:
        raise ValueError("scope 不能为空")
    return raw, sc


def create_job(
    job_type: str,
    scope: Optional[str] = None,
    params: Optional[dict] = None,
    *,
    max_retry: int = 3,
    priority: int = 0,
    depends_on: Optional[list] = None,
    cron_expr: Optional[str] = None,
) -> dict[str, Any]:
    job_type, scope = normalize_type_scope(job_type, scope)
    max_retry = max(0, int(max_retry))
    priority = int(priority)
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO `ops_jobs` "
            "(`type`, `scope`, `status`, `progress`, `total`, `done`, "
            "`retry_count`, `max_retry`, `priority`, `depends_on`, `cron_expr`, `params`) "
            "VALUES (%s, %s, 'pending', 0, 0, 0, 0, %s, %s, %s, %s, %s)",
            (
                job_type,
                scope,
                max_retry,
                priority,
                _dumps(depends_on),
                cron_expr,
                _dumps(params or {}),
            ),
        )
        conn.commit()
        job_id = int(cur.lastrowid)
    finally:
        conn.close()
    job = get_job(job_id)
    append_log(job_id, "INFO", f"created type={job_type} scope={scope}")
    return job


def get_job(job_id: int) -> Optional[dict[str, Any]]:
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM `ops_jobs` WHERE id = %s",
            (int(job_id),),
        )
        row = cur.fetchone()
        return _row_to_job(row) if row else None
    finally:
        conn.close()


def list_jobs(
    *,
    status: Optional[str] = None,
    job_type: Optional[str] = None,
    scope: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    page = max(1, int(page))
    page_size = min(100, max(1, int(page_size)))
    where: list[str] = []
    args: list[Any] = []
    if status:
        where.append("`status` = %s")
        args.append(status)
    if job_type:
        where.append("`type` = %s")
        args.append(job_type)
    if scope:
        where.append("`scope` = %s")
        args.append(scope)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(f"SELECT COUNT(*) AS c FROM `ops_jobs`{clause}", args)
        total = int(cur.fetchone()["c"])
        offset = (page - 1) * page_size
        cur.execute(
            f"SELECT * FROM `ops_jobs`{clause} "
            "ORDER BY id DESC LIMIT %s OFFSET %s",
            args + [page_size, offset],
        )
        items = [_row_to_job(r) for r in cur.fetchall()]
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    finally:
        conn.close()


def _set_status(
    job_id: int,
    new_status: str,
    *,
    expected: Optional[set[str]] = None,
    error: Optional[str] = None,
    finished: bool = False,
) -> Optional[dict[str, Any]]:
    job = get_job(job_id)
    if not job:
        return None
    cur_status = job["status"]
    if expected is not None and cur_status not in expected:
        raise ValueError(f"当前状态 {cur_status} 不允许转到 {new_status}")
    allowed = TRANSITIONS.get(cur_status, set())
    if new_status != cur_status and new_status not in allowed:
        raise ValueError(f"非法状态流转: {cur_status} → {new_status}")
    sets = ["`status` = %s"]
    args: list[Any] = [new_status]
    if error is not None:
        sets.append("`error` = %s")
        args.append(error[:4000] if error else None)
    if new_status == "running" and cur_status != "running":
        sets.append("started_at = COALESCE(started_at, %s)")
        args.append(_now())
        sets.append("heartbeat_at = %s")
        args.append(_now())
    if finished or new_status in ("done", "failed", "cancelled"):
        sets.append("finished_at = %s")
        args.append(_now())
        if new_status == "done":
            sets.append("progress = 100")
    args.append(int(job_id))
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE `ops_jobs` SET {', '.join(sets)} WHERE id = %s",
            args,
        )
        conn.commit()
    finally:
        conn.close()
    return get_job(job_id)


def claim_next_pending(busy_scopes: set[str]) -> Optional[dict[str, Any]]:
    """原子领取一条 pending 任务；同 scope 已在跑的跳过；依赖未完成的跳过。"""
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM `ops_jobs` WHERE `status` = 'pending' "
            "ORDER BY priority DESC, id ASC LIMIT 50"
        )
        candidates = [_row_to_job(r) for r in cur.fetchall()]
    finally:
        conn.close()

    for job in candidates:
        scope = job.get("scope") or ""
        if scope in busy_scopes:
            continue
        if not pending_retry_ready(job):
            continue
        if not _deps_ok(job):
            continue
        if not _cas_status(int(job["id"]), "pending", "running"):
            continue
        claimed = get_job(int(job["id"]))
        if claimed:
            update_heartbeat(int(job["id"]))
        return claimed
    return None


def _deps_ok(job: dict[str, Any]) -> bool:
    deps = job.get("depends_on") or []
    if isinstance(deps, str):
        deps = _loads(deps) or []
    if not deps:
        return True
    for dep_id in deps:
        dep = get_job(int(dep_id))
        if not dep or dep.get("status") != "done":
            return False
    return True


def _cas_status(job_id: int, from_status: str, to_status: str) -> bool:
    now = _now()
    conn = _conn()
    try:
        cur = conn.cursor()
        if to_status == "running":
            cur.execute(
                "UPDATE `ops_jobs` SET `status` = %s, "
                "started_at = COALESCE(started_at, %s), heartbeat_at = %s "
                "WHERE id = %s AND `status` = %s",
                (to_status, now, now, job_id, from_status),
            )
        else:
            cur.execute(
                "UPDATE `ops_jobs` SET `status` = %s "
                "WHERE id = %s AND `status` = %s",
                (to_status, job_id, from_status),
            )
        conn.commit()
        return int(cur.rowcount or 0) > 0
    finally:
        conn.close()


def pause_job(job_id: int) -> dict[str, Any]:
    job = _set_status(job_id, "paused", expected={"pending", "running"})
    if not job:
        raise KeyError(job_id)
    append_log(job_id, "INFO", "paused")
    return job


def resume_job(job_id: int) -> dict[str, Any]:
    job = _set_status(job_id, "pending", expected={"paused"})
    if not job:
        raise KeyError(job_id)
    append_log(job_id, "INFO", "resumed → pending")
    return job


def retry_job(job_id: int) -> dict[str, Any]:
    job = get_job(job_id)
    if not job:
        raise KeyError(job_id)
    if job["status"] != "failed":
        raise ValueError(f"仅 failed 可 retry，当前 {job['status']}")
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `ops_jobs` SET `status` = 'pending', "
            "retry_count = retry_count + 1, `error` = NULL, finished_at = NULL "
            "WHERE id = %s AND `status` = 'failed'",
            (int(job_id),),
        )
        conn.commit()
        if int(cur.rowcount or 0) <= 0:
            raise ValueError("retry 失败：状态已变化")
    finally:
        conn.close()
    append_log(job_id, "INFO", "retry → pending")
    return get_job(job_id)  # type: ignore[return-value]


def cancel_job(job_id: int) -> dict[str, Any]:
    job = _set_status(
        job_id, "cancelled",
        expected={"pending", "running", "paused"},
        finished=True,
    )
    if not job:
        raise KeyError(job_id)
    append_log(job_id, "INFO", "cancelled")
    return job


def mark_done(job_id: int) -> Optional[dict[str, Any]]:
    job = _set_status(job_id, "done", expected={"running"}, finished=True)
    if job:
        append_log(job_id, "INFO", "done")
    return job


def mark_failed(job_id: int, error: str) -> Optional[dict[str, Any]]:
    job = _set_status(job_id, "failed", expected={"running"}, error=error, finished=True)
    if job:
        append_log(job_id, "ERROR", f"failed: {error[:500]}")
    return job


def pending_retry_ready(job: dict[str, Any], now: datetime | None = None) -> bool:
    """False while ``params.retry_not_before`` is still in the future.

    Missing or unparseable values are ready, so a bad stamp cannot stick a
    job in pending forever. The stamp is naive Asia/Shanghai, matching ``_now``.
    """

    params = job.get("params") or {}
    if not isinstance(params, dict):
        return True
    raw = params.get("retry_not_before")
    if not raw:
        return True
    text = str(raw).strip().replace("T", " ")
    if len(text) >= 19:
        text = text[:19]
    try:
        when = datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return True
    current = now if now is not None else _now()
    if current.tzinfo is not None:
        current = current.astimezone(BEIJING_TZ).replace(tzinfo=None)
    return current >= when


def requeue_for_retry(
    job_id: int,
    error: str,
    *,
    delay_seconds: int | None = None,
) -> Optional[dict[str, Any]]:
    job = get_job(job_id)
    if not job or job["status"] != "running":
        return job
    params = dict(job.get("params") or {})
    if delay_seconds is not None and int(delay_seconds) > 0:
        not_before = _now() + timedelta(seconds=int(delay_seconds))
        params["retry_not_before"] = not_before.strftime("%Y-%m-%d %H:%M:%S")
    else:
        params.pop("retry_not_before", None)
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `ops_jobs` SET `status` = 'pending', "
            "retry_count = retry_count + 1, `error` = %s, finished_at = NULL, "
            "`params` = %s "
            "WHERE id = %s AND `status` = 'running'",
            (error[:4000], _dumps(params), int(job_id)),
        )
        conn.commit()
    finally:
        conn.close()
    wait = params.get("retry_not_before")
    append_log(
        job_id,
        "WARN",
        f"requeue retry{f' not_before={wait}' if wait else ''}: {error[:300]}",
    )
    return get_job(job_id)


def update_progress(
    job_id: int,
    *,
    done: Optional[int] = None,
    total: Optional[int] = None,
    last_cursor: Any = None,
    processed_key: Optional[str] = None,
) -> None:
    sets = ["heartbeat_at = %s"]
    args: list[Any] = [_now()]
    if done is not None:
        sets.append("`done` = %s")
        args.append(int(done))
    if total is not None:
        sets.append("`total` = %s")
        args.append(int(total))
    if last_cursor is not None:
        sets.append("last_cursor = %s")
        args.append(_dumps(last_cursor))
    if processed_key is not None:
        sets.append("processed_key = %s")
        args.append(processed_key[:128])
    # progress 由 done/total 推导
    if done is not None or total is not None:
        sets.append(
            "progress = CASE WHEN COALESCE(%s, `total`) > 0 "
            "THEN LEAST(100, ROUND(100 * COALESCE(%s, `done`) / COALESCE(%s, `total`))) "
            "ELSE progress END"
        )
        new_total = total
        new_done = done
        args.extend([new_total, new_done, new_total])
    args.append(int(job_id))
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE `ops_jobs` SET {', '.join(sets)} WHERE id = %s",
            args,
        )
        conn.commit()
    finally:
        conn.close()


def update_heartbeat(job_id: int) -> None:
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "UPDATE `ops_jobs` SET heartbeat_at = %s WHERE id = %s",
            (_now(), int(job_id)),
        )
        conn.commit()
    finally:
        conn.close()


def get_last_cursor(job_id: int) -> Any:
    job = get_job(job_id)
    return None if not job else job.get("last_cursor")


def set_last_cursor(job_id: int, cursor: Any) -> None:
    update_progress(job_id, last_cursor=cursor)


def append_log(
    job_id: int,
    level: str,
    message: str,
    step_id: Optional[int] = None,
) -> None:
    level = (level or "INFO")[:8]
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO `ops_job_logs` (job_id, step_id, `level`, message) "
            "VALUES (%s, %s, %s, %s)",
            (int(job_id), step_id, level, (message or "")[:4000]),
        )
        conn.commit()
    finally:
        conn.close()


def list_logs(
    job_id: int,
    *,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    limit = min(500, max(1, int(limit)))
    offset = max(0, int(offset))
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, job_id, step_id, `level`, message, created_at "
            "FROM `ops_job_logs` WHERE job_id = %s "
            "ORDER BY id DESC LIMIT %s OFFSET %s",
            (int(job_id), limit, offset),
        )
        rows = []
        for r in cur.fetchall():
            rows.append({
                "id": r["id"],
                "job_id": r["job_id"],
                "step_id": r["step_id"],
                "level": r["level"],
                "message": r["message"],
                "created_at": _jsonable(r["created_at"]),
            })
        return rows
    finally:
        conn.close()


def upsert_step(
    job_id: int,
    step_name: str,
    *,
    status: Optional[str] = None,
    progress: Optional[int] = None,
    details: Any = None,
) -> int:
    now = _now()
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id FROM `ops_job_steps` WHERE job_id = %s AND step_name = %s",
            (int(job_id), step_name),
        )
        row = cur.fetchone()
        if row:
            sets = []
            args: list[Any] = []
            if status is not None:
                sets.append("`status` = %s")
                args.append(status)
                if status == "running":
                    sets.append("started_at = COALESCE(started_at, %s)")
                    args.append(now)
                if status in ("done", "failed"):
                    sets.append("finished_at = %s")
                    args.append(now)
            if progress is not None:
                sets.append("progress = %s")
                args.append(int(progress))
            if details is not None:
                sets.append("details = %s")
                args.append(_dumps(details))
            if sets:
                args.append(int(row["id"]))
                cur.execute(
                    f"UPDATE `ops_job_steps` SET {', '.join(sets)} WHERE id = %s",
                    args,
                )
                conn.commit()
            return int(row["id"])
        cur.execute(
            "INSERT INTO `ops_job_steps` "
            "(job_id, step_name, `status`, progress, details, started_at) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (
                int(job_id),
                step_name[:64],
                status,
                int(progress or 0),
                _dumps(details),
                now if status == "running" else None,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def list_steps(job_id: int) -> list[dict[str, Any]]:
    conn = _conn()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, job_id, step_name, `status`, progress, details, "
            "started_at, finished_at FROM `ops_job_steps` "
            "WHERE job_id = %s ORDER BY id ASC",
            (int(job_id),),
        )
        out = []
        for r in cur.fetchall():
            out.append({
                "id": r["id"],
                "job_id": r["job_id"],
                "step_name": r["step_name"],
                "status": r["status"],
                "progress": r["progress"],
                "details": _loads(r["details"]),
                "started_at": _jsonable(r["started_at"]),
                "finished_at": _jsonable(r["finished_at"]),
            })
        return out
    finally:
        conn.close()


def current_step_name(job_id: int) -> Optional[str]:
    steps = list_steps(job_id)
    for s in reversed(steps):
        if s.get("status") == "running":
            return s.get("step_name")
    if steps:
        return steps[-1].get("step_name")
    return None


class JobContext:
    """任务执行体使用的上下文：进度 / 心跳 / 日志 / 协作式 pause。"""

    def __init__(self, job: dict[str, Any]):
        self.job_id = int(job["id"])
        self.job = job

    def refresh(self) -> dict[str, Any]:
        job = get_job(self.job_id)
        if job:
            self.job = job
        return self.job

    def params(self) -> dict[str, Any]:
        p = self.job.get("params") or {}
        return p if isinstance(p, dict) else {}

    def log(self, message: str, level: str = "INFO", step_id: Optional[int] = None) -> None:
        append_log(self.job_id, level, message, step_id=step_id)

    def progress(
        self,
        done: Optional[int] = None,
        total: Optional[int] = None,
        cursor: Any = None,
        processed_key: Optional[str] = None,
    ) -> None:
        update_progress(
            self.job_id,
            done=done,
            total=total,
            last_cursor=cursor,
            processed_key=processed_key,
        )

    def heartbeat(self) -> None:
        update_heartbeat(self.job_id)

    def cursor(self) -> Any:
        return get_last_cursor(self.job_id)

    def save_cursor(self, cursor: Any) -> None:
        set_last_cursor(self.job_id, cursor)

    def step(self, name: str, status: str = "running", **kwargs: Any) -> int:
        return upsert_step(self.job_id, name, status=status, **kwargs)

    def should_yield(self) -> Optional[str]:
        job = self.refresh()
        st = job.get("status")
        if st in ("paused", "cancelled"):
            return st
        return None

    @property
    def max_retry(self) -> int:
        return int(self.job.get("max_retry") or 3)
