"""Opt-in cancel/Page races on a disposable socket-only MariaDB or MySQL 8 instance."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import asyncio
import json
import os
import threading
import unittest
from unittest.mock import patch

import test_mybot_research_mysql as mysql_fixture

from app import mybot, mybot_stream as stream
from app.agent_types import AgentEvent
from app.db import _TRANSACTION_CONNECTION
from app.mybot_run_lifecycle import (LegacyCancelNotFound, LegacyCancelRequiresPlan,
    bind_legacy_execution, cancel_legacy_run, reset_legacy_execution)
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import ensure_turn


@unittest.skipUnless(os.environ.get("MYBOT_RESEARCH_MYSQL_SOCKET"), "opt-in disposable MariaDB/MySQL socket not configured")
class LegacyCancelMysqlTests(unittest.TestCase):
    connect = classmethod(mysql_fixture.ResearchMysqlTests.connect.__func__)
    tearDownClass = classmethod(mysql_fixture.ResearchMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        mysql_fixture.ResearchMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:
            conn.execute("ALTER TABLE mybot ADD enabled INTEGER NOT NULL DEFAULT 1")
            for column, definition in {"user_message": "TEXT", "answer": "MEDIUMTEXT", "error": "TEXT",
                    "origin": "VARCHAR(32)", "stream_json": "MEDIUMTEXT", "execution_owner": "VARCHAR(64)",
                    "execution_lease_until": "VARCHAR(40)", "created_at": "VARCHAR(40)", "finished_at": "VARCHAR(40)"}.items():
                conn.execute(f"ALTER TABLE mybot_run ADD {column} {definition}")
            conn.executescript_native(turn_schema(mysql=True))

    def factory(self):
        return _TRANSACTION_CONNECTION.get() or self.connect()

    def setUp(self):
        for rid in (100, 101, 200):
            stream.invalidate_run_stream(rid)
            self.addCleanup(stream.invalidate_run_stream, rid)
        with self.connect() as conn:
            for table in ("mybot_turn_checkpoint", "mybot_turn_action", "mybot_turn_item", "mybot_turn_task",
                          "mybot_turn_plan_revision", "mybot_turn_state", "mybot_run", "mybot"):
                conn.execute("DELETE FROM " + table)
            conn.execute("INSERT INTO mybot(id,user_id) VALUES(10,1),(20,2)")
            conn.execute("INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,answer,created_at,execution_owner,execution_lease_until) VALUES(100,1,10,'running','合成请求','','2026-10-31 00:00:00','worker-one','2026-11-01 00:00:00'),(101,1,10,'queued','下一轮','','2026-10-31 00:00:01',NULL,NULL),(200,2,20,'running','其他用户','','2026-10-31 00:00:00',NULL,NULL)")
        for target in ("app.db.get_conn", "app.mybot.get_conn", "app.mybot_run_lifecycle.get_conn",
                       "app.mybot_stream.get_conn", "app.mybot_turn_store.get_conn"):
            mock = patch(target, side_effect=self.factory); mock.start(); self.addCleanup(mock.stop)
        for target in ("app.mybot._turn_plan_for_row", "app.mybot.publish_run_finished_for", "app.mybot._persist_run_proposal",
                       "app.mybot.persist_history_focus", "app.mybot.schedule_history_summary_refresh",
                       "app.mybot_session.record_succeeded_user_turn", "app.mybot_wake.finalize_schedule_wake"):
            mock = patch(target, return_value=None); mock.start(); self.addCleanup(mock.stop)

    def row(self, rid=100):
        with self.connect() as conn:
            return dict(conn.execute("SELECT * FROM mybot_run WHERE id=?", (rid,)).fetchone())

    def test_owned_idempotent_cancel_does_not_touch_the_next_queue_item(self):
        with self.assertRaises(LegacyCancelNotFound):
            cancel_legacy_run(2, 20, 100)
        first, applied = cancel_legacy_run(1, 10, 100)
        second, duplicate = cancel_legacy_run(1, 10, 100)
        self.assertTrue(applied)
        self.assertFalse(duplicate)
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "cancelled")
        self.assertIsNone(first["execution_owner"])
        self.assertEqual(self.row(101)["status"], "queued")

    def test_v2_plan_requires_its_versioned_control_path(self):
        ensure_turn(1, 10, 100, text="v2")
        with self.assertRaises(LegacyCancelRequiresPlan):
            cancel_legacy_run(1, 10, 100)
        self.assertEqual(self.row()["status"], "running")

    def test_concurrent_cancel_requests_apply_only_once_under_repeatable_read(self):
        barrier = threading.Barrier(2)
        def cancel():
            barrier.wait(3)
            return cancel_legacy_run(1, 10, 100)
        with ThreadPoolExecutor(max_workers=2) as workers:
            a, b = [future.result(6) for future in (workers.submit(cancel), workers.submit(cancel))]
        self.assertEqual(sum((a[1], b[1])), 1)
        self.assertEqual(a[0], b[0])

    def test_cancel_wins_and_late_finalizer_cannot_create_a_page(self):
        cancel_legacy_run(1, 10, 100)
        with patch.object(mybot, "persist_turn_library_page") as page:
            mybot._finish_run(100, status="succeeded", answer="不得落库的晚到报告")
        page.assert_not_called()
        self.assertEqual(self.row()["status"], "cancelled")
        self.assertEqual(self.row()["answer"], "")

    def test_page_commit_wins_and_cancel_cannot_create_a_cancelled_ghost_page(self):
        entered, release, cancelling = threading.Event(), threading.Event(), threading.Event()
        def page(**values):
            entered.set()
            self.assertTrue(release.wait(4))
            return values["answer"]
        def cancel():
            cancelling.set()
            return cancel_legacy_run(1, 10, 100)
        with patch.object(mybot, "persist_turn_library_page", side_effect=page), ThreadPoolExecutor(max_workers=2) as workers:
            finished = workers.submit(mybot._finish_run, 100, status="succeeded", answer="正式报告")
            try:
                self.assertTrue(entered.wait(3))
                cancelled = workers.submit(cancel)
                self.assertTrue(cancelling.wait(3))
                self.assertFalse(cancelled.done())
            finally:
                release.set()
            finished.result(6)
            row, applied = cancelled.result(6)
        self.assertFalse(applied)
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["answer"], "正式报告")

    def test_cancel_keeps_only_published_answer_deltas_from_the_persistent_stream(self):
        events = [{"seq": 1, "kind": "step", "text": "私有推理"},
                  {"seq": 2, "kind": "answer_delta", "text": "旧草稿"},
                  {"seq": 3, "kind": "answer_reset"},
                  {"seq": 4, "kind": "answer_delta", "text": "已发布片段"}]
        with self.connect() as conn:
            conn.execute("UPDATE mybot_run SET stream_json=? WHERE id=100", (json.dumps({"events": events}),))
        row, applied = cancel_legacy_run(1, 10, 100)
        self.assertTrue(applied)
        self.assertEqual(row["answer"], "已发布片段")

    def test_stream_highwater_supports_null_malformed_and_legacy_json(self):
        for previous in (None, "", "{malformed", '{"events":[]}'):
            with self.subTest(previous=previous):
                with self.connect() as conn:
                    conn.execute("UPDATE mybot_run SET stream_json=? WHERE id=100", (previous,))
                stream._persist(100, [{"kind": "answer_delta", "seq": 10, "text": "中文🙂"}], False)
                saved = json.loads(self.row()["stream_json"])
                self.assertEqual(saved["last_seq"], 10)
                self.assertEqual(saved["events"][0]["text"], "中文🙂")
        legacy = {"events": [{"kind": "answer_delta", "seq": 12, "text": "旧格式"}], "closed": False}
        with self.connect() as conn:
            conn.execute("UPDATE mybot_run SET stream_json=? WHERE id=100", (json.dumps(legacy),))
        stream._persist(100, [{"kind": "answer_delta", "seq": 11, "text": "不得倒退"}], False)
        self.assertEqual(json.loads(self.row()["stream_json"]), legacy)
        stream._persist(100, [{"kind": "answer_delta", "seq": 13, "text": "新格式"}], False)
        self.assertEqual(json.loads(self.row()["stream_json"])["last_seq"], 13)

    def test_concurrent_stream_highwater_never_regresses_under_repeatable_read(self):
        for _ in range(5):
            with self.connect() as conn:
                conn.execute("UPDATE mybot_run SET stream_json=NULL WHERE id=100")
            barrier = threading.Barrier(2)
            def persist(seq):
                barrier.wait(3)
                stream._persist(100, [{"kind": "answer_delta", "seq": seq, "text": str(seq)}], False)
            with ThreadPoolExecutor(max_workers=2) as workers:
                for future in (workers.submit(persist, 40), workers.submit(persist, 60)):
                    future.result(6)
            self.assertEqual(json.loads(self.row()["stream_json"])["last_seq"], 60)

    def test_async_terminal_flush_and_cancel_fencing_on_actual_mysql(self):
        async def exercise():
            token = bind_legacy_execution(100, "worker-one")
            try:
                sink = stream.RunEventSink(100)
                await sink.aopen(execution="local")
                for _ in range(100):
                    sink.handle(AgentEvent(kind="answer_delta", text="字"))
                await sink.aclose(status="partial", answer="字" * 100)
            finally:
                reset_legacy_execution(token)
        asyncio.run(exercise())
        saved = json.loads(self.row()["stream_json"])
        self.assertTrue(saved["closed"])
        self.assertEqual(saved["last_seq"], 102)
        self.assertEqual(saved["events"][-1]["status"], "partial")
        cancelled, applied = cancel_legacy_run(1, 10, 100)
        self.assertTrue(applied)
        self.assertEqual(cancelled["answer"], "字" * 100)
        stream._persist(100, [{"kind": "done", "seq": 200, "status": "succeeded"}], True)
        self.assertEqual(json.loads(self.row()["stream_json"]), saved)


if __name__ == "__main__":
    unittest.main()
