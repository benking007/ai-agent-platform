"""Cross-engine regressions for lost responses, confirmation races and shutdown."""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import sqlite3
import threading
import unittest
import uuid
from datetime import timedelta
from unittest.mock import patch

from fastapi import HTTPException

from app import mybot, mybot_schedules, mybot_task_gate
from app.background_tasks import drain_background_tasks, set_background_tasks_accepting
from app.db import ensure_mybot_message_request_schema, get_conn, init_db, table_columns, transaction_scope
from app.mybot_run_lifecycle import (
    RUN_INTERRUPTED_ERROR, claim_run, queued_lease_until, recover_orphaned_runs, renew_run,
)
from app.mybot_stream import load_run_stream
from app.mybot_wake import prepare_wake
from app.time_semantics import format_utc_storage, utc_now


class ReliabilityDatabaseCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute(
                "INSERT INTO user(username, password_hash) VALUES (?, 'unused')",
                ("reliability_" + uuid.uuid4().hex,),
            ).lastrowid)
            self.bid = int(conn.execute(
                "INSERT INTO mybot(user_id, name, persona) VALUES (?, 'review', '')", (self.uid,),
            ).lastrowid)

    def _task(self):
        card = mybot_schedules.propose_bot_schedule(
            self.uid, self.bid, text="daily check", cron="0 9 * * *", prompt="daily check",
        )
        return mybot_task_gate.confirm_task_approval(self.uid, self.bid, card["approval_id"])

    def _run(self, *, task_id=None, lease=None, owner=None, created_at=None):
        with get_conn() as conn:
            return int(conn.execute(
                "INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin,schedule_task_id,"
                "execution_owner,execution_lease_until,created_at) VALUES (?,?,'running','test',?,?,?,?,?)",
                (self.uid, self.bid, "schedule" if task_id else "message", task_id, owner,
                 lease, created_at or format_utc_storage()),
            ).lastrowid)

    def _row(self, run_id):
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM mybot_run WHERE id=?", (run_id,)).fetchone())

    def _task_count(self):
        with get_conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM automation_task WHERE bot_id=?", (self.bid,)).fetchone()[0]


class MessageIdempotencyTests(ReliabilityDatabaseCase):
    @staticmethod
    def _drop_spawn(coro, **kwargs):
        coro.close()

    def _send(self, key=None, text="hello", bot_id=None):
        return asyncio.run(mybot.post_message(
            bot_id or self.bid,
            mybot.MessageIn(text=text, client_request_id=key),
            {"id": self.uid},
        ))

    def test_response_loss_retry_reuses_run_and_spawns_once(self):
        key = str(uuid.uuid4())
        with patch.object(mybot, "spawn_background_task", side_effect=self._drop_spawn) as spawn:
            first = self._send(key)
            retry = self._send(key)
        self.assertEqual(first["run_id"], retry["run_id"])
        self.assertTrue(retry["duplicate"])
        self.assertEqual(spawn.call_count, 1)
        self.assertIsNotNone(self._row(first["run_id"])["execution_lease_until"])

    def test_same_request_id_cannot_change_message(self):
        key = str(uuid.uuid4())
        with patch.object(mybot, "spawn_background_task", side_effect=self._drop_spawn):
            self._send(key)
            with self.assertRaises(HTTPException) as conflict:
                self._send(key, text="changed")
        self.assertEqual(conflict.exception.status_code, 409)

    def test_parallel_requests_have_one_run_and_one_spawn(self):
        key = str(uuid.uuid4())
        start = threading.Barrier(2)

        def send():
            start.wait(timeout=5)
            return self._send(key)

        with patch.object(mybot, "spawn_background_task", side_effect=self._drop_spawn) as spawn:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                a, b = list(pool.map(lambda _: send(), range(2)))
        self.assertEqual(a["run_id"], b["run_id"])
        self.assertEqual(spawn.call_count, 1)

    def test_request_keys_are_scoped_to_bot_and_legacy_clients_still_work(self):
        with get_conn() as conn:
            other = int(conn.execute(
                "INSERT INTO mybot(user_id,name,persona) VALUES (?, 'other', '')", (self.uid,),
            ).lastrowid)
        with patch.object(mybot, "spawn_background_task", side_effect=self._drop_spawn):
            a = self._send("same-key")
            b = self._send("same-key", bot_id=other)
            c = self._send()
            d = self._send()
        self.assertEqual(len({r["run_id"] for r in (a, b, c, d)}), 4)

    def test_spawn_rejection_closes_the_persisted_run(self):
        with patch.object(mybot, "spawn_background_task", side_effect=RuntimeError("closing")):
            with self.assertRaises(HTTPException) as failure:
                self._send("rejected")
        self.assertEqual(failure.exception.status_code, 503)
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM mybot_run WHERE bot_id=?", (self.bid,)).fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertIsNotNone(row["finished_at"])
        self.assertIsNone(row["execution_lease_until"])


