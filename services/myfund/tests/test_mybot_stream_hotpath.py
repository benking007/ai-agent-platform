"""Offline stream hot-path regressions; no model or external network is used."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from app import mybot_stream as stream
from app.agent_types import AgentEvent
from app.db import get_conn, init_db, _TRANSACTION_CONNECTION
from app.mybot_run_lifecycle import bind_legacy_execution, reset_legacy_execution
from app.mybot_turn_controller import TurnController
from app.mybot_turn_store import claim_turn, control_turn, ensure_turn


class StreamHotPathTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                ("stream_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled,expert_mounted) VALUES(?,'stream',1,1)",
                (self.uid,)).lastrowid)
            self.rid = int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message) VALUES(?,?,'running','analyse')",
                (self.uid, self.bid)).lastrowid)
        self.addCleanup(stream.invalidate_run_stream, self.rid)

    def raw(self):
        with get_conn() as conn:
            row = conn.execute("SELECT stream_json FROM mybot_run WHERE id=?", (self.rid,)).fetchone()
        return json.loads(row["stream_json"] or "{}")

    async def test_token_burst_coalesces_and_terminal_flush_does_not_block_loop(self):
        writes, ticks = [], []
        loop_thread = threading.get_ident()

        def slow_persist(rid, events, closed, controller=None):
            self.assertNotEqual(threading.get_ident(), loop_thread)
            time.sleep(0.06)
            writes.append((json.loads(json.dumps(events)), closed))

        async def ticker():
            for _ in range(20):
                ticks.append(time.monotonic())
                await asyncio.sleep(0.01)

        with patch.object(stream, "_persist", side_effect=slow_persist):
            ticking = asyncio.create_task(ticker())
            sink = stream.RunEventSink(self.rid)
            await sink.aopen(execution="local")
            for _ in range(100):
                sink.handle(AgentEvent(kind="answer_delta", text="字"))
            await sink.aclose(status="succeeded", answer="字" * 100)
            self.assertEqual(len(writes), 2)  # Initial meta + one terminal snapshot.
            self.assertTrue(writes[-1][1])
            self.assertEqual(writes[-1][0][-1]["status"], "succeeded")
            self.assertEqual("".join(e.get("text", "") for e in writes[-1][0] if e["kind"] == "answer_delta"), "字" * 100)
            self.assertGreaterEqual(len(ticks), 8)
            await ticking
        self.assertFalse(any(key[1] == self.rid for key in stream._PENDING_WRITES))

    async def test_terminal_flush_is_durable_without_waiting_for_batch_timer(self):
        sink = stream.RunEventSink(self.rid)
        await sink.aopen(execution="local")
        sink.handle(AgentEvent(kind="answer_delta", text="最终正文"))
        with patch.object(stream, "_WRITE_INTERVAL", 30):
            await asyncio.wait_for(sink.aclose(status="partial", answer="最终正文"), 1)
        raw = self.raw()
        self.assertTrue(raw["closed"])
        self.assertEqual(raw["last_seq"], 3)
        self.assertEqual(raw["events"][-1]["status"], "partial")

    async def test_cancelled_row_rejects_pending_partial_and_terminal_snapshots(self):
        sink = stream.RunEventSink(self.rid)
        await sink.aopen(execution="local")
        before = self.raw()
        sink.handle(AgentEvent(kind="answer_delta", text="late"))
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status='cancelled',answer='kept' WHERE id=?", (self.rid,))
        await sink.aclose(status="succeeded", answer="late success")
        self.assertEqual(self.raw(), before)
        events, closed = await asyncio.to_thread(stream.load_run_stream, self.rid)
        self.assertTrue(closed)
        self.assertEqual(events[-1]["status"], "cancelled")
        self.assertEqual(events[-1]["answer"], "kept")

    async def test_legacy_old_owner_cannot_flush_after_replacement(self):
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET execution_owner='old-owner' WHERE id=?", (self.rid,))
        token = bind_legacy_execution(self.rid, "old-owner")
        try:
            sink = stream.RunEventSink(self.rid)
            await sink.aopen(execution="local")
            before = self.raw()
            sink.handle(AgentEvent(kind="answer_delta", text="old owner"))
            with get_conn() as conn:
                conn.execute("UPDATE mybot_run SET execution_owner='replacement' WHERE id=?", (self.rid,))
            await sink.aclose(status="succeeded", answer="old owner")
            self.assertEqual(self.raw(), before)
        finally:
            reset_legacy_execution(token)

    async def test_nonterminal_pending_snapshot_cannot_rewrite_ended_run(self):
        for status in ("succeeded", "partial", "failed"):
            with self.subTest(status=status):
                stream.invalidate_run_stream(self.rid)
                with get_conn() as conn:
                    conn.execute("UPDATE mybot_run SET status='running',stream_json=NULL WHERE id=?", (self.rid,))
                sink = stream.RunEventSink(self.rid)
                await sink.aopen(execution="local")
                before = self.raw()
                sink.handle(AgentEvent(kind="answer_delta", text="late nonterminal callback"))
                with get_conn() as conn:
                    conn.execute("UPDATE mybot_run SET status=?,answer='durable result' WHERE id=?", (status, self.rid))
                await sink.flush()
                self.assertEqual(self.raw(), before)
                events, closed = stream.load_run_stream(self.rid)
                self.assertTrue(closed)
                self.assertEqual(events[-1]["status"], status)
                self.assertEqual(events[-1]["answer"], "durable result")
                self.assertNotIn(self.rid, stream._RUNS)

    async def test_v2_fenced_owner_rejects_pending_write_after_pause(self):
        ensure_turn(self.uid, self.bid, self.rid, text="research")
        lease = claim_turn(self.uid, self.bid, self.rid)
        ctrl = TurnController.from_lease(self.uid, self.bid, self.rid, lease)
        sink = stream.RunEventSink(self.rid, controller=ctrl)
        await sink.aopen(execution="local")
        before = self.raw()
        sink.handle(AgentEvent(kind="answer_delta", text="late"))
        control_turn(self.uid, self.bid, self.rid, "pause", expected_plan_version=1, client_request_id="pause")
        await sink.flush()
        self.assertEqual(self.raw(), before)

    async def test_sse_slow_reads_and_plan_probe_run_off_loop_once_for_legacy(self):
        reads, probes, ticks = [], [], []
        loop_thread = threading.get_ident()

        def read(rid, **kwargs):
            self.assertNotEqual(threading.get_ident(), loop_thread)
            time.sleep(0.025)
            reads.append(rid)
            return ([{"kind": "step", "seq": len(reads), "text": "step"}], len(reads) >= 4)

        def plan(rid):
            self.assertNotEqual(threading.get_ident(), loop_thread)
            time.sleep(0.025)
            probes.append(rid)
            return None, None

        async def ticker():
            while len(reads) < 4:
                ticks.append(True)
                await asyncio.sleep(0.005)

        with patch.object(stream, "load_run_stream", side_effect=read), patch.object(stream, "_initial_stream_plan", side_effect=plan):
            ticking = asyncio.create_task(ticker())
            frames = [frame async for frame in stream.iter_run_sse(self.rid)]
            await ticking
        self.assertEqual(len(frames), 4)
        self.assertEqual(probes, [self.rid])
        self.assertGreaterEqual(len(ticks), 10)

    async def test_fresh_thread_io_never_borrows_parent_transaction(self):
        marker = object()
        token = _TRANSACTION_CONNECTION.set(marker)
        try:
            actual = await asyncio.to_thread(stream._fresh_io, _TRANSACTION_CONNECTION.get)
            self.assertIsNone(actual)
            self.assertIs(_TRANSACTION_CONNECTION.get(), marker)
        finally:
            _TRANSACTION_CONNECTION.reset(token)

    async def test_cancel_during_threaded_open_is_reaped_before_final_close(self):
        actual = stream._persist

        def slow_persist(*args, **kwargs):
            time.sleep(0.06)
            return actual(*args, **kwargs)

        sink = stream.RunEventSink(self.rid)

        async def run():
            try:
                await sink.aopen(execution="local")
            finally:
                await sink.aclose(status="failed", error="cancelled during opening")

        with patch.object(stream, "_persist", side_effect=slow_persist):
            task = asyncio.create_task(run())
            await asyncio.sleep(0.01)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertNotIn(self.rid, stream._RUNS)
        self.assertTrue(self.raw()["closed"])
        self.assertEqual(self.raw()["events"][-1]["status"], "failed")

    async def test_new_v2_sink_restores_durable_cursor_not_stale_memory_bucket(self):
        ensure_turn(self.uid, self.bid, self.rid, text="research")
        old = TurnController.from_lease(self.uid, self.bid, self.rid, claim_turn(self.uid, self.bid, self.rid))
        sink = stream.RunEventSink(self.rid, controller=old)
        sink.open(execution="local")
        sink.handle(AgentEvent(kind="answer_delta", text="stale memory"))
        control_turn(self.uid, self.bid, self.rid, "pause", expected_plan_version=1, client_request_id="pause")
        control_turn(self.uid, self.bid, self.rid, "resume", expected_plan_version=1, client_request_id="resume")
        fresh = TurnController.from_lease(self.uid, self.bid, self.rid, claim_turn(self.uid, self.bid, self.rid))
        events = [{"kind": "answer_delta", "seq": 500, "text": "durable fresh owner"}]
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET stream_json=? WHERE id=?",
                         (json.dumps({"events": events, "closed": False, "last_seq": 500}), self.rid))
        replacement = stream.RunEventSink(self.rid, controller=fresh)
        await replacement.aopen(execution="local")
        raw = self.raw()
        self.assertEqual(raw["last_seq"], 501)
        self.assertIn("durable fresh owner", json.dumps(raw))
        self.assertNotIn("stale memory", json.dumps(raw))

    async def test_unchanged_cross_worker_snapshot_is_not_reparsed(self):
        sink = stream.RunEventSink(self.rid)
        sink.open(execution="local")
        sink.close(status="failed", error="done")
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status='failed' WHERE id=?", (self.rid,))
        cache = {}
        with patch.object(stream.json, "loads", wraps=json.loads) as loads:
            first = stream.load_run_stream(self.rid, _cache=cache)
            second = stream.load_run_stream(self.rid, _cache=cache)
        self.assertEqual(first, second)
        self.assertEqual(loads.call_count, 1)

    async def test_v1_without_turn_tables_still_replays_terminal_stream(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE mybot_run(id INTEGER,user_id INTEGER,bot_id INTEGER,status TEXT,stream_json TEXT,answer TEXT,error TEXT)")
        conn.execute("INSERT INTO mybot_run VALUES(?,?,?,?,?,?,?)", (self.rid, self.uid, self.bid, "partial", "{}", "bounded report", "gap"))
        with patch.object(stream, "get_conn", return_value=conn), patch("app.mybot_turn_worker.get_conn", return_value=conn):
            self.assertEqual(stream._initial_stream_plan(self.rid), (None, None))
            events, closed = stream.load_run_stream(self.rid)
        conn.close()
        self.assertTrue(closed)
        self.assertEqual(events[-1]["status"], "partial")


if __name__ == "__main__":
    unittest.main()
