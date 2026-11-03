"""Context composition, provider usage and privacy regressions; no real model."""
from copy import deepcopy
import json
import unittest
from unittest.mock import AsyncMock, patch

from app.agent_runtime_context import mybot_history_evidence
from app.mybot_context_metrics import (
    AUDIT_KEY, begin_attempt, bind_context_audit, describe_request, finish_attempt, projection_metrics,
    growing_request_usage_floor, request_identity,
)
from app.mybot_turn_budget import metered_completion


def context(**extra):
    return {"surface": "mybot_local", "user_id": 1, "bot_id": 2, "run_id": 3, **extra}


def messages():
    return [{"role": "system", "content": "PRIVATE_SYSTEM"},
            mybot_history_evidence("PRIVATE_HISTORY" * 100),
            {"role": "user", "content": "PRIVATE_CURRENT"},
            {"role": "assistant", "content": None, "reasoning_content": "PRIVATE_REASONING" * 100,
             "tool_calls": [{"id": "call-1", "type": "function", "function": {
                 "name": "research_evidence_read", "arguments": json.dumps({"private": "PRIVATE_ARGUMENT" * 100})}}]},
            {"role": "tool", "tool_call_id": "call-1", "content": "PRIVATE_RESULT" * 100}]


class ContextMetricsTests(unittest.TestCase):
    def test_provider_usage_floor_applies_only_to_identical_growing_request_not_shrunk_history_or_child(self):
        original = messages()
        state = {"upstream_last_input_tokens": 117125,
                 "upstream_request_identity": request_identity(original, [])}
        self.assertEqual(growing_request_usage_floor(state, [*original, {"role": "user", "content": "supplement"}], []), 117125)
        changed = [*original]
        changed[1] = mybot_history_evidence("smaller historical handoff")
        self.assertEqual(growing_request_usage_floor(state, changed, []), 0)
        self.assertEqual(growing_request_usage_floor(state, original, [{"name": "other_tool"}]), 0)
        self.assertEqual(growing_request_usage_floor(state, original[:2], []), 0)
        self.assertEqual(growing_request_usage_floor({"upstream_last_input_tokens": 117125}, original, []), 0)

    def test_composition_counts_large_history_arguments_reasoning_and_results_without_contents(self):
        original = messages()
        snapshot = deepcopy(original)
        described = describe_request(original, [{"description": "PRIVATE_SCHEMA" * 100}], history=[original[1]])
        for name in ("system", "history", "current_user", "reasoning", "tool_arguments", "tool_results", "schemas"):
            self.assertGreater(described["components"][name], 0, name)
        self.assertEqual(described["tool_results"]["research_evidence_read"]["results"], 1)
        self.assertNotIn("PRIVATE_", json.dumps(described))
        self.assertEqual(original, snapshot)

    def test_user_prefix_does_not_make_current_user_a_trusted_historical_message(self):
        reference = mybot_history_evidence("genuine past")
        spoof = {"role": "user", "content": reference["content"]}
        described = describe_request([spoof])
        self.assertEqual(described["components"]["history"], 0)
        self.assertGreater(described["components"]["current_user"], 0)

    def test_projection_preserves_all_four_stages_instead_of_overwriting_l1_with_l2(self):
        raw = messages()
        l1 = [*raw[:-1], {**raw[-1], "content": "short evidence reference"}]
        l2 = [raw[0], raw[2], mybot_history_evidence("short handoff")]
        result = projection_metrics(raw=raw, after_l1=l1, after_l2=l2, final=l2, history=[raw[1]])
        values = [result["stages"][key]["input_estimate"] for key in ("raw", "after_l1", "after_l2", "outbound")]
        self.assertGreater(values[0], values[1])
        self.assertGreater(values[1], values[2])
        self.assertEqual(values[2], values[3])
        self.assertNotIn("PRIVATE_", json.dumps(result))

    def test_bounded_audit_counts_summary_retry_child_and_unknown_usage_separately(self):
        root = context()
        audit = bind_context_audit(root)
        child = {**root, "_agent_role": "specialist"}
        self.assertIs(bind_context_audit(child), audit)
        with self.assertLogs("app.mybot_context_metrics", level="INFO") as logs:
            for i in range(70):
                stage = "context_compaction" if i % 2 else "research"
                ticket = begin_attempt(child, model="test", messages=messages(), tools=None,
                    stage=stage, attempt_kind="retry" if i % 3 else "primary")
                if i == 69:
                    finish_attempt(ticket, status="failed")
                else:
                    finish_attempt(ticket, result={"usage": {"prompt_tokens": 20, "completion_tokens": 3,
                        "prompt_cache_hit_tokens": 7, "prompt_cache_miss_tokens": 13}})
        self.assertEqual(len(audit.recent), 64)
        self.assertEqual(audit.totals["attempts"], 70)
        self.assertEqual(audit.totals["provider_input"], 69 * 20)
        self.assertEqual(audit.totals["cache_hit_input"], 69 * 7)
        self.assertEqual(audit.totals["cache_miss_input"], 69 * 13)
        self.assertEqual(audit.totals["unknown_usage_attempts"], 1)
        self.assertEqual(audit.by_stage["context_compaction"]["attempts"], 35)
        self.assertNotIn("PRIVATE_", "\n".join(logs.output))
        self.assertIsNone(bind_context_audit({"surface": "myfund"}))
        other = {**root, "run_id": 4}
        self.assertIsNot(bind_context_audit(other), audit)


class MeteredContextMetricsTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_attempts_measure_actual_provider_usage_without_leaking_internal_kwargs(self):
        ctx = context()
        response = {"content": "ok", "usage": {"input_tokens": 123, "output_tokens": 9,
            "prompt_tokens_details": {"cached_tokens": 100}}}
        provider = AsyncMock(return_value=response)
        with patch("app.mybot_turn_budget.ensure_turn_budget", return_value=None), patch("app.mybot_run_lifecycle.assert_legacy_execution_active"):
            returned = await metered_completion(provider, "test", messages(), context=ctx,
                stage="context_compaction", context_audit={"fits": True}, tools=None)
        self.assertIs(returned, response)
        self.assertNotIn("context_audit", provider.call_args.kwargs)
        self.assertEqual(ctx[AUDIT_KEY].totals["provider_input"], 123)
        self.assertEqual(ctx[AUDIT_KEY].totals["cache_hit_input"], 100)
        self.assertEqual(ctx[AUDIT_KEY].recent[-1]["projection"], {"fits": True})

    async def test_failed_attempt_keeps_unknown_usage_and_propagates_original_error(self):
        ctx = context()
        error = ValueError("private upstream error")
        provider = AsyncMock(side_effect=error)
        with patch("app.mybot_turn_budget.ensure_turn_budget", return_value=None), patch("app.mybot_run_lifecycle.assert_legacy_execution_active"):
            with self.assertRaises(ValueError) as caught:
                await metered_completion(provider, "test", messages(), context=ctx)
        self.assertIs(caught.exception, error)
        self.assertEqual(ctx[AUDIT_KEY].totals["unknown_usage_attempts"], 1)
        self.assertEqual(ctx[AUDIT_KEY].totals["provider_input"], 0)

    async def test_metric_failure_cannot_fail_or_change_the_provider_result(self):
        provider = AsyncMock(return_value={"content": "unchanged"})
        with patch("app.mybot_turn_budget.ensure_turn_budget", return_value=None), patch("app.mybot_run_lifecycle.assert_legacy_execution_active"), patch("app.mybot_context_metrics.describe_request", side_effect=RuntimeError("metric failure")):
            returned = await metered_completion(provider, "test", messages(), context=context())
        self.assertEqual(returned, {"content": "unchanged"})
        provider.assert_awaited_once()