class LegacyMessageSchemaTests(unittest.TestCase):
    def test_old_nullable_keys_upgrade_and_uniqueness(self):
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute(
                "CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,"
                "status TEXT DEFAULT 'running',created_at TEXT)"
            )
            conn.execute("INSERT INTO mybot_run(user_id,bot_id) VALUES (1,1)")
            ensure_mybot_message_request_schema(conn)
            ensure_mybot_message_request_schema(conn)
            self.assertTrue({"client_request_id", "request_fingerprint", "execution_owner", "execution_lease_until"}.issubset(table_columns(conn, "mybot_run")))
            self.assertEqual(
                [row[2] for row in conn.execute("PRAGMA index_info(idx_mybot_run_recovery)")],
                ["status", "execution_lease_until", "created_at"],
            )
            conn.execute("INSERT INTO mybot_run(user_id,bot_id) VALUES (1,1)")
            conn.execute("INSERT INTO mybot_run(user_id,bot_id,client_request_id) VALUES (1,1,'stable')")
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("INSERT INTO mybot_run(user_id,bot_id,client_request_id) VALUES (1,1,'stable')")
        finally:
            conn.close()


class ApprovalTransactionTests(ReliabilityDatabaseCase):
    def _card(self):
        return mybot_schedules.propose_bot_schedule(
            self.uid, self.bid, text="daily check", cron="0 9 * * *", prompt="daily check",
        )

    def test_overlapping_confirmations_create_exactly_one_task(self):
        aid = self._card()["approval_id"]
        inserted = threading.Event()
        release = threading.Event()
        original = mybot_schedules.insert_automation

        def pause_insert(*args, **kwargs):
            task = original(*args, **kwargs)
            inserted.set()
            if not release.wait(timeout=5):
                raise AssertionError("test release timed out")
            return task

        with patch.object(mybot_schedules, "insert_automation", side_effect=pause_insert):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(mybot_task_gate.confirm_task_approval, self.uid, self.bid, aid)
                self.assertTrue(inserted.wait(timeout=5))
                second = pool.submit(mybot_task_gate.confirm_task_approval, self.uid, self.bid, aid)
                release.set()
                a, b = first.result(timeout=8), second.result(timeout=8)
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(self._task_count(), 1)

    def test_failure_after_task_insert_rolls_back_task_and_approval_then_retries(self):
        aid = self._card()["approval_id"]
        with patch.object(mybot_task_gate, "consume_approval", side_effect=RuntimeError("write failed")):
            with self.assertRaisesRegex(RuntimeError, "write failed"):
                mybot_task_gate.confirm_task_approval(self.uid, self.bid, aid)
        self.assertEqual(self._task_count(), 0)
        with get_conn() as conn:
            row = conn.execute("SELECT status,task_id FROM mybot_task_approval WHERE id=?", (aid,)).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertIsNone(row["task_id"])
        task = mybot_task_gate.confirm_task_approval(self.uid, self.bid, aid)
        self.assertTrue(task["id"])
        self.assertEqual(self._task_count(), 1)

    def test_price_alert_insert_and_approval_consumption_also_roll_back_together(self):
        from app.price_alert_compile import create_bot_price_alert

        with self.assertRaises(mybot_task_gate.ApprovalRequired) as staged:
            create_bot_price_alert(
                self.uid, self.bid, text="盯伦敦金低于4000高于4200提醒我",
                turn=mybot_task_gate.USER_TURN, stage=True, commit=False,
            )
        aid = staged.exception.card["approval_id"]
        with patch.object(mybot_task_gate, "consume_approval", side_effect=RuntimeError("write failed")):
            with self.assertRaisesRegex(RuntimeError, "write failed"):
                mybot_task_gate.confirm_task_approval(self.uid, self.bid, aid)
        self.assertEqual(self._task_count(), 0)
        mybot_task_gate.confirm_task_approval(self.uid, self.bid, aid)
        self.assertEqual(self._task_count(), 1)

    def test_nested_connection_cannot_implicitly_commit_via_ddl(self):
        with self.assertRaisesRegex(RuntimeError, "DDL"):
            with transaction_scope():
                with get_conn() as conn:
                    conn.execute("UPDATE mybot SET name='uncommitted' WHERE id=?", (self.bid,))
                with get_conn() as conn:
                    conn.execute("CREATE TABLE IF NOT EXISTS invalid_in_transaction(id INTEGER)")
        with get_conn() as conn:
            name = conn.execute("SELECT name FROM mybot WHERE id=?", (self.bid,)).fetchone()[0]
        self.assertEqual(name, "review")


