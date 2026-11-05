"""Reproduce the numeric budget failure from runs 716/718 without any I/O."""
import unittest
from unittest.mock import AsyncMock, patch

from app.agent_orchestrator import _run_report_harness
from app.agent_types import _empty_usage
from app.orchestration_core import TokenBudget, UsageAccumulator


class ReportBudgetDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_input_is_preserved_and_exhaustion_is_auditable(self):
        for measured in (521_409, 532_644):
            with self.subTest(measured=measured):
                budget = TokenBudget(512_000, 48_000, final_input_reserve=240_000,
                                     final_output_reserve=24_000, cache_discount_percent=100)
                budget.commit(None, {"prompt_tokens": measured, "completion_tokens": 100})
                context = {"surface": "mybot_local", "user_id": 15, "bot_id": 1, "run_id": 716,
                    "_mybot_research": True, "_mybot_research_tools": (),
                    "_research_decision": {"asset_research": True},
                    "_chat_gate_config": {"orchestration_final_input_reserve_tokens": 240_000,
                                          "orchestration_final_output_reserve_tokens": 24_000}}
                with patch("app.agent_orchestrator.run_agent", new=AsyncMock()) as provider, self.assertLogs(
                    "app.agent_orchestrator", level="WARNING"
                ) as captured:
                    result = await _run_report_harness("synthetic", "private original request", {"coverage": {}},
                        history=None, context=context, role="invest", persona=None, symbols=None, max_iter=24,
                        budget=budget, usage=_empty_usage(), usage_ledger=UsageAccumulator(), events=[], on_event=None)
                provider.assert_not_awaited()
                self.assertEqual(result[1], "deterministic")
                self.assertEqual(result[3], "报告预留 token 预算不足")
                failure = context["_report_harness_audit"]["budget_failure"]
                self.assertEqual(failure["reason"], "input_tokens_total_exhausted")
                self.assertEqual(failure["actual"]["input_tokens"], measured)
                self.assertEqual(failure["limit"]["input_tokens"], 512_000)
                self.assertEqual(failure["final_reserve"]["input_tokens"], 240_000)
                self.assertEqual(budget.snapshot()["reported_actual"]["input_tokens"], measured)
                log = "\n".join(captured.output)
                self.assertIn("research_report_budget_denied", log)
                self.assertIn(str(measured), log)
                self.assertNotIn("private original request", log)


if __name__ == "__main__":
    unittest.main()
