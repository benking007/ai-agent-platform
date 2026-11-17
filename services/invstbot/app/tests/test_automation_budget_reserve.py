"""Run 938 budget replay with original evidence and real runtime/file verification."""

import asyncio
import hashlib
import json
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app import agent_runtime
from app.automation_parent_supplement import reserve_parent_capacity
from app.orchestration_core import TokenBudget
from app.run_workspace import create_child_workspace
from app.tests import test_automation_parent_supplement as parent_tests


class HardReserveTests(unittest.TestCase):
    def setUp(self):
        self.parent = parent_tests.ParentSupplementTests()
        self.parent.setUp()
        self.addCleanup(self.parent.doCleanups)
        self.fixture = json.loads(
            (
                Path(__file__).parent / "fixtures/parent_supplement_run_938.json"
            ).read_text()
        )

    def budget(self):
        s = self.fixture["budget_before"]
        return TokenBudget(
            s["limit"]["input_tokens"],
            s["limit"]["output_tokens"],
            final_input_reserve=s["final_reserve"]["input_tokens"],
            final_output_reserve=s["final_reserve"]["output_tokens"],
            fallback_input_reserve=s["fallback_reserve"]["input_tokens"],
            fallback_output_reserve=s["fallback_reserve"]["output_tokens"],
            # Replay the recorded run's price rather than today's default.
            cache_discount_percent=s["cache_discount_percent"],
        )

    def replay(self, budget):
        f = self.fixture
        path = self.parent.root / f["evidence_path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f["evidence_text"])
        self.assertEqual(
            hashlib.sha256(path.read_bytes()).hexdigest(), f["evidence_sha256"]
        )
        quote = json.loads(f["evidence_text"])
        requests = []

        async def completion(_backend, messages, **options):
            requests.append(options)
            if len(requests) == 1:
                self.assertTrue(
                    options["tools"], "replay must actually read original evidence"
                )
                return {
                    "content": "",
                    "finish_reason": "tool_calls",
                    "usage": {"input_tokens": 3000, "output_tokens": 80},
                    "tool_calls": [
                        {
                            "id": "read938",
                            "type": "function",
                            "function": {
                                "name": "read_run_file",
                                "arguments": json.dumps({"path": f["evidence_path"]}),
                            },
                        }
                    ],
                }
            return {
                "content": json.dumps(
                    {
                        "facts": [
                            {
                                "dimension": f["gaps"][0]["dimension"],
                                "fact": "黄金期货报价",
                                "value": quote["price"],
                                "unit": "USD",
                                "source": quote["source"],
                                "as_of": str(quote["_raw_meta"]["regularMarketTime"]),
                                "evidence_path": f["evidence_path"],
                                "evidence_locator": "/price",
                                "coverage_complete": False,
                            }
                        ]
                    }
                ),
                "finish_reason": "stop",
                "tool_calls": None,
                "usage": {"input_tokens": 2000, "output_tokens": 180},
            }

        async def invoke(prompt, **kwargs):
            result = await agent_runtime.run_agent(
                "flash",
                prompt,
                role=kwargs["role"],
                mode=kwargs["mode"],
                context=kwargs["context"],
                tools_allowlist=kwargs["tools_allowlist"],
                max_iter=kwargs["max_iter"],
                max_tokens=4096,
            )
            return {
                "ok": not result.error,
                "answer": result.answer,
                "usage": result.usage,
                "error": result.error,
                "tool_names": result.tool_calls,
            }

        with (
            patch("app.agent_runtime.chat_completion", side_effect=completion),
            patch("app.automation_parent_supplement.datetime") as clock,
            patch("app.points.get_balance", return_value=100),
        ):
            clock.now.return_value = datetime.fromisoformat(f["evaluation_time"])
            result = self.parent.supplement(
                budget=budget,
                invoke=invoke,
                tools=["read_run_file"],
                gaps=f["gaps"],
                run_files=[{"path": f["evidence_path"]}],
                deadline=time.monotonic() + 100,
            )
        self.assertTrue(result["diagnostic"]["invoked"])
        self.assertIsNone(result["skip_reason"], result)
        self.assertEqual(result["diagnostic"]["verified_fact_count"], 1)
        self.assertEqual(result["facts"][0]["value"], quote["price"])
        self.assertTrue(result["evidence"])
        self.assertEqual(result["resolved_dimensions"], [])
        return result

    def test_run_938_original_snapshot_borrows_fallback_and_reads_fact(self):
        budget = self.budget()
        s = self.fixture["budget_before"]
        budget.commit(budget.reserve(**s["actual"]), s["reported_actual"])
        self.assertEqual(budget.snapshot()["actual"], s["actual"])
        self.assertEqual(budget.allocate_children(1)["input_tokens"], 9582)
        result = self.replay(budget)
        self.assertEqual(result["diagnostic"]["input_limit"], 19582)
        self.assertEqual(result["diagnostic"]["budget_tier"], "supplement")
        self.assertIsNotNone(budget.reserve(60_000, 6144, final=True))
        print(
            "run938 snapshot replay: regular=9582/4096, allowance=19582/4096, "
            "invoked=true, verified_fact_count=1, original_price=4390.4, final=60000/6144 intact"
        )

    def test_run_938_concurrent_child_overruns_leave_full_parent_hold(self):
        budget = self.budget()
        hold = reserve_parent_capacity(budget)
        budget.commit(
            budget.reserve(20_000, 1024), self.fixture["usage"]["by_stage"]["plan"]
        )
        allowance = budget.allocate_children(2)
        self.assertEqual(allowance, {"input_tokens": 143920, "output_tokens": 4439})
        reservations = [budget.reserve(**allowance) for _ in range(2)]
        self.assertTrue(all(r is not None for r in reservations))
        for r, usage in zip(reservations, self.fixture["usage"]["by_child"].values()):
            budget.commit(r, usage)
            self.assertEqual(
                budget.allocate_children(1), {"input_tokens": 0, "output_tokens": 0}
            )
        self.assertEqual(
            budget.snapshot()["actual"], self.fixture["budget_before"]["actual"]
        )
        self.assertEqual(budget.snapshot()["isolated_overrun"]["input_tokens"], 20418)
        budget.commit(hold, {})
        self.assertEqual(
            budget.allocate_children(1), {"input_tokens": 30000, "output_tokens": 4096}
        )
        result = self.replay(budget)
        self.assertEqual(result["diagnostic"]["budget_tier"], "regular")
        print(
            "run938 hard reserve replay: actual=310418, accounted=290000, isolated_overrun=20418, "
            "hold=30000/4096, invoked=true, verified_fact_count=1"
        )

    def test_plan_and_output_overruns_cannot_spend_other_reservations(self):
        budget = self.budget()
        hold = reserve_parent_capacity(budget)
        plan = budget.reserve(20000, 1024)
        budget.commit(plan, {"input_tokens": 90000, "output_tokens": 8000})
        allowance = budget.allocate_children(2)
        children = [budget.reserve(**allowance) for _ in range(2)]
        for child in children:
            budget.commit(child, {"input_tokens": 500000, "output_tokens": 50000})
        budget.commit(hold, {})
        self.assertEqual(
            budget.allocate_children(1), {"input_tokens": 30000, "output_tokens": 4096}
        )
        self.assertGreater(budget.snapshot()["isolated_overrun"]["output_tokens"], 0)
        self.assertGreater(
            budget.snapshot()["actual"]["input_tokens"], budget.input_limit
        )
        self.assertTrue(budget.snapshot()["overrun"])

    def test_half_fallback_is_cumulative_and_final_can_spend_full_reserve(self):
        budget = self.budget()
        budget.enable_hard_limits()
        work = budget.allocate_children(1)
        budget.commit(budget.reserve(**work), work)
        self.assertEqual(
            budget.supplement_allowance(),
            {"input_tokens": 10000, "output_tokens": 2048},
        )
        self.assertIsNone(budget.reserve(10001, 2048, supplement=True))
        self.assertIsNone(budget.reserve(10000, 2049, supplement=True))
        first = budget.reserve(6000, 1024, supplement=True)
        self.assertIsNone(budget.reserve(4001, 0, supplement=True))
        budget.commit(first, {"input_tokens": 5000, "output_tokens": 1000})
        second = budget.reserve(5000, 1048, supplement=True)
        budget.commit(second, {"input_tokens": 100000, "output_tokens": 10000})
        self.assertEqual(
            budget.snapshot()["supplement_fallback_borrowed"],
            {"input_tokens": 10000, "output_tokens": 2048},
        )
        self.assertIsNone(budget.reserve(1, 0, supplement=True))
        final = budget.reserve(60000, 6144, final=True)
        self.assertIsNotNone(final)
        budget.commit(final, {"input_tokens": 60000, "output_tokens": 6144})
        self.assertIsNone(budget.reserve(1, 0, final=True))
        self.assertIsNotNone(budget.reserve(10000, 2048, fallback=True))

    def test_hard_reservations_do_not_speculate_on_cache_hits(self):
        budget = self.budget()
        hold = reserve_parent_capacity(budget)
        budget.commit(
            budget.reserve(1000, 0), {"input_tokens": 1000, "cached_input_tokens": 1000}
        )
        remaining = budget.allocate_children(1)
        self.assertIsNone(budget.reserve(remaining["input_tokens"] + 1, 0))
        self.assertIsNotNone(hold)

    def test_child_preflight_includes_tools_and_final_input_without_cache_credit(self):
        messages = [{"role": "user", "content": "数据" * 100}]
        tools = [{"schema": "x" * 2000}]
        plain = agent_runtime._request_input_bound(messages)
        bound = agent_runtime._request_input_bound(messages, tools)
        context = {
            "_child_token_budget": {
                "input_tokens": bound + 100,
                "output_tokens": 1000,
                "final_input_reserve": 100,
            }
        }
        self.assertTrue(agent_runtime._child_request_fits(context, {}, messages, tools))
        self.assertFalse(
            agent_runtime._child_request_fits(
                context, {"input_tokens": 1}, messages, tools
            )
        )
        context["_child_token_budget"]["input_tokens"] = plain - 1
        self.assertFalse(
            agent_runtime._child_request_fits(context, {}, messages, final=True)
        )

    def test_child_cannot_send_even_final_request_if_input_does_not_fit(self):
        child = create_child_workspace(
            self.parent.root,
            1,
            1,
            {
                "objective": "核验价格",
                "required_dimensions": ["price"],
                "target_gap_ids": ["initial:price"],
            },
        )
        context = {
            "_child_token_budget": {"input_tokens": 1, "output_tokens": 4096},
            "_run_workspace": str(child),
        }
        with (
            patch("app.agent_runtime.chat_completion") as provider,
            patch("app.points.get_balance", return_value=100),
        ):
            result = asyncio.run(
                agent_runtime.run_agent(
                    "flash",
                    "核验数据",
                    role="automation_child",
                    max_iter=14,
                    tools_allowlist=["agim_now"],
                    context=context,
                )
            )
        provider.assert_not_called()
        self.assertTrue(result.answer, result)
        self.assertEqual(json.loads(result.answer)["status"], "partial")
        self.assertEqual(result.usage.get("input_tokens", 0), 0)

    def test_empty_regular_fallback_can_still_read_original_material(self):
        budget = self.budget()
        budget.enable_hard_limits()
        allowance = budget.allocate_children(1)
        budget.commit(budget.reserve(**allowance), allowance)
        result = self.replay(budget)
        self.assertEqual(result["diagnostic"]["input_limit"], 10000)
        self.assertEqual(result["diagnostic"]["output_limit"], 2048)
        self.assertIsNotNone(budget.reserve(60000, 6144, final=True))

    def test_concurrent_regular_release_does_not_double_borrow_fallback(self):
        budget = self.budget()
        budget.enable_hard_limits()
        regular = budget.reserve(300000, 10000)
        first = budget.reserve(30000, 5808, supplement=True)
        self.assertIsNotNone(first)
        budget.commit(regular, {})
        second = budget.reserve(300000, 10000, supplement=True)
        self.assertIsNotNone(second)
        self.assertEqual(
            budget.snapshot()["supplement_fallback_borrowed"],
            {
                "input_tokens": 10000,
                "output_tokens": 2048,
            },
        )
        self.assertIsNone(budget.reserve(1, 0, supplement=True))
        budget.commit(first, {})
        budget.commit(second, {"input_tokens": 300000, "output_tokens": 10000})
        self.assertLessEqual(
            budget.snapshot()["supplement_fallback_borrowed"]["input_tokens"], 10000
        )

    def test_bounded_runner_failure_does_not_retry_with_fresh_counters(self):
        from dataclasses import replace
        from types import SimpleNamespace

        from app.automation_config import AutomationEngineConfig
        from app.automation_runner import invoke_agent

        config = replace(AutomationEngineConfig.defaults(), retry_attempts=3)
        for role, key in (
            ("automation_child", "_child_token_budget"),
            ("automation_parent", "_regular_token_budget"),
            ("automation_parent", "_parent_supplement_token_budget"),
        ):
            with (
                self.subTest(key=key),
                patch(
                    "app.automation_config.get_automation_config", return_value=config
                ),
                patch(
                    "app.automation_runner.run_agent_sync",
                    return_value=SimpleNamespace(
                        answer="",
                        error="provider failure",
                        usage={"input_tokens": 100},
                    ),
                ) as runtime,
            ):
                response = invoke_agent(
                    "核验价格",
                    role=role,
                    tools_allowlist=[],
                    context={
                        key: {"input_tokens": 10000, "output_tokens": 1024},
                    },
                )
            self.assertFalse(response["ok"])
            self.assertEqual(runtime.call_count, 1)
            self.assertEqual(response["usage"]["input_tokens"], 100)

    def test_plan_request_cannot_spend_beyond_its_reserved_input(self):
        with (
            patch("app.agent_runtime.chat_completion") as provider,
            patch("app.points.get_balance", return_value=100),
        ):
            result = asyncio.run(
                agent_runtime.run_agent(
                    "flash",
                    "规划任务",
                    role="automation_parent",
                    tools_allowlist=[],
                    context={
                        "_regular_token_budget": {
                            "input_tokens": 1,
                            "output_tokens": 1024,
                        }
                    },
                )
            )
        provider.assert_not_called()
        self.assertIn("regular token allowance exhausted", result.error)