class RunLeaseRecoveryTests(ReliabilityDatabaseCase):
    def test_shutdown_cancellation_finishes_run_and_unblocks_schedule(self):
        task_id = self._task()["id"]
        run_id = self._run(task_id=task_id)

        async def exercise():
            entered = asyncio.Event()
            async def blocked(*args):
                entered.set()
                await asyncio.Event().wait()
            set_background_tasks_accepting(True)
            with patch.object(mybot, "_execute_mybot_run", side_effect=blocked):
                self.assertTrue(mybot.enqueue_mybot_run(run_id, name="test-cancellation"))
                await entered.wait()
                self.assertIsNotNone(self._row(run_id)["execution_owner"])
                await drain_background_tasks()
            set_background_tasks_accepting(True)

        asyncio.run(exercise())
        row = self._row(run_id)
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["error"], RUN_INTERRUPTED_ERROR)
        self.assertIsNotNone(row["finished_at"])
        self.assertIsNone(row["execution_owner"])
        with patch("app.mybot_wake.breaker_is_open", return_value=False), patch("app.mybot_wake._should_skip_catchup", return_value=False):
            wake = prepare_wake(user_id=self.uid, bot_id=self.bid, task_id=task_id, origin="schedule")
        self.assertFalse(wake.get("skipped"))

    def test_cancellation_before_coroutine_starts_also_finishes_run(self):
        run_id = self._run()

        async def exercise():
            def cancel_before_start(coro, **kwargs):
                task = asyncio.create_task(coro)
                task.cancel()
                return task
            mybot.enqueue_mybot_run(run_id, name="queued", spawner=cancel_before_start)
            await asyncio.sleep(0)
            await asyncio.sleep(0)

        asyncio.run(exercise())
        self.assertEqual(self._row(run_id)["status"], "failed")

    def test_expired_lease_recovery_preserves_live_worker_and_persisted_stream(self):
        task_id = self._task()["id"]
        expired = self._run(task_id=task_id, owner="dead-worker", lease=format_utc_storage(utc_now()-timedelta(seconds=1)))
        live = self._run(owner="live-worker", lease=queued_lease_until())
        recent_legacy = self._run()
        old_legacy = self._run(created_at=format_utc_storage(utc_now()-timedelta(days=2)))
        stored = {"events": [{"seq": 1080, "kind": "answer_delta", "text": "partial"}], "closed": False}
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET stream_json=? WHERE id=?", (json.dumps(stored), expired))
        self.assertGreaterEqual(recover_orphaned_runs(), 2)
        self.assertEqual(self._row(expired)["status"], "failed")
        self.assertEqual(self._row(old_legacy)["status"], "failed")
        self.assertEqual(self._row(live)["status"], "running")
        self.assertEqual(self._row(recent_legacy)["status"], "running")
        self.assertEqual(json.loads(self._row(expired)["stream_json"]), stored)
        events, closed = load_run_stream(expired)
        self.assertTrue(closed)
        self.assertEqual(events[-1]["seq"], 1081)
        self.assertEqual(recover_orphaned_runs(), 0)
        with patch("app.mybot_wake.breaker_is_open", return_value=False), patch("app.mybot_wake._should_skip_catchup", return_value=False):
            wake = prepare_wake(user_id=self.uid, bot_id=self.bid, task_id=task_id, origin="schedule")
        self.assertFalse(wake.get("skipped"))

    def test_claim_is_single_owner_and_heartbeat_prevents_recovery(self):
        run_id = self._run()
        owner = claim_run(run_id)
        self.assertTrue(owner)
        self.assertIsNone(claim_run(run_id))
        self.assertFalse(renew_run(run_id, "not-owner"))
        self.assertTrue(renew_run(run_id, owner))
        recover_orphaned_runs()
        self.assertEqual(self._row(run_id)["status"], "running")

    def test_lost_lease_heartbeat_cancels_execution(self):
        from app.mybot_run_lifecycle import heartbeat_run

        run_id = self._run(owner="different-worker", lease=queued_lease_until())

        async def exercise():
            parent = asyncio.create_task(asyncio.Event().wait())
            with patch("app.mybot_run_lifecycle.RUN_HEARTBEAT_SECONDS", 0):
                await heartbeat_run(run_id, "old-worker", parent)
            with self.assertRaises(asyncio.CancelledError):
                await parent

        asyncio.run(exercise())

    def test_late_completion_cannot_write_proposals_or_history_for_recovered_run(self):
        run_id = self._run(owner="dead", lease=format_utc_storage(utc_now()-timedelta(seconds=1)))
        recover_orphaned_runs()
        with patch.object(mybot, "_persist_run_proposal") as proposal, patch.object(mybot, "persist_history_focus") as history:
            mybot._finish_run(run_id, status="succeeded", answer="stale response")
        proposal.assert_not_called()
        history.assert_not_called()
        self.assertEqual(self._row(run_id)["status"], "failed")
