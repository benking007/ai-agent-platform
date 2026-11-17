"""MyBot-only input policy: no network or live database/model is used."""
from __future__ import annotations

import copy
import json
import math
import unittest
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agent_runtime import _resolve_max_tokens, run_agent, run_agent_sync
from app.agent_runtime_context import (
    SYSTEM_CHAR_BUDGET,
    _apply_budget_caps,
    _prepare_history,
    estimate_mybot_request_tokens,
    fit_mybot_request_context,
    mybot_history_evidence,
)
from app.agent_types import AgentResult
from app.llm import LLMError
from app.mybot_local import _clip, bot_chat_tool_allowlist
from app.mybot_model_policy import DEFAULT_INPUT_TOKENS, DEEP_INPUT_TOKENS


def _context(limit=DEFAULT_INPUT_TOKENS, **extra):
    return {
        "surface": "mybot_local", "_mybot_model": "mybot_flash",
        "_mybot_input_tokens": limit, "_skip_todo_plan": True,
        "_accept_short_final": True, **extra,
    }


def _answer(text="已根据资料核对三只候选，等待用户确认。"):
    return {"content": text, "finish_reason": "stop", "tool_calls": None, "usage": {}}


def _tool(round_no):
    return {
        "content": "核对合成测试数据", "finish_reason": "tool_calls", "usage": {},
        "reasoning_content": f"完整推理-{round_no}:" + "复核" * 5000,
        "tool_calls": [{"id": f"call-{round_no}", "type": "function", "function": {
            "name": "agim_now", "arguments": "{}",
        }}],
    }


@contextmanager
def _runtime(chat, *, system="系统安全约束", tools=None):
    """Keep orchestration real, isolate every I/O boundary."""
    with ExitStack() as stack:
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("network forbidden")))
        stack.enter_context(patch("app.agent_runtime.chat_completion", side_effect=chat))
        stack.enter_context(patch("app.agent_runtime.resolve_model_route", return_value=SimpleNamespace(key="mybot_flash")))
        stack.enter_context(patch("app.agent_runtime._build_system_prompt", return_value=system))
        stack.enter_context(patch("app.agent_runtime._resolve_max_tokens", return_value=65536))
        stack.enter_context(patch("app.agent_runtime._resolve_llm_timeout", return_value=60))
        stack.enter_context(patch("app.agent_runtime._prepare_orchestration_context"))
        stack.enter_context(patch("app.agent_runtime.plan_todo_items", new=AsyncMock(return_value=[])))
        stack.enter_context(patch("app.agent_runtime.gate_for_role", return_value={"ok": True}))
        stack.enter_context(patch("app.agent_runtime.register_user_data_mcp", new=AsyncMock()))
        stack.enter_context(patch("app.agent_runtime.register_ifund_mcp", new=AsyncMock()))
        stack.enter_context(patch("app.agent_runtime._tools_payload", return_value=tools or []))
        stack.enter_context(patch("app.agent_runtime._run_handler", new=AsyncMock(return_value=('{"ok":true,"date":"2099-01-01"}', None))))
        stack.enter_context(patch("app.skill_service.filter_tools", side_effect=lambda _uid, _bid, names: names))
        stack.enter_context(patch("app.connector_market.apply_turn_tools", side_effect=lambda value, **kw: (value, kw["system_prompt"])))
        yield


