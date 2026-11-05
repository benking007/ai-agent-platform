"""Regression for run 609: bounded writing reserve and truthful outcomes.

All model responses and prices are synthetic; no external I/O is permitted.
"""
from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
import threading
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import mybot
from app.agent_runtime import _finalization_timeout, run_agent
from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.mybot_local import LocalTurnAnswer, local_result_status
from app.mybot_research import bind_research_deadlines
from app.tests import patch_mybot_local_billing
from test_mybot_runtime_budget import _answer, _context, _runtime


class ResearchDeadlineTests(unittest.TestCase):
    def test_legacy_uses_shared_policy_without_an_independent_final_call_gate(self):
        context = {"_chat_gate_config": {"main_wall_timeout_sec": 600, "finalization_timeout_sec": 300}}
        bind_research_deadlines(context, now=100)
        self.assertEqual(context["_hard_deadline_monotonic"], 700)
        self.assertEqual(context["_final_deadline_monotonic"], 1000)
        self.assertNotIn("_finalization_timeout_sec", context)
        bind_research_deadlines(context, now=900)
        self.assertEqual(context["_final_deadline_monotonic"], 1000)

    def test_durable_and_child_deadlines_are_never_extended(self):
        for key in ("_mybot_work_turn", "_specialist_subagent", "_mybot_turn_subtask"):
            context = {key: True, "_hard_deadline_monotonic": 130, "_final_deadline_monotonic": 140}
            bind_research_deadlines(context, now=100)
            self.assertEqual(context["_hard_deadline_monotonic"], 130)
            self.assertEqual(context["_final_deadline_monotonic"], 140)
        context = {"_hard_deadline_monotonic": 110, "_final_deadline_monotonic": 115}
        bind_research_deadlines(context, now=100)
        self.assertEqual(context["_final_deadline_monotonic"], 115)

    def test_elapsed_main_uses_only_remaining_final_allowance(self):
        context = {"surface": "mybot_local", "_hard_deadline_monotonic": 400, "_final_deadline_monotonic": 700,
                   "_finalization_timeout_sec": 60}
        with patch("app.agent_runtime.time.monotonic", return_value=420):
            self.assertEqual(_finalization_timeout(context, 60, "invest"), 280)
        with patch("app.agent_runtime.time.monotonic", return_value=701):
            self.assertEqual(_finalization_timeout(context, 300, "invest"), 0)

    def test_other_surfaces_still_honor_their_final_call_limit(self):
        context = {"surface": "chat", "_final_deadline_monotonic": 700,
                   "_finalization_timeout_sec": 60}
        with patch("app.agent_runtime.time.monotonic", return_value=420):
            self.assertEqual(_finalization_timeout(context, 300, "invest"), 60)

    def test_explicit_zero_shared_final_reserve_is_not_reset_to_a_default(self):
        context = {"_chat_gate_config": {"main_wall_timeout_sec": 120, "finalization_timeout_sec": 0}}
        bind_research_deadlines(context, now=100)
        self.assertEqual(context["_hard_deadline_monotonic"], 220)
        self.assertEqual(context["_final_deadline_monotonic"], 220)

    def test_invalid_nonfinite_deadline_cannot_make_a_call_unbounded(self):
        for value in (float('inf'), float('nan')):
            self.assertEqual(_finalization_timeout({"surface": "mybot_local", "_final_deadline_monotonic": value}, 300, "invest"), 300)


