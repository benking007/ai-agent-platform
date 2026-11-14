"""Versionless run cancel: the old client endpoint backed by WorkTurn control."""
from __future__ import annotations

import unittest
import uuid
from unittest.mock import patch

from fastapi import HTTPException

from app import mybot
from app.db import get_conn, init_db
from app.mybot_turn_store import claim_turn, ensure_turn, get_turn


class RunCancelTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                ("run_cancel_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name,persona,enabled,expert_mounted) VALUES(?,'cancel','',1,1)",
                (self.uid,)).lastrowid)
        self.user = {"id": self.uid}
        self.finished = patch("app.mybot.publish_run_finished_for")
        self.finished_mock = self.finished.start(); self.addCleanup(self.finished.stop)
        self.interrupt = patch("app.mybot_turn_worker.interrupt_local")
        self.interrupt_mock = self.interrupt.start(); self.addCleanup(self.interrupt.stop)
        self.enqueue = patch.object(mybot, "enqueue_mybot_run")
        self.enqueue_mock = self.enqueue.start(); self.addCleanup(self.enqueue.stop)
        for target in ("app.mybot_turn_worker.publish_plan", "app.mybot_wake.finalize_schedule_wake"):
            mock = patch(target); mock.start(); self.addCleanup(mock.stop)

    def tearDown(self):
        with get_conn() as conn:
            conn.execute("UPDATE mybot SET enabled=0 WHERE id=?", (self.bid,))

    def run_row(self, *, status="queued", pinned=True, owner=None):
        with get_conn() as conn:
            rid = int(conn.execute(
                "INSERT INTO mybot_run(user_id,bot_id,status,user_message,execution_owner) VALUES(?,?,?,?,?)",
                (self.uid, self.bid, status, "合成请求", owner)).lastrowid)
        if pinned:
            ensure_turn(self.uid, self.bid, rid, text="合成请求")
        return rid

    def status(self, rid):
        with get_conn() as conn:
            return conn.execute("SELECT status FROM mybot_run WHERE id=?", (rid,)).fetchone()["status"]

    async def test_owned_cancel_is_idempotent_and_leaves_later_queue_items(self):
        first, later = self.run_row(), self.run_row()
        result = await mybot.cancel_run(self.bid, first, self.user)
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["already_terminal"])
        self.assertEqual(result["run"]["id"], first)
        self.assertEqual(result["plan"]["phase"], "cancelled")
        again = await mybot.cancel_run(self.bid, first, self.user)
        self.assertTrue(again["cancelled"])
        self.assertTrue(again["already_terminal"])
        self.finished_mock.assert_called_once()
        self.assertEqual(self.status(later), "queued")
        self.assertEqual(get_turn(self.uid, self.bid, later)["phase"], "queued")
        self.assertIn(later, [call.args[0] for call in self.enqueue_mock.call_args_list])

    async def test_running_turn_is_cancelled_and_local_worker_interrupted(self):
        rid = self.run_row()
        self.assertIsNotNone(claim_turn(self.uid, self.bid, rid))
        result = await mybot.cancel_run(self.bid, rid, self.user)
        self.assertTrue(result["cancelled"])
        self.interrupt_mock.assert_called_once_with(rid)

    async def test_wrong_owner_and_missing_run_are_not_found(self):
        rid = self.run_row()
        for bot_id, run_id, user in ((self.bid, rid, {"id": self.uid + 10_000}),
                                     (self.bid + 10_000, rid, self.user),
                                     (self.bid, rid + 10_000, self.user)):
            with self.subTest(bot_id=bot_id, run_id=run_id), self.assertRaises(HTTPException) as caught:
                await mybot.cancel_run(bot_id, run_id, user)
            self.assertEqual(caught.exception.status_code, 404)
        self.assertEqual(self.status(rid), "queued")

    async def test_unpinned_pre_upgrade_run_is_pinned_then_cancelled(self):
        rid = self.run_row(status="running", pinned=False)
        result = await mybot.cancel_run(self.bid, rid, self.user)
        self.assertTrue(result["cancelled"])
        self.assertEqual(get_turn(self.uid, self.bid, rid)["phase"], "cancelled")

    async def test_terminal_runs_are_reported_without_change(self):
        for status in ("succeeded", "failed"):
            with self.subTest(status=status):
                rid = self.run_row(status=status, pinned=False)
                result = await mybot.cancel_run(self.bid, rid, self.user)
                self.assertFalse(result["cancelled"])
                self.assertTrue(result["already_terminal"])
                self.assertIsNone(result["plan"])
                self.assertEqual(self.status(rid), status)
        self.finished_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
