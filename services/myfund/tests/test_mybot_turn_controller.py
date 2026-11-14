"""Offline WorkTurn contract: SQLite isolation, CAS, fencing and real acceptance."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from app import config
from app.db import get_conn
from app.mybot_turn_controller import TurnController
from app.mybot_turn_plan import PlanError, bootstrap_plan, validate_plan
from app.mybot_turn_schema import turn_schema, turn_tables
from app.mybot_turn_store import (TurnConflict, TurnOwnershipError, claim_turn, control_turn,
    ensure_turn, events_since, get_turn, queue_candidates, requeue_expired, release_slot)


def research_plan():
    return {"goal": "核对盈利驱动并报告", "must_answer": ["user_request"], "input_ids": ["initial"], "tasks": [
        {"task_id": "evidence", "title": "取财务证据", "kind": "evidence", "question_ids": ["user_request"], "depends_on": [], "required": True,
         "acceptance": ["关键事实有实际收据"]},
        {"task_id": "report", "title": "汇总报告", "kind": "report", "question_ids": ["user_request"], "depends_on": ["evidence"], "required": True,
         "supersedes_task_id": "respond", "acceptance": ["正文与已核验材料及缺口一致"]}]}


class TurnPlanTests(unittest.TestCase):
    def test_every_input_bootstraps_without_a_model(self):
        for text in ("你好", "现价？", "深度分析", "a" * 20_000):
            self.assertEqual(bootstrap_plan(text)["tasks"][0]["task_id"], "respond")

    def test_stable_ids_and_changed_revision(self):
        original = bootstrap_plan("你好")
        unchanged = validate_plan(original, original)
        self.assertEqual(unchanged["tasks"][0]["task_revision"], 1)
        proposal = copy.deepcopy(original); proposal["tasks"][0]["title"] = "更新任务"
        self.assertEqual(validate_plan(proposal, original)["tasks"][0]["task_revision"], 2)

    def test_rejects_cycles_missing_dependencies_and_model_done(self):
        for key, val in (("depends_on", ["respond"]), ("depends_on", ["absent"]), ("status", "completed")):
            proposal = bootstrap_plan("分析"); proposal["tasks"][0][key] = val
            with self.subTest(key=key, val=val), self.assertRaises(PlanError):
                validate_plan(proposal)

    def test_original_questions_and_required_task_cannot_disappear(self):
        prior = bootstrap_plan("分析")
        proposal = research_plan(); del proposal["tasks"][1]["supersedes_task_id"]
        with self.assertRaises(PlanError):
            validate_plan(proposal, prior)
        proposal = bootstrap_plan("分析"); proposal["must_answer"] = ["different"]
        with self.assertRaises(PlanError):
            validate_plan(proposal, prior)

    def test_cannot_select_identity_budget_or_permissions(self):
        for key in ("user_id", "execution_owner", "fencing_token", "budget", "tool_scope", "outcome"):
            proposal = bootstrap_plan("分析"); proposal[key] = 1
            with self.subTest(key=key), self.assertRaises(PlanError):
                validate_plan(proposal)

    def test_unique_final_report_covers_questions(self):
        proposal = research_plan(); proposal["tasks"].append(dict(proposal["tasks"][1], task_id="other_report"))
        with self.assertRaises(PlanError):
            validate_plan(proposal)

    def test_mysql_schema_is_additive_and_separate(self):
        sql = turn_schema(True)
        self.assertEqual(len(turn_tables()), 6)
        self.assertEqual(sql.count("CREATE TABLE IF NOT EXISTS"), 6)
        self.assertNotIn("DROP ", sql)
        self.assertIn("MEDIUMTEXT", sql)


class TurnControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        settings = patch.multiple(config, DB_ENGINE="sqlite", DB_PATH=str(Path(self.temp.name) / "turn.db"))
        settings.start(); self.addCleanup(settings.stop)
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,user_message TEXT,answer TEXT,error TEXT,execution_owner TEXT,execution_lease_until TEXT,created_at TEXT,finished_at TEXT);
INSERT INTO mybot(id,user_id) VALUES(10,1),(11,1),(20,2);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,created_at) VALUES
 (100,1,10,'running','初始请求','2026-10-31 00:00:00'),
 (101,1,10,'running','下一请求','2026-10-31 00:00:01'),
 (110,1,11,'running','另一Bot','2026-10-31 00:00:00'),
 (200,2,20,'running','另一用户','2026-10-31 00:00:00');
""" + turn_schema())
        ensure_turn(1, 10, 100, text="初始完整请求")
        self.lease = claim_turn(1, 10, 100, owner="worker-one")
        self.ctrl = TurnController.from_lease(1, 10, 100, self.lease)

    def control(self, action, request_id="a", **kwargs):
        return control_turn(1, 10, 100, action, expected_plan_version=self.ctrl.snapshot()["plan_version"], client_request_id=request_id, **kwargs)

    def start(self):
        return self.ctrl.start_task("respond")

    def test_owned_get_and_mutation(self):
        for uid, bid, rid in ((2,10,100), (1,11,100), (1,10,200)):
            with self.subTest(uid=uid,bid=bid,rid=rid), self.assertRaises(TurnOwnershipError):
                get_turn(uid,bid,rid)

    def test_ensure_idempotent_preserves_original_input_and_plan(self):
        first = self.ctrl.snapshot()
        again = ensure_turn(1,10,100,text="不得覆盖")
        self.assertEqual(first["plan_version"], again["plan_version"])
        self.assertEqual(self.ctrl.inputs()[0]["text"], "初始完整请求")

    def test_fifo_and_one_active_slot(self):
        ensure_turn(1,10,101,text="第二轮")
        self.assertIsNone(claim_turn(1,10,101,owner="worker-two"))
        self.control("pause")
        self.assertIsNotNone(claim_turn(1,10,101,owner="worker-two"))

    def test_legacy_owner_never_overwritten(self):
        ensure_turn(1,11,110,text="另一Bot")
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET execution_owner='newer' WHERE id=110")
        self.assertIsNone(claim_turn(1,11,110,owner="older"))

    def test_single_concurrent_claim_winner(self):
        ensure_turn(1,11,110,text="并发")
        results=[]
        def claim():
            results.append(claim_turn(1,11,110))
        threads=[threading.Thread(target=claim) for _ in range(2)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(sum(x is not None for x in results),1)

    def test_dependencies_gate_start_and_completion_unlocks(self):
        snapshot = self.ctrl.revise_plan(research_plan(), expected_plan_version=1)
        self.assertEqual([t["task_id"] for t in self.ctrl.ready_tasks(10)], ["evidence"])
        with self.assertRaises(TurnConflict): self.ctrl.start_task("report")
        binding=self.ctrl.start_task("evidence")
        result="原始财报数值"
        context={"_mybot_research_evidence_state":{"owner":{"user_id":1,"bot_id":10,"run_id":100},"records":[{"id":"ev-one","result":result,"result_hash":hashlib.sha256(result.encode()).hexdigest()}]}}
        done=self.ctrl.finish_task(binding,{"status":"completed","evidence_refs":["toolreceipt:ev-one"],"covered_question_ids":["user_request"]},context=context)
        self.assertEqual(done["tasks"][0]["status"],"completed")
        self.assertEqual(self.ctrl.ready_tasks()[0]["task_id"],"report")
        self.assertEqual(snapshot["plan_version"],done["plan_version"])
        self.assertGreater(done["task_state_version"],snapshot["task_state_version"])

    def test_model_completion_claim_and_successful_tool_do_not_complete(self):
        binding=self.start()
        self.ctrl.record_tool_result(binding,name="quote",arguments={},result={"price":1})
        done=self.ctrl.finish_task(binding,{"status":"completed","checks":["all passed"],"answer":"invented"})
        self.assertEqual(done["tasks"][0]["status"],"blocked")
        final=self.ctrl.finalize(answer="有边界结果")
        self.assertEqual(final["outcome"],"partial")

    def test_actual_answer_simple_task_can_complete(self):
        binding=self.start()
        done=self.ctrl.finish_task(binding,{"status":"completed"},answer="你好")
        self.assertEqual(done["tasks"][0]["status"],"completed")
        final=self.ctrl.finalize(answer="你好")
        self.assertEqual(final["outcome"],"completed")
        self.assertTrue(final["changed"])
        self.assertFalse(self.ctrl.finalize(answer="不能覆盖")["changed"])
        with get_conn() as conn:
            row=conn.execute("SELECT * FROM mybot_run WHERE id=100").fetchone()
            self.assertEqual(row["status"],"succeeded"); self.assertEqual(row["answer"],"你好")

    def test_empty_response_retry_is_once_and_survives_controller_recreation(self):
        binding = self.start()
        blocked = self.ctrl.finish_task(binding, {"status": "completed", "reason": "正文误放入reason"})
        retry = self.ctrl.retry_empty_response("respond", expected_plan_version=1,
            expected_task_state_version=blocked["tasks"][0]["task_state_version"])
        self.assertEqual(retry["tasks"][0]["status"], "pending")
        self.assertEqual(retry["tasks"][0]["response_body_retries"], 1)
        replacement = TurnController.from_lease(1, 10, 100, self.lease)
        binding = replacement.start_task("respond")
        blocked = replacement.finish_task(binding, {"status": "completed"})
        self.assertIsNone(replacement.retry_empty_response("respond", expected_plan_version=1,
            expected_task_state_version=blocked["tasks"][0]["task_state_version"]))
        self.assertEqual(replacement.snapshot()["tasks"][0]["status"], "blocked")

    def test_response_retry_does_not_reopen_other_failures_or_stale_state(self):
        binding = self.start()
        blocked = self.ctrl.finish_task(binding, {"status": "blocked", "reason": "用户尚未确认"}, answer="请确认")
        self.assertIsNone(self.ctrl.retry_empty_response("respond", expected_plan_version=1,
            expected_task_state_version=blocked["tasks"][0]["task_state_version"]))
        with self.assertRaises(TurnConflict):
            self.ctrl.retry_empty_response("respond", expected_plan_version=1, expected_task_state_version=0)

    def test_failed_or_empty_evidence_cannot_pass(self):
        self.ctrl.revise_plan(research_plan(),expected_plan_version=1)
        b=self.ctrl.start_task("evidence")
        done=self.ctrl.finish_task(b,{"evidence_refs":["ev-fake"],"covered_question_ids":["user_request"]},context={})
        self.assertEqual(done["tasks"][0]["status"],"blocked")

    def test_finalizing_delivers_partial_without_forging_dependencies(self):
        self.ctrl.revise_plan(research_plan(),expected_plan_version=1)
        self.ctrl.set_phase("finalizing")
        final=self.ctrl.finalize(answer="尚未取得必要财务数据")
        self.assertEqual(final["outcome"],"partial")
        self.assertTrue(all(t["status"]=="pending" for t in final["tasks"]))

    def test_pause_cancel_and_steer_fence_old_workers(self):
        b=self.start(); self.control("pause")
        for operation in (lambda:self.ctrl.authorize_tool_binding(b),lambda:self.ctrl.budget_mutate(lambda x:x.update(a=1)),lambda:self.ctrl.finalize(answer="晚到")):
            with self.assertRaises(TurnConflict): operation()
        self.control("resume",request_id="resume")
        lease=claim_turn(1,10,100,owner="new-worker")
        new=TurnController.from_lease(1,10,100,lease)
        self.assertGreater(new.fencing_token,self.ctrl.fencing_token)
        control_turn(1,10,100,"steer",expected_plan_version=1,client_request_id="steer",text="改为历史口径")
        with self.assertRaises(TurnConflict): new.set_phase("running")
        snap=get_turn(1,10,100)
        self.assertEqual(snap["goal_revision"],2); self.assertEqual(snap["plan_version"],2)

    def test_control_idempotency_and_cas(self):
        first=self.control("pause")
        self.assertEqual(first["seq"],self.control("pause")["seq"])
        with self.assertRaises(TurnConflict): self.control("cancel")
        with self.assertRaises(TurnConflict):
            control_turn(1,10,100,"resume",expected_plan_version=0,client_request_id="resume")

    def test_budget_reservation_is_atomic_and_persists_pause(self):
        def mutate(state):
            state["used"]=state.get("used",0)+1
            return state["used"]
        values=[]
        threads=[threading.Thread(target=lambda:values.append(self.ctrl.budget_mutate(mutate))) for _ in range(6)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertEqual(sorted(values),list(range(1,7)))
        self.control("pause"); self.control("resume",request_id="resume")
        new=TurnController.from_lease(1,10,100,claim_turn(1,10,100,owner="new"))
        self.assertEqual(new.budget_mutate(lambda s:s["used"]),6)

    def test_action_receipts_private_and_no_replay_or_overwrite(self):
        b=self.start()
        metadata={"schema_hash":"schema-one"}
        self.ctrl.record_tool_result(b,name="create",arguments={"symbol":"600519"},result={"id":123,"authorization":"secret"},action_id="write-one",metadata=metadata)
        found=self.ctrl.find_tool_action("create",{"symbol":"600519"},binding=b,schema_hash="schema-one")
        self.assertEqual(found["status"],"succeeded")
        self.assertEqual(found["result"]["authorization"],"[credential omitted]")
        self.assertIsNone(self.ctrl.find_tool_action("create",{"symbol":"600519"},binding=b,schema_hash="different"))
        with self.assertRaises(TurnConflict):
            self.ctrl.record_tool_result(b,name="create",arguments={"symbol":"600519"},result={"id":456},action_id="write-one",metadata=metadata)
        public=json.dumps(events_since(1,10,100),ensure_ascii=False)
        self.assertNotIn("600519",public); self.assertNotIn("secret",public)

    def test_checkpoint_full_private_protocol_and_new_goal_not_replayed(self):
        b=self.start()
        data={"messages":[{"role":"assistant","reasoning_content":"private reasoning","tool_calls":[{"id":"one"}]}],"protocol_archive":["complete original"]}
        self.ctrl.checkpoint(data,binding=b)
        self.assertEqual(self.ctrl.restore_checkpoint(),data)
        self.assertNotIn("private reasoning",json.dumps(self.ctrl.snapshot()))
        self.control("steer",text="修改目标")
        new=TurnController.from_lease(1,10,100,claim_turn(1,10,100,owner="new"))
        self.assertIsNone(new.restore_checkpoint())

    def test_recovery_preserves_checkpoint_marks_unknown_actions(self):
        b=self.start(); self.ctrl.checkpoint({"messages":["original"]},binding=b)
        self.ctrl.record_action("tool","unknown",{"name":"create","arguments_hash":"hash","task_revision":1},binding=b)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_turn_state SET lease_until='2020-01-01 00:00:00' WHERE run_id=100")
            conn.execute("UPDATE mybot_run SET execution_lease_until='2020-01-01 00:00:00' WHERE id=100")
        self.assertEqual(requeue_expired(),[{"user_id":1,"bot_id":10,"run_id":100}])
        new=TurnController.from_lease(1,10,100,claim_turn(1,10,100,owner="new"))
        self.assertEqual(new.lookup_action("unknown")["status"],"uncertain")
        self.assertEqual(new.restore_checkpoint(),{"messages":["original"]})

    def test_events_monotonic_and_callback_after_commit(self):
        seen=[]
        self.ctrl.on_change=lambda snap:seen.append(get_turn(1,10,100)["seq"])
        b=self.start(); self.ctrl.finish_task(b,{"status":"completed"},answer="你好")
        seq=[e["seq"] for e in events_since(1,10,100)]
        self.assertEqual(seq,list(range(1,max(seq)+1)))
        self.assertEqual(seen,sorted(seen)); self.assertEqual(len(seen),2)

    def test_plan_revision_cas_retains_immutable_history(self):
        b=self.start(); proposal=bootstrap_plan("不同显示目标")
        self.ctrl.revise_plan(proposal,expected_plan_version=1)
        with self.assertRaises(TurnConflict): self.ctrl.revise_plan(proposal,expected_plan_version=1)
        with self.assertRaises(TurnConflict): self.ctrl.authorize_tool_binding(b)
        self.assertEqual(len(self.ctrl.snapshot()["revisions"]),2)

    def test_report_binding_not_arbitrary_model_flag(self):
        b=self.start(); self.assertFalse(self.ctrl.is_finalizer_task(b))

    def test_required_task_cannot_be_waived(self):
        b=self.start()
        result=self.ctrl.finish_task(b,{"status":"not_applicable","reason":"不想做"})
        self.assertEqual(result["tasks"][0]["status"],"blocked")

    def test_waiting_user_releases_slot_without_completion(self):
        b=self.start()
        result=self.ctrl.finish_task(b,{"status":"waiting_user","reason":"需要选定标的"})
        self.assertEqual(result["phase"],"waiting_user")
        self.assertEqual(result["tasks"][0]["status"],"waiting_user")
        self.assertIsNone(claim_turn(1,10,100,owner="wrong-resume"))

    def test_fixed_expiry_is_not_reset_by_resume(self):
        self.control("pause")
        with get_conn() as conn: conn.execute("UPDATE mybot_turn_state SET expires_at='2020-01-01 00:00:00' WHERE run_id=100")
        with self.assertRaises(TurnConflict): self.control("resume",request_id="resume")

    def test_disabled_bot_is_never_claimed_or_executed(self):
        ensure_turn(1,11,110,text="disabled")
        with get_conn() as conn: conn.execute("UPDATE mybot SET enabled=0 WHERE id IN (10,11)")
        self.assertIsNone(claim_turn(1,11,110))
        self.assertEqual(queue_candidates(),[])
        with self.assertRaises(TurnConflict): self.ctrl.assert_active()

    def test_pinned_unknown_executor_not_silently_migrated(self):
        ensure_turn(1,11,110,text="newer")
        with get_conn() as conn: conn.execute("UPDATE mybot_turn_state SET executor_version='work-turn-v99' WHERE run_id=110")
        self.assertIsNone(claim_turn(1,11,110))
        self.assertEqual(queue_candidates(),[])

    def test_page_write_and_finalize_can_share_guarded_transaction(self):
        from app.db import transaction_scope
        with transaction_scope() as conn:
            self.ctrl.assert_active()
            conn.execute("UPDATE mybot_run SET answer='private persisted artifact' WHERE id=100")
            self.ctrl.finalize(answer="public result",partial=True)
        self.assertEqual(self.ctrl.snapshot()["phase"],"partial")

    def test_unrelated_plan_revision_can_explicitly_rebind_unchanged_task(self):
        b=self.start()
        proposal=bootstrap_plan("仅修改目标展示，不修改任务定义")
        self.ctrl.revise_plan(proposal,expected_plan_version=1)
        with self.assertRaises(TurnConflict): self.ctrl.authorize_tool_binding(b)
        current=self.ctrl.rebind_task(b)
        self.assertEqual(current["task_revision"],b["task_revision"])
        self.assertTrue(self.ctrl.authorize_tool_binding(current))

    def test_pause_freezes_active_time_without_resetting_usage(self):
        import time
        self.ctrl.budget_mutate(lambda s:s.update(active_started_at=time.time()-3,active_used_seconds=2,attempts={"one":{"charged_input":20}}))
        self.control("pause")
        with get_conn() as conn:
            state=json.loads(conn.execute("SELECT budget_json FROM mybot_turn_state WHERE run_id=100").fetchone()[0])
        self.assertIsNone(state["active_started_at"])
        self.assertGreaterEqual(state["active_used_seconds"],5)
        self.assertEqual(state["attempts"]["one"]["charged_input"],20)

    def test_controls_preserve_unknown_write_and_model_exposure(self):
        b=self.start()
        self.ctrl.record_action("tool","issued-write",{"name":"create","task_revision":1},binding=b)
        self.ctrl.budget_mutate(lambda s:s.update(attempts={"issued-model":{"status":"in_flight","charged_input":600,"charged_output":500,"usage_known":False}},steps={"one":{"status":"started"}}))
        self.control("pause")
        with get_conn() as conn:
            action=conn.execute("SELECT status FROM mybot_turn_action WHERE run_id=100 AND action_id='issued-write'").fetchone()[0]
            budget=json.loads(conn.execute("SELECT budget_json FROM mybot_turn_state WHERE run_id=100").fetchone()[0])
        self.assertEqual(action,"uncertain")
        self.assertEqual(budget["attempts"]["issued-model"]["status"],"unknown")
        self.assertEqual(budget["attempts"]["issued-model"]["charged_output"],500)

    def test_nested_finalization_does_not_publish_before_outer_commit(self):
        from app.db import transaction_scope
        seen=[]; self.ctrl.on_change=lambda s:seen.append(s["phase"])
        with transaction_scope():
            self.ctrl.assert_active()
            self.ctrl.finalize(answer="阶段结果",partial=True)
            self.assertEqual(seen,[])
        self.ctrl.flush_changes()
        self.assertEqual(seen,["partial"])

    def test_stale_guard_prevents_page_write_in_shared_transaction(self):
        from app.db import transaction_scope
        self.control("cancel")
        with self.assertRaises(TurnConflict), transaction_scope() as conn:
            self.ctrl.assert_active()
            conn.execute("UPDATE mybot_run SET answer='late artifact' WHERE id=100")
        with get_conn() as conn:
            self.assertIsNone(conn.execute("SELECT answer FROM mybot_run WHERE id=100").fetchone()[0])

    def test_waiting_delivery_projects_question_but_not_terminal(self):
        b=self.start()
        self.ctrl.finish_task(b,{"status":"waiting_user","reason":"需选标的"})
        result=self.ctrl.deliver_waiting("请确认要研究哪家公司？")
        self.assertTrue(result["changed"])
        self.assertEqual(result["phase"],"waiting_user"); self.assertIsNone(result["outcome"])
        with get_conn() as conn:
            row=conn.execute("SELECT answer,status,finished_at FROM mybot_run WHERE id=100").fetchone()
            self.assertEqual(row["answer"],"请确认要研究哪家公司？")
            self.assertEqual(row["status"],"waiting_user"); self.assertIsNone(row["finished_at"])
        with self.assertRaises(TurnConflict): self.ctrl.deliver_waiting("重复")

    def test_waiting_delivery_cannot_follow_user_pause_or_steer(self):
        b=self.start(); self.ctrl.finish_task(b,{"status":"waiting_user"})
        self.control("pause")
        with self.assertRaises(TurnConflict): self.ctrl.deliver_waiting("旧问题")

    def test_no_waiting_transition_cannot_project_question(self):
        self.control("pause")
        with self.assertRaises(TurnConflict): self.ctrl.deliver_waiting("伪等待问题")

    def test_changed_upstream_invalidates_downstream_not_unrelated_definition(self):
        proposal=research_plan()
        proposal["tasks"].append({"task_id":"independent","title":"独立回应","kind":"respond","question_ids":["user_request"],"required":False,"depends_on":[],"acceptance":["单独回应"]})
        self.ctrl.revise_plan(proposal,expected_plan_version=1)
        b=self.ctrl.start_task("independent")
        self.ctrl.finish_task(b,{"status":"completed"},answer="独立产物")
        before=self.ctrl.snapshot()
        changed=copy.deepcopy(proposal); changed["tasks"][0]["title"]="改为核对修订财报"
        after=self.ctrl.revise_plan(changed,expected_plan_version=2)
        tasks={t["task_id"]:t for t in after["tasks"]}
        self.assertEqual(tasks["evidence"]["task_revision"],2)
        self.assertEqual(tasks["report"]["task_revision"],1)
        self.assertEqual(tasks["report"]["validation"]["status"],"not_checked")
        self.assertEqual(tasks["independent"]["status"],"completed")
        self.assertEqual(tasks["independent"]["task_state_version"],next(t for t in before["tasks"] if t["task_id"]=="independent")["task_state_version"])

    def test_actual_analysis_artifact_is_immutable_and_private(self):
        b=self.start()
        snapshot=self.ctrl.finish_task(b,{"status":"completed"},answer="真实私有分析产物")
        ref=snapshot["tasks"][0]["artifact_refs"][0]
        self.assertNotIn("真实私有分析产物",json.dumps(snapshot,ensure_ascii=False))
        with get_conn() as conn:
            raw=conn.execute("SELECT payload_json FROM mybot_turn_checkpoint WHERE run_id=100 AND checkpoint_id=?",(ref["checkpoint_id"],)).fetchone()[0]
        self.assertEqual(hashlib.sha256(raw.encode()).hexdigest(),ref["content_hash"])
        self.assertEqual(json.loads(raw)["answer"],"真实私有分析产物")

    def test_disabled_bot_resume_is_explicit_conflict_not_stuck_queue(self):
        self.control("pause")
        with get_conn() as conn:conn.execute("UPDATE mybot SET enabled=0 WHERE id=10")
        with self.assertRaises(TurnConflict) as error:self.control("resume",request_id="resume")
        self.assertEqual(error.exception.code,"bot_disabled")

    def test_queue_scan_selects_per_bot_heads_not_busy_owner_backlog(self):
        ensure_turn(1,10,101,text="本Bot第二轮")
        ensure_turn(1,11,110,text="另一Bot独立工作")
        self.assertEqual(queue_candidates(),[{"user_id":1,"bot_id":11,"run_id":110}])
        self.control("pause")
        heads=queue_candidates()
        self.assertEqual({row["run_id"] for row in heads},{101,110})

    def test_fixed_expiry_closes_queued_paused_and_waiting_not_forever_pending(self):
        self.control("pause")
        ensure_turn(1,10,101,text="排队工作")
        ensure_turn(1,11,110,text="等待工作")
        other=TurnController.from_lease(1,11,110,claim_turn(1,11,110))
        b=other.start_task("respond"); other.finish_task(b,{"status":"waiting_user"})
        with get_conn() as conn:
            conn.execute("UPDATE mybot_turn_state SET expires_at='2020-01-01 00:00:00' WHERE run_id IN (100,101,110)")
        recovered=requeue_expired()
        self.assertEqual({x["run_id"] for x in recovered},{100,101,110})
        for bid,rid in ((10,100),(10,101),(11,110)):
            snapshot=get_turn(1,bid,rid)
            self.assertEqual(snapshot["outcome"],"partial")
            self.assertEqual(snapshot["phase"],"partial")
            self.assertFalse(any(t["status"]=="completed" for t in snapshot["tasks"]))
        with get_conn() as conn:
            row=conn.execute("SELECT answer,error,finished_at FROM mybot_run WHERE id=101").fetchone()
        self.assertIn("尚未完成",row["answer"]); self.assertEqual(row["error"],"work_turn_expired"); self.assertTrue(row["finished_at"])
        self.assertEqual(requeue_expired(),[])

    def test_unexpired_pause_never_looks_orphaned(self):
        self.control("pause")
        self.assertEqual(requeue_expired(),[])
        self.assertEqual(self.ctrl.snapshot()["phase"],"paused")

    def test_old_goal_artifacts_do_not_replay_protocol_or_findings(self):
        owner={"user_id":1,"bot_id":10,"run_id":100}
        payload={"messages":[{"role":"assistant","reasoning_content":"旧目标CoT"}],
            "_mybot_research_evidence_state":{"schema_version":1,"owner":owner,"records":[]},
            "_research_models":[],"_mybot_research_findings_state":{"record":{"old":"conclusion"}},
            "permissions":["admin"],"_mybot_research_spec":{"as_of":"2099-01-01"}}
        self.ctrl.checkpoint(payload)
        self.control("steer",text="改为历史信息口径")
        newer=TurnController.from_lease(1,10,100,claim_turn(1,10,100,owner="newer"))
        self.assertIsNone(newer.restore_checkpoint())
        candidates=newer.restore_artifacts()
        self.assertEqual(candidates["_mybot_research_evidence_state"]["owner"],owner)
        self.assertEqual(candidates["_mybot_artifact_origin"]["source_plan_version"],1)
        self.assertEqual(candidates["_mybot_artifact_origin"]["freshness"],"not_certified")
        self.assertFalse(set(candidates)&{"messages","permissions","_mybot_research_findings_state","_mybot_research_spec"})


if __name__ == "__main__":
    unittest.main()
