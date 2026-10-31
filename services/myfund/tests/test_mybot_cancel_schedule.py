"""Cancellation ends one scheduled execution, without resurrecting once tasks."""
from __future__ import annotations

import json
import unittest
import uuid
from unittest.mock import patch

from fastapi import HTTPException

from app.db import get_conn, init_db, transaction_scope
from app.mybot_run_lifecycle import cancel_legacy_run
from app.mybot_turn_store import control_turn, ensure_turn
from app.mybot_wake import finalize_schedule_wake, prepare_wake, prevent_cancelled_one_shot


class CancelScheduleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                ("cancel_schedule_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'schedules',1)",
                (self.uid,)).lastrowid)
        rate = patch("app.mybot_wake._guard_rate")
        rate.start(); self.addCleanup(rate.stop)
        catchup = patch("app.mybot_wake._should_skip_catchup", return_value=False)
        catchup.start(); self.addCleanup(catchup.stop)

    def task(self, plan="once", *, uid=None, bid=None):
        with get_conn() as conn:
            return int(conn.execute(
                "INSERT INTO automation_task(user_id,bot_id,name,task_type,schedule_type,schedule_value,enabled,status,definition) VALUES(?,?,'scheduled','W6_SCHEDULED_REPORT','daily','09:00',1,'active',?)",
                (uid or self.uid, bid or self.bid, json.dumps({"plan_type": plan})),
            ).lastrowid)

    def wake(self, tid):
        return prepare_wake(user_id=self.uid, bot_id=self.bid, task_id=tid, origin="schedule")

    def task_row(self, tid):
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM automation_task WHERE id=?", (tid,)).fetchone())

    def cancel(self, rid, version):
        if version == "legacy":
            return cancel_legacy_run(self.uid, self.bid, rid)
        ensure_turn(self.uid, self.bid, rid, text="scheduled", origin="schedule")
        return control_turn(self.uid, self.bid, rid, "cancel", expected_plan_version=1,
            client_request_id="cancel-" + str(rid))

    def test_once_cancel_is_atomic_persistent_and_not_woken_again(self):
        for version in ("legacy", "v2"):
            with self.subTest(version=version):
                tid = self.task()
                rid = self.wake(tid)["run_id"]
                self.cancel(rid, version)
                self.assertEqual(self.task_row(tid)["enabled"], 0)
                self.assertEqual(self.task_row(tid)["status"], "paused")
                with self.assertRaises(HTTPException) as caught:
                    self.wake(tid)
                self.assertEqual(caught.exception.status_code, 409)

    def test_repeat_cancel_closes_current_slot_but_allows_future_execution(self):
        for version in ("legacy", "v2"):
            with self.subTest(version=version):
                tid = self.task("repeat")
                rid = self.wake(tid)["run_id"]
                self.cancel(rid, version)
                self.assertEqual(self.task_row(tid)["enabled"], 1)
                with get_conn() as conn:
                    active = conn.execute("SELECT COUNT(*) AS n FROM automation_run WHERE task_id=? AND status='running'", (tid,)).fetchone()
                self.assertEqual(active["n"], 0)
                future = self.wake(tid)
                self.assertFalse(future["skipped"])
                self.assertNotEqual(future["run_id"], rid)

    def test_duplicate_cancel_and_late_finalizer_do_not_disable_reenabled_plan(self):
        for version in ("legacy", "v2"):
            with self.subTest(version=version):
                tid = self.task()
                rid = self.wake(tid)["run_id"]
                self.cancel(rid, version)
                with get_conn() as conn:
                    conn.execute("UPDATE automation_task SET enabled=1,status='active',schedule_value='10:00' WHERE id=?", (tid,))
                self.cancel(rid, version)
                finalize_schedule_wake(rid, "cancelled")
                self.assertEqual(self.task_row(tid)["enabled"], 1)
                self.assertEqual(self.task_row(tid)["schedule_value"], "10:00")
                self.assertFalse(self.wake(tid)["skipped"])

    def test_wrong_owner_or_bot_and_nonschedule_origin_never_disable_task(self):
        own_task = self.task()
        with get_conn() as conn:
            other_uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                ("cancel_other_" + uuid.uuid4().hex,)).lastrowid)
            other_bot = int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'other',1)", (self.uid,)).lastrowid)
        for uid, bid, origin in ((other_uid, self.bid, "schedule"), (self.uid, other_bot, "schedule"), (self.uid, self.bid, "wake"), (self.uid, self.bid, "message")):
            with self.subTest(uid=uid, bid=bid, origin=origin), transaction_scope() as conn:
                rid = conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin,schedule_task_id) VALUES(?,?,'cancelled','cancel',?,?)",
                    (uid, bid, origin, own_task)).lastrowid
                self.assertFalse(prevent_cancelled_one_shot(conn, rid))
            self.assertEqual(self.task_row(own_task)["enabled"], 1)

    def test_partial_once_obeys_existing_failure_cooldown_instead_of_hot_retry(self):
        tid = self.task()
        rid = self.wake(tid)["run_id"]
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status='partial',answer='尚有缺口的阶段稿' WHERE id=?", (rid,))
        finalize_schedule_wake(rid, "partial")
        retry = self.wake(tid)
        self.assertTrue(retry["skipped"])
        self.assertEqual(retry["reason"], "once_cooldown")
        self.assertEqual(self.task_row(tid)["enabled"], 1)
