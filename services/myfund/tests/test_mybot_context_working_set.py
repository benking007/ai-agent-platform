"""Realistic replay of old history/pages; no model, database or network I/O."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest

from app.agent_runtime_context import estimate_mybot_request_tokens, is_mybot_history_evidence, mybot_history_evidence
from app.mybot_request_context import MybotRequestContext, OBSERVATION_TOOL, is_evidence_read_reuse
from app.mybot_tool_clearing import DEFAULT_CLEAR_EXCLUDE_TOOLS, apply_context_budget, resolve_context_budget_settings


def schema(name):
    return {"type": "function", "function": {"name": name, "description": "synthetic",
        "parameters": {"type": "object", "properties": {}}}}


def protocol(name="read_run_file", count=12, *, repeated=False):
    rows = [{"role": "system", "content": "不可变平台规则"}, {"role": "user", "content": "原始当前问题"}]
    for i in range(count):
        offset = 0 if repeated else i * 4000
        path = "derived/tool_outputs/report.txt"
        body = ("同一页" if repeated else f"第{i}页") + "财报证据数值123。" * 500
        result = {"status": "succeeded", "text": body}
        if name == "read_run_file":
            result = {"path": path, "content": body, "offset": offset,
                      "total_chars": 80_000, "next_offset": offset + len(body)}
        rows.extend([
            {"role": "assistant", "content": None, "reasoning_content": "完整活动推理" + str(i),
             "tool_calls": [{"id": f"c{i}", "type": "function", "function": {
                 "name": name, "arguments": json.dumps({"path": path, "offset": offset})}}]},
            {"role": "tool", "tool_call_id": f"c{i}",
             "content": json.dumps(result, ensure_ascii=False)}])
    return rows


def register_read_pages(state, messages):
    for call, tool in zip(messages[2::2], messages[3::2]):
        definition = call["tool_calls"][0]["function"]
        state.record_evidence_page(definition["name"], json.loads(definition["arguments"]),
                                   tool["tool_call_id"], tool["content"], tool["content"])


class ContextWorkingSetTests(unittest.TestCase):
    def test_explicit_full_default_exclusion_list_is_still_an_operator_override(self):
        state, messages = self.reader(), protocol()
        register_read_pages(state, messages)
        state.note_evidence_delivery(messages)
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

    def test_old_delivered_pages_keep_receipts_without_aliases_and_latest_pages_survive(self):
        state, messages = self.reader(), protocol()
        original = deepcopy(messages)
        register_read_pages(state, messages)
        pending = state.project_l1(messages, self.budget(), tools=state.payload())
        self.assertFalse(pending.cleared.applied)
        self.assertIs(pending.messages, messages)
        state.note_evidence_delivery(messages)
        projection = state.project_l1(messages, self.budget(), tools=state.payload())
        self.assertEqual(projection.cleared.cleared_count, 10)
        self.assertEqual(messages, original)
        self.assertEqual(projection.messages[-4:], messages[-4:])
        for call in projection.cleared.cleared_calls:
            receipt = projection.messages[call.message_index]["content"]
            self.assertIn('"code":"already_read"', receipt)
            self.assertIn("财报证据数值123", receipt)
            self.assertNotIn("原文恢复引用", receipt)
        self.assertFalse(state.observations)
        self.assertEqual(projection.cleared.stats["reason"], "applied")
        self.assertEqual(projection.cleared.stats["skips"]["recent"], 2)

    def test_candidate_planning_never_returns_a_projected_message(self):
        messages = protocol()
        plan = apply_context_budget(messages, self.budget(), tools=[], plan_recovery=True)
        self.assertIs(plan.messages, messages)
        self.assertFalse(plan.cleared.applied)
        self.assertEqual(len(plan.cleared.cleared_calls), 10)

    def test_full_archive_keeps_all_originals_and_does_not_advertise_reexecution(self):
        state, messages = self.reader(cap=0), protocol("fin_data_query")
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

    def test_identical_other_tool_result_has_one_stable_recovery_reference(self):
        state, messages = self.reader(), protocol("fin_data_query", repeated=True)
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
        register_read_pages(state, messages)
        state.note_evidence_delivery(messages)
        budget = self.budget()
        budget = replace(budget, clearing=replace(budget.clearing, exclude_tools=("read_run_file",)))
        projection = state.project_l1(messages, budget, tools=state.payload())
        self.assertFalse(projection.cleared.applied)
        self.assertFalse(state.observations)

    def test_only_the_original_bytes_sent_to_provider_enable_reuse(self):
        state, messages = self.reader(), protocol(count=1)
        register_read_pages(state, messages)
        args = {"path": "derived/tool_outputs/report.txt"}
        self.assertIsNone(state.evidence_read_shortcut("read_run_file", args))
        shortened = {**messages[-1], "content": "短预览 [结果已落盘]"}
        state.note_evidence_delivery([shortened])
        self.assertIsNone(state.evidence_read_shortcut("read_run_file", args))
        state.note_evidence_delivery(messages)
        result = state.evidence_read_shortcut("read_run_file", {**args, "offset": 0, "max_chars": 16000})
        self.assertTrue(is_evidence_read_reuse("read_run_file", result))
        self.assertFalse(is_evidence_read_reuse("read_run_file", str(result)))
        self.assertFalse(is_evidence_read_reuse("other_tool", result))
        self.assertEqual(json.loads(result)["next_offset"], json.loads(messages[-1]["content"])["next_offset"])
        self.assertNotIn("财报证据数值123", result)
        self.assertIsNone(state.evidence_read_shortcut("read_run_file", {**args, "offset": 1}))
        self.assertIsNone(state.evidence_read_shortcut("read_run_file", {**args, "max_chars": 256}))

    def test_page_recovery_is_bounded_across_checkpoint_restore(self):
        state, messages = self.reader(), protocol(count=5)
        register_read_pages(state, messages)
        state.note_evidence_delivery(messages)
        args = {"path": "derived/tool_outputs/report.txt", "recover": True}
        for i in range(4):
            self.assertIsNone(state.evidence_read_shortcut("read_run_file", {**args, "offset": i * 4000}))
        restored = self.reader()
        restored.restore_evidence_reads(json.loads(json.dumps(state.export_evidence_reads())))
        for offset in (0, 16_000):
            result = restored.evidence_read_shortcut("read_run_file", {**args, "offset": offset})
            self.assertEqual(json.loads(result)["code"], "recovery_limit")
        self.assertIsNone(restored.evidence_read_shortcut("read_run_file", {**args, "offset": 100}))

    def test_observation_eof_equivalence_and_unread_bypass_preview(self):
        state = self.reader()
        state.observations["p"] = {"id": "p", "tool": "evidence", "arguments": {}, "result": "完整证据"}
        args = {"observation_id": "p", "limit": 100}
        result = state.handle(OBSERVATION_TOOL, args)
        state.record_evidence_page(OBSERVATION_TOOL, args, "c", result, result[:10])
        state.note_evidence_delivery([{"role": "tool", "tool_call_id": "c", "content": result}])
        self.assertIsNone(state.evidence_read_shortcut(OBSERVATION_TOOL, args))
        state.record_evidence_page(OBSERVATION_TOOL, args, "c", result, result)
        state.note_evidence_delivery([{"role": "tool", "tool_call_id": "c", "content": result}])
        self.assertEqual(json.loads(state.evidence_read_shortcut(OBSERVATION_TOOL, {**args, "limit": 200}))["code"], "already_read")
        self.assertIsNone(state.evidence_read_shortcut(OBSERVATION_TOOL, {**args, "part": "arguments"}))
        self.assertIsNone(state.evidence_read_shortcut(OBSERVATION_TOOL, {**args, "observation_id": "different-owner"}))

    def test_bypass_preview_cannot_create_observation_to_file_alias(self):
        state, messages = self.reader(), protocol("fin_data_query", count=1)
        messages[-1]["content"] += "\n[结果已落盘] path=derived/tool_outputs/report.txt"
        budget = self.budget()
        budget = replace(budget, clearing=replace(budget.clearing, keep_tool_uses=0))
        projection = state.project_l1(messages, budget, tools=state.payload())
        self.assertIs(projection.messages, messages)
        self.assertFalse(state.observations)

    def test_mutable_manifest_is_not_reused_and_old_snapshot_can_be_archived(self):
        state, messages = self.reader(), protocol(count=3)
        for call in messages[2::2]:
            call["tool_calls"][0]["function"]["arguments"] = '{"path":"manifest.json"}'
        register_read_pages(state, messages)
        state.note_evidence_delivery(messages)
        self.assertIsNone(state.evidence_read_shortcut("read_run_file", {"path": "manifest.json"}))
        projected = state.project_l1(messages, self.budget(), tools=state.payload())
        self.assertEqual(projected.cleared.cleared_count, 1)
        self.assertIn("l1-c0", state.observations)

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
