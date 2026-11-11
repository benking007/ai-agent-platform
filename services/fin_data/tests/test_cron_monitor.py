"""采集监控汇总：未按时运行判断、失败统计、日志接口只读。只用临时 SQLite。"""

from __future__ import annotations

import sqlite3
from datetime import datetime

import pytest

pytest.importorskip("apscheduler")

ADMIN = {"X-Admin-Password": "test-admin-password"}
NOW = datetime.fromisoformat("2026-11-11T17:20:00+08:00")  # 周三


@pytest.fixture
def db(tmp_path, monkeypatch):
    import core.db_connection as db_connection
    from cron import cron_store, scheduler

    path = str(tmp_path / "fin_data.db")
    monkeypatch.setattr(db_connection, "DB_SQLITE_PATH", path)
    monkeypatch.setattr(db_connection, "is_mysql", lambda: False)
    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", ADMIN["X-Admin-Password"])
    monkeypatch.setattr(scheduler, "_scheduler", None)
    cron_store.init_cron_tables()
    return path


def _task(path, source_id, cron_expr, *, enabled=1, created="2026-11-01T00:00:00+08:00", label=None):
    conn = sqlite3.connect(path)
    try:
        cur = conn.execute(
            "INSERT INTO cron_tasks (source_id, label, cron_expr, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (source_id, label or source_id, cron_expr, enabled, created, created),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _log(path, task_id, started, status, *, finished=None, error="", output=""):
    conn = sqlite3.connect(path)
    try:
        cur = conn.execute(
            "INSERT INTO cron_logs (task_id, started_at, finished_at, status, output, error_msg) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, started, finished, status, output, error),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _snapshot(path):
    conn = sqlite3.connect(path)
    try:
        return (
            conn.execute("SELECT * FROM cron_tasks ORDER BY id").fetchall(),
            conn.execute("SELECT * FROM cron_logs ORDER BY id").fetchall(),
        )
    finally:
        conn.close()


def _by_source(data):
    return {row["source_id"]: row for row in data["tasks"]}


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from routes.cron_routes import build_router

    router, available = build_router()
    assert available
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def test_last_fire_handles_weekday_and_yearly_expressions():
    from cron.monitor import last_fire_at_or_before

    # APScheduler 的星期 0 是周一；周三 17:20 往回最近的周一 02:04。
    assert last_fire_at_or_before("4 2 * * 0,3", NOW).isoformat() == "2026-11-09T02:04:00+08:00"
    assert last_fire_at_or_before("3 5,17 * * *", NOW).isoformat() == "2026-11-11T17:03:00+08:00"
    assert last_fire_at_or_before("0 9 5 1 *", NOW).isoformat() == "2026-01-05T09:00:00+08:00"
    assert last_fire_at_or_before("*/2 9-11,13-15 * * 0-4", NOW).isoformat() == "2026-11-11T15:58:00+08:00"
    assert last_fire_at_or_before("not a cron", NOW) is None


def test_monitor_states(db):
    from cron.monitor import build_monitor

    ok = _task(db, "ok_task", "3 5,17 * * *")
    _log(db, ok, "2026-11-11T17:03:00+08:00", "success", finished="2026-11-11T17:04:30+08:00")

    missed = _task(db, "missed_task", "3 5,17 * * *")
    _log(db, missed, "2026-11-11T05:03:00+08:00", "success", finished="2026-11-11T05:04:00+08:00")

    failed = _task(db, "failed_task", "3 5,17 * * *")
    _log(db, failed, "2026-11-10T17:03:00+08:00", "failed", finished="2026-11-10T17:05:00+08:00",
         error="exit code 1: boom")
    _log(db, failed, "2026-11-11T05:03:00+08:00", "success", finished="2026-11-11T05:04:00+08:00")
    _log(db, failed, "2026-11-11T17:03:00+08:00", "failed", finished="2026-11-11T17:03:09+08:00",
         error="内存上限: 子进程地址空间超过 1073741824 字节\nTraceback ...")

    running = _task(db, "running_task", "*/6 16-23 * * 0-4")
    _log(db, running, "2026-11-11T16:30:00+08:00", "running")

    disabled = _task(db, "disabled_task", "40 15 * * 0-4", enabled=0)
    _log(db, disabled, "2026-10-01T15:40:00+08:00", "failed", error="old")

    _task(db, "never_task", "0 4 1 * *", created="2026-11-11T08:00:00+08:00")
    _task(db, "never_missed", "0 4 1 * *", created="2026-10-01T00:00:00+08:00")
    skipped = _task(db, "skipped_task", "3 5,17 * * *")
    _log(db, skipped, "2026-11-11T17:03:01+08:00", "skipped", finished="2026-11-11T17:03:01+08:00")

    before = _snapshot(db)
    data = build_monitor(days=7, now=NOW)
    assert _snapshot(db) == before
    rows = _by_source(data)

    assert data["scheduler_running"] is False
    assert rows["ok_task"]["state"] == "ok"
    assert rows["ok_task"]["duration_sec"] == 90
    assert rows["ok_task"]["next_run_at"] == "2026-11-12T05:03:00+08:00"
    assert rows["ok_task"]["in_scheduler"] is None

    assert rows["missed_task"]["state"] == "missed"
    assert rows["missed_task"]["expected_at"] == "2026-11-11T17:03:00+08:00"

    f = rows["failed_task"]
    assert f["state"] == "failed"
    assert (f["runs_recent"], f["failures_recent"]) == (3, 2)
    assert f["last_error_line"].startswith("内存上限")
    assert "Traceback" not in f["last_error_line"]
    assert f["last_error_memory_cap"] is True
    assert f["last_error_at"] == "2026-11-11T17:03:09+08:00"

    r = rows["running_task"]
    assert (r["state"], r["missed"], r["running_for_sec"]) == ("running", False, 50 * 60)

    d = rows["disabled_task"]
    assert (d["state"], d["missed"], d["next_run_at"], d["expected_at"]) == ("disabled", False, None, None)
    assert d["failures_recent"] == 0 and d["last_error_line"] == "old"

    assert rows["never_task"]["state"] == "never"
    assert rows["never_missed"]["state"] == "missed"
    assert rows["skipped_task"]["state"] == "ok"


def test_grace_period_before_flagging(db):
    from cron.monitor import build_monitor

    task = _task(db, "late", "15 17 * * *")
    _log(db, task, "2026-11-10T17:15:00+08:00", "success", finished="2026-11-10T17:15:05+08:00")
    # 17:15 才过去 5 分钟，还在宽限内，按昨天的触发点判断。
    assert _by_source(build_monitor(now=NOW))["late"]["state"] == "ok"


def test_scheduler_next_run_and_missing_job(db, monkeypatch):
    from cron import scheduler
    from cron.monitor import build_monitor

    on = _task(db, "on", "3 5,17 * * *")
    _task(db, "lost", "3 5,17 * * *")
    nxt = datetime.fromisoformat("2026-11-12T05:03:00+08:00")
    monkeypatch.setattr(scheduler, "task_next_run_times", lambda: {on: nxt})
    data = build_monitor(now=NOW)
    rows = _by_source(data)
    assert data["scheduler_running"] is True
    assert (rows["on"]["in_scheduler"], rows["on"]["next_run_at"]) == (True, "2026-11-12T05:03:00+08:00")
    assert (rows["lost"]["in_scheduler"], rows["lost"]["next_run_at"]) == (False, None)


def test_monitor_routes_require_admin_and_are_read_only(db):
    task = _task(db, "ths_flash", "3,13,23,33,43,53 * * * *", label="同花快讯")
    for i in range(3):
        _log(db, task, f"2026-11-11T17:{i:02d}:00+08:00", "failed",
             finished=f"2026-11-11T17:{i:02d}:07+08:00", error="x" * 5000, output="y" * 5000)

    client = _client()
    assert client.get("/api/v1/cron/monitor").status_code == 401
    assert client.get(f"/api/v1/cron/monitor/{task}/logs").status_code == 401

    before = _snapshot(db)
    resp = client.get("/api/v1/cron/monitor?days=1", headers=ADMIN)
    assert resp.status_code == 200, resp.text
    assert resp.json()["days"] == 1
    assert [t["source_id"] for t in resp.json()["tasks"]] == ["ths_flash"]

    resp = client.get(f"/api/v1/cron/monitor/{task}/logs?limit=2", headers=ADMIN)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["task"]["label"] == "同花快讯" and body["task"]["enabled"] is True
    assert len(body["logs"]) == 2
    first = body["logs"][0]
    assert first["started_at"] == "2026-11-11T17:02:00+08:00"
    assert first["duration_sec"] == 7
    assert len(first["error_msg"]) == 4000 and len(first["output_head"]) == 2000
    assert _snapshot(db) == before

    assert client.get("/api/v1/cron/monitor/999/logs", headers=ADMIN).status_code == 404
    assert client.get("/api/v1/cron/monitor?days=0", headers=ADMIN).status_code == 422
    assert client.post("/api/v1/cron/monitor", headers=ADMIN).status_code == 405
