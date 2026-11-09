"""内置定时任务 seed 只补缺、不覆盖运维改动；管理接口改动不被 reload/重启打回。只用临时 SQLite。"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ADMIN = {"X-Admin-Password": "test-admin-password"}

LEGACY_CRON_SCHEMA = """
CREATE TABLE cron_tasks (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id     TEXT NOT NULL,
    label         TEXT,
    cron_expr     TEXT NOT NULL,
    enabled       INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE TABLE cron_logs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id      INTEGER NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL,
    output       TEXT,
    error_msg    TEXT,
    FOREIGN KEY (task_id) REFERENCES cron_tasks(id)
);
CREATE INDEX idx_cron_logs_task_id ON cron_logs(task_id);
"""


@pytest.fixture
def default_db(tmp_path, monkeypatch):
    """把 db_path=None 的默认库指到临时 SQLite，并给每个用例一个干净的调度器。"""
    import core.db_connection as db_connection
    from cron import scheduler

    path = str(tmp_path / "fin_data.db")
    monkeypatch.setattr(db_connection, "DB_SQLITE_PATH", path)
    monkeypatch.setattr(db_connection, "is_mysql", lambda: False)
    monkeypatch.setenv("FIN_DATA_ADMIN_PASSWORD", ADMIN["X-Admin-Password"])
    monkeypatch.setattr(scheduler, "_register_ops_cron", lambda _sched: None)
    monkeypatch.setattr(scheduler, "_register_versioned_sync_cron", lambda _sched: 0)
    monkeypatch.setattr(scheduler, "_register_cron_log_sweeper", lambda _sched: None)
    monkeypatch.setattr(scheduler, "_start_ops_engine", lambda _sched: None)
    monkeypatch.setattr(scheduler, "_scheduler", None)
    yield path
    scheduler.shutdown_scheduler()


def _rows(path: str, source_id: str) -> list[dict]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM cron_tasks WHERE source_id = ? ORDER BY id", (source_id,)
            ).fetchall()
        ]
    finally:
        conn.close()


def _row(path: str, source_id: str) -> dict:
    rows = _rows(path, source_id)
    assert len(rows) == 1, rows
    return rows[0]


def _client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from routes.cron_routes import build_router

    router, available = build_router()
    assert available
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _bump_builtin(monkeypatch, key: str, **changes) -> None:
    from cron import cron_store

    spec = dict(cron_store.BUILTIN_CRON_TASKS[key])
    spec.update(changes)
    monkeypatch.setitem(cron_store.BUILTIN_CRON_TASKS, key, spec)


def _restart() -> None:
    from cron import scheduler

    scheduler.shutdown_scheduler()
    scheduler.start_scheduler()


def test_init_cron_tables_is_ddl_only_and_seed_is_idempotent(default_db):
    from cron import cron_store

    cron_store.init_cron_tables()
    assert cron_store.list_tasks() == []

    first = cron_store.seed_builtin_cron_tasks()
    assert first["inserted"] == len(cron_store.BUILTIN_CRON_TASKS)
    before = cron_store.list_tasks()
    assert len(before) == len(cron_store.BUILTIN_CRON_TASKS)

    second = cron_store.seed_builtin_cron_tasks()
    assert second == {"inserted": 0, "adopted": 0, "upgraded": 0, "kept_operator_edit": 0}
    assert cron_store.list_tasks() == before


def test_builtin_tasks_have_no_preserve_enabled_flag():
    from cron import cron_store

    assert not any("preserve_enabled" in cfg for cfg in cron_store.BUILTIN_CRON_TASKS.values())


def test_patch_disable_survives_reload_and_restart(default_db):
    pytest.importorskip("apscheduler")
    from cron import cron_store, scheduler

    scheduler.start_scheduler()
    task = _row(default_db, "ths_flash")
    job_id = f"task_{task['id']}"
    assert scheduler.get_scheduler().get_job(job_id) is not None
    other = _row(default_db, "yp_topic")

    client = _client()
    resp = client.patch(
        f"/api/v1/cron/tasks/{task['id']}",
        json={"enabled": False, "cron_expr": "0 9 * * 0-4"},
        headers=ADMIN,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] == 0
    assert scheduler.get_scheduler().get_job(job_id) is None
    assert scheduler.get_scheduler().get_job(f"task_{other['id']}") is not None

    # 其它路径（写日志、按 source 查询、全量 reload）都不能把改动打回。
    cron_store.add_log(other["id"])
    cron_store.get_task_by_source("ths_flash")
    scheduler.reload_jobs()
    after_reload = _row(default_db, "ths_flash")
    assert (after_reload["enabled"], after_reload["cron_expr"]) == (0, "0 9 * * 0-4")
    assert scheduler.get_scheduler().get_job(job_id) is None

    _restart()
    after_restart = _row(default_db, "ths_flash")
    assert (after_restart["enabled"], after_restart["cron_expr"]) == (0, "0 9 * * 0-4")
    assert scheduler.get_scheduler().get_job(job_id) is None

    resp = client.patch(f"/api/v1/cron/tasks/{task['id']}", json={"enabled": True}, headers=ADMIN)
    assert resp.status_code == 200, resp.text
    job = scheduler.get_scheduler().get_job(job_id)
    assert job is not None and "hour='9'" in str(job.trigger)
    _restart()
    assert _row(default_db, "ths_flash")["enabled"] == 1


def test_patch_rejects_invalid_cron_without_writing(default_db):
    pytest.importorskip("apscheduler")
    from cron import cron_store

    cron_store.seed_builtin_cron_tasks()
    task = _row(default_db, "yp_topic")
    resp = _client().patch(
        f"/api/v1/cron/tasks/{task['id']}", json={"cron_expr": "every day"}, headers=ADMIN
    )
    assert resp.status_code == 400
    assert _row(default_db, "yp_topic")["cron_expr"] == task["cron_expr"]


def test_operator_edited_cron_survives_builtin_version_bump(default_db, monkeypatch):
    from cron import cron_store

    cron_store.seed_builtin_cron_tasks()
    task = _row(default_db, "kaipanla_daily")
    cron_store.update_task(task["id"], cron_expr="0 20 * * 0-4")

    _bump_builtin(monkeypatch, "kaipanla_daily", cron_expr="*/5 16-23 * * 0-4", label="新标签")
    stats = cron_store.seed_builtin_cron_tasks()

    assert stats["kept_operator_edit"] == 1 and stats["upgraded"] == 0
    row = _row(default_db, "kaipanla_daily")
    assert (row["cron_expr"], row["label"], row["enabled"]) == ("0 20 * * 0-4", task["label"], 1)


def test_unedited_row_follows_builtin_bump_but_keeps_enabled(default_db, monkeypatch):
    from cron import cron_store

    cron_store.seed_builtin_cron_tasks()
    task = _row(default_db, "ths_flash")
    cron_store.update_task(task["id"], enabled=False)

    _bump_builtin(monkeypatch, "ths_flash", cron_expr="5,35 * * * *", label="同花快讯（半小时）")
    stats = cron_store.seed_builtin_cron_tasks()

    assert stats["upgraded"] == 1
    row = _row(default_db, "ths_flash")
    assert (row["cron_expr"], row["label"], row["enabled"]) == ("5,35 * * * *", "同花快讯（半小时）", 0)
    assert cron_store.seed_builtin_cron_tasks()["upgraded"] == 0


def test_deleted_builtin_comes_back_enabled_only_on_seed(default_db):
    from cron import cron_store

    cron_store.seed_builtin_cron_tasks()
    task = _row(default_db, "sentiment_popular")
    assert cron_store.delete_task(task["id"]) is True
    cron_store.init_cron_tables()
    assert _rows(default_db, "sentiment_popular") == []
    cron_store.seed_builtin_cron_tasks()
    assert _row(default_db, "sentiment_popular")["enabled"] == 1


def test_legacy_rows_are_adopted_without_modification(default_db, monkeypatch):
    from cron import cron_store

    conn = sqlite3.connect(default_db)
    conn.executescript(LEGACY_CRON_SCHEMA)
    legacy = [
        ("ths_flash", cron_store.BUILTIN_CRON_TASKS["ths_flash"]["label"], "0 9 * * 0-4", 0),
        ("yp_topic", cron_store.BUILTIN_CRON_TASKS["yp_topic"]["label"],
         cron_store.BUILTIN_CRON_TASKS["yp_topic"]["cron_expr"], 1),
        ("redk_daily_check", "am", "0 10,11 * * 0-4", 1),
        ("redk_daily_check", "pm", "30 13,14 * * 0-4", 0),
        ("kline_stats", cron_store.BUILTIN_CRON_TASKS["kline_stats"]["label"],
         cron_store.BUILTIN_CRON_TASKS["kline_stats"]["cron_expr"], 1),
    ]
    conn.executemany(
        "INSERT INTO cron_tasks (source_id, label, cron_expr, enabled, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 'legacy', 'legacy')",
        legacy,
    )
    conn.execute("INSERT INTO cron_logs (task_id, started_at, status) VALUES (1, 't', 'success')")
    conn.commit()
    conn.close()

    stats = cron_store.seed_builtin_cron_tasks()
    assert stats["adopted"] == len(legacy)
    assert stats["inserted"] == len(cron_store.BUILTIN_CRON_TASKS) - len(legacy)

    ths = _row(default_db, "ths_flash")
    assert (ths["cron_expr"], ths["enabled"], ths["updated_at"]) == ("0 9 * * 0-4", 0, "legacy")
    assert ths["builtin_key"] == "ths_flash"
    am, pm = _rows(default_db, "redk_daily_check")
    assert (am["builtin_key"], pm["builtin_key"]) == ("redk_daily_check", "redk_daily_check_pm")
    assert (pm["label"], pm["enabled"]) == ("pm", 0)
    kline = _rows(default_db, "kline_stats")
    assert [r["builtin_key"] for r in kline] == ["kline_stats", "kline_stats_recalibrate"]
    assert kline[1]["cron_expr"] == "30 22 * * 0-4"

    # 老行与当时定义一致才算没改过：定义变了跟进；不一致的冻结。
    _bump_builtin(monkeypatch, "yp_topic", cron_expr="20 15,18 * * 0-4")
    _bump_builtin(monkeypatch, "ths_flash", cron_expr="1,31 * * * *")
    stats = cron_store.seed_builtin_cron_tasks()
    assert (stats["upgraded"], stats["kept_operator_edit"]) == (1, 1)
    assert _row(default_db, "yp_topic")["cron_expr"] == "20 15,18 * * 0-4"
    assert _row(default_db, "ths_flash")["cron_expr"] == "0 9 * * 0-4"

    # 认领之后运维自建的同 source 行不会被认成内置任务。
    extra = cron_store.create_task("yp_topic", "0 12 * * *", label="manual")
    cron_store.seed_builtin_cron_tasks()
    assert _row_by_id(default_db, extra["id"])["builtin_key"] is None

    conn = sqlite3.connect(default_db)
    try:
        fks = conn.execute("PRAGMA foreign_key_list(cron_logs)").fetchall()
        assert [(r[2], r[6]) for r in fks] == [("cron_tasks", "CASCADE")]
        assert conn.execute("SELECT COUNT(*) FROM cron_logs").fetchone()[0] == 1
        cols = {r[1] for r in conn.execute("PRAGMA table_info(cron_logs)")}
        assert "stderr_output" in cols
    finally:
        conn.close()
    assert cron_store.delete_task(ths["id"]) is True


def _row_by_id(path: str, task_id: int) -> dict:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return dict(conn.execute("SELECT * FROM cron_tasks WHERE id = ?", (task_id,)).fetchone())
    finally:
        conn.close()


def test_delete_task_with_logs(default_db):
    pytest.importorskip("apscheduler")
    from cron import cron_store, scheduler

    cron_store.init_cron_tables()
    task = cron_store.create_task("ths_flash", "3 * * * *", label="tmp")
    log_id = cron_store.add_log(task["id"])
    cron_store.update_log(log_id, "success", output="ok")
    scheduler.reschedule_task(task["id"])
    assert scheduler.get_scheduler().get_job(f"task_{task['id']}") is not None

    client = _client()
    resp = client.delete(f"/api/v1/cron/tasks/{task['id']}", headers=ADMIN)
    assert resp.status_code == 200, resp.text
    assert cron_store.get_task(task["id"]) is None
    assert cron_store.get_log(log_id) is None
    assert scheduler.get_scheduler().get_job(f"task_{task['id']}") is None
    assert client.delete(f"/api/v1/cron/tasks/{task['id']}", headers=ADMIN).status_code == 404


def test_delete_cascades_at_database_level(default_db):
    from cron import cron_store

    cron_store.init_cron_tables()
    task = cron_store.create_task("ths_flash", "3 * * * *", label="tmp")
    cron_store.add_log(task["id"])
    conn = sqlite3.connect(default_db)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM cron_tasks WHERE id = ?", (task["id"],))
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM cron_logs").fetchone()[0] == 0
    finally:
        conn.close()


def test_delete_route_maps_integrity_error_to_409(default_db, monkeypatch):
    from cron import cron_store

    def broken_delete(_task_id, db_path=None):
        raise sqlite3.IntegrityError("FOREIGN KEY constraint failed")

    monkeypatch.setattr(cron_store, "delete_task", broken_delete)
    resp = _client().delete("/api/v1/cron/tasks/1", headers=ADMIN)
    assert resp.status_code == 409
    assert "FOREIGN KEY" in resp.json()["detail"]


def _crontab_entries() -> list[str]:
    text = (ROOT / "cron" / "fin_data_crontab.txt").read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def test_crontab_sets_shell_and_timezone():
    entries = _crontab_entries()
    assert "SHELL=/bin/bash" in entries
    assert "CRON_TZ=Asia/Shanghai" in entries
    assert entries.index("SHELL=/bin/bash") < next(
        i for i, line in enumerate(entries) if re.match(r"^[\d*]", line)
    )


def test_crontab_does_not_duplicate_scheduler_commands():
    from cron import cron_store

    targets = {"app.open_data.product_worker"}
    for cmd in cron_store.SOURCE_COMMANDS.values():
        for i, arg in enumerate(cmd):
            if arg == "-m" and i + 1 < len(cmd):
                targets.add(cmd[i + 1])
            elif arg.endswith(".py") and "/" in arg:
                targets.add(arg.lstrip("./").split("../", 1)[-1])
    jobs = [line for line in _crontab_entries() if re.match(r"^[\d*]", line)]
    assert jobs
    for line in jobs:
        hits = sorted(t for t in targets if t in line)
        assert not hits, f"crontab 与 APScheduler 重复: {hits} <- {line}"
        minute = line.split()[0]
        step = re.fullmatch(r"\*/(\d+)", minute)
        assert not step or 60 % int(step.group(1)) == 0, line
