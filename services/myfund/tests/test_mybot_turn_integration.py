"""Offline cross-layer V2 contracts: real SQL/API/worker/stream/Page storage.

Model decisions are deterministic test doubles. No live provider, quote service,
production DB or external side effect is called by this integration suite.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
import httpx

from app import config, mybot
from app.auth import get_current_user
from app.db import get_conn, init_db
from app.mybot_turn_context import (attach_turn_context, bind_turn_controller,
    current_turn_controller, reset_turn_controller)
from app.mybot_turn_controller import TurnController
from app.mybot_turn_store import (TurnConflict, claim_turn, control_turn, ensure_turn,
    get_turn)
from app.mybot_turn_worker import execute_work_turn


class WorkTurnIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mybot-turn-integration-")
        cls.addClassCleanup(cls.temp.cleanup)
        root = Path(cls.temp.name)
        settings = patch.multiple(config, DB_ENGINE="sqlite", DB_PATH=str(root / "turn.db"),
            UPLOAD_DIR=str(root / "uploads"))
        settings.start(); cls.addClassCleanup(settings.stop)
        env=patch.dict(os.environ,{"MYBOT_HISTORY_SUMMARY_LLM":"0", "MYBOT_SESSION_TRANSCRIPT":"1", "MYBOT_HISTORY_PACK":"1"})
        env.start(); cls.addClassCleanup(env.stop)
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid=int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",("turn_"+uuid.uuid4().hex,)).lastrowid)
            self.bid=int(conn.execute("INSERT INTO mybot(user_id,name,enabled,expert_mounted) VALUES(?,'离线回合测试',1,1)",(self.uid,)).lastrowid)
            self.other_uid=int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",("other_"+uuid.uuid4().hex,)).lastrowid)
        self.enqueued=[]
        def enqueue(rid,**kwargs): self.enqueued.append(int(rid)); return True
        self.enqueue_patch=patch.object(mybot,"enqueue_mybot_run",side_effect=enqueue)
        self.enqueue_patch.start(); self.addCleanup(self.enqueue_patch.stop)
        self.side_effects={}
        for name in ("publish_run_started_from_row", "publish_run_finished_for", "_persist_run_proposal", "persist_history_focus", "schedule_history_summary_refresh"):
            p=patch.object(mybot,name)
            self.side_effects[name]=p.start(); self.addCleanup(p.stop)
        for name in ("app.mybot_wake.finalize_schedule_wake", "app.mybot_session.record_succeeded_user_turn"):
            p=patch(name)
            self.side_effects[name.rsplit(".",1)[1]]=p.start(); self.addCleanup(p.stop)

    async def post(self,text="你好",request_id=None):
        return await mybot.post_message(self.bid,mybot.MessageIn(text=text,client_request_id=request_id or uuid.uuid4().hex),user={"id":self.uid})

    def row(self,rid):
        with get_conn() as conn: return dict(conn.execute("SELECT * FROM mybot_run WHERE id=?",(rid,)).fetchone())

    def controller(self,rid):
        lease=claim_turn(self.uid,self.bid,rid)
        self.assertIsNotNone(lease)
        return TurnController.from_lease(self.uid,self.bid,rid,lease)

    def bind(self,ctrl):
        token=bind_turn_controller(ctrl,user_id=self.uid,bot_id=self.bid,run_id=ctrl.run_id)
        self.addCleanup(reset_turn_controller,token)

    async def test_post_creates_persistent_light_plan_and_queued_run(self):
        accepted=await self.post()
        self.assertEqual(accepted["status"],"queued")
        plan=get_turn(self.uid,self.bid,accepted["run_id"])
        self.assertEqual(plan["phase"],"queued"); self.assertEqual(len(plan["tasks"]),1)
        self.assertEqual(self.enqueued,[accepted["run_id"]])
        self.assertEqual(mybot.get_run_plan(self.bid,accepted["run_id"],user={"id":self.uid})["plan"]["plan_version"],1)

    async def test_message_retry_is_idempotent_and_conflicting_retry_409(self):
        first=await self.post("原始请求","same-request")
        second=await self.post("原始请求","same-request")
        self.assertEqual(first["run_id"],second["run_id"]); self.assertTrue(second["duplicate"])
        self.assertEqual(self.enqueued,[first["run_id"]])
        with self.assertRaises(Exception) as caught: await self.post("不同请求","same-request")
        self.assertEqual(caught.exception.status_code,409)

    async def test_actual_http_owner_scope_and_control_cas(self):
        accepted=await self.post(); rid=accepted["run_id"]
        app=FastAPI(); app.include_router(mybot.router)
        identity={"id":self.uid}
        app.dependency_overrides[get_current_user]=lambda:identity
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://offline.test") as client:
            url=f"/api/mybots/{self.bid}/runs/{rid}"
            self.assertEqual((await client.get(url+"/plan")).status_code,200)
            body={"action":"pause","expected_plan_version":1,"client_request_id":"pause-one"}
            first=await client.post(url+"/control",json=body)
            self.assertEqual(first.status_code,200); self.assertEqual(first.json()["plan"]["phase"],"paused")
            duplicate=await client.post(url+"/control",json=body)
            self.assertEqual(first.json()["plan"]["seq"],duplicate.json()["plan"]["seq"])
            conflict=await client.post(url+"/control",json={"action":"resume","expected_plan_version":99,"client_request_id":"resume-wrong"})
            self.assertEqual(conflict.status_code,409)
            self.assertEqual(conflict.json()["detail"]["code"],"stale_plan_version")
            self.assertIn("plan",conflict.json()["detail"])
            identity={"id":self.other_uid}
            self.assertEqual((await client.get(url+"/plan")).status_code,404)
            self.assertEqual((await client.post(url+"/control",json=body)).status_code,404)

    async def test_worker_fifo_and_shared_controller_context(self):
        first=await self.post("第一轮"); second=await self.post("第二轮")
        executed=[]
        async def run(rid,sink):
            ctrl=current_turn_controller(); self.assertIsNotNone(ctrl)
            self.assertEqual(ctrl.run_id,rid)
            ctx={"surface":"mybot_local","user_id":self.uid,"bot_id":self.bid,"run_id":rid}
            self.assertIs(attach_turn_context(ctx),ctrl)
            self.assertIs(ctx["_mybot_work_turn"],ctrl)
            executed.append(rid)
            b=ctrl.start_task("respond")
            ctrl.finish_task(b,{"status":"completed"},answer="离线回答")
            mybot._finish_run(rid,status="succeeded",answer="离线回答")
        with patch.object(mybot,"_execute_mybot_run",side_effect=run):
            self.assertTrue(await execute_work_turn(second["run_id"]))
            self.assertEqual(executed,[])
            self.assertTrue(await execute_work_turn(first["run_id"]))
            self.assertTrue(await execute_work_turn(second["run_id"]))
        self.assertEqual(executed,[first["run_id"],second["run_id"]])
        self.assertEqual(self.row(second["run_id"])["status"],"succeeded")

    async def test_paused_old_worker_cannot_persist_page_or_terminal_answer(self):
        accepted=await self.post("请写入资料库"); rid=accepted["run_id"]
        ctrl=self.controller(rid); self.bind(ctrl)
        ctrl.start_task("respond")
        control_turn(self.uid,self.bid,rid,"pause",expected_plan_version=1,client_request_id="pause")
        with patch.object(mybot,"persist_turn_library_page",wraps=mybot.persist_turn_library_page) as page:
            with self.assertRaises(TurnConflict):
                mybot._finish_run(rid,status="succeeded",answer="旧执行器长报告"*200)
            page.assert_not_called()
        self.assertEqual(self.row(rid)["status"],"paused"); self.assertFalse(self.row(rid)["answer"])
        self.side_effects["persist_history_focus"].assert_not_called()

    async def test_waiting_clarification_projects_without_terminal_history(self):
        accepted=await self.post(); rid=accepted["run_id"]
        ctrl=self.controller(rid); self.bind(ctrl)
        b=ctrl.start_task("respond")
        ctrl.finish_task(b,{"status":"waiting_user","reason":"需要股票代码"})
        mybot._finish_run(rid,status="succeeded",answer="你希望分析哪家公司？")
        row=self.row(rid)
        self.assertEqual(row["status"],"waiting_user"); self.assertIsNone(row["finished_at"])
        self.assertEqual(row["answer"],"你希望分析哪家公司？")
        self.side_effects["record_succeeded_user_turn"].assert_not_called()
        self.side_effects["publish_run_finished_for"].assert_not_called()

    async def test_finish_persists_real_page_and_each_legacy_side_effect_once(self):
        accepted=await self.post("请写入资料库"); rid=accepted["run_id"]
        ctrl=self.controller(rid); self.bind(ctrl)
        b=ctrl.start_task("respond")
        answer="# 离线合成报告\n\n"+"仅测试持久化，不含投资建议。\n"*90
        ctrl.finish_task(b,{"status":"completed"},answer=answer)
        with patch.object(mybot,"persist_turn_library_page",wraps=mybot.persist_turn_library_page) as page:
            mybot._finish_run(rid,status="succeeded",answer=answer)
            mybot._finish_run(rid,status="succeeded",answer=answer)
            self.assertEqual(page.call_count,1)
        with get_conn() as conn:
            count=conn.execute("SELECT COUNT(*) FROM library_item WHERE user_id=? AND bot_id=? AND source='bot' AND source_ref=?",(self.uid,self.bid,f"turn:{rid}")).fetchone()[0]
        self.assertEqual(count,1)
        self.assertEqual(self.row(rid)["status"],"succeeded")
        self.assertEqual(get_turn(self.uid,self.bid,rid)["outcome"],"completed")
        for name in ("publish_run_finished_for","persist_history_focus","record_succeeded_user_turn","schedule_history_summary_refresh","_persist_run_proposal"):
            self.assertEqual(self.side_effects[name].call_count,1,name)

    async def test_unpinned_adoption_never_fails_expired_v2_lease(self):
        from app.mybot_turn_worker import adopt_unpinned_runs
        accepted=await self.post(); rid=accepted["run_id"]
        ctrl=self.controller(rid)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET execution_lease_until='2020-01-01 00:00:00' WHERE id=?",(rid,))
            conn.execute("UPDATE mybot_turn_state SET lease_until='2020-01-01 00:00:00' WHERE run_id=?",(rid,))
        adopt_unpinned_runs()
        self.assertEqual(self.row(rid)["status"],"running")
        self.assertEqual(get_turn(self.uid,self.bid,rid)["phase"],"planning")

    async def test_agim_finalizer_joins_outer_transaction_without_legacy_llm_followups(self):
        from app.db import transaction_scope
        from app.mybot_harness_binding import harness_binding_schema,pin_run
        accepted=await self.post("remote final"); rid=accepted["run_id"]
        with get_conn() as conn: conn.executescript(harness_binding_schema())
        pin_run(self.uid,self.bid,rid,runtime_backend="agim",runtime_version="agim@1",protocol_version=1,billing_owner="model_proxy_attempt_v1")
        lease=claim_turn(self.uid,self.bid,rid,runtime_backend="agim")
        ctrl=TurnController.from_lease(self.uid,self.bid,rid,lease); self.bind(ctrl)
        task=ctrl.start_task("respond"); ctrl.finish_task(task,{"status":"completed"},answer="remote answer")
        callbacks=[]
        with patch.object(ctrl,"flush_changes",wraps=ctrl.flush_changes) as flush:
            with transaction_scope():
                mybot._finish_run(rid,status="succeeded",answer="remote answer",_loop_callbacks=callbacks,_defer_flush=True)
                self.assertEqual(self.row(rid)["status"],"succeeded")
                flush.assert_not_called()
            ctrl.flush_changes()
        self.side_effects["schedule_history_summary_refresh"].assert_not_called()
        self.assertFalse(any(callback is mybot.schedule_history_summary_refresh for callback,_,_ in callbacks))
        self.assertTrue(self.side_effects["record_succeeded_user_turn"].call_args.kwargs["_defer_compact"])

    async def test_stream_reconnect_keeps_answer_cursor_and_plan_cursor_separate(self):
        from app.mybot_stream import RunEventSink, iter_run_sse, load_run_stream, invalidate_run_stream
        accepted=await self.post(); rid=accepted["run_id"]
        ctrl=self.controller(rid)
        sink=RunEventSink(rid,controller=ctrl); sink.open(execution="local")
        b=ctrl.start_task("respond"); ctrl.finish_task(b,{"status":"completed"},answer="最终正文")
        ctrl.finalize(answer="最终正文"); sink.close_from_row()
        events,_=load_run_stream(rid)
        cursor=int(events[0]["seq"])
        invalidate_run_stream(rid)
        frames=[frame async for frame in iter_run_sse(rid,after=cursor)]
        answer_ids=[]; plans=[]
        for frame in frames:
            for line in frame.splitlines():
                if line.startswith("id: "): answer_ids.append(int(line[4:]))
                if line.startswith("data: "):
                    item=json.loads(line[6:])
                    if item.get("kind")=="turn_plan": plans.append(item["plan"])
        self.assertTrue(plans)
        self.assertEqual(plans[-1]["task_state_version"],get_turn(self.uid,self.bid,rid)["seq"])
        self.assertTrue(all(value>cursor for value in answer_ids))
        self.assertEqual(answer_ids,sorted(set(answer_ids)))

    async def test_cross_worker_new_lease_does_not_read_old_memory_stream(self):
        from app import mybot_stream
        accepted=await self.post(); rid=accepted["run_id"]
        old=self.controller(rid)
        sink=mybot_stream.RunEventSink(rid,controller=old); sink.open(execution="local")
        # Simulate another process: its control invalidation cannot clear this
        # process's memory, but its fenced SQL answer is the authority.
        control_turn(self.uid,self.bid,rid,"pause",expected_plan_version=1,client_request_id="pause")
        control_turn(self.uid,self.bid,rid,"resume",expected_plan_version=1,client_request_id="resume")
        new=self.controller(rid)
        fresh={"events":[{"kind":"meta","seq":2,"execution":"local"},{"kind":"answer_delta","seq":3,"text":"新worker正文"}],"closed":False}
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET stream_json=? WHERE id=?",(json.dumps(fresh,ensure_ascii=False),rid))
        actual,_=mybot_stream.load_run_stream(rid)
        self.assertIn("新worker正文",json.dumps(actual,ensure_ascii=False))

    async def test_old_research_worker_cannot_persist_immutable_revision_after_steer(self):
        from types import SimpleNamespace
        from app.mybot_local import _persist_research_result
        accepted=await self.post("研究公司盈利"); rid=accepted["run_id"]
        old=self.controller(rid); self.bind(old)
        control_turn(self.uid,self.bid,rid,"steer",expected_plan_version=1,client_request_id="steer",text="改用历史信息截止")
        newer=self.controller(rid)
        context={"surface":"mybot_local","user_id":self.uid,"bot_id":self.bid,"run_id":rid,
            "_mybot_work_turn":old,"_mybot_research":True,
            "_mybot_research_spec":{"symbols":["600519"],"as_of":"2026-10-31","intent":"standard"},
            "_mybot_research_findings_state":{},"_mybot_research_prior_state":{}}
        _persist_research_result(context,"研究公司盈利","晚到旧研究",SimpleNamespace(finish_reason="partial"))
        with get_conn() as conn:
            count=conn.execute("SELECT COUNT(*) FROM mybot_research_revision WHERE user_id=? AND bot_id=? AND run_id=?",(self.uid,self.bid,rid)).fetchone()[0]
        self.assertEqual(count,0,"旧fence不可抢先写入同run不可变研究版本")

    async def test_valid_research_is_staged_until_guarded_final_delivery(self):
        from types import SimpleNamespace
        from app.mybot_local import _persist_research_result
        accepted=await self.post("研究公司盈利"); rid=accepted["run_id"]
        ctrl=self.controller(rid); self.bind(ctrl)
        context={"surface":"mybot_local","user_id":self.uid,"bot_id":self.bid,"run_id":rid,
            "_mybot_work_turn":ctrl,"_mybot_research":True,
            "_mybot_research_spec":{"symbols":["600519"],"as_of":"2026-10-31","intent":"standard"},
            "_mybot_research_findings_state":{},"_mybot_research_prior_state":{}}
        self.assertTrue(_persist_research_result(context,"研究公司盈利","有边界的研究材料",SimpleNamespace(finish_reason="partial")))
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM mybot_research_revision WHERE run_id=?",(rid,)).fetchone()[0],0)
        mybot._finish_run(rid,status="succeeded",answer="有边界的研究材料")
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM mybot_research_revision WHERE run_id=?",(rid,)).fetchone()[0],1)
            cases=conn.execute("SELECT parsed_contract FROM screen_badcase WHERE trace_id=? AND tool='mybot_output'",(f"mybot:run:{rid}",)).fetchall()
        self.assertEqual(len(cases),1,"控制器验收后的真实 partial 也必须落平台诊断")
        self.assertEqual(json.loads(cases[0]["parsed_contract"])["status"],"partial")
        self.assertEqual(get_turn(self.uid,self.bid,rid)["outcome"],"partial")

    async def test_steer_full_text_reaches_actual_local_execution_without_rewriting_history(self):
        accepted=await self.post("研究公司盈利"); rid=accepted["run_id"]
        supplement="仅使用截至2026年9月30日已公开资料，并重点核对海外分部毛利率。"
        control_turn(self.uid,self.bid,rid,"steer",expected_plan_version=1,client_request_id="steer",text=supplement)
        execute=AsyncMock(return_value="按新约束保留研究缺口")
        with patch.object(mybot,"execute_local_turn",execute),patch("app.mybot_peer_message.dispatch_explicit_mentions",return_value=[]):
            self.assertTrue(await execute_work_turn(rid))
        self.assertEqual(execute.await_count,1)
        self.assertIn("研究公司盈利",execute.call_args.kwargs["text"])
        self.assertIn(supplement,execute.call_args.kwargs["text"])
        self.assertEqual(self.row(rid)["user_message"],"研究公司盈利")


if __name__ == "__main__":
    unittest.main()
