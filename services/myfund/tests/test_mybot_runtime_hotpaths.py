"""Offline regressions: slow SQL must not block asyncio or legacy startup.

No timing benchmark claims: barriers prove SQL executes outside the loop, and
real disposable SQLite covers schema absence plus rollback queue ownership.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from app import config, mybot
from app.db import get_conn
from app.mybot_run_lifecycle import claim_run
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import claim_turn, control_turn, ensure_turn, get_turn
from app import mybot_turn_worker as worker


class WorkTurnRuntimeHotpathTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app import background_tasks, runtime_shutdown
        from app.jobs import chat_jobs_accepting, set_chat_jobs_accepting
        # The startup-failure case now closes all admission gates and latches
        # shutdown. Restore fixture state without reopening a real service.
        self.addCleanup(background_tasks.set_background_tasks_accepting, background_tasks._ACCEPTING)
        self.addCleanup(set_chat_jobs_accepting, chat_jobs_accepting())
        was_shutting_down = runtime_shutdown.is_shutting_down()
        self.addCleanup(runtime_shutdown.begin_shutdown if was_shutting_down else runtime_shutdown.reset_shutdown_state)
        runtime_shutdown.reset_shutdown_state()
        self.temp = tempfile.TemporaryDirectory(prefix="mybot-hotpath-")
        self.addCleanup(self.temp.cleanup)
        settings = patch.multiple(config, DB_ENGINE="sqlite",
            DB_PATH=str(Path(self.temp.name) / "hotpath.db"),
            MYBOT_WORK_TURN_ENABLED=False, MYBOT_WORK_TURN_BOT_IDS="")
        settings.start(); self.addCleanup(settings.stop)
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,
 user_message TEXT,answer TEXT,error TEXT,origin TEXT,execution_owner TEXT,
 execution_lease_until TEXT,created_at TEXT,finished_at TEXT,stream_json TEXT);
INSERT INTO mybot(id,user_id) VALUES(10,1);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,created_at) VALUES
 (100,1,10,'running','旧版请求','2099-01-01 00:00:00'),
 (101,1,10,'running','排队请求','2099-01-01 00:00:01');
""")

    async def _assert_thread_phase(self, target, operation, result):
        entered, release = threading.Event(), threading.Event()
        loop_thread = threading.get_ident()
        def slow(*args, **kwargs):
            self.assertNotEqual(threading.get_ident(), loop_thread,
                "blocking SQL phase executed on the asyncio thread")
            entered.set()
            if not release.wait(2):
                raise AssertionError("test did not release the SQL barrier")
            return result
        with patch(target, side_effect=slow):
            task = asyncio.create_task(operation())
            try:
                for _ in range(400):
                    if entered.is_set() or task.done():
                        break
                    await asyncio.sleep(.005)
                self.assertTrue(entered.is_set())
                # This callback models unrelated health/API loop work while SQL
                # is still blocked. Dispatch must not have completed yet.
                health = asyncio.Event()
                asyncio.get_running_loop().call_soon(health.set)
                await asyncio.wait_for(health.wait(), .5)
                self.assertFalse(task.done())
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
            return task.result()

    async def test_absent_turn_tables_keep_legacy_recovery_and_claim_available(self):
        with patch.object(mybot, "enqueue_mybot_run") as enqueue:
            await worker.recover_and_drain()
            await worker.drain_queue(1, 10)
            self.assertFalse(await worker.execute_work_turn(100))
            enqueue.assert_not_called()
        owner = claim_run(100)
        self.assertTrue(owner)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT execution_owner FROM mybot_run WHERE id=100").fetchone()[0], owner)
            self.assertFalse(conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'mybot_turn_%'").fetchall())

    async def test_drain_queries_in_thread_but_enqueue_uses_event_loop(self):
        loop_thread = threading.get_ident()
        rows = [{"user_id": 1, "bot_id": 10, "run_id": 100}]
        dispatched = []
        prepared = []
        def prepare(rid):
            self.assertNotEqual(threading.get_ident(), loop_thread)
            prepared.append(rid)
        def enqueue(rid, **kwargs):
            self.assertEqual(threading.get_ident(), loop_thread)
            self.assertIs(asyncio.get_running_loop(), asyncio.get_event_loop())
            self.assertTrue(kwargs.get("_prepared"))
            self.assertIn(rid, prepared)
            dispatched.append(rid)
        with patch.object(mybot, "enqueue_mybot_run", side_effect=enqueue), patch.object(mybot, "_prepare_run_enqueue", side_effect=prepare):
            await self._assert_thread_phase("app.mybot_turn_worker._queue_heads",
                lambda: worker.drain_queue(1, 10), rows)
        self.assertEqual(dispatched, [100])

    async def test_recovery_sql_yields_before_loop_dispatch(self):
        with patch.object(worker, "drain_queue") as drain:
            await self._assert_thread_phase("app.mybot_turn_worker._recover_work_turns",
                worker.recover_and_drain, None)
            drain.assert_awaited_once_with()

    async def test_execute_initial_lookup_does_not_block_health(self):
        result = await self._assert_thread_phase("app.mybot_turn_worker._load_work_turn",
            lambda: worker.execute_work_turn(100), (None, None))
        self.assertFalse(result)

    async def test_claim_sql_does_not_block_health(self):
        self.assertIsNone(await self._assert_thread_phase("app.mybot_turn_worker.claim_turn",
            lambda: worker._claim_work_turn(1, 10, 100), None))

    async def test_startup_schema_work_runs_off_loop(self):
        from app.main import lifespan
        loop_thread = threading.get_ident()
        def initialize():
            self.assertNotEqual(threading.get_ident(), loop_thread)
            raise RuntimeError("offline stop after schema work")
        with patch("app.main.config.validate_runtime_config"), patch("app.main.init_db", side_effect=initialize):
            with self.assertRaisesRegex(RuntimeError, "offline stop after schema work"):
                async with lifespan(None):
                    self.fail("startup should stop at the isolated schema stub")

    async def test_heartbeat_sql_does_not_block_health_and_revokes_parent(self):
        parent = Mock()
        ctrl = Mock(run_id=100)
        with patch.object(worker, "_heartbeat_state", return_value=False) as check:
            task = asyncio.create_task(worker._heartbeat(ctrl, parent))
            try:
                await asyncio.wait_for(task, 1.5)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        check.assert_called_once_with(ctrl, False)
        parent.cancel.assert_called_once_with()

    async def test_slow_heartbeat_snapshot_runs_off_loop(self):
        parent = Mock()
        task = None
        async def once():
            nonlocal task
            task = asyncio.create_task(worker._heartbeat(Mock(run_id=100), parent))
            await task
        await self._assert_thread_phase("app.mybot_turn_worker._heartbeat_state", once, False)
        parent.cancel.assert_called_once_with()

    async def test_flag_off_recovers_and_dispatches_pinned_work(self):
        with get_conn() as conn:
            conn.executescript(turn_schema())
        ensure_turn(1, 10, 100, text="固定版本工作")
        lease = claim_turn(1, 10, 100, owner="old-process")
        self.assertIsNotNone(lease)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_turn_state SET lease_until='2020-01-01 00:00:00' WHERE run_id=100")
        enqueued = []
        with patch.object(mybot, "enqueue_mybot_run", side_effect=lambda rid, **kw: enqueued.append(rid)):
            await worker.recover_and_drain()
        self.assertEqual(enqueued, [100])
        plan = get_turn(1, 10, 100)
        self.assertEqual(plan["phase"], "queued")
        # The legacy claim still shares the Bot lock/slot while V2 is live.
        new_lease = claim_turn(1, 10, 100, owner="new-process")
        self.assertIsNotNone(new_lease)
        self.assertIsNone(claim_run(101))

    async def test_expired_pinned_work_is_partial_not_succeeded(self):
        with get_conn() as conn:
            conn.executescript(turn_schema())
        ensure_turn(1, 10, 100, text="已过期的固定版本工作")
        claim_turn(1, 10, 100, owner="old-process")
        with get_conn() as conn:
            conn.execute("UPDATE mybot_turn_state SET expires_at='2020-01-01 00:00:00' WHERE run_id=100")
        with patch.object(mybot, "enqueue_mybot_run") as enqueue, patch("app.mybot_events.publish_run_finished_for") as finished:
            await worker.recover_and_drain()
        enqueue.assert_not_called()
        finished.assert_called_once_with(run_id=100, user_id=1, bot_id=10, status="partial")
        self.assertEqual(get_turn(1, 10, 100)["phase"], "partial")
        with get_conn() as conn:
            row = conn.execute("SELECT status,answer,error FROM mybot_run WHERE id=100").fetchone()
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["error"], "work_turn_expired")
        self.assertIn("尚未完成", row["answer"])

    async def test_cancel_during_thread_claim_releases_only_its_late_lease(self):
        with get_conn() as conn:
            conn.executescript(turn_schema())
        ensure_turn(1, 10, 100, text="固定版本工作")
        entered, release = threading.Event(), threading.Event()
        original = worker.claim_turn
        def slow_claim(*args, **kwargs):
            entered.set()
            if not release.wait(2):
                raise AssertionError("claim barrier timed out")
            return original(*args, **kwargs)
        with patch.object(worker, "claim_turn", side_effect=slow_claim):
            task = asyncio.create_task(worker._claim_work_turn(1, 10, 100))
            try:
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.005)
                self.assertTrue(entered.is_set())
                task.cancel()
                await asyncio.sleep(0)
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
        plan = get_turn(1, 10, 100)
        self.assertEqual(plan["phase"], "queued")
        with get_conn() as conn:
            row = conn.execute("SELECT execution_owner FROM mybot_turn_state WHERE run_id=100").fetchone()
        self.assertIsNone(row["execution_owner"])

    async def test_late_cancelled_claim_cannot_release_a_newer_lease(self):
        with get_conn() as conn:
            conn.executescript(turn_schema())
        ensure_turn(1, 10, 100, text="固定版本工作")
        entered, release = threading.Event(), threading.Event()
        original = worker.claim_turn
        def slow_return(*args, **kwargs):
            lease = original(*args, **kwargs)
            entered.set()
            if not release.wait(2):
                raise AssertionError("claim return barrier timed out")
            return lease
        with patch.object(worker, "claim_turn", side_effect=slow_return):
            task = asyncio.create_task(worker._claim_work_turn(1, 10, 100))
            try:
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.005)
                self.assertTrue(entered.is_set())
                task.cancel()
                control_turn(1, 10, 100, "pause", expected_plan_version=1, client_request_id="pause-claim")
                control_turn(1, 10, 100, "resume", expected_plan_version=1, client_request_id="resume-claim")
                replacement = claim_turn(1, 10, 100, owner="replacement")
                self.assertIsNotNone(replacement)
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
                await asyncio.gather(task, return_exceptions=True)
        with get_conn() as conn:
            row = conn.execute("SELECT phase,execution_owner,fencing_token FROM mybot_turn_state WHERE run_id=100").fetchone()
        self.assertEqual(row["phase"], "planning")
        self.assertEqual(row["execution_owner"], "replacement")
        self.assertEqual(row["fencing_token"], replacement["fencing_token"])


if __name__ == "__main__":
    unittest.main()
