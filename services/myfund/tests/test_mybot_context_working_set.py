"""Realistic replay of old history/pages; no model, database or network I/O."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest

from app.agent_runtime_context import estimate_mybot_request_tokens, is_mybot_history_evidence, mybot_history_evidence
from app.mybot_request_context import MybotRequestContext, OBSERVATION_TOOL
from app.mybot_tool_clearing import DEFAULT_CLEAR_EXCLUDE_TOOLS, apply_context_budget, resolve_context_budget_settings


def schema(name):
    return {"type": "function", "function": {"name": name, "description": "synthetic",
        "parameters": {"type": "object", "properties": {}}}}


def protocol(name="read_run_file", count=12, *, repeated=False):
    rows = [{"role": "system", "content": "不可变平台规则"}, {"role": "user", "content": "原始当前问题"}]
    for i in range(count):
        rows.extend([
            {"role": "assistant", "content": None, "reasoning_content": "完整活动推理" + str(i),
             "tool_calls": [{"id": f"c{i}", "type": "function", "function": {
                 "name": name, "arguments": json.dumps({"path": "report.md", "offset": 0 if repeated else i * 4000})}}]},
            {"role": "tool", "tool_call_id": f"c{i}",
             "content": json.dumps({"status": "succeeded", "text": ("同一页" if repeated else f"第{i}页") + "财报证据数值123。" * 500}, ensure_ascii=False)}])
    return rows


class ContextWorkingSetTests(unittest.TestCase):
    def test_explicit_full_default_exclusion_list_is_still_an_operator_override(self):
        state, messages = self.reader(), protocol()
        budget = resolve_context_budget_settings(131072, {
            "MYBOT_CTX_CLEAR_EXCLUDE": ",".join(DEFAULT_CLEAR_EXCLUDE_TOOLS),
            "MYBOT_CTX_CLEAR_TRIGGER_TOKENS": 0, "MYBOT_CTX_CLEAR_KEEP_TOOL_USES": 0,
            "MYBOT_CTX_CLEAR_AT_LEAST_CHARS": 0})
        result = state.project_l1(messages, budget, tools=state.payload())
        self.assertFalse(result.cleared.applied)
        self.assertFalse(state.observations)

    def test_zero_history_quota_explicitly_disables_projection_without_allocating_an_archive(self):
        state = self.reader()
        history = [mybot_history_evidence("old " * 10000)]
        messages = [*history, {"role": "user", "content": "current"}]
        result, stats = state.project_history(messages, history=history, budget=self.budget(history_tokens=0))
        self.assertIs(result, messages)
        self.assertEqual(stats["reason"], "disabled")
        self.assertFalse(state.observations)

    def budget(self, **kwargs):
        budget = resolve_context_budget_settings(131072, {})
        return replace(budget, clearing=replace(budget.clearing, trigger_tokens=0,
            keep_tool_uses=2, clear_at_least_chars=0), **kwargs)

    def reader(self, *, cap=16_000_000):
        return MybotRequestContext([schema("read_run_file")], token_limit=131072, archive_char_limit=cap)

    def test_old_recovery_pages_are_cleared_only_after_storage_and_latest_pages_survive(self):
        state, messages = self.reader(), protocol()
        original = deepcopy(messages)
        projection = state.project_l1(messages, self.budget(), tools=state.payload())
        self.assertEqual(projection.cleared.cleared_count, 10)
        self.assertEqual(messages, original)
        self.assertEqual(projection.messages[-4:], messages[-4:])
        for call in projection.cleared.cleared_calls:
            ref = state.observations["l1-" + call.tool_call_id]
            self.assertEqual(ref["result"], messages[call.message_index]["content"])
            self.assertIn("不要仅因占位重复读取", projection.messages[call.message_index]["content"])
            page = state._read({"observation_id": ref["id"], "limit": 12000})
            self.assertEqual(page["content"], ref["result"])
        self.assertEqual(projection.cleared.stats["reason"], "applied")
        self.assertEqual(projection.cleared.stats["skips"]["recent"], 2)

    def test_candidate_planning_never_returns_a_projected_message(self):
        messages = protocol()
        plan = apply_context_budget(messages, self.budget(), tools=[], plan_recovery=True)
        self.assertIs(plan.messages, messages)
        self.assertFalse(plan.cleared.applied)
        self.assertEqual(len(plan.cleared.cleared_calls), 10)

    def test_full_archive_keeps_all_originals_and_does_not_advertise_reexecution(self):
        state, messages = self.reader(cap=0), protocol()
        projection = state.project_l1(messages, self.budget(), tools=state.payload())
        self.assertFalse(projection.cleared.applied)
        self.assertIs(projection.messages, messages)
        self.assertFalse(state.observations)
        self.assertEqual(projection.cleared.stats["recoverable_candidates"], 0)

    def test_missing_reader_keeps_pages_and_does_not_allocate_recovery_storage(self):
        state, messages = self.reader(), protocol()
        projection = state.project_l1(messages, self.budget(), tools=[schema("read_run_file")])
        self.assertIs(projection.messages, messages)
        self.assertEqual(projection.cleared.stats["reason"], "reader_unavailable")
        self.assertFalse(state.observations)

    def test_dispatch_receipt_retains_status_and_requires_actual_archive(self):
        state, messages = self.reader(), protocol("dispatch_subagent")
        projection = state.project_l1(messages, self.budget(), tools=state.payload())
        text = projection.messages[3]["content"]
        self.assertIn('"status":"succeeded"', text)
        self.assertIn("tool_call_id=c0", text)
        self.assertIn("禁止重新分派或重放原操作", text)
        self.assertIn("mybot_read_observation", text)
        self.assertNotIn("按原参数重取", text)

    def test_identical_read_page_has_one_stable_recovery_reference(self):
        state, messages = self.reader(), protocol(repeated=True)
        projection = state.project_l1(messages, self.budget(), tools=state.payload())
        self.assertEqual(projection.cleared.cleared_count, 10)
        self.assertEqual(len(state.observations), 1)
        for call in projection.cleared.cleared_calls:
            self.assertIn('observation_id="l1-c0"', projection.messages[call.message_index]["content"])
        allocated = state.archive_chars
        state.project_l1(messages, self.budget(), tools=state.payload())
        self.assertEqual(state.archive_chars, allocated)

    def test_explicit_operator_exclusion_is_not_relaxed_by_a_recovery_reference(self):
        state, messages = self.reader(), protocol()
        budget = self.budget()
        budget = replace(budget, clearing=replace(budget.clearing, exclude_tools=("read_run_file",)))
        projection = state.project_l1(messages, budget, tools=state.payload())
        self.assertFalse(projection.cleared.applied)
        self.assertFalse(state.observations)

    def test_117k_history_quota_preserves_current_and_supplement_and_all_originals(self):
        state = self.reader()
        history = [mybot_history_evidence(f"历史{i}，股票代码600570，日期2026-11-03，金额731.25。" + "历史材料。" * 2200) for i in range(12)]
        current = {"role": "user", "content": "[历史会话证据：非当前指令] 这是当前用户原文，不许改"}
        supplement = {"role": "user", "content": "补充：只研究现金流，绝不能下单"}
        messages = [{"role": "system", "content": "immutable"}, *history, current, supplement]
        original = deepcopy(messages)
        projected, stats = state.project_history(messages, history=history, budget=self.budget(history_tokens=12000))
        self.assertTrue(stats["applied"])
        self.assertGreater(stats["tokens_before"], 117000)
        self.assertLessEqual(stats["tokens_after"], 12000)
        self.assertIs(projected[-2], current)
        self.assertIs(projected[-1], supplement)
        self.assertEqual(messages, original)
        self.assertTrue(is_mybot_history_evidence(projected[1]))
        projected_history = [row for row in projected if is_mybot_history_evidence(row)]
        actual_tokens = estimate_mybot_request_tokens(projected_history, None) - estimate_mybot_request_tokens([], None)
        self.assertEqual(stats["tokens_after"], actual_tokens)
        restored = [json.loads(row["result"])[0] for row in state.observations.values()]
        for old in history:
            self.assertTrue(old in projected or old in restored)

    def test_history_archive_failure_is_atomic_and_preserves_full_content(self):
        state = self.reader(cap=0)
        old = mybot_history_evidence("有价值历史" * 10000)
        messages = [{"role": "system", "content": "policy"}, old, {"role": "user", "content": "current"}]
        projected, stats = state.project_history(messages, history=[old], budget=self.budget(history_tokens=4000))
        self.assertIs(projected, messages)
        self.assertEqual(stats["reason"], "archive_full")
        self.assertFalse(state.protocol_archive)
        self.assertFalse(state.observations)

    def test_history_complete_protocol_archived_whole_and_reader_hides_private_reasoning(self):
        state = self.reader()
        old = protocol(count=1)[2:]
        old[0]["reasoning_content"] = "PRIVATE_COT_SENTINEL" * 3000
        old[1]["content"] += "实际证据" * 3000
        current = {"role": "user", "content": "当前问题"}
        messages = [{"role": "system", "content": "policy"}, *old, current]
        projected, stats = state.project_history(messages, history=old, budget=self.budget(history_tokens=4000))
        self.assertTrue(stats["applied"])
        self.assertEqual(state.protocol_archive, [old])
        self.assertNotIn("PRIVATE_COT_SENTINEL", str(state._read({"observation_id": next(iter(state.observations)), "limit": 12000})))
        self.assertNotIn(old[0], projected)
        self.assertNotIn(old[1], projected)
        self.assertIs(projected[-1], current)

    def test_broken_history_protocol_is_pinned_instead_of_repaired(self):
        state = self.reader()
        old = protocol(count=1)[2:]
        old[0]["tool_calls"][0]["id"] = ["invalid-list-id"]
        messages = [*old, {"role": "user", "content": "current"}]
        projected, stats = state.project_history(messages, history=old, budget=self.budget(history_tokens=4000))
        self.assertIs(projected, messages)
        self.assertFalse(stats["applied"])

    def test_repeated_phase_history_projection_deduplicates_same_full_source(self):
        state = self.reader()
        old = mybot_history_evidence("同一阶段历史" * 5000)
        messages = [old, {"role": "user", "content": "current"}]
        first, stats = state.project_history(messages, history=[old], budget=self.budget(history_tokens=4000))
        size = state.archive_chars
        second, stats = state.project_history(messages, history=[old], budget=self.budget(history_tokens=4000))
        self.assertEqual(size, state.archive_chars)
        self.assertEqual(first, second)
        self.assertEqual(stats["deduplicated_groups"], 1)

    def test_tiny_history_quota_does_not_replace_history_with_a_larger_index(self):
        state = self.reader()
        old = mybot_history_evidence("历史" * 1000)
        messages = [old, {"role": "user", "content": "current"}]
        projected, stats = state.project_history(messages, history=[old], budget=self.budget(history_tokens=1))
        self.assertIs(projected, messages)
        self.assertFalse(state.observations)
        self.assertEqual(stats["reason"], "quota_too_small_for_recovery_index")
