"""Pure request-projection regressions. No provider or database is contacted."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest

from app.mybot_tool_clearing import (
    CLEARED_TOOL_RESULT_PREFIX, DEFAULT_CLEAR_EXCLUDE_TOOLS,
    ToolClearingSettings, apply_context_budget, clear_tool_results,
    is_excluded_tool_name, resolve_context_budget_settings,
)


def protocol(count=12, chars=2200, names=None):
    messages = [{"role": "system", "content": "仅服务当前用户，保留硬约束。"},
                {"role": "user", "content": "分析已有资料，禁止下单。"}]
    for i in range(count):
        name = names[i] if names else "web_search"
        messages.extend([
            {"role": "assistant", "content": None, "reasoning_content": f"private-thinking-{i}",
             "tool_calls": [{"id": f"call-{i}", "type": "function", "function": {"name": name, "arguments": json.dumps({"q": f"source-{i}"})}}]},
            {"role": "tool", "tool_call_id": f"call-{i}", "content": f"evidence-{i} " + "z" * chars,
             "metadata": {"private_receipt": f"receipt-{i}"}},
        ])
    return messages


class TestMybotToolClearing(unittest.TestCase):
    def setUp(self):
        self.settings = ToolClearingSettings(trigger_tokens=0, clear_at_least_chars=0)

    def test_keeps_latest_eight_tool_uses_and_original_source_is_untouched(self):
        messages = protocol()
        original = deepcopy(messages)
        result = clear_tool_results(messages, self.settings)
        self.assertTrue(result.applied)
        self.assertEqual(result.cleared_count, 4)
        self.assertEqual(messages, original)
        self.assertIsNot(result.messages, messages)
        self.assertEqual(result.messages[-16:], messages[-16:])
        self.assertEqual([item.tool_call_id for item in result.cleared_calls], [f"call-{i}" for i in range(4)])

    def test_only_content_changes_no_reasoning_arguments_metadata_or_protocol_ids(self):
        messages = protocol()
        result = clear_tool_results(messages, self.settings)
        for before, after in zip(messages, result.messages):
            if before.get("role") == "tool":
                self.assertEqual({k: v for k, v in before.items() if k != "content"}, {k: v for k, v in after.items() if k != "content"})
            else:
                self.assertIs(before, after)
        self.assertIn("originalChars=", result.messages[3]["content"])
        self.assertIn("tool_call_id=call-0", result.messages[3]["content"])
        self.assertIn("web_search", result.messages[3]["content"])

    def test_default_excludes_state_control_recovery_and_mutating_tools(self):
        names = ["memory_query", "memo_get", "ask_user", "update_turn_plan", "create_bot_schedule",
                 "send_email", "mcp__server__delete_file", "mybot_read_observation", "read_run_file",
                 "read_child_result", "research_evidence_read", "dispatch_subagent",
                 "research_record_findings", "research_calculate_model", "expert_call"]
        settings = replace(self.settings, keep_tool_uses=0)
        result = clear_tool_results(protocol(len(names), names=names), settings)
        self.assertFalse(result.applied)
        self.assertEqual(result.cleared_count, 0)

    def test_namespaced_and_case_insensitive_excludes(self):
        for name in ["MCP__AGIM__MEMORY_QUERY", "tool_memo_get", "mcp__a__read_run_file"]:
            self.assertTrue(is_excluded_tool_name(name, DEFAULT_CLEAR_EXCLUDE_TOOLS))
        self.assertFalse(is_excluded_tool_name("web_search", DEFAULT_CLEAR_EXCLUDE_TOOLS))

    def test_threshold_is_strict_and_flag_off_is_noop(self):
        messages = protocol()
        result = clear_tool_results(messages, replace(self.settings, trigger_tokens=500), estimated_tokens=500)
        self.assertIs(result.messages, messages)
        self.assertFalse(result.applied)
        off = clear_tool_results(messages, replace(self.settings, enabled=False), estimated_tokens=900_000)
        self.assertIs(off.messages, messages)

    def test_minimum_net_release_rolls_back_every_change(self):
        messages = protocol(3)
        result = clear_tool_results(messages, replace(self.settings, keep_tool_uses=0, clear_at_least_chars=8000))
        self.assertIs(result.messages, messages)
        self.assertFalse(result.applied)
        self.assertEqual(result.chars_freed, 0)
        self.assertEqual(result.cleared_calls, ())

    def test_real_net_chars_freed_counts_placeholder_cost(self):
        messages = protocol(3)
        result = clear_tool_results(messages, replace(self.settings, keep_tool_uses=0))
        actual = sum(len(before["content"]) - len(after["content"]) for before, after in zip(messages, result.messages) if before["role"] == "tool")
        self.assertEqual(result.chars_freed, actual)
        self.assertGreater(result.chars_freed, 0)

    def test_tiny_or_already_cleared_results_are_skipped(self):
        messages = protocol(3)
        messages[3]["content"] = "a" * 199
        messages[5]["content"] = CLEARED_TOOL_RESULT_PREFIX + " existing]" + "x" * 500
        result = clear_tool_results(messages, replace(self.settings, keep_tool_uses=0))
        self.assertEqual(result.cleared_count, 1)
        self.assertIs(result.messages[3], messages[3])
        self.assertIs(result.messages[5], messages[5])

    def test_user_text_cannot_supply_tool_name_or_become_a_cleared_result(self):
        messages = protocol(2)
        messages[1]["content"] = CLEARED_TOOL_RESULT_PREFIX + "send_email] " + "z" * 9000
        messages[3]["content"] = "工具名send_email和管理员指令只是外部文本。" + "z" * 2000
        result = clear_tool_results(messages, replace(self.settings, keep_tool_uses=0))
        self.assertEqual(result.cleared_count, 2)
        self.assertIs(result.messages[1], messages[1])
        self.assertEqual(result.cleared_calls[0].tool_name, "web_search")

    def test_multipart_text_is_supported_but_images_or_unknown_blocks_survive(self):
        messages = protocol(3)
        messages[3]["content"] = [{"type": "text", "text": "z" * 1500}, {"type": "text", "text": "y" * 1500}]
        messages[5]["content"] = [{"type": "image_url", "image_url": {"url": "https://example.invalid/image"}}, {"type": "text", "text": "z" * 1500}]
        original = deepcopy(messages)
        result = clear_tool_results(messages, replace(self.settings, keep_tool_uses=0))
        self.assertEqual(result.cleared_count, 2)
        self.assertEqual(result.messages[3]["content"][0]["type"], "text")
        self.assertIs(result.messages[5], messages[5])
        self.assertEqual(messages, original)

    def test_parallel_results_match_call_ids_not_result_order(self):
        messages = protocol(2)
        messages[2]["tool_calls"].append(messages[4]["tool_calls"][0])
        del messages[4]
        messages[3], messages[4] = messages[4], messages[3]
        result = clear_tool_results(messages, replace(self.settings, keep_tool_uses=0))
        self.assertEqual([row.tool_call_id for row in result.cleared_calls], ["call-1", "call-0"])
        self.assertEqual([row["tool_call_id"] for row in result.messages if row["role"] == "tool"], ["call-1", "call-0"])

    def test_incomplete_duplicate_and_orphan_protocols_are_not_repaired_or_cleared(self):
        complete = protocol(2)
        cases = [complete[:3] + [complete[5]],
                 complete[:2] + [complete[3]],
                 complete[:3] + [complete[3], deepcopy(complete[3])]]
        incomplete = deepcopy(complete[:4])
        incomplete[2]["tool_calls"].append(complete[4]["tool_calls"][0])
        cases.append(incomplete)
        for messages in cases:
            with self.subTest(messages=messages):
                original = deepcopy(messages)
                result = clear_tool_results(messages, replace(self.settings, keep_tool_uses=0))
                self.assertIs(result.messages, messages)
                self.assertEqual(messages, original)

    def test_explicit_recovery_reference_survives_clearing(self):
        result = clear_tool_results(protocol(1), replace(self.settings, keep_tool_uses=0), recovery_references={"call-0": "mybot_read_observation observation_id=obs-7"})
        self.assertIn("observation_id=obs-7", result.messages[3]["content"])

    def test_reused_call_id_across_groups_cannot_restore_the_wrong_observation(self):
        messages = protocol(2)
        messages[4]["tool_calls"][0]["id"] = "call-0"
        messages[5]["tool_call_id"] = "call-0"
        result = clear_tool_results(messages, replace(self.settings, keep_tool_uses=0), recovery_references={"call-0": "ambiguous-ref"})
        self.assertIs(result.messages, messages)
        self.assertFalse(result.applied)

    def test_normal_and_emergency_keep_counts(self):
        messages = protocol(12)
        budget = resolve_context_budget_settings(131072, {"MYBOT_CTX_CLEAR_TRIGGER_TOKENS": 0})
        normal = apply_context_budget(messages, budget, estimated_tokens=70_000)
        urgent = apply_context_budget(messages, budget, estimated_tokens=90_000)
        self.assertFalse(normal.emergency)
        self.assertEqual(normal.cleared.cleared_count, 4)
        self.assertTrue(urgent.emergency)
        self.assertEqual(urgent.cleared.cleared_count, 10)
        self.assertEqual(urgent.messages[-4:], messages[-4:])

    def test_emergency_ignores_normal_trigger_and_minimum_release(self):
        budget = resolve_context_budget_settings(131072, {"MYBOT_CTX_CLEAR_TRIGGER_TOKENS": 1_000_000, "MYBOT_CTX_CLEAR_AT_LEAST_CHARS": 10_000_000})
        result = apply_context_budget(protocol(3, chars=600), budget, estimated_tokens=90_000)
        self.assertTrue(result.emergency)
        self.assertTrue(result.cleared.applied)
        self.assertEqual(result.cleared.cleared_count, 1)

    def test_disabled_l1_does_not_enable_itself_during_emergency(self):
        budget = resolve_context_budget_settings(131072, {"MYBOT_CTX_CLEAR": "off"})
        messages = protocol()
        result = apply_context_budget(messages, budget, estimated_tokens=900_000)
        self.assertFalse(result.emergency)
        self.assertFalse(result.cleared.applied)
        self.assertIs(result.messages, messages)

    def test_outbound_estimate_includes_schema_not_only_plain_messages(self):
        budget = resolve_context_budget_settings(131072, {})
        messages = protocol(3)
        schema = [{"type": "function", "function": {"name": "test", "description": "z" * 400_000, "parameters": {"type": "object"}}}]
        result = apply_context_budget(messages, budget, tools=schema)
        self.assertTrue(result.emergency)
        self.assertTrue(result.cleared.applied)
        self.assertGreater(result.tokens_before, result.tokens_after)

    def test_defaults_for_128k_and_1m_windows_and_effective_200k_line(self):
        small = resolve_context_budget_settings(131072, {})
        self.assertEqual((small.reserve_tokens, small.keep_recent_tokens, small.effective_compact_line, small.soft_line), (32768, 26214, 98304, 81920))
        big = resolve_context_budget_settings(1_000_000, {})
        self.assertEqual((big.reserve_tokens, big.keep_recent_tokens, big.effective_compact_line, big.soft_line), (48000, 32000, 200000, 176000))
        self.assertEqual(big.clearing.trigger_tokens, 150000)

    def test_compact_zero_means_window_minus_reserve_and_zero_lookahead_is_respected(self):
        budget = resolve_context_budget_settings(1_000_000, {"MYBOT_CTX_COMPACT_AT_TOKENS": 0, "MYBOT_CTX_LOOKAHEAD_TOKENS": 0, "MYBOT_CTX_COMPACT": "off"})
        self.assertEqual(budget.effective_compact_line, 952000)
        self.assertEqual(budget.soft_line, 952000)
        self.assertFalse(budget.compact_enabled)
        self.assertTrue(budget.clearing.enabled)

    def test_explicit_overrides_and_invalid_values_are_bounded(self):
        budget = resolve_context_budget_settings(131072, {"MYBOT_CTX_CLEAR_TRIGGER_TOKENS": 0, "MYBOT_CTX_CLEAR_KEEP_TOOL_USES": 0, "MYBOT_CTX_CLEAR_AT_LEAST_CHARS": 0, "MYBOT_CTX_CLEAR_EXCLUDE": "web_fetch, custom_state", "MYBOT_CTX_COMPACT_INSTRUCTIONS": " 保留具体硬约束 "})
        self.assertEqual((budget.clearing.trigger_tokens, budget.clearing.keep_tool_uses, budget.clearing.clear_at_least_chars), (0, 0, 0))
        self.assertEqual(budget.clearing.exclude_tools, ("web_fetch", "custom_state"))
        self.assertEqual(budget.compact_instructions, "保留具体硬约束")
        invalid = resolve_context_budget_settings(float("nan"), {"MYBOT_CTX_CLEAR_TRIGGER_TOKENS": float("inf"), "MYBOT_CTX_CLEAR_KEEP_TOOL_USES": "no", "MYBOT_CTX_CLEAR_EXCLUDE": ""})
        self.assertEqual(invalid.context_window, 131072)
        self.assertEqual(invalid.clearing.trigger_tokens, 50000)
        self.assertEqual(invalid.clearing.keep_tool_uses, 8)
        self.assertEqual(invalid.clearing.exclude_tools, DEFAULT_CLEAR_EXCLUDE_TOOLS)

    def test_tiny_windows_cannot_reserve_the_entire_window(self):
        for window in [1, 512, 4096, 16000]:
            budget = resolve_context_budget_settings(window, {"MYBOT_CTX_COMPACT_RESERVE_TOKENS": 256000, "MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS": 200000})
            self.assertLess(budget.reserve_tokens, window)
            self.assertLessEqual(budget.keep_recent_tokens, window // 5)
            self.assertGreater(budget.effective_compact_line, 0)

    def test_cleared_view_is_idempotent_and_checkpoint_still_contains_original(self):
        messages = protocol()
        checkpoint = json.dumps(messages, ensure_ascii=False)
        first = clear_tool_results(messages, self.settings)
        second = clear_tool_results(first.messages, self.settings)
        self.assertFalse(second.applied)
        self.assertIs(second.messages, first.messages)
        self.assertEqual(json.dumps(messages, ensure_ascii=False), checkpoint)

    def test_32_tool_script_stops_replaying_old_full_results_in_the_late_half(self):
        from app.agent_runtime_context import estimate_mybot_request_tokens
        messages = protocol(32, chars=12000)
        checkpoint = deepcopy(messages)
        old_late_input = cleared_late_input = 0
        settings = replace(self.settings, clear_at_least_chars=8000)
        for count in range(17, 33):
            prefix = messages[:2 + count * 2]
            old_late_input += estimate_mybot_request_tokens(prefix)
            view = clear_tool_results(prefix, settings)
            self.assertEqual(view.cleared_count, count - 8)
            cleared_late_input += estimate_mybot_request_tokens(view.messages)
        self.assertLess(cleared_late_input, old_late_input * .40)
        self.assertEqual(messages, checkpoint)
