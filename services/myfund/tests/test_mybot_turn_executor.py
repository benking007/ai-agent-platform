"""Offline execution/attempt-budget regressions; no network or paid models."""
from __future__ import annotations

import asyncio
import copy
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.mybot_turn_budget import TurnBudget, TurnBudgetExceeded, TurnBudgetLimits, ensure_turn_budget, metered_completion, record_external_io
from app.mybot_turn_executor import PLAN_SCHEMA, PLAN_TOOL, TurnExecutionDenied, TurnExecutor, public_answer_body, restore_candidate_artifacts, validate_arguments
import test_mybot_turn_controller as controller_tests
from test_mybot_runtime_budget import _answer, _context, _runtime, _tool
from app.agent_runtime import run_agent
from app.llm import LLMError
from app.agent_tool_registry import TOOL_REGISTRY, ToolSpec
from app.agent_tools import openai_tools
import app.agent_runtime as runtime_module
from app.research_evidence import init_research_evidence, record_observation
from test_research_evidence import findings


class BudgetTests(unittest.TestCase):
    def budget(self, **kwargs):
        values = {"input_tokens": 10000, "output_tokens": 10000, "final_input_tokens": 1000, "final_output_tokens": 1000,
                  "active_seconds": 100, "final_seconds": 20}
        values.update(kwargs)
        return TurnBudget(limits=TurnBudgetLimits(**values))

    def test_unknown_usage_retains_reserved_exposure_and_settlement_is_idempotent(self):
        budget = self.budget()
        step = budget.begin_step()
        attempt = budget.reserve_attempt(step_id=step, input_tokens=2000, max_output_tokens=500, model="synthetic")
        self.assertTrue(budget.settle_attempt(attempt["attempt_id"], {}))
        self.assertFalse(budget.settle_attempt(attempt["attempt_id"], {"prompt_tokens": 1, "completion_tokens": 1}))
        metrics = budget.snapshot()
        self.assertEqual(metrics["unknown_usage_attempts"], 1)
        self.assertEqual(metrics["input_token_exposure"], 2000)
        self.assertEqual(metrics["output_token_exposure"], 500)

    def test_known_usage_releases_difference_without_double_counting_reasoning(self):
        budget = self.budget(); step = budget.begin_step()
        a = budget.reserve_attempt(step_id=step, input_tokens=2000, max_output_tokens=500, model="s")
        budget.settle_attempt(a["attempt_id"], {"prompt_tokens": 100, "completion_tokens": 150, "completion_tokens_details": {"reasoning_tokens": 100}})
        self.assertEqual(budget.snapshot()["output_token_exposure"], 150)
        self.assertEqual(budget.snapshot()["input_token_exposure"], 100)

    def test_concurrent_attempts_cannot_spend_same_remaining(self):
        budget = self.budget(); step = budget.begin_step(); outcomes = []
        def reserve():
            try:
                budget.reserve_attempt(step_id=step, input_tokens=6000, max_output_tokens=100, model="s")
                outcomes.append("ok")
            except TurnBudgetExceeded:
                outcomes.append("denied")
        threads = [threading.Thread(target=reserve) for _ in range(2)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertCountEqual(outcomes, ["ok", "denied"])

    def test_final_request_reservation_cannot_be_consumed_by_research(self):
        budget = self.budget(); step = budget.begin_step()
        budget.reserve_attempt(step_id=step, input_tokens=9000, max_output_tokens=9000, model="s")
        with self.assertRaises(TurnBudgetExceeded):
            budget.reserve_attempt(step_id=step, input_tokens=1, max_output_tokens=1, model="s")
        final = budget.begin_step(final=True)
        a = budget.reserve_attempt(step_id=final, input_tokens=1000, max_output_tokens=1000, model="s", final=True)
        self.assertEqual(a["max_tokens"], 1000)

    def test_pause_stops_active_time_but_absolute_expiry_does_not_move(self):
        now = [100.0]
        budget = TurnBudget(limits=TurnBudgetLimits(active_seconds=100, final_seconds=20, expires_seconds=200), clock=lambda: now[0])
        now[0] += 10; budget.pause(); now[0] += 100
        self.assertEqual(budget.remaining_seconds(), 70)
        budget.resume(); now[0] += 10
        self.assertEqual(budget.remaining_seconds(), 60)
        now[0] = 300
        self.assertEqual(budget.remaining_seconds(final=True), 0)
        with self.assertRaises(TurnBudgetExceeded): budget.resume()

    def test_soft_extension_needs_required_work_and_real_new_progress(self):
        budget = self.budget(); step = budget.begin_step()
        budget.reserve_attempt(step_id=step, input_tokens=7500, max_output_tokens=100, model="s")
        self.assertIsNotNone(budget.research_stop_reason(required_remaining=True))
        budget.record_tool("t", name="read", status="succeeded", result_fingerprint="receipt-1")
        self.assertIsNone(budget.research_stop_reason(required_remaining=True))
        budget.reserve_attempt(step_id=step, input_tokens=1000, max_output_tokens=100, model="s")
        self.assertIsNotNone(budget.research_stop_reason(required_remaining=True))

    def test_missing_price_is_not_reported_as_free_or_exact(self):
        budget = self.budget()
        self.assertIsNone(budget.snapshot()["estimated_cost_exposure"])
        self.assertEqual(budget.snapshot()["financial_boundary"], "unpriced_token_and_time_caps_only")


class ExecutorTests(unittest.TestCase):
    # Reuse only the isolated SQLite fixture, not duplicate its test cases.
    setUp = controller_tests.TurnControllerTests.setUp
    def context(self):
        return _context(user_id=1, bot_id=10, run_id=100, _mybot_work_turn=self.ctrl)

    def test_runtime_simple_answer_reuses_plan_without_extra_planner(self):
        async def model(*args, **kwargs):
            return {**_answer("你好，我可以帮助你核对投资资料。"), "usage": {"prompt_tokens": 20, "completion_tokens": 10}}
        context = self.context()
        with _runtime(model), patch("app.points.get_balance", return_value=10000), patch("app.points.balance_floor", return_value=-500):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context, tools_allowlist=[], max_iter=1))
        self.assertFalse(result.error)
        self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "completed")
        self.assertEqual(context["_mybot_turn_budget"].snapshot()["api_attempts"], 1)

    def test_persistent_budget_shares_reservations_across_controller_instances(self):
        first = TurnBudget(self.ctrl); step = first.begin_step()
        first.reserve_attempt(step_id=step, input_tokens=2000, max_output_tokens=300, model="synthetic")
        second = TurnBudget(self.ctrl)
        self.assertEqual(second.snapshot()["api_attempts"], 1)
        self.assertEqual(second.snapshot()["input_token_exposure"], 2000)

    def test_ledger_from_other_owner_or_attempt_cannot_attach_to_new_context(self):
        context = self.context(); ledger = ensure_turn_budget(context)
        for key in ("user_id", "bot_id", "run_id", "owner", "fencing_token"):
            values = {name: getattr(self.ctrl, name) for name in ("user_id", "bot_id", "run_id", "owner", "fencing_token")}
            values[key] = "other" if key == "owner" else values[key] + 1
            bad_context = dict(context, _mybot_work_turn=SimpleNamespace(**values))
            with self.subTest(key=key), self.assertRaises(TurnBudgetExceeded): ensure_turn_budget(bad_context)
        self.assertIs(ledger.controller, self.ctrl)

    def test_old_model_step_cannot_dispatch_under_new_execution_fence(self):
        ledger = TurnBudget(self.ctrl); step = ledger.begin_step()
        ledger.pause()
        controller_tests.control_turn(1, 10, 100, "pause", expected_plan_version=1, client_request_id="pause-step")
        controller_tests.control_turn(1, 10, 100, "resume", expected_plan_version=1, client_request_id="resume-step")
        lease = controller_tests.claim_turn(1, 10, 100, owner="worker-two")
        newer = controller_tests.TurnController.from_lease(1, 10, 100, lease)
        replacement = TurnBudget(newer)
        with self.assertRaises(TurnBudgetExceeded): replacement.reserve_attempt(step_id=step, input_tokens=10, max_output_tokens=10, model="synthetic")

    def test_runtime_executes_one_batch_and_then_model_once_not_once_per_tool(self):
        context = self.context(); model_calls = []; entered = set(); gate = asyncio.Event()
        async def model(key, messages, **kwargs):
            model_calls.append(copy.deepcopy(messages))
            if len(model_calls) == 1:
                return {"content": "", "finish_reason": "tool_calls", "usage": {"prompt_tokens": 40, "completion_tokens": 20},
                        "tool_calls": [{"id": name, "type": "function", "function": {"name": name, "arguments": "{}"}} for name in ("qa_a", "qa_b")]}
            return {**_answer("已核对两份资料；这次没有代用户执行交易。"), "usage": {"prompt_tokens": 50, "completion_tokens": 20}}
        async def handler(name, args, allowlist, ctx):
            entered.add(name)
            if len(entered) == 2: gate.set()
            await asyncio.wait_for(gate.wait(), timeout=.5)
            return json.dumps({"name": name, "ok": True}), None
        tools = [{"type": "function", "function": {"name": name, "parameters": {"type": "object"}}} for name in ("qa_a", "qa_b")]
        specs = {name: ToolSpec(name, "", {}, AsyncMock(), access="read") for name in ("qa_a", "qa_b")}
        with _runtime(model, tools=tools), patch.dict(TOOL_REGISTRY, specs), patch("app.skill_service.authorize_tool", return_value=True), patch("app.agent_runtime._run_handler", side_effect=handler), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context, max_iter=1))
        self.assertFalse(result.error)
        self.assertEqual(context["_mybot_turn_budget"].snapshot()["model_steps"], 2)
        self.assertEqual(context["_mybot_turn_budget"].snapshot()["tool_calls"], 2)
        self.assertEqual([m["tool_call_id"] for m in model_calls[1] if m.get("role") == "tool"], ["qa_a", "qa_b"])
        self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "completed")

    def test_runtime_stream_fallback_is_two_attempts_in_one_logical_step(self):
        context = self.context(); context["_answer_streaming_enabled"] = True
        calls = []
        async def model(*args, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1: raise LLMError("offline stream unsupported", status_code=400)
            return {**_answer("你好，已完成这次回应。"), "usage": {"prompt_tokens": 50, "completion_tokens": 10}}
        with _runtime(model), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context, tools_allowlist=[], on_event=lambda event: None))
        self.assertFalse(result.error)
        metrics = context["_mybot_turn_budget"].snapshot()
        self.assertEqual((metrics["model_steps"], metrics["api_attempts"], metrics["unknown_usage_attempts"]), (1, 2, 1))

    def test_reserved_finalization_runs_after_pure_tool_last_step(self):
        context = self.context(); context["_mybot_turn_limits"] = {"model_steps": 2}
        calls = []
        async def model(key, messages, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                value = _tool(1); value["content"] = ""; value["reasoning_content"] = "complete retained reasoning"
                value["usage"] = {"prompt_tokens": 50, "completion_tokens": 10}
                return value
            self.assertIsNone(kwargs["tools"])
            return {**_answer("阶段结果：已取得资料，但剩余任务尚未全部验收。"), "usage": {"prompt_tokens": 70, "completion_tokens": 20}}
        tool = {"type": "function", "function": {"name": "agim_now", "parameters": {"type": "object"}}}
        with _runtime(model, tools=[tool]), patch("app.skill_service.authorize_tool", return_value=True), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context, max_iter=1))
        self.assertTrue(result.answer)
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "阶段结果：已取得资料，但剩余任务尚未全部验收。")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "in_progress")
        self.assertTrue(context["_mybot_turn_budget"].snapshot()["finalizing"])

    def test_empty_respond_reason_gets_one_body_only_retry_before_finalization(self):
        context = self.context(); calls = []
        answer = "当前账户还没有持仓记录，可以先添加持仓后查看组合情况。"
        async def model(key, messages, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return {"content": "", "finish_reason": "tool_calls", "usage": {"prompt_tokens": 20, "completion_tokens": 20},
                    "tool_calls": [{"id": "empty-respond", "type": "function", "function": {"name": PLAN_TOOL,
                        "arguments": json.dumps({"operation": "complete_task", "expected_plan_version": 1,
                            "task_id": "respond", "reason": answer, "proposal": {}})}}]}
            self.assertEqual(len(calls), 2, "only one response-body retry is allowed")
            self.assertIsNone(kwargs["tools"])
            self.assertIn("不要写进", messages[-1]["content"])
            self.assertIn("reason", messages[-1]["content"])
            self.assertFalse(context["_mybot_turn_budget"].snapshot()["finalizing"])
            self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "in_progress")
            return {**_answer(answer), "usage": {"prompt_tokens": 20, "completion_tokens": 20}}
        with _runtime(model), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "看下我的持仓吧", context=context))
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, answer)
        self.assertEqual(len(calls), 2)
        task = self.ctrl.snapshot()["tasks"][0]
        self.assertEqual(task["status"], "completed")
        self.assertEqual(task["response_body_retries"], 1)

    def test_empty_response_retry_exhausts_once_then_uses_existing_fallback(self):
        context = self.context(); calls = []
        async def model(key, messages, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return {"content": "", "finish_reason": "tool_calls", "usage": {"prompt_tokens": 20, "completion_tokens": 20},
                    "tool_calls": [{"id": "empty-respond", "type": "function", "function": {"name": PLAN_TOOL,
                        "arguments": json.dumps({"operation": "complete_task", "expected_plan_version": 1,
                            "reason": "答复错误地写在reason里", "proposal": {}})}}]}
            self.assertLessEqual(len(calls), 3, "one body retry and at most one normal finalizer")
            self.assertIsNone(kwargs["tools"])
            return {**_answer(""), "usage": {"prompt_tokens": 20, "completion_tokens": 20}}
        with _runtime(model), patch("app.points.get_balance", return_value=10000), self.assertLogs("app.mybot_turn_executor", level="WARNING") as logs:
            result = asyncio.run(run_agent("mybot_flash", "看下我的持仓吧", context=context))
        self.assertTrue(result.error)
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "blocked")
        self.assertIn("task_id=respond", " ".join(logs.output))
        self.assertIn("retried=True", " ".join(logs.output))

    def test_plain_chat_forced_finalization_accepts_unmarked_body_after_retry_exhausted(self):
        """Fix1: 无 report 任务时强制收尾不要求 <final_answer>，普通非空正文即可。"""
        context = self.context(); calls = []
        answer = "当前没有持仓记录，可以先添加持仓后再查看。"
        async def model(key, messages, **kwargs):
            calls.append({"tools": kwargs.get("tools"), "tail": messages[-1]["content"] if messages else ""})
            if len(calls) == 1:
                return {"content": "", "finish_reason": "tool_calls", "usage": {"prompt_tokens": 20, "completion_tokens": 20},
                    "tool_calls": [{"id": "empty-respond", "type": "function", "function": {"name": PLAN_TOOL,
                        "arguments": json.dumps({"operation": "complete_task", "expected_plan_version": 1,
                            "task_id": "respond", "reason": "本应给用户的答复被写进了 reason", "proposal": {}})}}]}
            self.assertIsNone(kwargs["tools"])
            if len(calls) == 2:
                # Body-only retry still empty → reject_response_retry → forced finalization.
                return {**_answer(""), "usage": {"prompt_tokens": 20, "completion_tokens": 20}}
            self.assertEqual(len(calls), 3)
            self.assertIn("不要求报告标签", messages[-1]["content"])
            self.assertNotIn("<final_answer>", messages[-1]["content"])
            return {**_answer(answer), "usage": {"prompt_tokens": 20, "completion_tokens": 20}}
        with _runtime(model), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "看下我的持仓吧", context=context))
        self.assertIsNone(result.error)
        self.assertFalse(getattr(result, "deterministic_fallback", False))
        self.assertEqual(result.answer, answer)
        self.assertNotIn("<final_answer>", result.answer)
        self.assertEqual(len(calls), 3)
        self.assertFalse(any(task.get("kind") == "report" for task in self.ctrl.snapshot()["tasks"]))

    def test_requires_report_markers_and_final_instruction_follow_plan_kinds(self):
        plain = TurnExecutor(self.context())
        self.assertFalse(plain.requires_report_markers())
        plain_instruction = plain.final_instruction()
        self.assertIn("不要求报告标签", plain_instruction)
        self.assertNotIn("<final_answer>", plain_instruction)

        self.ctrl.revise_plan(controller_tests.research_plan(), expected_plan_version=1, reason="深研")
        reported = TurnExecutor(self.context())
        self.assertTrue(reported.requires_report_markers())
        report_instruction = reported.final_instruction()
        self.assertIn("<final_answer>", report_instruction)
        self.assertNotIn("不要求报告标签", report_instruction)

    def test_response_retry_never_executes_unexpected_provider_tool_calls(self):
        context = self.context(); calls = []
        async def model(key, messages, **kwargs):
            calls.append(kwargs)
            if len(calls) <= 2:
                arguments = {"operation": "complete_task", "expected_plan_version": 1, "proposal": {}}
                return {"content": "", "finish_reason": "tool_calls", "usage": {"prompt_tokens": 20, "completion_tokens": 20},
                    "tool_calls": [{"id": f"unexpected-{len(calls)}", "type": "function", "function": {
                        "name": PLAN_TOOL if len(calls) == 1 else "agim_now", "arguments": json.dumps(arguments)}}]}
            self.assertEqual(len(calls), 3)
            return {**_answer(""), "usage": {"prompt_tokens": 20, "completion_tokens": 20}}
        with _runtime(model), patch("app.points.get_balance", return_value=10000), patch("app.agent_runtime._run_handler", new_callable=AsyncMock) as handler:
            result = asyncio.run(run_agent("mybot_flash", "看下我的持仓吧", context=context))
        handler.assert_not_awaited()
        self.assertEqual(len(calls), 3)
        self.assertTrue(result.error)
        self.assertEqual(self.ctrl.snapshot()["tasks"][0]["response_body_retries"], 1)

    def test_real_plan_loop_revises_executes_validates_then_unlocks_report(self):
        """Real controller/evidence/findings handlers; only source and LLM mocked."""
        context = self.context()
        context.update(_mybot_research=True, _mybot_research_tools=("qa_read", "research_record_findings"),
                       _mybot_research_findings_state={}, _mybot_research_spec={"as_of": "2026-10-31"})
        init_research_evidence(context)
        plan = controller_tests.research_plan()
        actual_handler = runtime_module._run_handler
        model_tasks = []
        def call(name, args, text=""):
            return {"content": text, "finish_reason": "tool_calls", "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                    "reasoning_content": "完整协议推理，仅保存在模型协议中，不投影为新user。",
                    "tool_calls": [{"id": "call-" + str(len(model_tasks)), "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}
        async def model(key, messages, **kwargs):
            model_tasks.append(context["_mybot_work_task"]["task_id"])
            if len(model_tasks) == 1:
                return call(PLAN_TOOL, {"operation": "revise_plan", "expected_plan_version": 1, "proposal": plan})
            if len(model_tasks) == 2:
                self.assertEqual(self.ctrl.snapshot()["tasks"][1]["status"], "pending")
                self.assertFalse(context["_mybot_research_finalizer"])
                return call("qa_read", {})
            receipt = context["_mybot_research_evidence_state"]["records"][0]["id"]
            if len(model_tasks) == 3:
                self.assertIn(receipt, messages[-1]["content"])
                return call(PLAN_TOOL, {"operation": "complete_task", "expected_plan_version": 2, "task_id": "evidence",
                                       "proposal": {"evidence_refs": [receipt], "covered_question_ids": ["user_request"]}})
            if len(model_tasks) == 4:
                self.assertTrue(context["_mybot_research_finalizer"])
                self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "completed")
                return call("research_record_findings", {"findings": findings("toolreceipt:" + receipt)})
            return {**_answer("<final_answer>合成资料显示收入为100；利润修复仍需需求持续，需求消失将使判断失效。仅验证研究链，不构成真实投资建议。</final_answer>"), "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
        async def handler(name, args, allowlist, ctx):
            if name == "qa_read":
                return '{"revenue":100,"period":"2026Q3","unit":"CNY million"}', None
            return await actual_handler(name, args, allowlist, ctx)
        tools = [{"type": "function", "function": {"name": "qa_read", "description": "读取冻结合成财务资料", "parameters": {"type": "object", "additionalProperties": False}}},
                 next(tool for tool in openai_tools() if tool["function"]["name"] == "research_record_findings")]
        with _runtime(model, tools=tools), patch.dict(TOOL_REGISTRY, {"qa_read": ToolSpec("qa_read", "", {}, AsyncMock(), access="read")}), patch("app.skill_service.authorize_tool", return_value=True), patch("app.agent_runtime._run_handler", side_effect=handler), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context, max_iter=1))
        self.assertFalse(result.error)
        self.assertEqual(model_tasks, ["respond", "evidence", "evidence", "report", "report"])
        self.assertEqual([task["status"] for task in self.ctrl.snapshot()["tasks"]], ["completed", "completed"])
        self.assertTrue(context["_mybot_research_findings_state"]["provenance"]["ok"])
        self.assertEqual(context["_mybot_turn_budget"].snapshot()["model_steps"], 5)
        self.assertEqual(context["_mybot_turn_budget"].snapshot()["tool_calls"], 4)

    def test_legacy_delegation_is_hidden_and_direct_execution_denied(self):
        context = self.context(); seen = []
        async def model(key, messages, **kwargs):
            seen.extend(tool["function"]["name"] for tool in kwargs["tools"])
            return {**_answer(), "usage": {"prompt_tokens": 10, "completion_tokens": 10}}
        tools = [{"type": "function", "function": {"name": name, "parameters": {"type": "object"}}} for name in ("dispatch_subagent", "dispatch_to_expert")]
        with _runtime(model, tools=tools), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context))
        self.assertFalse(result.error)
        self.assertNotIn("dispatch_subagent", seen)
        self.assertNotIn("dispatch_to_expert", seen)
        for name in ("dispatch_subagent", "dispatch_to_expert"):
            output, _ = asyncio.run(runtime_module._run_handler(name, {}, [name], context))
            self.assertEqual(json.loads(output)["code"], "turn_legacy_delegation_denied")

    def test_resume_restores_complete_protocol_and_does_not_repeat_write(self):
        context = self.context(); calls = []
        async def before_crash(key, messages, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                return {"content": "", "finish_reason": "tool_calls", "usage": {"prompt_tokens": 10, "completion_tokens": 10},
                        "reasoning_content": "原始完整思考，不能变成新用户指令。", "tool_calls": [{"id": "write-1", "type": "function", "function": {"name": "qa_write", "arguments": "{}"}}]}
            raise asyncio.CancelledError
        tool = {"type": "function", "function": {"name": "qa_write", "parameters": {"type": "object"}}}
        write = AsyncMock(return_value=('created-reminder-123', None))
        with _runtime(before_crash, tools=[tool]), patch.dict(TOOL_REGISTRY, {"qa_write": ToolSpec("qa_write", "", {}, AsyncMock(), access="write")}), patch("app.skill_service.authorize_tool", return_value=True), patch("app.agent_runtime._run_handler", new=write), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context))
        self.assertEqual(result.finish_reason, "cancelled")
        self.assertEqual(write.await_count, 1)
        context["_mybot_turn_budget"].pause()
        controller_tests.control_turn(1, 10, 100, "pause", expected_plan_version=1, client_request_id="pause-for-test")
        controller_tests.control_turn(1, 10, 100, "resume", expected_plan_version=1, client_request_id="resume-for-test")
        lease = controller_tests.claim_turn(1, 10, 100, owner="worker-two")
        self.ctrl = controller_tests.TurnController.from_lease(1, 10, 100, lease)
        restored_context = self.context()
        async def after_resume(key, messages, **kwargs):
            assistant = next(item for item in messages if item.get("tool_calls"))
            self.assertEqual(assistant["reasoning_content"], "原始完整思考，不能变成新用户指令。")
            self.assertEqual(next(item["content"] for item in messages if item.get("role") == "tool"), "created-reminder-123")
            return {**_answer("提醒已创建，恢复后复用已有回执，没有重复创建。"), "usage": {"prompt_tokens": 10, "completion_tokens": 10}}
        with _runtime(after_resume, tools=[tool]), patch("app.agent_runtime._run_handler", new=write), patch("app.points.get_balance", return_value=10000):
            answer = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=restored_context))
        self.assertTrue(answer.answer)
        self.assertEqual(write.await_count, 1)
        self.assertEqual(restored_context["_mybot_turn_budget"].snapshot()["api_attempts"], 3)

    def report_context(self):
        plan = controller_tests.research_plan()
        plan["tasks"] = [dict(plan["tasks"][1], depends_on=[])]
        self.ctrl.revise_plan(plan, expected_plan_version=1)
        return self.context()

    def test_marked_report_returns_public_body_without_extra_model_call(self):
        context = self.report_context(); calls = []
        body = "结论：合成利润改善有依据，但需求转弱会使判断失效。仅用于测试。"
        async def model(key, messages, **kwargs):
            calls.append(kwargs)
            self.assertIn("<final_answer>", messages[-1]["content"])
            return {"content": "compute_valuation 已通过验收。现在撰写 report。<final_answer>" + body + "</final_answer>现在申请report任务验收。",
                    "finish_reason": "tool_calls", "usage": {"prompt_tokens": 20, "completion_tokens": 20},
                    "tool_calls": [{"id": "report-accept", "type": "function", "function": {"name": PLAN_TOOL, "arguments": json.dumps({"operation": "complete_task", "expected_plan_version": 2, "proposal": {}})}}]}
        with _runtime(model), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context))
        self.assertEqual(result.answer, body)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "completed")

    def test_unmarked_control_chatter_uses_one_no_tools_cleanup_then_accepts_report(self):
        context = self.report_context(); calls = []
        body = "结论：合成资料支持有条件的利润改善判断；需求下降是主要反证，不能据此直接交易。"
        async def model(key, messages, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return {"content": "compute_valuation 已通过验收。现在撰写并提交 report。利润可能改善。现在申请report任务验收。",
                        "finish_reason": "tool_calls", "usage": {"prompt_tokens": 20, "completion_tokens": 20},
                        "tool_calls": [{"id": "report-accept", "type": "function", "function": {"name": PLAN_TOOL, "arguments": json.dumps({"operation": "complete_task", "expected_plan_version": 2, "proposal": {}})}}]}
            self.assertIsNone(kwargs["tools"])
            self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "in_progress")
            self.assertNotIn("update_turn_plan", messages[-1]["content"])
            return {**_answer("<final_answer>" + body + "</final_answer>"), "usage": {"prompt_tokens": 20, "completion_tokens": 20}}
        with _runtime(model), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context))
        self.assertEqual(result.answer, body)
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "completed")
        self.assertEqual(context["_mybot_turn_budget"].snapshot()["stages"]["finalization"]["api_attempts"], 1)

    def _assert_invalid_report_stays_unaccepted(self, cleanup_content):
        context = self.report_context(); calls = []
        failed_control = "工具参数格式有误，重新以完整 JSON 提交 `report` 验收。"
        async def model(key, messages, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                return {"content": failed_control, "finish_reason": "tool_calls",
                        "usage": {"prompt_tokens": 20, "completion_tokens": 20},
                        "tool_calls": [{"id": "report-accept", "type": "function", "function": {
                            "name": PLAN_TOOL, "arguments": json.dumps({"operation": "complete_task", "expected_plan_version": 2, "proposal": {}})}}]}
            self.assertEqual(len(calls), 2, "at most one reserved cleanup is allowed")
            self.assertIsNone(kwargs["tools"])
            self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "in_progress")
            return {**_answer(cleanup_content), "usage": {"prompt_tokens": 20, "completion_tokens": 20}}
        with _runtime(model), patch("app.points.get_balance", return_value=10000):
            result = asyncio.run(run_agent("mybot_flash", "初始完整请求", context=context))
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(self.ctrl.snapshot()["tasks"][0]["status"], "completed")
        self.assertTrue(result.answer)
        self.assertNotIn(failed_control, result.answer)
        self.assertNotIn(cleanup_content, result.answer)
        self.assertEqual(context["_mybot_turn_budget"].snapshot()["stages"]["finalization"]["api_attempts"], 1)

    def test_unmarked_main_and_unmarked_clean_cleanup_cannot_complete_report(self):
        self._assert_invalid_report_stays_unaccepted("结论：合成收入改善，但需求下降会使判断失效。")

    def test_marked_internal_error_cleanup_cannot_complete_report(self):
        self._assert_invalid_report_stays_unaccepted("<final_answer>工具参数格式有误，重新以完整 JSON 提交 `report` 验收。</final_answer>")

    def test_old_goal_only_reuses_explicit_historical_receipts_not_quote_or_future(self):
        previous = self.context()
        previous.update(_mybot_research=True, _mybot_research_tools=("qa_historical", "qa_quote"))
        init_research_evidence(previous)
        old = record_observation(previous, "qa_historical", {"path": "/findata/stock/income", "period": "2026Q3"}, '{"as_of":"2026-10-20","period":"2026Q3","revenue":100}')
        record_observation(previous, "qa_quote", {}, '{"as_of":"2026-10-31","period":"today","price":100}')
        record_observation(previous, "qa_historical", {"path": "/findata/stock/income", "period": "2026Q4"}, '{"as_of":"2026-11-01","period":"2026Q4","revenue":120}')
        payload = {"_mybot_research_evidence_state": copy.deepcopy(previous["_mybot_research_evidence_state"]), "_mybot_artifact_origin": {"source_plan_version": 1}}
        context = self.context(); context.update(_mybot_research=True, _mybot_research_spec={"as_of": "2026-10-31"})
        init_research_evidence(context)
        with patch.dict(TOOL_REGISTRY, {name: ToolSpec(name, "", {}, AsyncMock(), access="read") for name in ("qa_historical", "qa_quote")}):
            restore_candidate_artifacts(payload, context)
        self.assertEqual([row["id"] for row in context["_mybot_research_evidence_state"]["records"]], [old["receipt_id"]])
        self.assertEqual(context["_mybot_artifact_reuse"]["must_refetch_receipts"], 2)
        self.assertNotIn("_mybot_research_findings_state", context)

    def test_candidate_corrupt_receipt_is_rejected_before_context_mutation(self):
        previous = self.context(); previous.update(_mybot_research=True, _mybot_research_tools=("qa_historical",))
        init_research_evidence(previous)
        record_observation(previous, "qa_historical", {}, '{"as_of":"2026-10-20","period":"2026Q3","revenue":100}')
        payload = {"_mybot_research_evidence_state": copy.deepcopy(previous["_mybot_research_evidence_state"])}
        payload["_mybot_research_evidence_state"]["records"][0]["result"] = "tampered"
        context = self.context()
        with self.assertRaises(TurnExecutionDenied): restore_candidate_artifacts(payload, context)
        self.assertNotIn("_mybot_research_evidence_state", context)

    def test_independent_reads_run_concurrently_and_results_preserve_call_order(self):
        context = self.context(); executor = TurnExecutor(context); executor.select_task()
        tools = [{"type": "function", "function": {"name": name, "parameters": {"type": "object"}}} for name in ("qa_a", "qa_b")]
        executor.mount(tools)
        calls = [{"id": name, "function": {"name": name}, "_args": {}} for name in ("qa_a", "qa_b")]
        entered = set(); gate = asyncio.Event()
        async def handler(name, args, ctx):
            entered.add(name)
            if len(entered) == 2: gate.set()
            await asyncio.wait_for(gate.wait(), timeout=.5)
            return name, None
        specs = {name: ToolSpec(name, "", {"type": "object"}, AsyncMock(), access="read") for name in ("qa_a", "qa_b")}
        with patch.dict(TOOL_REGISTRY, specs), patch("app.skill_service.authorize_tool", return_value=True):
            result = asyncio.run(executor.prefetch_reads(calls, handler, cancelled=lambda: False))
        self.assertEqual(list(result.values()), [("qa_a", None), ("qa_b", None)])

    def test_write_and_unknown_connector_are_never_speculated(self):
        context = self.context(); executor = TurnExecutor(context); executor.select_task()
        executor.mount([{"function": {"name": "qa_write", "parameters": {"type": "object"}}}, {"function": {"name": "mcp_unknown", "parameters": {"type": "object"}}}])
        calls = [{"id": str(i), "function": {"name": name}, "_args": {}} for i, name in enumerate(("qa_write", "mcp_unknown"))]
        handler = AsyncMock()
        with patch.dict(TOOL_REGISTRY, {"qa_write": ToolSpec("qa_write", "", {}, AsyncMock(), access="write")}):
            self.assertEqual(asyncio.run(executor.prefetch_reads(calls, handler, cancelled=lambda: False)), {})
        handler.assert_not_awaited()

    def test_schema_preflight_rejects_entire_read_batch_before_any_handler(self):
        context = self.context(); executor = TurnExecutor(context); executor.select_task()
        executor.mount([{"function": {"name": name, "parameters": {"type": "object", "properties": {"code": {"type": "string"}}, "required": ["code"]}}} for name in ("qa_a", "qa_b")])
        calls = [{"id": name, "function": {"name": name}, "_args": {}} for name in ("qa_a", "qa_b")]
        handler = AsyncMock()
        with patch.dict(TOOL_REGISTRY, {name: ToolSpec(name, "", {}, AsyncMock(), access="read") for name in ("qa_a", "qa_b")}), patch("app.skill_service.authorize_tool", return_value=True):
            with self.assertRaises(TurnExecutionDenied): asyncio.run(executor.prefetch_reads(calls, handler, cancelled=lambda: False))
        handler.assert_not_awaited()

    def test_side_effect_success_is_reused_and_uncertain_is_never_replayed(self):
        context = self.context(); executor = TurnExecutor(context); executor.select_task()
        executor.mount([{"function": {"name": "qa_write", "parameters": {"type": "object"}}}])
        operation = AsyncMock(return_value=('created-reminder-123', None))
        with patch.dict(TOOL_REGISTRY, {"qa_write": ToolSpec("qa_write", "", {}, operation, access="write")}), patch("app.skill_service.authorize_tool", return_value=True):
            first = asyncio.run(executor.perform("qa_write", {}, context, operation))
            second = asyncio.run(executor.perform("qa_write", {}, context, operation))
            self.assertEqual(first, second)
            self.assertEqual(operation.await_count, 1)
            bad = AsyncMock(side_effect=asyncio.TimeoutError)
            with self.assertRaises(asyncio.TimeoutError): asyncio.run(executor.perform("qa_write", {"other": 1}, context, bad))
            with self.assertRaises(TurnExecutionDenied): asyncio.run(executor.perform("qa_write", {"other": 1}, context, bad))
            self.assertEqual(bad.await_count, 1)

    def test_each_attempt_in_same_step_is_counted_unknown_failure_keeps_exposure(self):
        context = self.context(); ledger = TurnBudget(self.ctrl); context["_mybot_turn_budget"] = ledger
        step = ledger.begin_step(); model = AsyncMock(side_effect=[RuntimeError("offline"), {"usage": {"prompt_tokens": 10, "completion_tokens": 5}}])
        async def scenario():
            with self.assertRaises(RuntimeError): await metered_completion(model, "synthetic", [{"role": "user", "content": "test"}], context=context, step_id=step, max_tokens=100)
            await metered_completion(model, "synthetic", [{"role": "user", "content": "test"}], context=context, step_id=step, max_tokens=100)
        asyncio.run(scenario())
        metrics = ledger.snapshot()
        self.assertEqual((metrics["model_steps"], metrics["api_attempts"], metrics["unknown_usage_attempts"]), (1, 2, 1))

    def test_external_io_counts_actual_instrumented_requests_not_tool_count(self):
        context = self.context(); executor = TurnExecutor(context); executor.select_task()
        executor.mount([{"function": {"name": "qa_read", "parameters": {"type": "object"}}}])
        async def operation():
            record_external_io(source="synthetic"); record_external_io(source="synthetic")
            return "actual material", None
        with patch.dict(TOOL_REGISTRY, {"qa_read": ToolSpec("qa_read", "", {}, operation, access="read", external=True)}), patch("app.skill_service.authorize_tool", return_value=True):
            asyncio.run(executor.perform("qa_read", {}, context, operation))
        metrics = executor.budget.snapshot()
        self.assertEqual((metrics["tool_calls"], metrics["external_io_attempts"]), (1, 2))
        self.assertEqual(metrics["external_io_unknown_calls"], 1)

    def test_single_serial_tool_cannot_consume_reserved_finalization_time(self):
        context = self.context(); context["_mybot_turn_limits"] = {"active_seconds": .2, "final_seconds": .1}
        executor = TurnExecutor(context); executor.select_task()
        executor.mount([{"function": {"name": "qa_slow", "parameters": {"type": "object"}}}])
        async def slow():
            await asyncio.sleep(1)
            return "too late", None
        with patch.dict(TOOL_REGISTRY, {"qa_slow": ToolSpec("qa_slow", "", {}, AsyncMock(), access="read")}), patch("app.skill_service.authorize_tool", return_value=True):
            with self.assertRaises(asyncio.TimeoutError): asyncio.run(executor.perform("qa_slow", {}, context, slow))
        self.assertGreater(executor.budget.remaining_seconds(final=True), .05)
        self.assertEqual(executor.budget.snapshot()["tool_calls"], 1)
        self.assertEqual(self.ctrl.snapshot()["tasks"][0]["status"], "in_progress")


