# -*- coding: utf-8 -*-
"""Restart recovery: notification claim is covered in test_notify; this file
covers automation lease heartbeat and one-time schedule requeue."""

from __future__ import annotations

import sqlite3
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.automation_runner import (
    LEASE_HEARTBEAT_TTL_SEC,
    claim_schedule_requeue,
    collect_due_tasks,
    finalize_orphaned_runs,
    lease_heartbeat_loop,
)
from app.db import _ensure_notification_outbox_delivery_status


class _ConnCtx(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False


def _memory() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", factory=_ConnCtx)
    conn.row_factory = sqlite3.Row
    return conn


class LeaseHeartbeatTests(unittest.TestCase):
    def test_loop_renews_with_short_ttl_until_stopped(self):
        calls = []
        stop = threading.Event()

        def _renew(task_id, ttl_seconds=None):
            calls.append((task_id, ttl_seconds))
            return True

        with patch("app.automation_runner.renew_task_lease", side_effect=_renew):
            thread = threading.Thread(
                target=lease_heartbeat_loop, args=(7, stop, 0.01), daemon=True
            )
            thread.start()
            deadline = time.monotonic() + 1
            while not calls and time.monotonic() < deadline:
                time.sleep(0.01)
            stop.set()
            thread.join(1)
        self.assertTrue(calls)
        self.assertEqual(calls[0], (7, LEASE_HEARTBEAT_TTL_SEC))
        self.assertFalse(thread.is_alive())


class ScheduleRequeueTests(unittest.TestCase):
    def _schema(self):
        conn = _memory()
        conn.execute(
            "CREATE TABLE automation_task ("
            "id INTEGER PRIMARY KEY, user_id INTEGER, enabled INTEGER, status TEXT, "
            "schedule_type TEXT, schedule_value TEXT, timezone TEXT, created_at TEXT, "
            "definition TEXT, exec_lease_until TEXT, "
            "schedule_requeue_pending INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "CREATE TABLE automation_run ("
            "id INTEGER PRIMARY KEY, task_id INTEGER, status TEXT, error TEXT, "
            "finished_at TEXT, trigger TEXT, started_at TEXT, "
            "schedule_requeue INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "CREATE TABLE notification_outbox ("
            "id INTEGER PRIMARY KEY, automation_run_id INTEGER, status TEXT)"
        )
        conn.execute(
            "INSERT INTO automation_task "
            "(id, user_id, enabled, status, schedule_type, schedule_value, timezone, "
            "created_at, schedule_requeue_pending) "
            "VALUES (3, 1, 1, 'active', 'daily', '08:30', 'Asia/Shanghai', "
            "'2020-01-01 00:00:00', 0)"
        )
        return conn

    def test_dead_schedule_run_requeues_once_when_nothing_was_sent(self):
        conn = self._schema()
        conn.execute(
            "INSERT INTO automation_run "
            "(id, task_id, status, trigger, schedule_requeue) "
            "VALUES (8, 3, 'running', 'schedule', 0)"
        )
        cleaned = finalize_orphaned_runs(conn, clear_all_leases=True)
        self.assertEqual(cleaned, 1)
        run = conn.execute("SELECT status, error FROM automation_run WHERE id = 8").fetchone()
        self.assertEqual(run["status"], "failed")
        self.assertEqual(run["error"], "执行被服务重启中断")
        pending = conn.execute(
            "SELECT schedule_requeue_pending FROM automation_task WHERE id = 3"
        ).fetchone()["schedule_requeue_pending"]
        self.assertEqual(pending, 1)

        conn.execute(
            "UPDATE automation_task SET schedule_requeue_pending = 0 WHERE id = 3"
        )
        conn.execute(
            "INSERT INTO automation_run "
            "(id, task_id, status, trigger, schedule_requeue) "
            "VALUES (9, 3, 'running', 'schedule', 1)"
        )
        finalize_orphaned_runs(conn, clear_all_leases=True)
        pending = conn.execute(
            "SELECT schedule_requeue_pending FROM automation_task WHERE id = 3"
        ).fetchone()["schedule_requeue_pending"]
        self.assertEqual(pending, 0)

    def test_sent_or_unknown_notification_does_not_requeue(self):
        conn = self._schema()
        conn.execute(
            "INSERT INTO notification_outbox (id, automation_run_id, status) "
            "VALUES (1, 10, 'sent')"
        )
        conn.execute(
            "INSERT INTO automation_run "
            "(id, task_id, status, trigger, schedule_requeue) "
            "VALUES (10, 3, 'running', 'schedule', 0)"
        )
        finalize_orphaned_runs(conn, clear_all_leases=False)
        self.assertEqual(
            conn.execute(
                "SELECT schedule_requeue_pending FROM automation_task WHERE id = 3"
            ).fetchone()["schedule_requeue_pending"],
            0,
        )
        conn.execute(
            "INSERT INTO notification_outbox (id, automation_run_id, status) "
            "VALUES (2, 11, 'outcome_unknown')"
        )
        conn.execute(
            "INSERT INTO automation_run "
            "(id, task_id, status, trigger, schedule_requeue) "
            "VALUES (11, 3, 'running', 'schedule', 0)"
        )
        finalize_orphaned_runs(conn, clear_all_leases=False)
        self.assertEqual(
            conn.execute(
                "SELECT status, error FROM automation_run WHERE id = 11"
            ).fetchone()["error"],
            "执行被服务重启中断。通知可能已经发出，请到通知渠道核对，系统不会再次推送。",
        )
        self.assertEqual(
            conn.execute(
                "SELECT schedule_requeue_pending FROM automation_task WHERE id = 3"
            ).fetchone()["schedule_requeue_pending"],
            0,
        )

    def test_sweep_leaves_heartbeated_run_alone(self):
        conn = self._schema()
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        conn.execute(
            "UPDATE automation_task SET exec_lease_until = ? WHERE id = 3", (future,)
        )
        conn.execute(
            "INSERT INTO automation_run "
            "(id, task_id, status, trigger, schedule_requeue) "
            "VALUES (12, 3, 'running', 'schedule', 0)"
        )
        cleaned = finalize_orphaned_runs(conn, only_unleased=True)
        self.assertEqual(cleaned, 0)
        self.assertEqual(
            conn.execute("SELECT status FROM automation_run WHERE id = 12").fetchone()[
                "status"
            ],
            "running",
        )

    def test_pending_flag_is_due_even_before_the_next_slot(self):
        conn = self._schema()
        conn.execute(
            "UPDATE automation_task SET schedule_requeue_pending = 1 WHERE id = 3"
        )
        conn.execute(
            "INSERT INTO automation_run (id, task_id, status, trigger, started_at) "
            "VALUES (20, 3, 'failed', 'schedule', ?)",
            (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),),
        )

        def _ctx():
            return conn

        with patch("app.automation_runner.get_conn", return_value=conn):
            due = collect_due_tasks(datetime.now(timezone.utc))
        self.assertIn(3, [item["id"] for item in due])

    def test_claim_consumes_the_flag_once(self):
        conn = self._schema()
        conn.execute(
            "UPDATE automation_task SET schedule_requeue_pending = 1 WHERE id = 3"
        )
        conn.commit()
        with patch("app.automation_runner.get_conn", return_value=conn):
            self.assertTrue(claim_schedule_requeue(3))
            self.assertFalse(claim_schedule_requeue(3))
        self.assertEqual(
            conn.execute(
                "SELECT schedule_requeue_pending FROM automation_task WHERE id = 3"
            ).fetchone()["schedule_requeue_pending"],
            0,
        )


class OutboxStatusMigrationTests(unittest.TestCase):
    def test_sqlite_rebuild_accepts_delivering_and_outcome_unknown(self):
        conn = _memory()
        conn.execute(
            "CREATE TABLE notification_outbox ("
            "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kind TEXT NOT NULL, "
            "payload TEXT NOT NULL DEFAULT '{}', "
            "status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN "
            "('pending','sent','failed','expired')), "
            "attempt_count INTEGER NOT NULL DEFAULT 0, "
            "max_attempts INTEGER NOT NULL DEFAULT 3, "
            "backoff_seconds REAL NOT NULL DEFAULT 3, "
            "idempotency_key TEXT NOT NULL UNIQUE)"
        )
        conn.execute(
            "INSERT INTO notification_outbox (user_id, kind, idempotency_key) "
            "VALUES (1, 'alert', 'legacy')"
        )
        _ensure_notification_outbox_delivery_status(conn)
        conn.execute(
            "UPDATE notification_outbox SET status = 'delivering' WHERE id = 1"
        )
        conn.execute(
            "UPDATE notification_outbox SET status = 'outcome_unknown' WHERE id = 1"
        )
        self.assertEqual(
            conn.execute("SELECT status FROM notification_outbox").fetchone()["status"],
            "outcome_unknown",
        )


if __name__ == "__main__":
    unittest.main()
