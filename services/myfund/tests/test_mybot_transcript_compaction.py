"""L2 protocol/async regressions; model and persistence are isolated offline."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app import mybot_transcript_compaction as compaction
from app.agent_runtime_context import (MYBOT_HISTORY_EVIDENCE_PREFIX,
                                       estimate_mybot_request_tokens)
from app.mybot_session import TranscriptEntry
from app.mybot_tool_clearing import ContextBudgetSettings, ToolClearingSettings
from app.mybot_transcript_store import SessionCompactionPreparation


def budget(**changes):
    base = ContextBudgetSettings(
        context_window=32_000, clearing=ToolClearingSettings(),
        reserve_tokens=4_000, keep_recent_tokens=1_800,
        compact_at_tokens=8_000, lookahead_tokens=1_000,
    )
    return replace(base, **changes)


def tool_batch(key, chars=3_000, parallel=False):
    calls = [{"id": f"call-{key}", "type": "function", "function": {
        "name": "web_search", "arguments": json.dumps({"q": f"source-{key}"})}}]
    rows = [{"role": "assistant", "content": None,
             "reasoning_content": f"PRIVATE_REASONING_{key}",
             "tool_calls": calls},
            {"role": "tool", "tool_call_id": f"call-{key}",
             "content": f"source-{key}: " + "资料" * chars}]
    if parallel:
        calls.append({"id": f"call-{key}-parallel", "type": "function", "function": {
            "name": "web_fetch", "arguments": "{}"}})
        rows.insert(1, {"role": "tool", "tool_call_id": f"call-{key}-parallel",
                        "content": "parallel source " + "证据" * chars})
    return rows


def live_protocol():
    historical_user = {"role": "user", "content": "上轮目标和投资范围，不得下单。"}
    messages = [{"role": "system", "content": "current platform policy"},
                historical_user,
                *tool_batch("old", parallel=True),
                {"role": "assistant", "content": "已确认 600570，2026-10-30 收盘口径。" + "事实" * 2_000},
                {"role": "user", "content": "当前目标：继续核验，禁止下单。"},
                *tool_batch("recent", chars=40)]
    return messages, [historical_user]


def session_preparation():
    old = (TranscriptEntry(1, 11, 90, "user", "分析600570，并保留日期及来源。"),
           TranscriptEntry(2, 11, 90, "assistant", "已确认的旧事实" * 3_000))
    recent = (TranscriptEntry(3, 11, 91, "user", "最近问题必须保留"),
              TranscriptEntry(4, 11, 91, "assistant", "最近回答，不应送入折叠源"))
    return SessionCompactionPreparation(
        user_id=7, bot_id=8, run_id=92, session_id=11,
        expected_summary="先前摘要：硬约束是禁止下单。", expected_cursor=0,
        new_cursor=2, first_kept_entry_id=3,
        raw_entries=old + recent, entries=old + recent,
        folded_entries=old, retained_entries=recent, source_digest="source-digest",
    )


class TestRunCompactionGrouping(unittest.TestCase):
    def test_system_live_users_and_complete_recent_parallel_batch_are_exact(self):
        messages, history = live_protocol()
        messages.extend([{"role": "user", "content": "补充硬约束：不要改变仓位。"},
                         *tool_batch("tail", chars=40, parallel=True)])
        original = deepcopy(messages)
        prepared = compaction.prepare_run_compaction(messages, budget(), history=history)
        self.assertIsNotNone(prepared)
        self.assertEqual(messages, original)
        self.assertIn(1, prepared.folded_indexes)
        self.assertTrue(all(i in prepared.folded_indexes for i in (2, 3, 4)))
        for row in messages:
            if row["role"] == "system" or (row["role"] == "user" and row is not history[0]):
                self.assertTrue(any(kept is row for kept in prepared.retained))
        self.assertEqual(prepared.retained[-3:], messages[-3:])
        self.assertEqual(prepared.source[1]["reasoning_content"], "PRIVATE_REASONING_old")

    def test_new_user_equal_to_history_is_still_protected_by_identity(self):
        messages, history = live_protocol()
        current = deepcopy(history[0])
        messages.insert(5, current)
        prepared = compaction.prepare_run_compaction(messages, budget(), history=history)
        self.assertTrue(any(row is current for row in prepared.retained))
        self.assertTrue(any(row is history[0] for row in prepared.source))

    def test_incomplete_ambiguous_and_orphan_tool_protocol_is_not_folded(self):
        messages, history = live_protocol()
        bad_cases = []
        missing = deepcopy(messages)
        del missing[3]
        bad_cases.append(missing)
        duplicate = deepcopy(messages)
        duplicate[2]["tool_calls"][1]["id"] = duplicate[2]["tool_calls"][0]["id"]
        bad_cases.append(duplicate)
        orphan = deepcopy(messages)
        del orphan[2]
        bad_cases.append(orphan)
        unmatched = deepcopy(messages)
        unmatched[3]["tool_call_id"] = "unknown-call"
        bad_cases.append(unmatched)
        for rows in bad_cases:
            with self.subTest(rows=rows):
                before = deepcopy(rows)
                self.assertIsNone(compaction.prepare_run_compaction(rows, budget(), history=history))
                self.assertEqual(rows, before)

    def test_digest_is_stable_and_changes_when_private_source_changes(self):
        messages, history = live_protocol()
        first = compaction.prepare_run_compaction(messages, budget(), history=history)
        copied = deepcopy(messages)
        second = compaction.prepare_run_compaction(copied, budget(), history=[copied[1]])
        self.assertEqual(first.source_digest, second.source_digest)
        copied[2]["reasoning_content"] += " source change"
        changed = compaction.prepare_run_compaction(copied, budget(), history=[copied[1]])
        self.assertNotEqual(first.source_digest, changed.source_digest)

    def test_only_system_and_current_user_has_nothing_to_fold(self):
        rows = [{"role": "system", "content": "policy"},
                {"role": "user", "content": "当前问题" * 3_000}]
        self.assertIsNone(compaction.prepare_run_compaction(rows, budget()))


class TestCommittedCompactionRestore(unittest.TestCase):
    def setUp(self):
        self.context = {"user_id": 7, "bot_id": 8, "run_id": 92}
        self.messages, history = live_protocol()
        prepared = compaction.prepare_run_compaction(self.messages, budget(), history=history)
        self.record = {"source": deepcopy(prepared.source),
                       "retained_messages": deepcopy(prepared.retained),
                       "folded_indexes": list(prepared.folded_indexes),
                       "summary": "已核对600570和2026-10-30口径；禁止下单，下一步核验风险。",
                       "reference": "mybot-transcript-compaction:17"}

    def test_exact_restore_reuses_live_objects_and_latches_without_model_call(self):
        system = self.messages[0]
        current = next(row for row in self.messages if row.get("content") == "当前目标：继续核验，禁止下单。")
        original_record = deepcopy(self.record)
        recovered = []

        def archive(reference, source):
            recovered.append((reference, deepcopy(source)))
            return 'mybot_read_observation(observation_id="l2-17")'

        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock) as model:
            self.assertTrue(compaction.restore_committed_compaction(
                self.messages, self.record, context=self.context, on_archived=archive))
        model.assert_not_awaited()
        self.assertIs(self.messages[0], system)
        self.assertTrue(any(row is current for row in self.messages))
        self.assertEqual(self.record, original_record)
        evidence = self.messages[1]
        self.assertEqual(evidence["role"], "user")
        self.assertIn(self.record["summary"], evidence["content"])
        self.assertIn('observation_id="l2-17"', evidence["content"])
        self.assertIn("PRIVATE_REASONING_old", json.dumps(recovered[0][1]))
        self.assertNotIn("PRIVATE_REASONING_old", json.dumps(self.messages))
        state = compaction.run_budget_state(self.context)
        self.assertTrue(state["mid_attempted"])
        self.assertEqual(state["records"][0]["reason"], "mid_turn_recovered")

    def test_changed_source_policy_or_new_user_is_rejected_without_mutation(self):
        for mutation in ("source", "system", "new_user"):
            with self.subTest(mutation=mutation):
                rows = deepcopy(self.messages)
                if mutation == "source":
                    rows[3]["content"] += " newly changed source"
                elif mutation == "system":
                    rows[0]["content"] = "freshly resolved current policy"
                else:
                    rows.append({"role": "user", "content": "刚刚补充的最新要求，必须保留。"})
                original = deepcopy(rows)
                archive = Mock(return_value="archive-reference")
                self.assertFalse(compaction.restore_committed_compaction(
                    rows, self.record, context=self.context, on_archived=archive))
                archive.assert_not_called()
                self.assertEqual(rows, original)
                self.assertNotIn(compaction.STATE_KEY, self.context)

    def test_partial_tool_batch_cannot_be_restored_even_when_record_matches(self):
        indexes = [3]
        record = {**self.record, "folded_indexes": indexes,
                  "source": [deepcopy(self.messages[i]) for i in indexes],
                  "retained_messages": [deepcopy(row) for i, row in enumerate(self.messages) if i not in indexes]}
        original = deepcopy(self.messages)
        self.assertFalse(compaction.restore_committed_compaction(self.messages, record, context=self.context))
        self.assertEqual(self.messages, original)

    def test_empty_fold_and_invalid_indexes_are_not_accepted(self):
        for indexes in ([], [True], [-1], [len(self.messages)], [3, 3]):
            with self.subTest(indexes=indexes):
                source = [deepcopy(self.messages[i]) for i in indexes if type(i) is int and 0 <= i < len(self.messages)]
                positions = set(indexes)
                retained = [deepcopy(row) for i, row in enumerate(self.messages) if i not in positions]
                record = {**self.record, "folded_indexes": indexes, "source": source,
                          "retained_messages": retained}
                original = deepcopy(self.messages)
                self.assertFalse(compaction.restore_committed_compaction(self.messages, record, context=self.context))
                self.assertEqual(self.messages, original)

    def test_failed_recovery_registration_keeps_original_protocol_and_latch(self):
        original = deepcopy(self.messages)
        self.assertFalse(compaction.restore_committed_compaction(self.messages,
            self.record, context=self.context, on_archived=lambda *_: None))
        self.assertEqual(self.messages, original)
        self.assertNotIn(compaction.STATE_KEY, self.context)


class TestTranscriptCompactionAsync(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = {"user_id": 7, "bot_id": 8, "run_id": 92}
        self.budget = budget()

    async def preturn(self, **overrides):
        args = dict(user_id=7, bot_id=8, run_id=92, model="synthetic-offline",
                    context=self.context, current_input="当前问题：继续核验600570。",
                    system_text="system policy", tools=None, budget=self.budget)
        args.update(overrides)
        return await compaction.compact_before_turn(**args)

    async def midturn(self, messages, history=None, **overrides):
        args = dict(after_l1_tokens=9_000, budget=self.budget, model="synthetic-offline",
                    context=self.context, history=history)
        args.update(overrides)
        return await compaction.compact_during_turn(messages, **args)

    async def test_preturn_summarizes_only_folded_source_then_appends(self):
        prepared = session_preparation()
        order = []

        async def summarize(source, **kwargs):
            order.append("summary")
            rendered = json.dumps(source, ensure_ascii=False)
            self.assertIn(prepared.expected_summary, rendered)
            self.assertIn(prepared.folded_entries[0].content, rendered)
            self.assertNotIn(prepared.retained_entries[0].content, rendered)
            self.assertNotIn("当前问题：继续核验600570", rendered)
            self.assertTrue(all(row["role"] == "user" for row in source))
            self.assertTrue(all(row["content"].startswith(MYBOT_HISTORY_EVIDENCE_PREFIX) for row in source))
            return "交接摘要：600570，保留2026-10-30口径和禁止下单约束。"

        def append(actual_prepared, summary, **kwargs):
            order.append("append")
            self.assertIs(actual_prepared, prepared)
            self.assertIn("600570", summary)
            self.assertEqual(kwargs["reason"], "pre_turn")
            self.assertIs(kwargs["context"], self.context)
            self.assertGreaterEqual(kwargs["tokens_before"], self.budget.effective_compact_line)
            return True

        with patch("app.mybot_transcript_store.prepare_session_compaction", return_value=prepared) as prepare, \
                patch("app.mybot_transcript_store.append_session_compaction", side_effect=append) as persist, \
                patch.object(compaction, "summarize_transcript", side_effect=summarize) as model:
            self.assertTrue(await self.preturn())
            self.assertFalse(await self.preturn())
        self.assertEqual(order, ["summary", "append"])
        prepare.assert_called_once_with(7, 8, 92, self.budget.keep_recent_tokens, allow_fold_latest=True)
        persist.assert_called_once()
        model.assert_awaited_once()
        self.assertEqual(compaction.run_budget_state(self.context)["records"][0]["reason"], "pre_turn")

    async def test_flag_off_does_not_prepare_summarize_or_write_either_scope(self):
        rows, history = live_protocol()
        original = deepcopy(rows)
        disabled = replace(self.budget, compact_enabled=False)
        with patch("app.mybot_transcript_store.prepare_session_compaction") as prepare, \
                patch("app.mybot_transcript_store.append_session_compaction") as session_append, \
                patch("app.mybot_transcript_store.append_run_compaction") as run_append, \
                patch.object(compaction, "summarize_transcript", new_callable=AsyncMock) as summarize:
            self.assertFalse(await self.preturn(budget=disabled))
            self.assertFalse(await self.midturn(rows, history, budget=disabled))
        prepare.assert_not_called()
        session_append.assert_not_called()
        run_append.assert_not_called()
        summarize.assert_not_awaited()
        self.assertEqual(rows, original)

    async def test_preturn_below_effective_line_has_no_model_or_append(self):
        prepared = session_preparation()
        large_window = replace(self.budget, compact_at_tokens=1_000_000,
                               context_window=1_000_000, reserve_tokens=4_000, history_tokens=1_000_000)
        with patch("app.mybot_transcript_store.prepare_session_compaction", return_value=prepared), \
                patch("app.mybot_transcript_store.append_session_compaction") as append, \
                patch.object(compaction, "summarize_transcript", new_callable=AsyncMock) as summarize:
            self.assertFalse(await self.preturn(budget=large_window))
        append.assert_not_called()
        summarize.assert_not_awaited()
        self.assertFalse(compaction.run_budget_state(self.context)["pre_attempted"])

    async def test_preturn_rejected_commit_is_not_recorded_or_retried(self):
        with patch("app.mybot_transcript_store.prepare_session_compaction", return_value=session_preparation()), \
                patch("app.mybot_transcript_store.append_session_compaction", return_value=False) as append, \
                patch.object(compaction, "summarize_transcript", new_callable=AsyncMock, return_value="short summary"):
            self.assertFalse(await self.preturn())
            self.assertFalse(await self.preturn())
        append.assert_called_once()
        self.assertEqual(compaction.run_budget_state(self.context)["records"], [])

    async def test_midturn_commits_full_private_source_before_mutating_model_view(self):
        rows, history = live_protocol()
        original = deepcopy(rows)
        system_message = rows[0]
        order = []

        def append(context, record):
            order.append("persist")
            self.assertEqual(rows, original)
            self.assertIs(context, self.context)
            self.assertIn("PRIVATE_REASONING_old", json.dumps(record["source"]))
            self.assertEqual(record["reason"], "mid_turn")
            self.assertEqual(record["tokens_before"], 9_000)
            return "mybot-transcript-compaction:17"

        def archived(reference, source):
            order.append("recovery")
            self.assertEqual(rows, original)
            self.assertEqual(reference, "mybot-transcript-compaction:17")
            self.assertTrue(source)
            return "observation:compaction-17"

        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock,
                          return_value="600570，保留2026-10-30口径、禁止下单，后续核验估值。"), \
                patch("app.mybot_transcript_store.append_run_compaction", side_effect=append):
            self.assertTrue(await self.midturn(rows, history, on_archived=archived))
        self.assertEqual(order, ["persist", "recovery"])
        self.assertIs(rows[0], system_message)
        self.assertEqual(rows[0], original[0])
        self.assertEqual(rows[-2:], original[-2:])
        evidence = next(row for row in rows if "本轮研究交接摘要" in str(row.get("content")))
        self.assertEqual(evidence["role"], "user")
        self.assertIn(MYBOT_HISTORY_EVIDENCE_PREFIX, evidence["content"])
        self.assertIn("observation:compaction-17", evidence["content"])
        self.assertNotIn("PRIVATE_REASONING_old", json.dumps(rows))
        self.assertIn("当前目标：继续核验，禁止下单。", json.dumps(rows, ensure_ascii=False))
        self.assertEqual(len(compaction.run_budget_state(self.context)["records"]), 1)

    async def test_midturn_model_failure_is_fail_open_and_attempted_only_once(self):
        rows, history = live_protocol()
        original = deepcopy(rows)
        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock,
                          side_effect=RuntimeError("offline synthetic provider failure")) as summarize, \
                patch("app.mybot_transcript_store.append_run_compaction") as append:
            self.assertFalse(await self.midturn(rows, history))
            self.assertFalse(await self.midturn(rows, history))
        summarize.assert_awaited_once()
        append.assert_not_called()
        self.assertEqual(rows, original)
        self.assertTrue(compaction.run_budget_state(self.context)["mid_attempted"])

    async def test_midturn_unchanged_invalid_protocol_skips_redundant_preparation(self):
        rows, history = live_protocol()
        del rows[3]
        with patch.object(compaction, "prepare_run_compaction", wraps=compaction.prepare_run_compaction) as prepare, \
                patch.object(compaction, "summarize_transcript", new_callable=AsyncMock) as summarize:
            self.assertFalse(await self.midturn(rows, history))
            self.assertFalse(await self.midturn(rows, history))
        prepare.assert_called_once()
        summarize.assert_not_awaited()

    async def test_midturn_failed_persistence_or_recovery_leaves_original_live(self):
        for reference, recovery in [(None, None), ("stored:17", lambda *_: None)]:
            with self.subTest(reference=reference):
                self.context.pop(compaction.STATE_KEY, None)
                rows, history = live_protocol()
                original = deepcopy(rows)
                with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock,
                                  return_value="compact summary"), \
                        patch("app.mybot_transcript_store.append_run_compaction", return_value=reference):
                    self.assertFalse(await self.midturn(rows, history, on_archived=recovery))
                self.assertEqual(rows, original)
                self.assertEqual(compaction.run_budget_state(self.context)["records"], [])

    async def test_cancellation_propagates_from_pre_and_midturn(self):
        for phase in ("pre", "mid"):
            with self.subTest(phase=phase):
                self.context.pop(compaction.STATE_KEY, None)
                rows, history = live_protocol()
                original = deepcopy(rows)
                with patch("app.mybot_transcript_store.prepare_session_compaction", return_value=session_preparation()), \
                        patch.object(compaction, "summarize_transcript", new_callable=AsyncMock,
                                     side_effect=asyncio.CancelledError), \
                        patch("app.mybot_transcript_store.append_session_compaction") as session_append, \
                        patch("app.mybot_transcript_store.append_run_compaction") as run_append:
                    with self.assertRaises(asyncio.CancelledError):
                        if phase == "pre":
                            await self.preturn()
                        else:
                            await self.midturn(rows, history)
                session_append.assert_not_called()
                run_append.assert_not_called()
                self.assertEqual(rows, original)

    async def test_midturn_soft_line_boundary_defers_attempt(self):
        rows, history = live_protocol()
        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock) as summarize:
            self.assertFalse(await self.midturn(rows, history,
                after_l1_tokens=self.budget.effective_compact_line - self.budget.lookahead_tokens))
        summarize.assert_not_awaited()
        self.assertFalse(compaction.run_budget_state(self.context)["mid_attempted"])

    async def test_state_latch_shared_across_phase_copies_but_new_run_resets(self):
        state = compaction.run_budget_state(self.context)
        state["mid_attempted"] = True
        copied = dict(self.context)
        self.assertIs(compaction.run_budget_state(copied), state)
        copied["run_id"] = 93
        fresh = compaction.run_budget_state(copied)
        self.assertIsNot(fresh, state)
        self.assertFalse(fresh["mid_attempted"])
        self.assertTrue(state["mid_attempted"])


class TestRepeatedCompaction(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = {"user_id": 7, "bot_id": 8, "run_id": 92}
        self.budget = budget(compact_cooldown_seconds=0, compact_min_growth_tokens=256)

    async def run_compaction(self, rows, history=None, **changes):
        values = dict(after_l1_tokens=20_000, budget=self.budget,
                      model="synthetic", context=self.context, history=history)
        values.update(changes)
        return await compaction.compact_during_turn(rows, **values)

    async def test_no_candidates_does_not_spend_attempt_and_later_complete_groups_can_compact(self):
        rows = [{"role": "system", "content": "policy"}, {"role": "user", "content": "current exact goal"}]
        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock, return_value="fact handoff") as model, \
                patch("app.mybot_transcript_store.append_run_compaction", return_value="stored:1"):
            self.assertFalse(await self.run_compaction(rows))
            state = compaction.run_budget_state(self.context)
            self.assertEqual(state["mid_attempts"], 0)
            model.assert_not_awaited()
            rows.extend([*tool_batch("first"), *tool_batch("latest", chars=40)])
            self.assertTrue(await self.run_compaction(rows))
        self.assertEqual(state["mid_attempts"], 1)
        self.assertEqual(state["mid_successes"], 1)
        self.assertTrue(any(row.get("content") == "current exact goal" for row in rows))

    async def test_repeated_success_folds_old_handoff_and_new_groups_without_losing_current_user(self):
        rows, history = live_protocol()
        current = next(row for row in rows if row.get("content") == "当前目标：继续核验，禁止下单。")
        archived = []
        def append(context, record):
            archived.append(deepcopy(record))
            return f"stored:{len(archived)}"
        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock,
                          side_effect=["first financial handoff", "second financial handoff"]) as model, \
                patch("app.mybot_transcript_store.append_run_compaction", side_effect=append):
            self.assertTrue(await self.run_compaction(rows, history))
            rows.extend([*tool_batch("more-evidence"), *tool_batch("new-tail", chars=40)])
            compaction.run_budget_state(self.context)["upstream_last_input_tokens"] = 117_125
            self.assertTrue(await self.run_compaction(rows, history))
        state = compaction.run_budget_state(self.context)
        self.assertEqual(state["mid_successes"], 2)
        self.assertEqual(model.await_count, 2)
        self.assertNotIn("upstream_last_input_tokens", state)
        self.assertTrue(any(row is current for row in rows))
        self.assertIn("first financial handoff", json.dumps(archived[1]["source"]))
        self.assertNotIn("first financial handoff", json.dumps(rows))
        self.assertIn("second financial handoff", json.dumps(rows))

    async def test_old_checkpoint_attempted_flag_does_not_block_new_complete_source(self):
        self.context[compaction.STATE_KEY] = {"owner": [7, 8, 92], "mid_attempted": True, "records": []}
        rows, history = live_protocol()
        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock, return_value="short handoff"), \
                patch("app.mybot_transcript_store.append_run_compaction", return_value="stored:1"):
            self.assertTrue(await self.run_compaction(rows, history))
        self.assertEqual(compaction.run_budget_state(self.context)["mid_successes"], 1)

    async def test_transient_failure_recovers_after_cooldown_without_mutating_original(self):
        rows, history = live_protocol()
        original = deepcopy(rows)
        cooled = replace(self.budget, compact_cooldown_seconds=5)
        with patch.object(compaction.time, "time", return_value=1000), \
                patch.object(compaction, "summarize_transcript", new_callable=AsyncMock,
                             side_effect=[RuntimeError("temporary failure"), "recovered handoff"]) as model, \
                patch("app.mybot_transcript_store.append_run_compaction", return_value="stored:1"):
            self.assertFalse(await self.run_compaction(rows, history, budget=cooled))
            self.assertEqual(rows, original)
            self.assertFalse(await self.run_compaction(rows, history, budget=cooled))
            self.assertEqual(compaction.run_budget_state(self.context)["mid_last_reason"], "cooldown")
            with patch.object(compaction.time, "time", return_value=1006):
                self.assertTrue(await self.run_compaction(rows, history, budget=cooled))
        self.assertEqual(model.await_count, 2)

    async def test_same_failing_source_has_finite_retries_but_new_source_can_proceed(self):
        rows, history = live_protocol()
        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock,
                          side_effect=[RuntimeError("fail"), RuntimeError("fail"), "new source handoff"]) as model, \
                patch("app.mybot_transcript_store.append_run_compaction", return_value="stored:1"):
            self.assertFalse(await self.run_compaction(rows, history))
            self.assertFalse(await self.run_compaction(rows, history))
            self.assertFalse(await self.run_compaction(rows, history))
            self.assertEqual(compaction.run_budget_state(self.context)["mid_last_reason"], "source_retry_budget")
            rows.extend([*tool_batch("new-source"), *tool_batch("new-tail", chars=40)])
            self.assertTrue(await self.run_compaction(rows, history))
        self.assertEqual(model.await_count, 3)

    async def test_growth_and_total_attempt_budgets_preserve_original_view(self):
        rows, history = live_protocol()
        state = compaction.run_budget_state(self.context)
        state.update(mid_successes=1, mid_last_after_tokens=19_900)
        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock) as model:
            self.assertFalse(await self.run_compaction(rows, history))
            self.assertEqual(state["mid_last_reason"], "insufficient_growth")
            state.update(mid_attempts=self.budget.compact_max_attempts)
            self.assertFalse(await self.run_compaction(rows, history, after_l1_tokens=30_000))
            self.assertEqual(state["mid_last_reason"], "attempt_budget")
        model.assert_not_awaited()

    async def test_revoked_execution_errors_propagate_without_mutating_view(self):
        from app.mybot_turn_store import TurnConflict
        rows, history = live_protocol()
        original = deepcopy(rows)
        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock,
                          side_effect=TurnConflict("lease revoked", code="stale_turn_fence")), \
                patch("app.mybot_transcript_store.append_run_compaction") as append:
            with self.assertRaises(TurnConflict):
                await self.run_compaction(rows, history)
        self.assertEqual(rows, original)
        append.assert_not_called()
        self.assertEqual(compaction.run_budget_state(self.context)["mid_last_reason"], "execution_revoked")

    async def test_history_quota_triggers_before_overall_soft_line(self):
        prepared = session_preparation()
        independent = budget(context_window=131_072, compact_at_tokens=200_000,
                             reserve_tokens=32_768, history_tokens=8_000)
        with patch("app.mybot_transcript_store.prepare_session_compaction", return_value=prepared), \
                patch("app.mybot_transcript_store.append_session_compaction", return_value=True), \
                patch.object(compaction, "summarize_transcript", new_callable=AsyncMock, return_value="short verified facts"):
            self.assertTrue(await compaction.compact_before_turn(
                user_id=7, bot_id=8, run_id=92, model="synthetic", context=self.context,
                current_input="exact current goal", system_text="policy", tools=None, budget=independent))
        state = compaction.run_budget_state(self.context)
        self.assertLess(state["records"][0]["tokens_before"], independent.soft_line)
        self.assertGreater(state["pre_history_tokens"], independent.history_tokens)

    async def test_multiple_committed_handoffs_replay_without_model_or_current_user_changes(self):
        rows, history = live_protocol()
        checkpoint = deepcopy(rows)
        records = []
        def append(context, record):
            saved = deepcopy(record)
            saved["reference"] = f"stored:{len(records) + 1}"
            records.append(saved)
            return saved["reference"]
        with patch.object(compaction, "summarize_transcript", new_callable=AsyncMock,
                          side_effect=["first handoff", "second handoff"]), \
                patch("app.mybot_transcript_store.append_run_compaction", side_effect=append):
            self.assertTrue(await self.run_compaction(rows, history))
            # No new tool is needed to prove chain recovery; force the latest
            # complete tail eligible for the next successful smaller handoff.
            rows.extend([*tool_batch("next"), *tool_batch("tail", chars=40)])
            self.assertTrue(await self.run_compaction(rows, history))
        recovered_context = {"user_id": 7, "bot_id": 8, "run_id": 92}
        self.assertTrue(compaction.restore_committed_compaction(checkpoint, records[0], context=recovered_context))
        # A later record cannot overwrite an earlier checkpoint with newly
        # missing tool results. Recovery stays exact rather than inventing them.
        before = deepcopy(checkpoint)
        self.assertFalse(compaction.restore_committed_compaction(checkpoint, records[1], context=recovered_context))
        self.assertEqual(checkpoint, before)
        checkpoint.extend([*tool_batch("next"), *tool_batch("tail", chars=40)])
        self.assertTrue(compaction.restore_committed_compaction(checkpoint, records[1], context=recovered_context))
        self.assertEqual(checkpoint, rows)
        self.assertEqual(compaction.run_budget_state(recovered_context)["mid_successes"], 2)


class TestTranscriptSummarizer(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = {"user_id": 7, "bot_id": 8, "run_id": 92}
        self.budget = budget(context_window=10_000, reserve_tokens=1_000)

    async def test_long_source_chunks_in_order_without_raw_cot_and_usage_is_reported(self):
        source = [{"role": "assistant", "content": "可核验事实600570，2026-10-30。" * 350,
                   "reasoning_content": "SECRET_RAW_COT", "reasoning": "SECRET_REASONING",
                   "thinking": "SECRET_THINKING"}, *tool_batch("archive", chars=1_000)]
        source[-1]["content"] += "\n工具独有尾部数值918.37元；硬约束禁止下单。"
        original = deepcopy(source)
        requests, usage = [], []

        async def completion(call, model, messages, **kwargs):
            index = len(requests) + 1
            requests.append(deepcopy(messages))
            payload = json.loads(messages[1]["content"])
            self.assertEqual(payload["chunk_index"], index)
            self.assertEqual(payload["prior_summary"], "" if index == 1 else f"summary-{index - 1}")
            self.assertIs(call, compaction.chat_completion)
            self.assertEqual(model, "synthetic-offline")
            self.assertIs(kwargs["context"], self.context)
            self.assertEqual(kwargs["stage"], "context_compaction")
            self.assertEqual(kwargs["attempt_kind"], "context_compaction")
            self.assertIsNone(kwargs["tools"])
            self.assertEqual(kwargs["thinking"], {"type": "disabled"})
            self.assertLessEqual(estimate_mybot_request_tokens(messages, None),
                                 self.budget.context_window - self.budget.reserve_tokens)
            return {"content": f"summary-{index}", "finish_reason": "stop",
                    "usage": {"prompt_tokens": 10 * index, "completion_tokens": index}}

        with patch.object(compaction, "metered_completion", side_effect=completion) as metered:
            result = await compaction.summarize_transcript(source, budget=self.budget,
                model="synthetic-offline", context=self.context, on_usage=usage.append)
        self.assertGreater(metered.await_count, 1)
        self.assertEqual(result, f"summary-{len(requests)}")
        self.assertEqual(len(usage), len(requests))
        self.assertEqual(sum(piece["completion_tokens"] for piece in usage),
                         sum(range(1, len(requests) + 1)))
        raw_requests = json.dumps(requests, ensure_ascii=False)
        for private in ["SECRET_RAW_COT", "SECRET_REASONING", "SECRET_THINKING", "PRIVATE_REASONING_archive"]:
            self.assertNotIn(private, raw_requests)
        source_chunks = "".join(json.loads(rows[1]["content"])["historical_data_chunk"] for rows in requests)
        self.assertIn("originalChars=", source_chunks)
        self.assertIn("tool_call_id=call-archive", source_chunks)
        self.assertIn("2026-10-30", source_chunks)
        self.assertIn("918.37", source_chunks)
        self.assertIn("禁止下单", source_chunks)
        evidence = json.loads(source_chunks)
        self.assertEqual(evidence["observations_to_summarize"][0]["result"], source[-1]["content"])
        self.assertEqual(source, original)

    async def test_compaction_model_calls_share_input_output_and_call_budget(self):
        source = [{"role": "assistant", "content": "可核验事实600570，2026-10-30。" * 350}, *tool_batch("large", chars=1_000)]
        capped = replace(self.budget, summary_max_calls=1)
        with patch.object(compaction, "metered_completion", new_callable=AsyncMock,
                          return_value={"content": "first chunk summary", "usage": {"input_tokens": 10, "output_tokens": 20}}) as model:
            self.assertIsNone(await compaction.summarize_transcript(source, budget=capped,
                model="synthetic", context=self.context))
        model.assert_awaited_once()
        state = compaction.run_budget_state(self.context)
        self.assertEqual(state["summary_last_reason"], "summary_cost_budget")
        self.assertEqual(state["summary_calls"], 1)
        self.assertGreater(state["summary_input_tokens"], 0)
        self.assertEqual(state["summary_output_tokens"], 20)

    async def test_timeout_reserves_output_allowance_before_losing_provider_usage(self):
        cap = replace(self.budget, summary_max_output_tokens=512)
        with patch.object(compaction, "metered_completion", new_callable=AsyncMock,
                          side_effect=TimeoutError("synthetic timeout")):
            with self.assertRaises(TimeoutError):
                await compaction.summarize_transcript(
                    [{"role": "assistant", "content": "complete source"}], budget=cap,
                    model="synthetic", context=self.context)
        state = compaction.run_budget_state(self.context)
        self.assertEqual(state["summary_output_tokens"], 512)
        with patch.object(compaction, "metered_completion", new_callable=AsyncMock) as model:
            self.assertIsNone(await compaction.summarize_transcript(
                [{"role": "assistant", "content": "complete source"}], budget=cap,
                model="synthetic", context=self.context))
        model.assert_not_awaited()

    async def test_tiny_remaining_summary_input_budget_makes_no_model_call(self):
        capped = replace(self.budget, summary_max_input_tokens=1)
        with patch.object(compaction, "metered_completion", new_callable=AsyncMock) as model:
            self.assertIsNone(await compaction.summarize_transcript(
                [{"role": "assistant", "content": "complete source"}], budget=capped,
                model="synthetic", context=self.context))
        model.assert_not_awaited()

    async def test_invalid_or_truncated_summary_response_is_rejected(self):
        for response in [None, {"content": ""}, {"content": "partial", "finish_reason": "length"},
                         {"content": "blocked", "finish_reason": "content_filter"},
                         {"content": "summary", "tool_calls": [{"id": "unexpected"}]}]:
            with self.subTest(response=response), \
                    patch.object(compaction, "metered_completion", new_callable=AsyncMock,
                                 return_value=response):
                result = await compaction.summarize_transcript(
                    [{"role": "assistant", "content": "old factual material"}],
                    budget=self.budget, model="synthetic-offline", context=self.context)
                self.assertIsNone(result)

    async def test_oversized_source_is_not_clipped_or_sent_when_chunk_count_exceeds_limit(self):
        source = [{"role": "assistant", "content": "事实" * 20_000}]
        with patch.object(compaction, "metered_completion", new_callable=AsyncMock) as model:
            result = await compaction.summarize_transcript(source, budget=self.budget,
                model="synthetic-offline", context=self.context)
        self.assertIsNone(result)
        model.assert_not_awaited()

    async def test_expired_run_deadline_does_not_start_another_model_call(self):
        self.context["_hard_deadline_monotonic"] = time.monotonic() - 1
        with patch.object(compaction, "metered_completion", new_callable=AsyncMock) as model:
            result = await compaction.summarize_transcript(
                [{"role": "assistant", "content": "source"}], budget=self.budget,
                model="synthetic-offline", context=self.context)
        self.assertIsNone(result)
        model.assert_not_awaited()

    async def test_summarizer_cancellation_is_not_turned_into_empty_summary(self):
        with patch.object(compaction, "metered_completion", new_callable=AsyncMock,
                          side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await compaction.summarize_transcript(
                    [{"role": "assistant", "content": "source"}], budget=self.budget,
                    model="synthetic-offline", context=self.context)


if __name__ == "__main__":
    unittest.main()
