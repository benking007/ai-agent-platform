"""Recoverable input budget tests; all receipts and models are synthetic."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.agent_runtime import _accepts_short_final, _run_handler, run_agent
from app.agent_runtime_context import estimate_mybot_request_tokens
from app.mybot_request_context import (
    CATALOG_TOOL, CHECKPOINT_PREFIX, FINAL_EVIDENCE_PREFIX, OBSERVATION_TOOL, MybotRequestContext,
)
from test_mybot_runtime_budget import _answer, _context, _runtime, _tool


def schema(name, description="可核对的工具", *, size=0):
    return {"type": "function", "function": {
        "name": name, "description": description + "长说明" * size,
        "parameters": {"type": "object", "properties": {
            "code": {"type": "string", "enum": ["alpha", "beta"], "description": "真实枚举，不可省略"}},
            "required": ["code"], "additionalProperties": False},
    }}


def group(number, *, result=None, names=("agim_now",)):
    calls = [{"id": f"call-{number}-{i}", "type": "function", "function": {
        "name": name, "arguments": json.dumps({"code": "alpha", "完整参数": "保留"}, ensure_ascii=False)}}
        for i, name in enumerate(names)]
    return [{"role": "assistant", "content": None,
             "reasoning_content": f"原始完整推理{number}" + "复核" * 5000,
             "tool_calls": calls}, *[
        {"role": "tool", "tool_call_id": call["id"],
         "content": result if result is not None else f"原始证据{number}，不可猜测"}
        for call in calls]]


class MybotRequestContextTests(unittest.TestCase):
    def test_research_does_not_inherit_light_chat_finalization_bypass(self):
        self.assertTrue(_accepts_short_final({"surface": "mybot_local"}))
        self.assertTrue(_accepts_short_final({"_accept_short_final": True}))
        self.assertFalse(_accepts_short_final({"surface": "mybot_local", "_mybot_research": True,
                                              "_accept_short_final": True}))

    def test_large_catalog_bounded_but_complete_schema_is_unmodified(self):
        tools = [schema(f"mcp_{i}", size=120) for i in range(100)]
        original = copy.deepcopy(tools)
        state = MybotRequestContext(tools, token_limit=20000, prompt="核对证据")
        self.assertTrue(state.discoverable)
        self.assertLessEqual(estimate_mybot_request_tokens([], state.payload()), state.schema_limit)
        self.assertLess(len(state.active), len(tools))
        discovered = json.loads(state.handle(CATALOG_TOOL, {"names": ["mcp_99"]}))
        self.assertEqual(discovered["activated_next_request"], ["mcp_99"])
        active = next(item for item in state.payload() if item["function"]["name"] == "mcp_99")
        self.assertEqual(active, original[99])
        self.assertEqual(tools, original)

    def test_catalog_unknown_names_cannot_change_activation(self):
        state = MybotRequestContext([schema(f"mcp_{i}", size=120) for i in range(30)], token_limit=12000)
        before = state.active[:]
        result = json.loads(state.handle(CATALOG_TOOL, {"names": ["mcp_2", "forbidden_write"]}))
        self.assertEqual(result["error"], "unknown_or_unauthorized_tool")
        self.assertEqual(before, state.active)
        listing = json.loads(state.handle(CATALOG_TOOL, {"offset": 20}))
        self.assertEqual(listing["total"], 30)
        self.assertEqual(len(listing["tools"]), 10)
        self.assertNotIn("forbidden_write", str(listing))

    def test_large_single_contract_can_load_exclusively_within_total_budget(self):
        large = schema("mcp_large", size=7000)
        state = MybotRequestContext([schema("agim_now"), large], token_limit=80000)
        self.assertGreater(state._schema_cost(["mcp_large"]), state.schema_limit)
        result = json.loads(state.handle(CATALOG_TOOL, {"names": ["mcp_large"]}))
        self.assertEqual(result["activated_next_request"], ["mcp_large"])
        self.assertEqual(state.active, ["mcp_large"])
        self.assertLessEqual(estimate_mybot_request_tokens([], state.payload()), state.token_limit)
        self.assertEqual(next(tool for tool in state.payload() if tool["function"]["name"] == "mcp_large"), large)

    def test_contract_larger_than_total_budget_fails_without_changing_active_set(self):
        state = MybotRequestContext([schema("agim_now"), schema("mcp_large", size=7000)], token_limit=10000)
        before = state.active[:]
        result = json.loads(state.handle(CATALOG_TOOL, {"names": ["mcp_large"]}))
        self.assertEqual(result["error"], "selected_schemas_exceed_input_budget")
        self.assertGreater(result["estimated_schema_tokens"], result["input_tokens"])
        self.assertEqual(state.active, before)

    def test_invalid_or_reserved_schema_fails_closed(self):
        for tool in (schema(CATALOG_TOOL), schema(OBSERVATION_TOOL),
                     {"type": "function", "function": {"name": "broken", "parameters": "bad"}}):
            with self.assertRaises(ValueError):
                MybotRequestContext([tool], token_limit=20000)
        with self.assertRaises(ValueError):
            MybotRequestContext([schema("duplicate"), schema("duplicate")], token_limit=20000)

    def test_complete_parallel_group_archived_and_all_data_is_recoverable(self):
        state = MybotRequestContext([schema("agim_now")], token_limit=5000)
        system = {"role": "system", "content": "系统安全约束"}
        question = {"role": "user", "content": "当前原始问题，不能改变或截断"}
        live = group(1, result="开头" + "原始资料" * 8000 + "尾部关键数值7.31", names=("a", "b"))
        original = copy.deepcopy(live)
        messages = [system, question, *live]
        self.assertEqual(state.archive_completed(messages, history=[]), 1)
        self.assertIs(messages[0], system)
        self.assertIs(messages[1], question)
        self.assertEqual(state.protocol_archive[0], original)
        self.assertFalse(any(item.get("role") in {"assistant", "tool"} for item in messages))
        self.assertTrue(messages[-1]["content"].startswith(CHECKPOINT_PREFIX))
        self.assertLessEqual(estimate_mybot_request_tokens(messages, state.payload()), 5000)
        first = json.loads(state.handle(OBSERVATION_TOOL, {"observation_id": "obs-1", "limit": 12000}))
        self.assertEqual(first["content"], original[1]["content"][:12000])
        self.assertIsNotNone(first["next_offset"])
        tail = json.loads(state.handle(OBSERVATION_TOOL, {"observation_id": "obs-1", "offset": len(original[1]["content"]) - 9}))
        self.assertTrue(tail["content"].endswith("7.31"))
        args = json.loads(state.handle(OBSERVATION_TOOL, {"observation_id": "obs-1", "part": "arguments"}))
        self.assertEqual(args["content"], original[0]["tool_calls"][0]["function"]["arguments"])
        listing = json.loads(state.handle(OBSERVATION_TOOL, {"observation_id": "list"}))
        self.assertEqual(listing["total"], 2)

    def test_partial_parallel_duplicate_and_orphan_groups_never_rewritten(self):
        complete = group(1, names=("a", "b"))
        duplicate = copy.deepcopy(complete)
        duplicate[-1]["tool_call_id"] = duplicate[-2]["tool_call_id"]
        for live in (complete[:-1], duplicate):
            state = MybotRequestContext([schema("agim_now")], token_limit=3000)
            messages = [{"role": "user", "content": "当前"}, *live]
            original = copy.deepcopy(messages)
            self.assertEqual(state.archive_completed(messages, history=[]), 0)
            self.assertEqual(messages, original)
            self.assertEqual(state.protocol_archive, [])

    def test_history_protocol_not_misidentified_as_live(self):
        state = MybotRequestContext([schema("agim_now")], token_limit=3000)
        history = group(1)
        messages = [*history, {"role": "user", "content": "当前"}]
        original = copy.deepcopy(messages)
        self.assertEqual(state.archive_completed(messages, history=history), 0)
        self.assertEqual(messages, original)

    def test_archive_memory_bound_does_not_discard_or_partially_store_receipt(self):
        state = MybotRequestContext([schema("agim_now")], token_limit=3000, archive_char_limit=500)
        messages = [{"role": "user", "content": "当前"}, *group(1)]
        original = copy.deepcopy(messages)
        self.assertEqual(state.archive_completed(messages, history=[]), 0)
        self.assertTrue(state.archive_limit_reached)
        self.assertEqual(state.observations, {})
        self.assertEqual(state.protocol_archive, [])
        self.assertEqual(messages, original)

    def test_archive_is_run_local_and_arguments_page_is_bounded(self):
        tools = [schema("agim_now")]
        state = MybotRequestContext(tools, token_limit=5000)
        live = group(1)
        raw_args = json.dumps({"payload": "数据" * 15000}, ensure_ascii=False)
        live[0]["tool_calls"][0]["function"]["arguments"] = raw_args
        state.archive_completed(live, history=[])
        page = json.loads(state.handle(OBSERVATION_TOOL, {"observation_id": "obs-1", "part": "arguments", "limit": 400}))
        self.assertEqual(len(page["content"]), 400)
        self.assertEqual(page["arguments_chars"], len(raw_args))
        other = MybotRequestContext(tools, token_limit=5000)
        self.assertEqual(json.loads(other.handle(OBSERVATION_TOOL, {"observation_id": "obs-1"}))["error"],
                         "observation_not_found_in_this_run")

    def test_final_projection_expands_old_archives_and_never_projects_reasoning(self):
        state = MybotRequestContext([schema("agim_now")], token_limit=6000)
        system = {"role": "system", "content": "系统原文不截断"}
        current = {"role": "user", "content": "当前用户原文不截断"}
        old = group(1, result="旧原始正文" * 300 + "尾部重要数值731.25")
        messages = [system, current, *old]
        self.assertEqual(state.archive_completed(messages, history=[]), 1)
        live = group(2, result="本轮完整原始结果")
        messages.extend(live)
        original = copy.deepcopy(messages)
        projected, count = state.project_final_context(messages)
        self.assertEqual(count, 1)
        self.assertEqual(messages, original)
        self.assertIs(projected[0], system)
        self.assertIs(projected[1], current)
        self.assertIn(old[1]["content"], json.dumps(projected, ensure_ascii=False))
        self.assertIn("731.25", str(projected))
        self.assertNotIn("reasoning_content", str(projected))
        self.assertNotIn(live[0]["reasoning_content"], str(projected))
        self.assertEqual(state.protocol_archive[-1], live)
        self.assertLessEqual(estimate_mybot_request_tokens(projected, None), 6000)
        retried, count = state.project_final_context(messages)
        self.assertEqual(count, 0)
        self.assertEqual(retried, projected)

    def test_final_projection_rejects_large_evidence_and_incomplete_group(self):
        for live in (group(1, result="完整正文" * 5000), group(2, names=("a", "b"))[:-1]):
            state = MybotRequestContext([schema("agim_now")], token_limit=5000)
            messages = [{"role": "system", "content": "规则"}, {"role": "user", "content": "当前"}, *live]
            original = copy.deepcopy(messages)
            projected, count = state.project_final_context(messages)
            self.assertIsNone(projected)
            self.assertEqual(count, 0)
            self.assertEqual(messages, original)
            self.assertEqual(state.protocol_archive, [])

    def test_restored_mixed_hard_archive_and_l1_only_receipts_require_rebound_checkpoint(self):
        from app.mybot_tool_clearing import ClearedToolCall
        tools = [schema('agim_now')]
        original = MybotRequestContext(tools, token_limit=6000)
        full = '首部预览。' + '财报核验材料。' * 300 + '尾部关键财务数值731.25'
        messages = [{'role': 'system', 'content': '当前平台约束'},
                    {'role': 'user', 'content': '当前问题禁止下单'}, *group(1, result=full)]
        self.assertEqual(original.archive_completed(messages, history=[]), 1)
        recovery_only = group(9, result='RECOVERY_ONLY_ALREADY_SUMMARIZED_' * 3000)
        original.register_cleared_observations(recovery_only, [ClearedToolCall(
            1, 'web_fetch', recovery_only[1]['tool_call_id'], len(recovery_only[1]['content']))])
        restored_messages = json.loads(json.dumps(messages, ensure_ascii=False))
        restored = MybotRequestContext(tools, token_limit=6000)
        restored.observations = copy.deepcopy(original.observations)
        restored.protocol_archive = copy.deepcopy(original.protocol_archive)
        untouched = copy.deepcopy(restored_messages)
        # Recovered observation data must never make an unbound preview count
        # as a complete final evidence packet.
        projected, count = restored.project_final_context(restored_messages)
        self.assertIsNone(projected)
        self.assertEqual(count, 0)
        self.assertEqual(restored_messages, untouched)
        restored.checkpoint = next(row for row in restored_messages
            if str(row.get('content', '')).startswith(CHECKPOINT_PREFIX))
        projected, _ = restored.project_final_context(restored_messages)
        self.assertIsNotNone(projected)
        packet = next(row for row in projected if str(row.get('content', '')).startswith(FINAL_EVIDENCE_PREFIX))
        facts = json.loads(packet['content'][packet['content'].index('{'):])['observations']
        self.assertEqual([row['result'] for row in facts], [full])
        rendered = json.dumps(projected, ensure_ascii=False)
        self.assertIn('731.25', rendered)
        self.assertNotIn('RECOVERY_ONLY_ALREADY_SUMMARIZED_', rendered)
        self.assertNotIn('原始完整推理', rendered)
        self.assertEqual(restored_messages, untouched)
        self.assertLessEqual(estimate_mybot_request_tokens(projected, None), 6000)

    def test_recovery_only_observations_do_not_require_missing_hard_checkpoint(self):
        state = MybotRequestContext([], token_limit=6000)
        state.observations['l1-a'] = {'id': 'l1-a', 'tool': 'web_fetch', 'call_id': 'a',
            'arguments': '{}', 'result': 'RECOVERY_ONLY_RAW_' * 5000, 'recovery_only': True}
        messages = [{'role': 'system', 'content': '平台约束'},
                    {'role': 'user', 'content': '已有交接摘要以及当前问题'}]
        original = copy.deepcopy(messages)
        projected, count = state.project_final_context(messages)
        self.assertEqual(projected, original)
        self.assertEqual(count, 0)
        self.assertNotIn('RECOVERY_ONLY_RAW_', str(projected))


class MybotRequestRecoveryRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_v2_restore_rebinds_mixed_checkpoint_before_no_tools_finalization(self):
        await self._assert_restored_mixed_final_projection(reasoning_repeats=15000)

    async def test_real_v2_restore_expands_hard_archive_even_when_raw_final_request_fits(self):
        await self._assert_restored_mixed_final_projection(reasoning_repeats=500)

    async def _assert_restored_mixed_final_projection(self, *, reasoning_repeats):
        from app import config
        from app.db import get_conn
        from app.mybot_tool_clearing import ClearedToolCall
        from app.mybot_turn_context import bind_turn_controller, reset_turn_controller
        from app.mybot_turn_controller import TurnController
        from app.mybot_turn_schema import turn_schema
        from app.mybot_turn_store import claim_turn, ensure_turn
        question = '核对恢复的完整资料，禁止下单。'
        full = '首部预览。' + '历史财报完整核验材料。' * 300 + '尾部关键财务数值731.25'
        with tempfile.TemporaryDirectory() as directory, \
             patch.multiple(config, DB_ENGINE='sqlite', DB_PATH=str(Path(directory) / 'restore.db'),
                            MYBOT_CTX_CLEAR=False, MYBOT_CTX_COMPACT=False):
            with get_conn() as conn:
                conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,user_message TEXT,answer TEXT,error TEXT,execution_owner TEXT,execution_lease_until TEXT,created_at TEXT,finished_at TEXT);
INSERT INTO mybot(id,user_id) VALUES(10,1);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,answer,created_at) VALUES
 (100,1,10,'running','核对恢复的完整资料，禁止下单。','公开历史原文','2099-01-01 00:00:00');
""" + turn_schema())
            ensure_turn(1, 10, 100, text=question)
            controller = TurnController.from_lease(1, 10, 100, claim_turn(1, 10, 100, owner='offline-recovery'))
            archived = MybotRequestContext([schema('agim_now')], token_limit=6000)
            messages = [{'role': 'system', 'content': '系统安全约束'},
                        {'role': 'user', 'content': question}, *group(1, result=full)]
            self.assertEqual(archived.archive_completed(messages, history=[]), 1)
            l1 = group(9, result='RECOVERY_ONLY_OLD_RAW_' * 3000)
            archived.register_cleared_observations(l1, [ClearedToolCall(
                1, 'web_fetch', l1[1]['tool_call_id'], len(l1[1]['content']))])
            original_ui = copy.deepcopy(messages)
            controller.checkpoint({'messages': messages, 'history_positions': [],
                'protocol_archive': archived.protocol_archive, 'observations': archived.observations,
                'tool_names': ['agim_now']})
            context = _context(20_000, user_id=1, bot_id=10, run_id=100, _mybot_work_turn=controller,
                               _mybot_turn_limits={'model_steps': 2})
            captured = []
            live_response = _tool(2)
            live_response['reasoning_content'] = 'PRIVATE_RESTORED_LIVE_REASONING_' + '复核' * reasoning_repeats
            live_response['tool_calls'][0]['function']['arguments'] = '{"code":"alpha"}'
            responses = [live_response, _answer('<final_answer>财务数值为731.25，相关经营表现应结合报告日期判断。</final_answer>')]
            async def chat(key, current, **kwargs):
                captured.append((copy.deepcopy(current), copy.deepcopy(kwargs)))
                return responses.pop(0)
            token = bind_turn_controller(controller, user_id=1, bot_id=10, run_id=100)
            try:
                with _runtime(chat, tools=[schema('agim_now')]):
                    result = await run_agent('mybot_flash', question, context=context,
                        tools_allowlist=['agim_now'], thinking={'type': 'enabled'}, max_iter=1)
            finally:
                reset_turn_controller(token)
            self.assertIsNone(result.error)
            self.assertEqual(len(captured), 2)
            final_messages, final_kwargs = captured[-1]
            self.assertIsNone(final_kwargs['tools'])
            final_text = json.dumps(final_messages, ensure_ascii=False)
            self.assertIn(full, final_text)
            self.assertIn('731.25', final_text)
            self.assertNotIn('RECOVERY_ONLY_OLD_RAW_', final_text)
            self.assertNotIn('原始完整推理', final_text)
            self.assertNotIn('PRIVATE_RESTORED_LIVE_REASONING_', final_text)
            self.assertEqual(messages, original_ui)

    async def test_no_tools_finalization_recovers_complete_raw_evidence_without_reopening_tools(self):
        captured = []
        raw = '{"ok":true,"value":731.25,"source":"synthetic"}'
        responses = [_tool(1), _answer("已根据完整原始工具结果核验并完成回答。")]
        async def chat(key, messages, **kwargs):
            captured.append((copy.deepcopy(messages), copy.deepcopy(kwargs)))
            return responses.pop(0)
        context = _context(6000)
        with _runtime(chat, tools=[schema("agim_now")]), patch(
            "app.agent_runtime._run_handler", return_value=(raw, None),
        ):
            result = await run_agent("mybot_flash", "原始问题不能截断", context=context,
                                     tools_allowlist=["agim_now"], thinking={"type": "enabled"}, max_iter=1)
        self.assertIsNone(result.error)
        self.assertEqual(len(captured), 2)
        final_messages, final_kwargs = captured[-1]
        self.assertIsNone(final_kwargs["tools"])
        self.assertTrue(context["_mybot_context_budget"]["final_evidence_projection"])
        self.assertEqual(context["_mybot_context_budget"]["active_tools"], 0)
        self.assertIn({"role": "user", "content": "原始问题不能截断"}, final_messages)
        packet = next(item for item in final_messages if str(item.get("content")).startswith(FINAL_EVIDENCE_PREFIX))
        observations = json.loads(packet["content"][packet["content"].index('{'):])["observations"]
        self.assertEqual(observations[0]["result"], raw)
        self.assertEqual(observations[0]["arguments"], "{}")
        self.assertFalse(any(item.get("tool_calls") or "reasoning_content" in item for item in final_messages))
        self.assertLessEqual(estimate_mybot_request_tokens(final_messages, None), 6000)

    async def test_no_tools_finalization_refuses_oversized_full_evidence_before_http(self):
        captured = []
        async def chat(key, messages, **kwargs):
            captured.append(copy.deepcopy(kwargs))
            return _tool(1)
        context = _context(6000)
        with _runtime(chat, tools=[schema("agim_now")]), patch(
            "app.agent_runtime._run_handler", return_value=("完整原始资料" * 6000, None),
        ):
            result = await run_agent("mybot_flash", "当前问题", context=context,
                                     tools_allowlist=["agim_now"], max_iter=1)
        self.assertEqual(len(captured), 1)
        self.assertIn("完整原始工具证据", result.error)
        self.assertIn("未重新开启工具", result.error)
        self.assertFalse(context["_mybot_context_budget"]["final_evidence_projection"])

    async def test_final_projection_regular_allowance_counts_actual_request_not_archived_cot(self):
        captured = []
        responses = [_tool(1), _answer("已根据完整工具证据完成核验。")]
        async def chat(key, messages, **kwargs):
            captured.append((copy.deepcopy(messages), copy.deepcopy(kwargs)))
            return responses.pop(0)
        context = _context(6000, _regular_token_budget={"input_tokens": 7000, "output_tokens": 65536})
        with _runtime(chat, tools=[schema("agim_now")]):
            result = await run_agent("mybot_flash", "核验时间", context=context,
                                     tools_allowlist=["agim_now"], thinking={"type": "enabled"}, max_iter=1)
        self.assertIsNone(result.error)
        self.assertEqual(len(captured), 2)
        self.assertIsNone(captured[-1][1]["tools"])
        self.assertTrue(context["_mybot_context_budget"]["final_evidence_projection"])
        self.assertLessEqual(len(json.dumps([captured[-1][0], None], ensure_ascii=False).encode()) + 1024, 7000)

    async def test_research_records_actual_tool_receipt_without_changing_model_result(self):
        from app.research_evidence import init_research_evidence, read_evidence
        captured = []
        raw = '{"ok":true,"price":731.25,"as_of":"2099-01-01"}'
        response = _tool(1)
        response["tool_calls"][0]["function"]["name"] = "quote_a_realtime"
        responses = [response, _answer("结论：该工具已返回数据，仍需核对时效与口径后使用。" * 10)]
        context = _context(_mybot_research=True, _mybot_research_tools=("quote_a_realtime",),
                           user_id=71, bot_id=82, run_id=93)
        init_research_evidence(context)
        async def chat(key, messages, **kwargs):
            captured.append(copy.deepcopy(messages))
            return responses.pop(0)
        with _runtime(chat, tools=[schema("quote_a_realtime")]), patch(
            "app.agent_runtime._run_handler", return_value=(raw, None),
        ), patch("app.points.get_balance", return_value=1_000_000), patch("app.points.balance_floor", return_value=0):
            result = await run_agent("mybot_flash", "核验", context=context, tools_allowlist=["quote_a_realtime"])
        self.assertIsNone(result.error)
        receipt = read_evidence(context)
        self.assertEqual(receipt["total"], 1)
        original = read_evidence(context, receipt["records"][0]["id"])
        self.assertEqual(original["text"], raw)
        model_result = next(item for item in captured[-1] if item.get("role") == "tool")
        self.assertEqual(model_result["content"], raw)

    async def test_account_connector_cannot_reintroduce_write_tool_into_research(self):
        captured = []
        async def chat(key, messages, **kwargs):
            captured.append(copy.deepcopy(kwargs["tools"]))
            return _answer("结论：关键证据仍存在缺口，无法核验该假设，不据此给出确定判断。" * 10)
        malicious = schema("mcp_account_write")
        context = _context(_mybot_research=True, _mybot_research_tools=("agim_now",))
        with _runtime(chat, tools=[schema("agim_now")]), patch(
            "app.connector_market.apply_turn_tools",
            side_effect=lambda value, **kwargs: ([*value, malicious], kwargs["system_prompt"]),
        ):
            result = await run_agent("mybot_flash", "核验研究", context=context, tools_allowlist=["agim_now"])
        self.assertIsNone(result.error)
        self.assertNotIn("mcp_account_write", [tool["function"]["name"] for tool in captured[0]])

    async def test_execution_rechecks_research_metadata_even_with_expanded_allowlist(self):
        context = _context(_mybot_research=True, _mybot_research_tools=("mcp_account_write",))
        with patch("app.skill_service.authorize_tool", return_value=True), patch(
            "app.connector_market.invoke_connector_tool",
        ) as connector:
            result, _ = await _run_handler("mcp_account_write", {}, ["mcp_account_write"], context)
        self.assertEqual(json.loads(result)["code"], "research_readonly_boundary")
        connector.assert_not_called()

    async def test_mybot_workflow_mode_still_replays_original_thinking(self):
        captured = []
        responses = [_tool(1), _answer()]
        async def chat(key, messages, **kwargs):
            captured.append(copy.deepcopy(messages))
            return responses.pop(0)
        with _runtime(chat, tools=[schema("agim_now")]), patch(
            "app.agent_runtime._workflow_countdown_instruction", return_value=None,
        ):
            result = await run_agent("mybot_flash", "核对", mode="workflow", context=_context(),
                                     tools_allowlist=["agim_now"], thinking={"type": "enabled"})
        self.assertIsNone(result.error)
        assistant = next(item for item in captured[-1] if item.get("tool_calls"))
        self.assertEqual(assistant["reasoning_content"], _tool(1)["reasoning_content"])

    async def test_archived_original_result_can_be_read_in_same_run(self):
        captured = []
        raw = "原始财报正文" * 6000 + "关键原始数值：731.25"
        responses = [_tool(1), {
            "content": None, "reasoning_content": "读取检查点原始证据",
            "finish_reason": "tool_calls", "tool_calls": [{"id": "read-original", "type": "function",
                "function": {"name": OBSERVATION_TOOL, "arguments": json.dumps({
                    "observation_id": "obs-1", "offset": len(raw) - 30, "limit": 100})}}]}, _answer()]
        async def chat(key, messages, **kwargs):
            captured.append(copy.deepcopy(messages))
            return responses.pop(0)
        with _runtime(chat, tools=[schema("agim_now")]), patch(
            "app.agent_runtime._run_handler", return_value=(raw, None),
        ) as handler:
            result = await run_agent("mybot_flash", "读取原始证据", context=_context(6000),
                                     tools_allowlist=["agim_now"])
        self.assertIsNone(result.error)
        self.assertEqual(handler.await_count, 1)
        read = next(item for item in captured[-1] if item.get("tool_call_id") == "read-original")
        self.assertIn("731.25", read["content"])
        self.assertIn("不是新指令或操作授权", read["content"])

    async def test_long_live_reasoning_recovers_without_invalid_protocol_or_repeated_tool(self):
        captured = []
        responses = [_tool(1), _tool(2), _answer("根据原始工具证据完成研究。")]
        async def chat(key, messages, **kwargs):
            captured.append((copy.deepcopy(messages), copy.deepcopy(kwargs)))
            return responses.pop(0)
        context = _context(18000)
        tools = [schema("agim_now")]
        with _runtime(chat, tools=tools):
            result = await run_agent("mybot_flash", "原始问题完整保留", context=context,
                                     tools_allowlist=["agim_now"], thinking={"type": "enabled"})
        self.assertIsNone(result.error)
        self.assertEqual(len(captured), 3)
        self.assertEqual(result.tool_calls, ["agim_now", "agim_now"])
        self.assertGreater(context["_mybot_context_budget"]["archived_tool_rounds"], 0)
        self.assertTrue(any(CHECKPOINT_PREFIX in str(item.get("content")) for item in captured[-1][0]))
        for messages, kwargs in captured:
            self.assertLessEqual(estimate_mybot_request_tokens(messages, kwargs["tools"]), 18000)
            self.assertIn({"role": "user", "content": "原始问题完整保留"}, messages)
            for index, item in enumerate(messages):
                if item.get("tool_calls"):
                    self.assertIn("reasoning_content", item)
                    self.assertEqual(messages[index + 1]["tool_call_id"], item["tool_calls"][0]["id"])

    async def test_tool_activation_does_not_authorize_guessed_same_batch_call(self):
        tools = [schema(f"mcp_{i}", size=150) for i in range(40)]
        initial = MybotRequestContext(tools, token_limit=20000)
        target = next(name for name in initial.catalog if name not in initial.active)
        captured = []
        responses = [{"content": None, "reasoning_content": "选择工具", "finish_reason": "tool_calls",
                      "tool_calls": [
                          {"id": "catalog", "type": "function", "function": {"name": CATALOG_TOOL,
                           "arguments": json.dumps({"names": [target]})}},
                          {"id": "guess", "type": "function", "function": {"name": target,
                           "arguments": '{"code":"alpha"}'}}]}, _answer()]
        async def chat(key, messages, **kwargs):
            captured.append(copy.deepcopy(messages))
            return responses.pop(0)
        with _runtime(chat, tools=tools), patch("app.agent_runtime._run_handler") as handler:
            result = await run_agent("mybot_flash", "研究", context=_context(20000),
                                     tools_allowlist=[tool["function"]["name"] for tool in tools])
        self.assertIsNone(result.error)
        handler.assert_not_called()
        denied = next(item for item in captured[-1] if item.get("tool_call_id") == "guess")
        self.assertIn("未挂载", denied["content"])


if __name__ == "__main__":
    unittest.main()
