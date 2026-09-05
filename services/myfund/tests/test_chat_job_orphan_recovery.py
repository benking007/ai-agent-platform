"""P0/P1/P2 regression coverage for orphan chat-job recovery."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[1]
_jobs_dir = tempfile.mkdtemp(prefix="myfund-orphan-jobs-")
os.environ["MYFUND_JOB_DATA_DIR"] = _jobs_dir
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from fastapi import HTTPException

from app import config
from app.chat import start_chat_job
from app.chat_job_recovery import (
    CHAT_JOB_LOST_ERROR,
    CHAT_JOB_RESTART_ERROR,
    CHAT_JOB_SHUTDOWN_ERROR,
    finalize_orphan_chat_jobs,
    heartbeat_is_expired,
    sweep_orphan_chat_jobs,
)
from app.db import (
    _is_mysql_conn,
    finish_chat_job,
    get_chat_job,
    get_conn,
    init_db,
    insert_chat_job,
    table_columns,
)
from app.jobs import (
    _write_status,
    drain_chat_jobs,
    job_status,
    job_stop,
    set_chat_jobs_accepting,
    spawn_coro_job,
)

config.MYFUND_JOB_DATA_DIR = Path(_jobs_dir)


def tearDownModule() -> None:
    shutil.rmtree(_jobs_dir, ignore_errors=True)


def _create_running_job(job_id: str, *, heartbeat_at: str | None = None) -> str:
    session_uuid = str(uuid.uuid4())
    username = f"orphan_{uuid.uuid4().hex[:12]}"
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO user (username, password_hash, email) VALUES (?, ?, ?)",
            (username, "unused", f"{username}@example.test"),
        )
        user_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO chat_session "
            "(user_id, session_uuid, job_id, message, symbols, status, name, "
            "is_pinned, is_archived, updated_at) "
            "VALUES (?, ?, NULL, ?, NULL, 'running', ?, 0, 0, CURRENT_TIMESTAMP)",
            (user_id, session_uuid, "test", "test"),
        )
        insert_chat_job(
            conn,
            session_uuid,
            job_id,
            "prompt",
            "flash",
            "single",
            user_id=user_id,
        )
        if heartbeat_at is not None:
            conn.execute(
                "UPDATE chat_job SET heartbeat_at = ? WHERE job_id = ?",
                (heartbeat_at, job_id),
            )
    return session_uuid


def _db_status(job_id: str) -> tuple[str, str | None, str]:
    with get_conn() as conn:
        row = get_chat_job(conn, job_id)
        assert row is not None
        session = conn.execute(
            "SELECT status FROM chat_session WHERE session_uuid = ?",
            (row["session_id"],),
        ).fetchone()
    assert session is not None
    return str(row["status"]), row.get("error"), str(session["status"])


class ChatJobMigrationSqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    def test_migration_executes_only_on_local_test_database(self) -> None:
        if config.MYFUND_DB_NAME != "myfund_test_local":
            self.skipTest("DDL verification is restricted to myfund_test_local")
        migration = _ROOT / "migrations" / "20260904_chat_job_heartbeat.sql"
        statement = "\n".join(
            line
            for line in migration.read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("--")
        ).strip()
        with get_conn() as conn:
            if not _is_mysql_conn(conn):
                self.skipTest("migration SQL targets MySQL/MariaDB")
            if "heartbeat_at" in table_columns(conn, "chat_job"):
                conn.execute("ALTER TABLE chat_job DROP COLUMN heartbeat_at")
            conn.execute(statement)
            self.assertIn("heartbeat_at", table_columns(conn, "chat_job"))


class ChatJobRecoveryTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        init_db()

    async def asyncSetUp(self) -> None:
        set_chat_jobs_accepting(True)

    async def asyncTearDown(self) -> None:
        set_chat_jobs_accepting(True)

    async def test_startup_orphan_finalizes_db_disk_with_backup_and_is_idempotent(
        self,
    ) -> None:
        job_id = "myfund-dx-restart-orphan"
        _create_running_job(job_id, heartbeat_at="2000-01-01 00:00:00")
        _write_status(job_id, "running", None, extra={"heartbeat_ts": "old"})
        status_path = config.MYFUND_JOB_DATA_DIR / job_id / "status.json"

        first = finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR)
        self.assertIn(job_id, first)
        self.assertEqual(
            _db_status(job_id),
            ("failed", CHAT_JOB_RESTART_ERROR, "failed"),
        )
        disk = json.loads(status_path.read_text(encoding="utf-8"))
        self.assertEqual(disk["status"], "failed")
        self.assertEqual(disk["exit_code"], -1)
        self.assertEqual(disk["error"], CHAT_JOB_RESTART_ERROR)
        backups = list(status_path.parent.glob("status.json.orphan-*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text())["status"], "running")

        second = finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR)
        self.assertEqual(second, [])
        self.assertEqual(
            len(list(status_path.parent.glob("status.json.orphan-*.bak"))),
            1,
        )

    async def test_startup_reconciles_terminal_db_running_disk_and_is_idempotent(
        self,
    ) -> None:
        cases = (
            ("stopped", "stopped", -1),
            ("failed", "boom", -1),
            ("done", None, 0),
        )
        job_ids: list[str] = []
        for status, error, _exit_code in cases:
            job_id = f"myfund-dx-terminal-split-{status}"
            job_ids.append(job_id)
            _create_running_job(job_id)
            with get_conn() as conn:
                finish_chat_job(conn, job_id, status, error=error)
                conn.execute(
                    "UPDATE chat_session SET status = ? WHERE session_uuid = "
                    "(SELECT session_id FROM chat_job WHERE job_id = ?)",
                    (status, job_id),
                )
            _write_status(job_id, "running", None, extra={"marker": status})

        first = finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR)

        for status, error, exit_code in cases:
            job_id = f"myfund-dx-terminal-split-{status}"
            self.assertIn(job_id, first)
            self.assertEqual(_db_status(job_id), (status, error, status))
            status_path = config.MYFUND_JOB_DATA_DIR / job_id / "status.json"
            disk = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual(disk["status"], status)
            self.assertEqual(disk["exit_code"], exit_code)
            self.assertEqual(disk["error"], error)
            self.assertEqual(disk["marker"], status)
            backups = list(status_path.parent.glob("status.json.orphan-*.bak"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(json.loads(backups[0].read_text())["status"], "running")

        second = finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR)
        self.assertTrue(set(job_ids).isdisjoint(second))
        for job_id in job_ids:
            status_path = config.MYFUND_JOB_DATA_DIR / job_id / "status.json"
            self.assertEqual(
                len(list(status_path.parent.glob("status.json.orphan-*.bak"))),
                1,
            )

    async def test_startup_skips_done_job_and_terminal_snapshot(self) -> None:
        job_id = "myfund-dx-done-preserved"
        _create_running_job(job_id)
        with get_conn() as conn:
            finish_chat_job(conn, job_id, "done", result="ok")
            conn.execute(
                "UPDATE chat_session SET status = 'done' WHERE session_uuid = "
                "(SELECT session_id FROM chat_job WHERE job_id = ?)",
                (job_id,),
            )
        _write_status(job_id, "done", 0, extra={"answer": "ok"})

        self.assertNotIn(job_id, finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR))
        self.assertEqual(_db_status(job_id), ("done", None, "done"))
        status_path = config.MYFUND_JOB_DATA_DIR / job_id / "status.json"
        self.assertEqual(json.loads(status_path.read_text())["answer"], "ok")
        self.assertEqual(list(status_path.parent.glob("status.json.orphan-*.bak")), [])

    async def test_shutdown_drain_cancel_responsive_job(self) -> None:
        job_id = "myfund-dx-drain-responsive"
        started = asyncio.Event()

        async def factory(_handle):
            started.set()
            await asyncio.Event().wait()
            return 0

        handle = spawn_coro_job(job_id, factory, heartbeat=True)
        _create_running_job(job_id)
        await asyncio.wait_for(started.wait(), timeout=2)
        result = await drain_chat_jobs(timeout=0.5)

        self.assertEqual(result, {"requested": 1, "completed": 1, "timed_out": 0})
        self.assertTrue(handle.task is not None and handle.task.done())
        self.assertEqual(
            _db_status(job_id),
            ("failed", CHAT_JOB_SHUTDOWN_ERROR, "failed"),
        )
        self.assertEqual((await job_status(job_id))["error"], CHAT_JOB_SHUTDOWN_ERROR)

    async def test_shutdown_drain_timeout_forces_failed_and_cannot_be_overwritten(
        self,
    ) -> None:
        job_id = "myfund-dx-drain-timeout"
        started = asyncio.Event()
        release = asyncio.Event()

        async def cancellation_resistant(_handle):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
                return 0

        handle = spawn_coro_job(job_id, cancellation_resistant, heartbeat=True)
        _create_running_job(job_id)
        await asyncio.wait_for(started.wait(), timeout=2)
        result = await drain_chat_jobs(timeout=0.01)

        self.assertEqual(result["timed_out"], 1)
        self.assertEqual(
            _db_status(job_id),
            ("failed", CHAT_JOB_SHUTDOWN_ERROR, "failed"),
        )
        release.set()
        assert handle.task is not None
        await asyncio.wait_for(handle.task, timeout=2)
        disk = await job_status(job_id)
        self.assertEqual(disk["status"], "failed")
        self.assertEqual(disk["error"], CHAT_JOB_SHUTDOWN_ERROR)

    async def test_sweeper_finalizes_stale_handleless_job(self) -> None:
        job_id = "myfund-dx-sweeper-stale"
        _create_running_job(job_id, heartbeat_at="2000-01-01 00:00:00")
        _write_status(job_id, "running", None)

        self.assertIn(job_id, sweep_orphan_chat_jobs())
        self.assertEqual(
            _db_status(job_id),
            ("failed", CHAT_JOB_LOST_ERROR, "failed"),
        )

    async def test_sqlite_naive_utc_heartbeat_uses_utc_reference(self) -> None:
        china_tz = timezone(timedelta(hours=8))
        heartbeat = "2026-09-05 01:00:00"

        self.assertFalse(
            heartbeat_is_expired(
                heartbeat,
                now=datetime(2026, 9, 5, 9, 1, tzinfo=china_tz),
                timeout_seconds=180,
            )
        )
        self.assertTrue(
            heartbeat_is_expired(
                heartbeat,
                now=datetime(2026, 9, 5, 9, 4, tzinfo=china_tz),
                timeout_seconds=180,
            )
        )

    async def test_independent_heartbeat_keeps_long_eventless_job_alive(self) -> None:
        job_id = "myfund-dx-long-no-events"
        _create_running_job(job_id, heartbeat_at="2000-01-01 00:00:00")
        started = asyncio.Event()

        async def eventless_factory(_handle):
            started.set()
            await asyncio.Event().wait()
            return 0

        with patch("app.jobs.CHAT_JOB_HEARTBEAT_INTERVAL_SECONDS", 0.01):
            spawn_coro_job(job_id, eventless_factory, heartbeat=True)
            await asyncio.wait_for(started.wait(), timeout=2)
            await asyncio.sleep(0.15)
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT heartbeat_at FROM chat_job WHERE job_id = ?", (job_id,)
                ).fetchone()
            assert row is not None
            self.assertNotEqual(str(row["heartbeat_at"]), "2000-01-01 00:00:00")
            self.assertNotIn(job_id, sweep_orphan_chat_jobs())
            self.assertEqual(_db_status(job_id)[0], "running")

        self.assertTrue(await job_stop(job_id))
        with get_conn() as conn:
            finish_chat_job(conn, job_id, "stopped", error="stopped")

    async def test_user_stop_cancellation_resistant_job_stays_stopped(self) -> None:
        job_id = "myfund-dx-user-stop-resistant"
        started = asyncio.Event()

        async def cancellation_resistant(_handle):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return 0

        handle = spawn_coro_job(job_id, cancellation_resistant, heartbeat=True)
        _create_running_job(job_id)
        await asyncio.wait_for(started.wait(), timeout=2)

        self.assertTrue(await job_stop(job_id))
        self.assertTrue(handle.task is not None and handle.task.done())
        disk = await job_status(job_id)
        self.assertEqual(disk["status"], "stopped")
        self.assertEqual(disk["error"], "cancelled")

    async def test_shutdown_flag_rejects_new_chat_job_with_503(self) -> None:
        set_chat_jobs_accepting(False)
        with self.assertRaises(HTTPException) as captured:
            start_chat_job("should not start")
        self.assertEqual(captured.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