class ResearchFinalizationTests(unittest.IsolatedAsyncioTestCase):
    async def test_final_model_call_uses_remaining_task_time_not_the_old_sixty_second_gate(self):
        from app import agent_runtime
        actual_await = agent_runtime._await_registered
        observed = []
        async def record(awaitable, *, timeout, context):
            observed.append(timeout)
            return await actual_await(awaitable, timeout=timeout, context=context)
        now = time.monotonic()
        provider = AsyncMock(return_value=_answer("合成研究正文，保留真实投资风险。"))
        context = _context(_hard_deadline_monotonic=now - 1,
            _final_deadline_monotonic=now + 180, _finalization_timeout_sec=60)
        with _runtime(provider), patch.object(agent_runtime, "_await_registered", side_effect=record):
            result = await run_agent("mybot_flash", "分析合成标的", role="invest", context=context)
        self.assertEqual(provider.await_count, 1)
        self.assertGreater(observed[0], 120)
        self.assertIn("合成研究正文", result.answer)

    async def test_slow_legacy_stop_guards_do_not_starve_event_loop(self):
        loop_thread = threading.get_ident()
        guard_threads = []
        ticks = 0
        def slow_guard(*args, **kwargs):
            guard_threads.append(threading.get_ident())
            time.sleep(0.025)
        provider = AsyncMock(return_value=_answer("合成测试已完成"))
        with _runtime(provider), patch("app.mybot_run_lifecycle.assert_legacy_execution_active", side_effect=slow_guard):
            pending = asyncio.create_task(run_agent("mybot_flash", "你好", role="invest", context=_context()))
            while not pending.done():
                ticks += 1
                await asyncio.sleep(0.003)
            await pending
        self.assertGreaterEqual(ticks, 5)
        self.assertTrue(guard_threads)
        self.assertNotIn(loop_thread, guard_threads)

    async def test_local_answer_carries_research_failure_or_partial_to_run_writer(self):
        from app import config
        from app.mybot_local import _execute_light_chat
        for status in ("failed", "partial", "succeeded"):
            result = AgentResult(answer="有明确证据边界的合成回复",
                finish_reason="mybot_research_partial" if status == "partial" else "stop")
            if status == "failed":
                result.deterministic_fallback = True
                result.error = "主执行墙钟已耗尽"
            async def research(*args, **kwargs):
                kwargs["context"]["_mybot_research"] = True
                return result
            with ExitStack() as stack:
                stack.enter_context(patch.multiple(config, MYBOT_RESEARCH_ENABLED=True, MYBOT_RESEARCH_BOT_IDS=""))
                for target in ("app.mybot_local._mybot_local_system_base", "app.mybot_messaging.messaging_runtime_hint",
                               "app.mybot_mentions.load_turn_mention_hint", "app.mybot_memo.memo_injection_text", "app.skill_service.runtime_hint",
                               "app.mybot_work_agreement.runtime_agreement"):
                    stack.enter_context(patch(target, return_value=""))
                stack.enter_context(patch("app.mybot_local.bot_chat_tool_allowlist", return_value=[]))
                stack.enter_context(patch("app.skill_service.filter_tools", side_effect=lambda u,b,n:n))
                stack.enter_context(patch("app.mybot_models.resolve_mybot_model", return_value=SimpleNamespace(key="mybot_pro", thinking_level="max")))
                # This outcome-only test has no persisted run. Preparation must
                # not resolve the synthetic run_id against an unrelated DB row.
                stack.enter_context(patch("app.mybot_tool_results.bind_mybot_workspace", return_value=None))
                stack.enter_context(patch("app.mybot_transcript_compaction.compact_before_turn", new=AsyncMock(return_value=False)))
                stack.enter_context(patch("app.mybot_session.render_transcript_messages_for_prompt", return_value=[]))
                stack.enter_context(patch("app.mybot_local._humanize_local_final", new=AsyncMock(side_effect=lambda text, **_: text)))
                stack.enter_context(patch("app.mybot_local._persist_research_result", return_value=True))
                stack.enter_context(patch("app.mybot_research.run_mybot_research", side_effect=research))
                stack.enter_context(patch_mybot_local_billing())
                answer = await _execute_light_chat(user_id=1, bot_id=1, run_id=1,
                    text="深度分析合成股票600570", symbols=["600570"], persona="", bot_name="")
            self.assertIsInstance(answer, LocalTurnAnswer)
            self.assertEqual(answer.status, status)

    async def test_async_finalization_keeps_db_and_blocking_followup_off_loop(self):
        loop_thread = threading.get_ident()
        events = []
        def followup():
            events.append(threading.get_ident())
            time.sleep(0.04)
        def finish(*args, _loop_callbacks, **kwargs):
            self.assertNotEqual(threading.get_ident(), loop_thread)
            time.sleep(0.05)
            _loop_callbacks.append((followup, (), {}))
        ticks = 0
        with patch.object(mybot, "_finish_run", side_effect=finish):
            pending = asyncio.create_task(mybot._finish_run_async(1, status="partial", answer="保留正文"))
            while not pending.done():
                ticks += 1
                await asyncio.sleep(0.003)
            await pending
        self.assertGreaterEqual(ticks, 10)
        self.assertEqual(len(events), 1)
        self.assertNotIn(loop_thread, events)

    async def test_real_finish_publication_sql_and_summary_eligibility_are_off_loop(self):
        from app import mybot_events, mybot_history
        loop_thread = threading.get_ident()
        eligibility_threads, publication_threads, spawn_threads = [], [], []
        def eligibility(**kwargs):
            eligibility_threads.append(threading.get_ident())
            time.sleep(0.04)
            return True
        def title(run_id):
            publication_threads.append(threading.get_ident())
            time.sleep(0.04)
            return "合成任务"
        def spawn(coro, **kwargs):
            spawn_threads.append(threading.get_ident())
            coro.close()
        def finish(*args, _loop_callbacks, **kwargs):
            _loop_callbacks.append((mybot.publish_run_finished_for, (),
                {"run_id": 1, "user_id": 1, "bot_id": 1, "status": "partial"}))
            _loop_callbacks.append((mybot.schedule_history_summary_refresh, (),
                {"user_id": 1, "bot_id": 1, "after_run_id": 1}))
        ticks = 0
        with patch.object(mybot, "_finish_run", side_effect=finish), \
             patch.object(mybot_events, "schedule_title_for_run", side_effect=title), \
             patch.object(mybot_events, "publish_run_finished", return_value=None), \
             patch.object(mybot_history, "history_summary_enabled", return_value=True), \
             patch.object(mybot_history, "_needs_summary_refresh", side_effect=eligibility), \
             patch("app.background_tasks.spawn_background_task", side_effect=spawn):
            pending = asyncio.create_task(mybot._finish_run_async(1, status="partial", answer="保留正文"))
            while not pending.done():
                ticks += 1
                await asyncio.sleep(0.003)
            await pending
        self.assertGreaterEqual(ticks, 10)
        self.assertTrue(eligibility_threads and publication_threads)
        self.assertNotIn(loop_thread, eligibility_threads + publication_threads)
        self.assertEqual(spawn_threads, [loop_thread])

    async def test_spawned_history_refresh_queries_and_write_do_not_block_loop(self):
        from app import mybot_history
        loop_thread = threading.get_ident()
        db_threads = []
        def older(**kwargs):
            db_threads.append(threading.get_ident()); time.sleep(0.025)
            return [{"run_id": 1, "user": "合成问题", "assistant": "合成证据"}], 1
        def load(**kwargs):
            db_threads.append(threading.get_ident()); time.sleep(0.025)
            return mybot_history.SessionSummary()
        def save(**kwargs):
            db_threads.append(threading.get_ident()); time.sleep(0.025)
            return mybot_history.SessionSummary(summary_text=kwargs["summary_text"], covered_run_id=1)
        ticks = 0
        with patch.object(mybot_history, "history_summary_enabled", return_value=True), \
             patch.object(mybot_history, "_older_turns_to_fold", side_effect=older), \
             patch.object(mybot_history, "load_session_summary", side_effect=load), \
             patch.object(mybot_history, "save_session_summary", side_effect=save), \
             patch.object(mybot_history, "_compose_rolling_summary", new=AsyncMock(return_value="合成滚动摘要")):
            pending = asyncio.create_task(mybot_history.refresh_history_summary(user_id=1, bot_id=1, after_run_id=2))
            while not pending.done():
                ticks += 1
                await asyncio.sleep(0.003)
            result = await pending
        self.assertEqual(result.covered_run_id, 1)
        self.assertGreaterEqual(ticks, 10)
        self.assertEqual(len(db_threads), 3)
        self.assertNotIn(loop_thread, db_threads)

    async def test_cancellation_reaps_inflight_final_commit_and_its_callbacks(self):
        committed = []
        def finish(*args, _loop_callbacks, **kwargs):
            time.sleep(0.03)
            _loop_callbacks.append((lambda: committed.append(True), (), {}))
        with patch.object(mybot, "_finish_run", side_effect=finish):
            pending = asyncio.create_task(mybot._finish_run_async(1, status="failed", answer="阶段性材料"))
            await asyncio.sleep(0.005)
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
        self.assertEqual(committed, [True])

    async def test_expired_main_still_calls_model_once_for_actual_finalization(self):
        provider = AsyncMock(return_value=_answer("已经核验的事实支持有限判断；尚缺的分项明确保留，不把缺失数字当成已知。"))
        now = time.monotonic()
        context = _context(_hard_deadline_monotonic=now - 1, _final_deadline_monotonic=now + 5,
                           _finalization_timeout_sec=5)
        with _runtime(provider):
            result = await run_agent("mybot_flash", "分析合成标的", role="invest", context=context)
        self.assertEqual(provider.await_count, 1)
        self.assertIsNone(result.error)
        self.assertFalse(getattr(result, "deterministic_fallback", False))
        self.assertIn("已经核验", result.answer)

    async def test_expired_final_window_never_calls_provider_and_is_failed(self):
        provider = AsyncMock(return_value=_answer())
        now = time.monotonic()
        with _runtime(provider):
            result = await run_agent("mybot_flash", "分析合成标的", role="invest",
                context=_context(_hard_deadline_monotonic=now - 2, _final_deadline_monotonic=now - 1))
        provider.assert_not_awaited()
        self.assertTrue(result.answer)
        self.assertTrue(result.deterministic_fallback)
        self.assertEqual(local_result_status(result), "failed")

    async def test_cancelled_analysis_cannot_use_reserved_model_window(self):
        cancel = asyncio.Event(); cancel.set()
        provider = AsyncMock(return_value=_answer())
        now = time.monotonic()
        with _runtime(provider):
            result = await run_agent("mybot_flash", "分析合成标的", role="invest",
                context=_context(_cancel_event=cancel, _hard_deadline_monotonic=now - 1,
                                 _final_deadline_monotonic=now + 60))
        provider.assert_not_awaited()
        self.assertEqual(result.finish_reason, "cancelled")

    def test_status_is_not_inferred_from_nonempty_failure_summary(self):
        failure = AgentResult(answer="本轮未能形成报告", finish_reason="wall_timeout_partial", error="主执行墙钟已耗尽")
        failure.deterministic_fallback = True
        self.assertEqual(local_result_status(failure), "failed")
        self.assertEqual(local_result_status(AgentResult(answer="有证据的有限报告", finish_reason="mybot_research_partial")), "partial")
        self.assertEqual(local_result_status(AgentResult(answer="正常非研究问候", finish_reason="stop")), "succeeded")
        answer = LocalTurnAnswer("可读正文", status="partial", finish_reason="mybot_research_partial")
        self.assertIsInstance(answer, str)
        self.assertEqual(answer, "可读正文")
        self.assertEqual(answer.status, "partial")


class ResearchRunPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        with get_conn() as conn:
            self.uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES(?,'unused')",
                ("research_outcome_" + uuid.uuid4().hex,)).lastrowid)
            self.bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'synthetic',1)", (self.uid,)).lastrowid)

    def tearDown(self):
        # This suite shares the offline runner's disposable DB. Its one pinned
        # queued fixture must not be picked by another suite's global drain.
        with get_conn() as conn:
            conn.execute("UPDATE mybot SET enabled=0 WHERE id=? AND user_id=?", (self.bid, self.uid))
            conn.execute("UPDATE mybot_turn_state SET phase='cancelled',outcome='cancelled',execution_owner=NULL,lease_until=NULL,fencing_token=fencing_token+1 "
                         "WHERE user_id=? AND bot_id=? AND phase NOT IN ('completed','partial','cancelled','failed')", (self.uid, self.bid))
            conn.execute("UPDATE mybot_run SET status='cancelled',finished_at=CURRENT_TIMESTAMP,execution_owner=NULL,execution_lease_until=NULL "
                         "WHERE user_id=? AND bot_id=? AND status IN ('running','queued')", (self.uid, self.bid))

    def new_run(self):
        with get_conn() as conn:
            return int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message) VALUES(?,?,'running','分析合成标的')",
                (self.uid, self.bid)).lastrowid)

    def test_legacy_run_page_does_not_probe_durable_plan_per_row(self):
        ids = [self.new_run() for _ in range(100)]
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM mybot_run WHERE user_id=? AND bot_id=?", (self.uid, self.bid)).fetchall()
        queries = []
        @contextmanager
        def traced():
            with get_conn() as conn:
                conn.set_trace_callback(queries.append)
                yield conn
                conn.set_trace_callback(None)
        with patch.object(mybot, "get_conn", side_effect=traced), \
             patch("app.mybot_turn_store.get_turn") as load:
            self.assertEqual(mybot._plans_for_run_page(self.uid, self.bid, rows), {})
        load.assert_not_called()
        self.assertEqual(len([sql for sql in queries if sql.startswith("SELECT run_id FROM mybot_turn_state")]), 1)

    def test_mixed_run_page_loads_only_owned_pinned_durable_plan(self):
        from app.mybot_turn_store import ensure_turn
        legacy, durable = self.new_run(), self.new_run()
        ensure_turn(self.uid, self.bid, durable, text="合成研究")
        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM mybot_run WHERE id IN (?,?)", (legacy, durable)).fetchall()
        with patch("app.mybot_turn_store.get_turn", return_value={"run_id": durable}) as load:
            plans = mybot._plans_for_run_page(self.uid, self.bid, rows)
        self.assertEqual(plans, {durable: {"run_id": durable}})
        load.assert_called_once_with(self.uid, self.bid, durable)

    def test_partial_and_failed_are_truthful_terminal_rows_with_answer_retained(self):
        for status in ("partial", "failed", "succeeded"):
            rid = self.new_run()
            with patch.object(mybot, "_turn_plan_for_row", return_value=None), \
                 patch.object(mybot, "persist_turn_library_page", return_value="有边界的合成报告") as page, \
                 patch.object(mybot, "publish_run_finished_for"), \
                 patch("app.mybot_wake.finalize_schedule_wake"), \
                 patch.object(mybot, "_persist_run_proposal"), \
                 patch.object(mybot, "persist_history_focus"), \
                 patch.object(mybot, "schedule_history_summary_refresh"), \
                 patch("app.mybot_session.record_succeeded_user_turn"):
                mybot._finish_run(rid, status=status, answer="有边界的合成报告", error="数据仍不足" if status == "failed" else "")
                with get_conn() as conn:
                    row = conn.execute("SELECT * FROM mybot_run WHERE id=?", (rid,)).fetchone()
                self.assertEqual(row["status"], status)
                self.assertTrue(row["answer"])
                self.assertTrue(row["finished_at"])
                if status == "failed":
                    page.assert_not_called()
                else:
                    page.assert_called_once()
                api = mybot._run_dict(row)
                self.assertEqual(api["outcome"], "completed" if status == "succeeded" else status)
                # Late completion cannot change any terminal result.
                mybot._finish_run(rid, status="succeeded", answer="late stale completion")
                with get_conn() as conn:
                    latest = conn.execute("SELECT status,answer FROM mybot_run WHERE id=?", (rid,)).fetchone()
                self.assertEqual(latest["status"], status)
                self.assertEqual(latest["answer"], row["answer"])
