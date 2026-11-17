"""Offline regressions for rollout queue ordering and idempotent controls."""
from __future__ import annotations

import asyncio
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from app import mybot
from app.db import get_conn, init_db
from app.mybot_turn_controller import TurnController
from app.mybot_turn_store import claim_turn, control_turn, ensure_turn, get_turn
from app.mybot_turn_worker import adopt_unpinned_runs, drain_queue, execute_work_turn, recover_and_drain


class FinalTurnReviewTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                ("turn_review_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled,expert_mounted) VALUES(?,'review',1,1)",
                (self.uid,)).lastrowid)
        for target in ("app.mybot.publish_run_started_from_row", "app.mybot.publish_run_finished_for",
                       "app.mybot._persist_run_proposal", "app.mybot.persist_history_focus",
                       "app.mybot.schedule_history_summary_refresh", "app.mybot_session.record_succeeded_user_turn",
                       "app.mybot_events.publish_run_finished_for", "app.mybot_wake.finalize_schedule_wake",
                       "app.mybot_wake.publish_run_started_from_row"):
            mock = patch(target); mock.start(); self.addCleanup(mock.stop)

    def new_run(self, *, v2=False, text="review", status=None):
        status = status or ("queued" if v2 else "running")
        with get_conn() as conn:
            rid = int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,execution_lease_until) VALUES(?,?,?,?,?)",
                (self.uid, self.bid, status, text, "2020-01-01 00:00:00")).lastrowid)
        if v2:
            ensure_turn(self.uid, self.bid, rid, text=text)
        return rid

    def tearDown(self):
        # Global queue draining deliberately considers every Bot. Keep each
        # synthetic fixture terminal so later tests cannot execute this one's
        # queued work when thread offloading adds scheduling boundaries.
        with get_conn() as conn:
            conn.execute("UPDATE mybot SET enabled=0 WHERE id=? AND user_id=?", (self.bid, self.uid))
            conn.execute("UPDATE mybot_turn_state SET phase='cancelled',outcome='cancelled',execution_owner=NULL,lease_until=NULL,fencing_token=fencing_token+1 "
                         "WHERE user_id=? AND bot_id=? AND phase NOT IN ('completed','partial','cancelled','failed')", (self.uid, self.bid))
            conn.execute("UPDATE mybot_run SET status='cancelled',finished_at=CURRENT_TIMESTAMP,execution_owner=NULL,execution_lease_until=NULL "
                         "WHERE user_id=? AND bot_id=? AND status IN ('running','queued')", (self.uid, self.bid))

    def row(self, rid):
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM mybot_run WHERE id=?", (rid,)).fetchone())

    def controller(self, rid):
        lease = claim_turn(self.uid, self.bid, rid)
        self.assertIsNotNone(lease)
        return TurnController.from_lease(self.uid, self.bid, rid, lease)

    async def test_pre_upgrade_unpinned_run_joins_the_v2_queue_in_order(self):
        unpinned = self.new_run(status="queued")
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET execution_lease_until=NULL WHERE id=?", (unpinned,))
        later = self.new_run(v2=True)
        self.assertGreaterEqual(adopt_unpinned_runs(), 1)
        self.assertEqual(get_turn(self.uid, self.bid, unpinned)["phase"], "queued")
        self.assertIsNone(claim_turn(self.uid, self.bid, later))
        enqueued = []
        with patch.object(mybot, "enqueue_mybot_run", side_effect=lambda rid, **kw: enqueued.append(rid)):
            await recover_and_drain()
        self.assertIn(unpinned, enqueued)
        self.assertNotIn(later, enqueued)

    async def test_duplicate_pause_does_not_cancel_a_replacement_worker(self):
        rid = self.new_run(v2=True)
        self.controller(rid)
        control_turn(self.uid, self.bid, rid, "pause", expected_plan_version=1, client_request_id="pause-review")
        control_turn(self.uid, self.bid, rid, "resume", expected_plan_version=1, client_request_id="resume-review")
        replacement = self.controller(rid)
        from app import mybot_turn_worker
        task = asyncio.create_task(asyncio.Event().wait())
        try:
            with patch.dict(mybot_turn_worker._ACTIVE, {rid: task}):
                await mybot.control_run(self.bid, rid,
                    mybot.TurnControlIn(action="pause", expected_plan_version=1, client_request_id="pause-review"),
                    user={"id": self.uid})
                await asyncio.sleep(0)
                self.assertFalse(task.cancelled(), "an idempotent retry interrupted the newer lease")
                replacement.assert_active()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_once_wake_deduplicates_every_accepted_nonterminal_status(self):
        from app.mybot_turn_worker import prepare_new_turn
        from app.mybot_wake import prepare_wake
        for status in ("queued", "paused", "waiting_user"):
            with self.subTest(status=status), get_conn() as conn:
                task_id = int(conn.execute("INSERT INTO automation_task(user_id,bot_id,name,task_type,schedule_type,schedule_value,status,enabled,definition) VALUES(?,?,'once','review','cron','0 9 31 10 *','active',1,?)",
                    (self.uid, self.bid, '{"plan_type":"once"}')).lastrowid)
            with patch("app.mybot_wake._guard_rate"):
                initial = prepare_wake(user_id=self.uid, bot_id=self.bid, task_id=task_id, origin="schedule")
                prepare_new_turn(initial["run_id"])
                with get_conn() as conn:
                    conn.execute("UPDATE mybot_run SET status=? WHERE id=?", (status, initial["run_id"]))
                    # A newer terminal run must not hide the older accepted wait.
                    conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin,schedule_task_id) VALUES(?,?,'failed','later terminal','schedule',?)",
                        (self.uid, self.bid, task_id))
                duplicate = prepare_wake(user_id=self.uid, bot_id=self.bid, task_id=task_id, origin="schedule")
            self.assertTrue(duplicate.get("skipped"), duplicate)
            self.assertEqual(duplicate.get("reason"), "inflight")


if __name__ == "__main__":
    unittest.main()