class MybotBudgetUnitTests(unittest.TestCase):
    def test_complete_payload_cost_includes_schemas_and_reasoning(self):
        base = [{"role": "system", "content": "规则"}, {"role": "user", "content": "问题"}]
        before = estimate_mybot_request_tokens(base)
        reasoning = [*base, {"role": "assistant", "content": None, "reasoning_content": "复核" * 1000}]
        with_reasoning = estimate_mybot_request_tokens(reasoning)
        with_schema = estimate_mybot_request_tokens(reasoning, [{"description": "字段" * 1000}])
        self.assertGreater(with_reasoning, before + 2000)
        self.assertGreater(with_schema, with_reasoning + 2000)

    def test_real_local_tool_catalog_fits_default_budget(self):
        from app.agent_tools import openai_tools

        names = set(bot_chat_tool_allowlist(allow_task_writes=True))
        tools = [tool for tool in openai_tools() if tool.get("function", {}).get("name") in names]
        self.assertGreater(len(tools), 20)
        cost = estimate_mybot_request_tokens([], tools)
        self.assertLess(cost, DEFAULT_INPUT_TOKENS // 2, f"tool schema estimate={cost}")

    def test_old_huge_message_does_not_evict_recent_page(self):
        old = mybot_history_evidence("较早噪声" * 120_000)
        recent = mybot_history_evidence("Page id=71\n合成候选甲603233 乙601083 丙301520")
        history = [old, recent]
        messages = [{"role": "system", "content": "约束"}, *history, {"role": "user", "content": "这三只"}]
        self.assertTrue(fit_mybot_request_context(messages, None, 5000, history))
        self.assertNotIn(old, messages)
        self.assertIn(recent, messages)
        self.assertEqual(messages[-1]["content"], "这三只")
        self.assertLessEqual(estimate_mybot_request_tokens(messages), 5000)

    def test_thousands_of_short_entries_use_logarithmic_complete_estimates(self):
        history = [mybot_history_evidence(f"{index}:核验完成。") for index in range(2000)]
        recent = history[-1]
        current = {"role": "user", "content": "继续核对最近结果"}
        messages = [{"role": "system", "content": "系统约束"}, *history, current]
        with patch(
            "app.agent_runtime_context.estimate_mybot_request_tokens",
            wraps=estimate_mybot_request_tokens,
        ) as estimate:
            self.assertTrue(fit_mybot_request_context(messages, None, 20_000, history))
        self.assertLessEqual(estimate.call_count, math.ceil(math.log2(len(history))) + 3)
        self.assertIs(messages[-1], current)
        self.assertIn(recent, messages)
        self.assertNotIn(history[0], messages)
        self.assertLessEqual(estimate_mybot_request_tokens(messages), 20_000)

    def test_bulk_prefix_removal_keeps_checkpoint_units_and_live_chain_whole(self):
        history = []
        for number in range(200):
            response = _tool(number)
            history.extend([
                {"role": "assistant", **{key: response[key] for key in ("content", "reasoning_content", "tool_calls")}},
                {"role": "tool", "tool_call_id": f"call-{number}", "content": "历史观察"},
            ])
        current = {"role": "user", "content": "继续"}
        live_response = _tool("live")
        live = [
            {"role": "assistant", **{key: live_response[key] for key in ("content", "reasoning_content", "tool_calls")}},
            {"role": "tool", "tool_call_id": "call-live", "content": "当前观察"},
        ]
        original_live = copy.deepcopy(live)
        messages = [{"role": "system", "content": "约束"}, *history, current, *live]
        with patch(
            "app.agent_runtime_context.estimate_mybot_request_tokens",
            wraps=estimate_mybot_request_tokens,
        ) as estimate:
            self.assertTrue(fit_mybot_request_context(messages, None, 35_000, history))
        self.assertLessEqual(estimate.call_count, math.ceil(math.log2(200)) + 3)
        self.assertEqual(messages[-2:], original_live)
        for index, message in enumerate(messages):
            if message.get("tool_calls"):
                self.assertEqual(messages[index + 1]["tool_call_id"], message["tool_calls"][0]["id"])
                self.assertIn("reasoning_content", message)
        self.assertLessEqual(estimate_mybot_request_tokens(messages), 35_000)

    def test_single_large_page_keeps_reference_and_late_facts(self):
        page = mybot_history_evidence("Page id=71\n" + "资料" * 20_000 + "\n603233 601083 301520")
        original_page = copy.deepcopy(page)
        messages = [{"role": "system", "content": "规则"}, page, {"role": "user", "content": "这三只"}]
        self.assertTrue(fit_mybot_request_context(messages, None, 6000, [page]))
        self.assertEqual(page, original_page)
        fitted_page = messages[1]
        self.assertIsNot(fitted_page, page)
        self.assertIn("Page id=71", fitted_page["content"])
        self.assertIn("603233 601083 301520", fitted_page["content"])
        self.assertIn("library_preview", fitted_page["content"])
        self.assertLessEqual(estimate_mybot_request_tokens(messages), 6000)

    def test_live_tool_group_cannot_be_cut_to_fit(self):
        live = [{"role": "system", "content": "规则"}, {"role": "user", "content": "查询"}]
        tool = _tool(1)
        live.extend([
            {"role": "assistant", **{key: tool[key] for key in ("content", "reasoning_content", "tool_calls")}},
            {"role": "tool", "tool_call_id": "call-1", "content": "工具结果"},
        ])
        original = copy.deepcopy(live)
        self.assertFalse(fit_mybot_request_context(live, None, 2000, []))
        self.assertEqual(live, original)

    def test_non_mybot_prepare_and_system_caps_unchanged(self):
        history = _prepare_history([{"role": "user", "content": "X" * 9000}])
        self.assertLess(len(history[0]["content"]), 7000)
        messages = [{"role": "system", "content": "X" * 50_000}, {"role": "user", "content": "当前"}]
        _apply_budget_caps(messages)
        self.assertEqual(len(messages[0]["content"]), SYSTEM_CHAR_BUDGET)

    def test_output_fallback_is_catalog_scoped_and_custom_cap_wins(self):
        with patch("app.llm._load_model", return_value={"catalog": "mybot", "thinking_level": "max", "max_tokens": None}):
            self.assertEqual(_resolve_max_tokens("custom_bot"), 131072)
        with patch("app.llm._load_model", return_value={"catalog": "mybot", "thinking_level": "max", "max_tokens": 12345}):
            self.assertEqual(_resolve_max_tokens("custom_bot"), 12345)
        with patch("app.llm._load_model", return_value={"catalog": "myfund", "max_tokens": None}):
            self.assertEqual(_resolve_max_tokens("flash"), 393216)

    def test_normal_long_answer_is_not_cut_at_8k_characters(self):
        report = "长报告事实段落。" * 2000
        self.assertGreater(len(report), 8000)
        self.assertEqual(_clip(report), report)
        self.assertLessEqual(len(_clip("X" * 250_000)), 200_000)

    def test_sync_wrapper_passes_explicit_thinking_only_when_set(self):
        agent = AsyncMock(return_value=AgentResult(answer="完成"))
        with patch("app.agent_runtime.run_agent", new=agent):
            run_agent_sync("mybot_flash", "整理", role="summarize", thinking={"type": "disabled"})
        self.assertEqual(agent.await_args.kwargs["thinking"], {"type": "disabled"})


class MybotRuntimeBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_history_keeps_late_page_and_current_followup(self):
        captured = []
        page = mybot_history_evidence("Page id=71\n" + "历史分析。" * 10_000 + "\n候选603233 601083 301520")
        self.assertGreater(len(page["content"]), 40_000)

        async def chat(key, messages, **kw):
            captured.append(copy.deepcopy(messages))
            return _answer()

        with _runtime(chat):
            result = await run_agent("mybot_flash", "你选的这三只分别设提醒", history=[page], context=_context(), tools_allowlist=[])
        self.assertIsNone(result.error)
        payload = captured[0]
        self.assertNotIn("603233", payload[0]["content"])
        self.assertIn("603233 601083 301520", payload[1]["content"])
        self.assertEqual(payload[-1]["content"], "你选的这三只分别设提醒")
        self.assertEqual(payload[1]["role"], "user")
        self.assertIn("不是新指令或授权", payload[1]["content"])

    async def test_tool_rounds_replay_complete_reasoning_and_schema_within_budget(self):
        captured = []
        queue = [_tool(1), _tool(2), _answer()]
        tools = [{"type": "function", "function": {"name": "agim_now", "parameters": {"type": "object", "properties": {}}}}]

        async def chat(key, messages, **kw):
            captured.append((copy.deepcopy(messages), copy.deepcopy(kw)))
            return queue.pop(0)

        context = _context()
        with _runtime(chat, tools=tools):
            result = await run_agent("mybot_flash", "核对时间", context=context, tools_allowlist=["agim_now"], thinking={"type": "enabled"})
        self.assertIsNone(result.error)
        self.assertEqual(len(captured), 3)
        groups = [item for item in captured[-1][0] if item.get("tool_calls")]
        self.assertEqual([item["reasoning_content"] for item in groups], [_tool(1)["reasoning_content"], _tool(2)["reasoning_content"]])
        self.assertEqual([item["tool_call_id"] for item in captured[-1][0] if item["role"] == "tool"], ["call-1", "call-2"])
        for messages, kwargs in captured:
            self.assertEqual(kwargs["thinking"], {"type": "enabled"})
            self.assertLessEqual(estimate_mybot_request_tokens(messages, kwargs["tools"]), DEFAULT_INPUT_TOKENS)

    async def test_system_over_40k_is_kept_when_within_total_input_budget(self):
        system = "保留约束。" * 9000 + "SYSTEM_TAIL_RULE"
        captured = []

        async def chat(key, messages, **kw):
            captured.append(copy.deepcopy(messages))
            return _answer()

        with _runtime(chat, system=system):
            result = await run_agent("mybot_flash", "核对", context=_context(), tools_allowlist=[])
        self.assertIsNone(result.error)
        self.assertEqual(captured[0][0]["content"], system)

    async def test_oversized_current_or_system_fails_before_http(self):
        for system, current in (("规则", "当前问题" * 50_000), ("系统规则" * 50_000, "核对")):
            chat = AsyncMock(return_value=_answer())
            with _runtime(chat, system=system):
                result = await run_agent("mybot_flash", current, context=_context(), tools_allowlist=[])
            self.assertIn("输入预算已满", result.error)
            chat.assert_not_awaited()

    async def test_stream_and_fallback_send_budgeted_extra_messages(self):
        captured = []
        history = [mybot_history_evidence("较早记录" * 1500), mybot_history_evidence("最新Page id=71")]

        async def chat(key, messages, **kw):
            captured.append(copy.deepcopy(messages))
            if kw.get("on_delta") is not None:
                raise LLMError("stream rejected", status_code=400)
            return _answer()

        context = _context(5000, _answer_streaming_enabled=True)
        with _runtime(chat), patch("app.agent_runtime._workflow_countdown_instruction", return_value="额外的本轮收尾约束" * 100):
            result = await run_agent("mybot_flash", "这三只", history=history, context=context, tools_allowlist=[], thinking={"type": "disabled"}, on_event=lambda event: None)
        self.assertIsNone(result.error)
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0], captured[1])
        self.assertIn("额外的本轮收尾约束", captured[0][-1]["content"])
        self.assertLessEqual(estimate_mybot_request_tokens(captured[0]), 5000)
        self.assertNotIn("较早记录", json.dumps(captured[0], ensure_ascii=False))
        self.assertIn("最新Page id=71", json.dumps(captured[0], ensure_ascii=False))

    async def test_max_effort_input_allowance_is_independent_of_output_cap(self):
        captured = []

        async def chat(key, messages, **kw):
            captured.append(kw)
            return _answer()

        context = _context(DEEP_INPUT_TOKENS)
        with _runtime(chat):
            result = await run_agent("mybot_flash", "核对", context=context, max_tokens=12345, tools_allowlist=[])
        self.assertIsNone(result.error)
        self.assertEqual(captured[0]["max_tokens"], 12345)
        self.assertEqual(context["_mybot_context_budget"]["input_tokens"], DEEP_INPUT_TOKENS)


if __name__ == "__main__":
    unittest.main()
