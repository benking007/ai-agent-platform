"""Opt-in WorkTurn MariaDB / MySQL 8 QA; fresh socket-only disposable instance only.

Shares the defensive database/user fixture of the research transaction tests.
No application credentials, existing database, TCP or production API is used.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
import unittest
from unittest.mock import patch

import test_mybot_research_mysql as mysql_fixture

from app.mybot_turn_controller import TurnController
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import (TurnConflict, TurnOwnershipError, claim_turn, control_turn,
    ensure_turn, get_turn, queue_candidates, requeue_expired)


@unittest.skipUnless(os.environ.get("MYBOT_RESEARCH_MYSQL_SOCKET"), "opt-in disposable MariaDB/MySQL socket not configured")
class WorkTurnMysqlTests(unittest.TestCase):
    connect = classmethod(mysql_fixture.ResearchMysqlTests.connect.__func__)
    _factory = mysql_fixture.ResearchMysqlTests._factory
    tearDownClass = classmethod(mysql_fixture.ResearchMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        mysql_fixture.ResearchMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:
            conn.execute("ALTER TABLE mybot ADD enabled INTEGER NOT NULL DEFAULT 1")
            for col, definition in {"user_message":"TEXT", "answer":"MEDIUMTEXT", "error":"TEXT", "execution_owner":"VARCHAR(64)",
                    "execution_lease_until":"VARCHAR(40)", "created_at":"VARCHAR(40)", "finished_at":"VARCHAR(40)"}.items():
                conn.execute(f"ALTER TABLE mybot_run ADD {col} {definition}")
            conn.executescript_native(turn_schema(mysql=True))

    def setUp(self):
        with self.connect() as conn:
            for table in ("mybot_turn_checkpoint","mybot_turn_action","mybot_turn_item","mybot_turn_task","mybot_turn_plan_revision","mybot_turn_state","mybot_run","mybot"):
                conn.execute("DELETE FROM " + table)
            conn.execute("INSERT INTO mybot(id,user_id) VALUES(10,1),(20,2)")
            conn.execute("INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,created_at) VALUES(100,1,10,'running','合成请求','2026-10-31 00:00:00'),(101,1,10,'running','下一轮','2026-10-31 00:00:01'),(200,2,20,'running','其他用户','2026-10-31 00:00:00')")
        self.barrier=None; self.run_lock_entered=None
        for target in ("app.db.get_conn","app.mybot_turn_store.get_conn"):
            p=patch(target,side_effect=self._factory); p.start(); self.addCleanup(p.stop)
        ensure_turn(1,10,100,text="合成完整请求")

    def controller(self):
        return TurnController.from_lease(1,10,100,claim_turn(1,10,100,owner="worker-one"))

    def test_mysql_additive_ddl_indexes_and_mediumtext(self):
        with self.connect() as conn:
            conn.executescript_native(turn_schema(mysql=True))
            ddl=conn.execute("SHOW CREATE TABLE mybot_turn_state").fetchone()["Create Table"]
            self.assertIn("ENGINE=InnoDB",ddl)
            self.assertIn("mediumtext",ddl.lower())
            keys={r["Key_name"] for r in conn.execute("SHOW INDEX FROM mybot_turn_state").fetchall()}
            self.assertIn("idx_mybot_turn_queue",keys); self.assertIn("idx_mybot_turn_lease",keys)

    def test_two_workers_single_claim_under_repeatable_read(self):
        self.barrier=threading.Barrier(2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(claim_turn,1,10,100) for _ in range(2)]
            results=[f.result(timeout=10) for f in futures]
        self.barrier=None
        self.assertEqual(sum(r is not None for r in results),1)
        self.assertEqual(get_turn(1,10,100)["phase"],"planning")

    def test_fifo_single_bot_slot_and_owner_isolation(self):
        ensure_turn(1,10,101,text="排队下一轮")
        self.assertIsNone(claim_turn(1,10,101))
        ctrl=self.controller()
        self.assertIsNone(claim_turn(1,10,101))
        with self.assertRaises(TurnOwnershipError): get_turn(2,10,100)
        control_turn(1,10,100,"pause",expected_plan_version=1,client_request_id="pause")
        self.assertIsNotNone(claim_turn(1,10,101))

    def test_atomic_budget_reservations_do_not_oversubscribe(self):
        ctrl=self.controller()
        def reserve():
            def apply(state):
                used=state.get("used",0)
                if used >= 3:return False
                state["used"]=used+1
                return True
            return ctrl.budget_mutate(apply)
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures=[pool.submit(reserve) for _ in range(8)]
            self.assertEqual(sum(f.result(timeout=12) for f in futures),3)
        self.assertEqual(ctrl.budget_mutate(lambda state:state["used"]),3)

    def test_cancel_fences_late_page_and_budget_commit(self):
        ctrl=self.controller(); binding=ctrl.start_task("respond")
        control_turn(1,10,100,"cancel",expected_plan_version=1,client_request_id="cancel")
        with self.assertRaises(TurnConflict):ctrl.finish_task(binding,{"status":"completed"},answer="晚到")
        with self.assertRaises(TurnConflict):ctrl.budget_mutate(lambda s:s.update(used=0))
        self.assertEqual(get_turn(1,10,100)["phase"],"cancelled")

    def test_pause_preserves_unknown_action_and_resume_checkpoint(self):
        ctrl=self.controller(); b=ctrl.start_task("respond")
        ctrl.record_action("tool","issued",{"name":"create","task_revision":1},binding=b)
        ctrl.checkpoint({"messages":[{"role":"assistant","reasoning_content":"完整协议"}]},binding=b)
        control_turn(1,10,100,"pause",expected_plan_version=1,client_request_id="pause")
        control_turn(1,10,100,"resume",expected_plan_version=1,client_request_id="resume")
        newer=TurnController.from_lease(1,10,100,claim_turn(1,10,100,owner="worker-two"))
        self.assertEqual(newer.lookup_action("issued")["status"],"uncertain")
        self.assertEqual(newer.restore_checkpoint()["messages"][0]["reasoning_content"],"完整协议")

    def test_goal_revision_cas_and_immutable_plan_versions(self):
        ctrl=self.controller()
        first=control_turn(1,10,100,"steer",expected_plan_version=1,client_request_id="steer",text="改为历史口径")
        self.assertEqual(first["goal_revision"],2)
        self.assertEqual(first["plan_version"],2)
        with self.assertRaises(TurnConflict):control_turn(1,10,100,"pause",expected_plan_version=1,client_request_id="stale")
        with self.connect() as conn:
            self.assertEqual(len(conn.execute("SELECT * FROM mybot_turn_plan_revision WHERE run_id=100").fetchall()),2)

    def test_terminal_status_and_plan_outcome_commit_together(self):
        ctrl=self.controller(); b=ctrl.start_task("respond")
        ctrl.finish_task(b,{"status":"completed"},answer="真实回答")
        result=ctrl.finalize(answer="真实回答")
        self.assertEqual(result["outcome"],"completed")
        with self.connect() as conn:
            row=conn.execute("SELECT status,answer,execution_owner FROM mybot_run WHERE id=100").fetchone()
            self.assertEqual(row["status"],"succeeded"); self.assertEqual(row["answer"],"真实回答"); self.assertIsNone(row["execution_owner"])

    def test_mysql_queue_query_skips_busy_bot_and_preserves_other_owner_progress(self):
        ensure_turn(1,10,101,text="同Bot第二轮")
        ensure_turn(2,20,200,text="其他用户的独立Bot")
        ctrl=self.controller()
        self.assertEqual(queue_candidates(),[{"user_id":2,"bot_id":20,"run_id":200}])

    def test_mysql_v2_waits_for_live_legacy_lease(self):
        with self.connect() as conn:
            conn.execute("UPDATE mybot_run SET execution_owner='old-v1',execution_lease_until='2099-01-01 00:00:00' WHERE id=101")
        self.assertIsNone(claim_turn(1,10,100))
        self.assertEqual(queue_candidates(),[])

    def test_mysql_absolute_expiry_closes_even_unclaimed_queue(self):
        with self.connect() as conn:
            conn.execute("UPDATE mybot_turn_state SET expires_at='2020-01-01 00:00:00' WHERE run_id=100")
        self.assertEqual(requeue_expired(),[{"user_id":1,"bot_id":10,"run_id":100}])
        snapshot=get_turn(1,10,100)
        self.assertEqual(snapshot["phase"],"partial")
        self.assertEqual(snapshot["tasks"][0]["status"],"pending")
        with self.connect() as conn:
            row=conn.execute("SELECT answer,error FROM mybot_run WHERE id=100").fetchone()
        self.assertIn("尚未完成",row["answer"]); self.assertEqual(row["error"],"work_turn_expired")


if __name__ == "__main__":
    unittest.main()
