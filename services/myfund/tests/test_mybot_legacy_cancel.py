"""Real legacy cancellation, without live models, sockets or user data."""
from __future__ import annotations

import asyncio
import json
import concurrent.futures
import threading
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app import config, mybot
from app.agent_types import AgentEvent
from app.db import get_conn, init_db
from app.mybot_run_lifecycle import (assert_legacy_execution_active,
    bind_legacy_execution, cancel_legacy_run, claim_run, heartbeat_run,
    reset_legacy_execution)
from app.mybot_stream import RunEventSink, invalidate_run_stream, load_run_stream
from app.mybot_turn_store import ensure_turn, get_turn


class LegacyCancelTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        setting = patch.object(config, "MYBOT_WORK_TURN_ENABLED", False)
        setting.start(); self.addCleanup(setting.stop)
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                ("legacy_cancel_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled,expert_mounted) VALUES(?,'cancel',1,1)",
                (self.uid,)).lastrowid)
        self.finished = patch.object(mybot, "publish_run_finished_for").start()
        self.addCleanup(patch.stopall)
        patch("app.mybot_wake.finalize_schedule_wake").start()
        patch.object(mybot, "_persist_run_proposal").start()
        patch.object(mybot, "persist_history_focus").start()
        patch.object(mybot, "schedule_history_summary_refresh").start()
        patch("app.mybot_session.record_succeeded_user_turn").start()
        self.drain = patch("app.mybot_turn_worker.drain_queue", new=AsyncMock()).start()

    def new_run(self, status="running", answer="", **values):
        with get_conn() as conn:
            rid = int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,answer) VALUES(?,?,?,?,?)",
                (self.uid, self.bid, status, "analyse", answer)).lastrowid)
            for column, value in values.items():
                self.assertIn(column, {"error", "stream_json", "progress_json", "finished_at"})
                conn.execute(f"UPDATE mybot_run SET {column}=? WHERE id=?", (value, rid))
        self.addCleanup(invalidate_run_stream, rid)
        return rid

    def row(self, rid):
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM mybot_run WHERE id=?", (rid,)).fetchone())

    async def cancel(self, rid, *, uid=None, bid=None):
        return await mybot.cancel_run(bid or self.bid, rid, user={"id": uid or self.uid})

    async def test_owned_idempotent_ack_preserves_records_and_does_not_double_notify(self):
        rid = self.new_run(answer="已发布正文", progress_json='[{"text":"已取数"}]')
        claim_run(rid)
        first = await self.cancel(rid)
        second = await self.cancel(rid)
        self.assertTrue(first["cancelled"])
        self.assertFalse(first["already_terminal"])
        self.assertTrue(second["already_terminal"])
        self.assertTrue(second["cancelled"])
        self.assertEqual(first["run"]["status"], "cancelled")
        row = self.row(rid)
        self.assertIsNone(row["execution_owner"])
        self.assertIsNone(row["execution_lease_until"])
        self.assertEqual(row["answer"], "已发布正文")
        self.assertEqual(row["progress_json"], '[{"text":"已取数"}]')
        self.assertTrue(row["finished_at"])
        self.assertEqual(self.finished.call_count, 1)

    async def test_wrong_user_wrong_bot_and_missing_run_are_not_found(self):
        rid = self.new_run()
        for uid, bid, target in ((self.uid + 100000, self.bid, rid),
                                 (self.uid, self.bid + 100000, rid),
                                 (self.uid, self.bid, rid + 100000)):
            with self.subTest(uid=uid, bid=bid, target=target):
                with self.assertRaises(HTTPException) as caught:
                    await self.cancel(target, uid=uid, bid=bid)
                self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(self.row(rid)["status"], "running")
        self.finished.assert_not_called()

    async def test_terminal_success_and_failure_are_immutable_not_reported_as_cancelled(self):
        for status in ("succeeded", "failed"):
            rid = self.new_run(status, "正式结果", error="old", finished_at="2026-10-01 00:00:00")
            before = self.row(rid)
            ack = await self.cancel(rid)
            self.assertFalse(ack["cancelled"])
            self.assertTrue(ack["already_terminal"])
            self.assertEqual(self.row(rid), before)
        self.finished.assert_not_called()

    async def test_v2_cannot_bypass_versioned_cancel(self):
        rid = self.new_run("queued")
        ensure_turn(self.uid, self.bid, rid, text="v2")
        before = get_turn(self.uid, self.bid, rid)
        with self.assertRaises(HTTPException) as caught:
            await self.cancel(rid)
        self.assertEqual(caught.exception.status_code, 409)
        self.assertEqual(caught.exception.detail["code"], "versioned_control_required")
        self.assertEqual(get_turn(self.uid, self.bid, rid), before)
        self.finished.assert_not_called()

    async def test_cancel_does_not_cancel_later_queued_messages_and_drains(self):
        first = self.new_run()
        second = self.new_run("queued")
        await self.cancel(first)
        self.assertEqual(self.row(second)["status"], "queued")
        self.drain.assert_awaited_once_with(self.uid, self.bid)
        self.assertIsNotNone(claim_run(second))
        self.assertIsNone(claim_run(first))

    async def test_cancel_queued_item_leaves_active_worker_and_other_queue_untouched(self):
        active = self.new_run()
        owner = claim_run(active)
        target, later = self.new_run("queued"), self.new_run("queued")
        await self.cancel(target)
        self.assertEqual(self.row(active)["status"], "running")
        self.assertEqual(self.row(active)["execution_owner"], owner)
        self.assertEqual(self.row(target)["status"], "cancelled")
        self.assertEqual(self.row(later)["status"], "queued")

    async def test_committed_cancel_ack_survives_optional_wake_and_queue_failures(self):
        rid = self.new_run()
        self.drain.side_effect = RuntimeError("queue unavailable")
        with patch("app.mybot_wake.finalize_schedule_wake", side_effect=RuntimeError("wake unavailable")):
            ack = await self.cancel(rid)
        self.assertTrue(ack["cancelled"])
        self.assertEqual(ack["run"]["status"], "cancelled")

    async def test_published_draft_is_saved_without_private_thinking_or_reset_draft(self):
        rid = self.new_run()
        sink = RunEventSink(rid)
        sink.open(execution="local")
        sink.handle(AgentEvent(kind="thinking", text="私有推理不能进入回答"))
        sink.handle(AgentEvent(kind="answer_delta", text="旧草稿"))
        sink.handle(AgentEvent(kind="answer_reset", text=""))
        sink.handle(AgentEvent(kind="answer_delta", text="可见的新草稿"))
        ack = await self.cancel(rid)
        self.assertEqual(ack["run"]["answer"], "可见的新草稿")
        self.assertEqual(self.row(rid)["answer"], "可见的新草稿")
        events, closed = load_run_stream(rid)
        self.assertTrue(closed)
        self.assertEqual(events[-1]["status"], "cancelled")
        self.assertEqual(events[-1]["answer"], "可见的新草稿")

    async def test_late_finish_cannot_create_page_or_replace_terminal_answer(self):
        rid = self.new_run(answer="已发布片段")
        owner = claim_run(rid)
        token = bind_legacy_execution(rid, owner)
        try:
            await self.cancel(rid)
            with patch.object(mybot, "persist_turn_library_page") as page:
                mybot._finish_run(rid, status="succeeded", answer="晚到完整结果")
                mybot._finish_run(rid, status="failed", error="晚到错误")
            page.assert_not_called()
            with self.assertRaises(asyncio.CancelledError):
                assert_legacy_execution_active()
        finally:
            reset_legacy_execution(token)
        self.assertEqual(self.row(rid)["status"], "cancelled")
        self.assertEqual(self.row(rid)["answer"], "已发布片段")
        self.assertEqual(self.finished.call_count, 1)
        mybot._persist_run_proposal.assert_not_called()
        mybot.persist_history_focus.assert_not_called()

    async def test_stale_execution_owner_cannot_create_page(self):
        rid = self.new_run()
        owner = claim_run(rid)
        token = bind_legacy_execution(rid, "old-" + owner)
        try:
            with patch.object(mybot, "persist_turn_library_page") as page:
                mybot._finish_run(rid, status="succeeded", answer="stale owner")
            page.assert_not_called()
        finally:
            reset_legacy_execution(token)
        self.assertEqual(self.row(rid)["status"], "running")

    async def test_completed_run_summary_does_not_inherit_its_revoked_lease(self):
        rid = self.new_run()
        owner = claim_run(rid)
        token = bind_legacy_execution(rid, owner)
        jobs, executed = [], []
        async def independent_summary():
            assert_legacy_execution_active()  # Must not read its completed parent's lease.
            executed.append(True)
        def schedule(**kwargs):
            jobs.append(asyncio.create_task(independent_summary()))
        try:
            with patch.object(mybot, "schedule_history_summary_refresh", side_effect=schedule):
                mybot._finish_run(rid, status="succeeded", answer="完成")
            await asyncio.gather(*jobs)
            self.assertEqual(executed, [True])
            with self.assertRaises(asyncio.CancelledError):
                assert_legacy_execution_active()  # Original same-run binding remains strict.
        finally:
            reset_legacy_execution(token)

    async def test_independent_v2_worker_detaches_legacy_parent_binding(self):
        parent = self.new_run()
        owner = claim_run(parent)
        token = bind_legacy_execution(parent, owner)
        child = self.new_run("queued")
        ensure_turn(self.uid, self.bid, child, text="v2 child")
        cancel_legacy_run(self.uid, self.bid, parent)
        entered = []
        async def v2_worker(rid):
            assert_legacy_execution_active()  # Child may use its own V2 controller.
            entered.append(rid)
            return True
        try:
            with patch("app.mybot_turn_worker.execute_work_turn", side_effect=v2_worker):
                await mybot.execute_mybot_run(child)
            self.assertEqual(entered, [child])
            with self.assertRaises(asyncio.CancelledError):
                assert_legacy_execution_active()
        finally:
            reset_legacy_execution(token)

    async def test_page_commit_and_cancel_are_serialized_not_a_ghost_page(self):
        rid = self.new_run()
        page_started, release_page, cancel_started = threading.Event(), threading.Event(), threading.Event()
        def page(**values):
            page_started.set()
            self.assertTrue(release_page.wait(3))
            return values["answer"]
        def cancel_other_worker():
            cancel_started.set()
            return cancel_legacy_run(self.uid, self.bid, rid)
        with patch.object(mybot, "persist_turn_library_page", side_effect=page):
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
                finishing = workers.submit(mybot._finish_run, rid, status="succeeded", answer="正式结果")
                try:
                    self.assertTrue(await asyncio.to_thread(page_started.wait, 2))
                    cancellation = workers.submit(cancel_other_worker)
                    self.assertTrue(await asyncio.to_thread(cancel_started.wait, 2))
                    await asyncio.sleep(0.02)
                    self.assertFalse(cancellation.done(), "cancel bypassed the Page transaction lock")
                finally:
                    release_page.set()
                await asyncio.to_thread(finishing.result, 3)
                row, applied = await asyncio.to_thread(cancellation.result, 3)
        self.assertFalse(applied, "a completed Page/answer must remain completed")
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["answer"], "正式结果")

    async def test_local_worker_is_interrupted_and_late_cancellation_exit_does_not_overwrite(self):
        rid = self.new_run()
        entered, stopped = asyncio.Event(), asyncio.Event()
        async def work(run_id, sink):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        with patch.object(mybot, "_execute_mybot_run", side_effect=work):
            task = asyncio.create_task(mybot.execute_mybot_run(rid))
            await asyncio.wait_for(entered.wait(), 1)
            await self.cancel(rid)
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task, 1)
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.row(rid)["status"], "cancelled")
        self.assertEqual(self.finished.call_count, 1)

    async def test_other_worker_heartbeat_detects_durable_cancel_without_local_registry(self):
        rid = self.new_run()
        owner = claim_run(rid)
        parent = asyncio.create_task(asyncio.Event().wait())
        cancel_legacy_run(self.uid, self.bid, rid)
        try:
            with patch("app.mybot_run_lifecycle.RUN_CANCEL_CHECK_SECONDS", 0.001):
                await asyncio.wait_for(heartbeat_run(rid, owner, parent), 1)
            with self.assertRaises(asyncio.CancelledError):
                await parent
        finally:
            parent.cancel()
            await asyncio.gather(parent, return_exceptions=True)

    async def test_cancelled_remote_stream_bucket_cannot_resurrect_running_or_new_text(self):
        rid = self.new_run()
        sink = RunEventSink(rid)
        sink.open(execution="local")
        sink.handle(AgentEvent(kind="answer_delta", text="已发布"))
        cancel_legacy_run(self.uid, self.bid, rid)  # No local invalidate, like a different worker.
        snapshot = self.row(rid)["stream_json"]
        sink.handle(AgentEvent(kind="answer_delta", text="取消后晚到"))
        self.assertEqual(self.row(rid)["stream_json"], snapshot)
        events, closed = load_run_stream(rid)
        self.assertTrue(closed)
        self.assertEqual(events[-1]["status"], "cancelled")
        self.assertEqual(events[-1]["answer"], "已发布")
        self.assertNotIn("取消后晚到", json.dumps(events, ensure_ascii=False))

    async def test_cancel_during_model_prevents_the_returned_tool_from_running(self):
        from app.agent_runtime import run_agent
        from test_mybot_runtime_budget import _runtime, _context, _tool
        rid = self.new_run()
        owner = claim_run(rid)
        token = bind_legacy_execution(rid, owner)
        async def model(*args, **kwargs):
            cancel_legacy_run(self.uid, self.bid, rid)
            return _tool(1)
        tools = [{"type": "function", "function": {"name": "agim_now", "parameters": {"type": "object", "properties": {}}}}]
        try:
            with _runtime(model, tools=tools), patch("app.agent_runtime._run_handler", new=AsyncMock()) as handler:
                try:
                    result = await run_agent("mybot_flash", "核对时间", context=_context(), tools_allowlist=["agim_now"])
                except asyncio.CancelledError:
                    pass
                else:
                    self.assertEqual(result.finish_reason, "cancelled")
                handler.assert_not_awaited()
        finally:
            reset_legacy_execution(token)

    async def test_cancel_after_tool_prevents_the_next_model_request(self):
        from app.agent_runtime import run_agent
        from test_mybot_runtime_budget import _runtime, _context, _tool
        rid = self.new_run()
        owner = claim_run(rid)
        token = bind_legacy_execution(rid, owner)
        model = AsyncMock(return_value=_tool(1))
        async def handler(*args):
            cancel_legacy_run(self.uid, self.bid, rid)
            return '{"ok":true}', None
        tools = [{"type": "function", "function": {"name": "agim_now", "parameters": {"type": "object", "properties": {}}}}]
        try:
            with _runtime(model, tools=tools), patch("app.agent_runtime._run_handler", side_effect=handler):
                try:
                    result = await run_agent("mybot_flash", "核对时间", context=_context(), tools_allowlist=["agim_now"])
                except asyncio.CancelledError:
                    pass
                else:
                    self.assertEqual(result.finish_reason, "cancelled")
            self.assertEqual(model.await_count, 1)
        finally:
            reset_legacy_execution(token)


if __name__ == "__main__":
    unittest.main()