class ArgumentTests(unittest.TestCase):
    def test_marked_long_report_checks_control_chatter_in_middle(self):
        prefix, suffix = "收入与风险资料。" * 100, "经营与估值资料。" * 100
        clean_body = prefix + "利润改善仍需需求持续。" + suffix
        self.assertEqual(public_answer_body("<final_answer>" + clean_body + "</final_answer>", report=True), clean_body)
        self.assertIsNone(public_answer_body("<final_answer>" + prefix + "现在申请report任务验收。" + suffix + "</final_answer>", report=True))

    def test_public_report_contract_does_not_publish_internal_chatter(self):
        self.assertEqual(public_answer_body("控制说明<final_answer>结论正文</final_answer>申请验收", report=True), "结论正文")
        self.assertIsNone(public_answer_body("compute_valuation 已通过验收，现在撰写report。", report=True))
        self.assertIsNone(public_answer_body("<final_answer>现在申请report任务验收</final_answer>", report=True))
        self.assertIsNone(public_answer_body("<final_answer>缺失闭合", report=True))
        self.assertIsNone(public_answer_body("结论：收入改善，需求下降构成风险。", report=True))
        self.assertIsNone(public_answer_body("工具参数格式有误，重新以完整 JSON 提交 `report` 验收。", report=True))
        self.assertIsNone(public_answer_body("<final_answer>工具参数格式有误，重新以完整 JSON 提交 `report` 验收。</final_answer>", report=True))
        for invalid in ("<final_answer> </final_answer>", "<final_answer>甲</final_answer><final_answer>乙</final_answer>",
                        "<final_answer>正文<final_answer>嵌套</final_answer></final_answer>",
                        "<final_answer>正文</final_answer><FINAL_ANSWER>重复</FINAL_ANSWER>"):
            with self.subTest(invalid=invalid):
                self.assertIsNone(public_answer_body(invalid, report=True))
        self.assertEqual(public_answer_body("你好，我可以帮助你分析。"), "你好，我可以帮助你分析。")

    def test_unsupported_constraints_and_external_refs_fail_closed(self):
        for schema in ({"type": "object", "if": {}}, {"$ref": "https://untrusted/schema"}, {"oneOf": [{"type": "object"}, {"if": {}}]}):
            with self.assertRaises(TurnExecutionDenied): validate_arguments({}, schema)

    def test_nested_required_enum_and_bounds_are_not_dropped(self):
        schema = {"type": "object", "properties": {"x": {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 1}}, "required": ["x"], "additionalProperties": False}
        validate_arguments({"x": [1, 2]}, schema)
        for value in ({}, {"x": []}, {"x": [True]}, {"x": [0]}, {"x": [1], "extra": 2}):
            with self.subTest(value=value), self.assertRaises(TurnExecutionDenied): validate_arguments(value, schema)
