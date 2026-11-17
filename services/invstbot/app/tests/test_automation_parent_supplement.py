"""Parent recovery uses the real runtime/tool loop; providers are simulated."""

import asyncio
import json
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import automation_orchestrator as orchestrator
from app.agent_runtime import _run_handler, run_agent
from app.automation_parent_supplement import (
    render_supplement_section,
    reserve_parent_capacity,
    supplement_parent,
)
from app.automation_policy import automation_parent_tools_for
from app.orchestration_core import TokenBudget, UsageAccumulator
from app.run_workspace import create_run_workspace
from app.tests import test_automation_orchestrator as fixtures


class ParentSupplementTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.OrchestratorTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        artifacts = patch("app.config.ARTIFACTS_ROOT", Path(self.fixture._tmp.name))
        artifacts.start()
        self.addCleanup(artifacts.stop)
        self.root = create_run_workspace(1, "task-1", "run-1")
        self.fixture.root = self.root
        self.calls = []
        self.fact_value = 42
        self.first_input_tokens = 100
        self.completion_requests = []
        self.empty_model_facts = False
        self.runtime_tools = ["agim_now"]
        self.tool_name = "agim_now"
        self.tool_args = {}
        self.tool_sequence = None
        self.handler = AsyncMock(return_value=(json.dumps({"value": 42}), ""))
        self.gaps = [self.gap("price"), self.gap("news")]
        self.context = {
            "_run_workspace": str(self.root),
            "_automation_config": {"final_reserve_sec": 5},
        }
        self.budget = TokenBudget(
            200_000,
            16_000,
            final_input_reserve=20_000,
            final_output_reserve=4096,
            fallback_input_reserve=20_000,
            fallback_output_reserve=4096,
        )

    @staticmethod
    def gap(dimension):
        return {
            "id": "initial:" + dimension,
            "gap_id": "initial:" + dimension,
            "dimension": dimension,
            "description": "缺少核验数据",
            "severity": "blocking",
            "retryable": True,
            "attempted_request_hashes": [],
        }

    async def invoke(self, prompt, **kwargs):
        self.calls.append(prompt)
        if "主代理补充证据" not in prompt.split("\n", 1)[0]:
            return {"ok": False, "error": "simulated synthesis failure"}
        self.assertEqual(kwargs["role"], "automation_parent")
        self.assertNotIn("dispatch_subagent", kwargs["tools_allowlist"])
        ctx = kwargs["context"]

        async def completion(_backend, _messages, **options):
            self.completion_requests.append((list(_messages), options))
            evidence = ctx["_parent_supplement_observation"]["evidence"]
            sequence = self.tool_sequence or [(self.tool_name, self.tool_args)]
            if len(evidence) < len(sequence):
                name, arguments = sequence[len(evidence)]
                return {
                    "content": "",
                    "finish_reason": "tool_calls",
                    "usage": {
                        "input_tokens": self.first_input_tokens,
                        "output_tokens": 20,
                    },
                    "tool_calls": [
                        {
                            "id": f"parent{len(evidence) + 1}",
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(arguments),
                            },
                        }
                    ],
                }
            return {
                "content": json.dumps(
                    {
                        "facts": []
                        if self.empty_model_facts
                        else [
                            {
                                "dimension": "price",
                                "fact": "主代理确认价格",
                                "value": self.fact_value,
                                "unit": "元",
                                "source": "模拟行情源",
                                "as_of": datetime.now(timezone.utc).isoformat(),
                                "evidence_path": evidence[-1]["path"],
                                "evidence_locator": "/value",
                                "coverage_complete": True,
                            }
                        ]
                    }
                ),
                "finish_reason": "stop",
                "tool_calls": None,
                "usage": {"input_tokens": 100, "output_tokens": 100},
            }

        with (
            patch("app.agent_runtime.chat_completion", side_effect=completion),
            patch("app.agent_runtime._run_handler", new=self.handler),
            patch("app.points.get_balance", return_value=100),
        ):
            result = await run_agent(
                "flash",
                prompt,
                role=kwargs["role"],
                mode=kwargs["mode"],
                max_iter=kwargs["max_iter"],
                max_tokens=4096,
                tools_allowlist=kwargs["tools_allowlist"],
                context=ctx,
            )
        return {
            "ok": not result.error,
            "answer": result.answer,
            "error": result.error,
            "usage": result.usage,
            "tool_names": result.tool_calls,
        }

    def supplement(self, **changes):
        args = {
            "invoke": self.invoke,
            "invoke_agent": orchestrator._invoke,
            "context": self.context,
            "tools": self.runtime_tools,
            "gaps": self.gaps,
            "conflicts": [],
            "goal": "核验 price 与 news",
            "deadline": time.monotonic() + 60,
            "budget": self.budget,
            "usage": UsageAccumulator(),
            "user_id": 1,
        }
        args.update(changes)
        return asyncio.run(supplement_parent(**args))

    def test_every_early_return_has_reason_and_quantities(self):
        cases = [
            ("invoke_missing", {"invoke": None}),
            ("invoke_missing", {"invoke_agent": None}),
            ("no_blocking_gaps", {"gaps": []}),
            ("no_blocking_gaps", {"gaps": [{"severity": "non_blocking"}]}),
            ("deadline_too_close", {"deadline": time.monotonic() + 1}),
            ("no_tools", {"tools": []}),
            ("no_tools", {"tools": ["dispatch_subagent"]}),
            ("insufficient_regular_budget", {"budget": TokenBudget(30_000, 16_000)}),
            ("insufficient_regular_budget", {"budget": TokenBudget(200_000, 4096)}),
        ]
        stop = threading.Event()
        stop.set()
        cases.append(
            ("cancelled", {"context": {**self.context, "_cancel_event": stop}})
        )
        for reason, changes in cases:
            with self.subTest(reason=reason, changes=changes):
                result = self.supplement(**changes)
                self.assertEqual(result["skip_reason"], reason)
                diagnostic = result["diagnostic"]
                self.assertFalse(diagnostic["invoked"])
                for key in (
                    "seconds",
                    "blocking_count",
                    "allowance",
                    "input_limit",
                    "output_limit",
                    "tool_count",
                    "response_has_answer",
                    "response_has_error",
                ):
                    self.assertIn(key, diagnostic)
        with patch.object(self.budget, "reserve", return_value=None):
            self.assertEqual(self.supplement()["skip_reason"], "reservation_denied")
        self.handler.assert_not_awaited()

    def test_terminal_response_diagnostics(self):
        for response, reason in [
            ({}, "empty_response"),
            (None, "empty_response"),
            ({"answer": "{}"}, "no_facts"),
            ({"answer": "invalid"}, "no_facts"),
            ({"error": "provider failed"}, "response_error"),
        ]:
            with self.subTest(reason=reason):
                result = self.supplement(
                    invoke_agent=AsyncMock(return_value=response), budget=None
                )
                self.assertEqual(result["skip_reason"], reason)
                self.assertTrue(result["diagnostic"]["invoked"])
                self.assertEqual(
                    result["diagnostic"]["response_has_error"],
                    bool((response or {}).get("error")),
                )

    def test_default_time_reserve_allows_sixty_seconds_remaining(self):
        self.context["_automation_config"] = {"final_reserve_sec": 90}
        result = self.supplement()
        self.handler.assert_awaited_once()
        self.assertIsNone(result["skip_reason"])
        self.assertGreater(result["diagnostic"]["seconds"], 29)
        self.assertEqual(
            result["diagnostic"]["seconds"], result["diagnostic"]["final_seconds"]
        )

    def test_run_934_replay_locates_output_exhaustion_and_protects_recovery(self):
        fixture = json.loads(
            (
                Path(__file__).parent / "fixtures/parent_supplement_run_934.json"
            ).read_text()
        )
        snapshot = fixture["budget"]

        def new_budget():
            return TokenBudget(
                input_limit=snapshot["limit"]["input_tokens"],
                output_limit=snapshot["limit"]["output_tokens"],
                final_input_reserve=snapshot["final_reserve"]["input_tokens"],
                final_output_reserve=snapshot["final_reserve"]["output_tokens"],
                fallback_input_reserve=snapshot["fallback_reserve"]["input_tokens"],
                fallback_output_reserve=snapshot["fallback_reserve"]["output_tokens"],
            )

        remaining = (
            datetime.fromisoformat(fixture["deadline_at"])
            - datetime.fromisoformat(fixture["gate_checked_at"])
        ).total_seconds()
        self.context["_automation_config"] = fixture["config"]
        original = new_budget()
        for actual in [fixture["plan_usage"], *fixture["child_usage"].values()]:
            original.commit(
                original.reserve(actual["input_tokens"], actual["output_tokens"]),
                actual,
            )
        result = self.supplement(
            budget=original, gaps=fixture["gaps"], deadline=time.monotonic() + remaining
        )
        self.assertTrue(result["diagnostic"]["invoked"])
        self.assertEqual(result["diagnostic"]["budget_tier"], "supplement")
        self.assertEqual(
            result["diagnostic"]["regular_allowance"],
            {"input_tokens": 85011, "output_tokens": 0},
        )
        self.assertEqual(result["diagnostic"]["seconds"], 45)
        self.assertEqual(result["diagnostic"]["blocking_count"], 6)
        self.handler.assert_awaited_once()
        self.handler.reset_mock()

        repaired = new_budget()
        hold = reserve_parent_capacity(repaired)
        self.assertIsNotNone(hold)
        repaired.commit(repaired.reserve(20_000, 1024), fixture["plan_usage"])
        child_allowance = repaired.allocate_children(2)
        self.assertEqual(child_allowance["output_tokens"], 4501)
        for recorded in fixture["child_usage"].values():
            actual = {**recorded, "output_tokens": child_allowance["output_tokens"]}
            repaired.commit(repaired.reserve(**child_allowance), actual)
        repaired.commit(hold, {})
        self.assertEqual(repaired.allocate_children(1)["output_tokens"], 4096)
        result = self.supplement(
            budget=repaired, gaps=fixture["gaps"], deadline=time.monotonic() + remaining
        )
        self.handler.assert_awaited_once()
        self.assertTrue(result["evidence"])
        self.assertIn("42", result["evidence"][0]["preview"])
        self.assertIn("D 定价因子与历史参照", self.calls[-1])
        self.assertIn("L 产品与买入决策", self.calls[-1])
        self.assertIn("实际利率、美元指数、金银比", self.calls[-1])
        self.assertFalse(repaired.snapshot()["overrun"])

    def test_regular_thirty_thousand_with_production_tools_respects_budget(self):
        self.runtime_tools = [
            t for t in automation_parent_tools_for() if t != "dispatch_subagent"
        ]
        self.budget = TokenBudget(50_000, 8192)
        result = self.supplement()
        # The expanded production tool schemas exceed this turn's remaining input
        # allowance. The runtime must reserve finalization instead of fetching.
        self.handler.assert_not_awaited()
        self.assertEqual(
            result["diagnostic"]["facts_recovery_reason"],
            "supplement_budget_facts_only",
        )
        self.assertEqual(result["diagnostic"]["input_limit"], 30_000)
        self.assertFalse(self.budget.snapshot()["overrun"])

    def test_sufficient_regular_budget_with_production_tools_executes(self):
        self.runtime_tools = [
            t for t in automation_parent_tools_for() if t != "dispatch_subagent"
        ]
        self.budget = TokenBudget(100_000, 8192)
        result = self.supplement()
        self.assertTrue(result["evidence"], result)
        self.handler.assert_awaited_once()

    def test_real_read_run_file_is_persisted_and_verified(self):
        (self.root / "inputs/price.json").write_text('{"value":42}')
        self.runtime_tools = ["read_run_file"]
        self.tool_name = "read_run_file"
        self.tool_args = {"path": "inputs/price.json"}
        self.handler = AsyncMock(wraps=_run_handler)
        result = self.supplement()
        self.handler.assert_awaited_once()
        self.assertIsNone(result["skip_reason"], result)
        self.assertEqual(result["facts"][0]["value"], 42)
        self.assertEqual(result["evidence"][0]["tool"], "read_run_file")
        self.assertEqual(
            json.loads((self.root / result["evidence"][0]["path"]).read_text()),
            {"value": 42},
        )
        self.assertIn("42 元", result["section"])

    def test_reuses_file_then_calls_market_handler_and_keeps_both_sources(self):
        (self.root / "inputs/price.json").write_text('{"value":40}')
        self.runtime_tools = ["read_run_file", "web_quote"]
        self.tool_sequence = [
            ("read_run_file", {"path": "inputs/price.json"}),
            ("web_quote", {"symbol": "GLD", "market": "US"}),
        ]
        self.handler = AsyncMock(wraps=_run_handler)
        # Only the remote transport and LLM are simulated; registry, argument
        # validation, file reader, tool loop, persistence and fact gate are real.
        with patch(
            "app.agent_tools._fin_text", new=AsyncMock(return_value='{"value":42}')
        ) as transport:
            result = self.supplement()
        self.assertEqual(self.handler.await_count, 2)
        transport.assert_awaited_once_with(
            "/api/v1/web/quote",
            {"symbol": "GLD", "market": "US", "source": "auto"},
            extra={"source_path": "/api/v1/web/quote"},
        )
        self.assertEqual(result["tool_names"], ["read_run_file", "web_quote"])
        self.assertEqual(len(result["evidence"]), 3)
        self.assertIn("inputs/price.json", [e["path"] for e in result["evidence"]])
        self.assertEqual(result["facts"][0]["value"], 42)
        self.assertIn("42 元", result["section"])
        self.assertNotIn("：40 元", result["section"])
        self.assertIn("40", result["evidence"][0]["preview"])

    def test_timeout_cancel_and_exception_after_tools_keep_evidence(self):
        for failure, reason in [
            (TimeoutError("provider stalled"), "timeout"),
            (asyncio.CancelledError(), "cancelled"),
            (RuntimeError("provider failed"), "invocation_error"),
        ]:
            with self.subTest(reason=reason):

                async def invoke(prompt, _failure=failure, **kwargs):
                    await self.invoke(prompt, **kwargs)
                    raise _failure

                result = self.supplement(invoke=invoke, budget=None)
                self.assertEqual(result["skip_reason"], reason)
                self.assertTrue(result["evidence"])
                self.assertIn("42", result["evidence"][0]["preview"])
                self.assertTrue(result["usage"])

    def test_task_cancellation_returns_already_observed_evidence(self):
        async def scenario():
            ready = asyncio.Event()

            async def invoke(prompt, **kwargs):
                await self.invoke(prompt, **kwargs)
                ready.set()
                await asyncio.Event().wait()

            task = asyncio.create_task(
                supplement_parent(
                    invoke=invoke,
                    invoke_agent=orchestrator._invoke,
                    context=self.context,
                    tools=self.runtime_tools,
                    gaps=self.gaps,
                    conflicts=[],
                    goal="price",
                    deadline=time.monotonic() + 60,
                    budget=self.budget,
                    usage=UsageAccumulator(),
                    user_id=1,
                )
            )
            await asyncio.wait_for(ready.wait(), timeout=5)
            task.cancel()
            return await task

        result = asyncio.run(scenario())
        self.assertEqual(result["skip_reason"], "cancelled")
        self.assertTrue(result["evidence"])
        self.assertIn("42", result["evidence"][0]["preview"])
        self.assertEqual(result["unsettled_budget_reservation"]["output_tokens"], 4096)

    def test_wait_for_timeout_keeps_observed_evidence(self):
        async def invoke(prompt, **kwargs):
            await self.invoke(prompt, **kwargs)
            await asyncio.Event().wait()

        result = self.supplement(invoke=invoke, deadline=time.monotonic() + 10.05)
        self.assertEqual(result["skip_reason"], "timeout")
        self.assertTrue(result["evidence"])
        self.assertIn("42", result["evidence"][0]["preview"])
        self.assertEqual(result["unsettled_budget_reservation"]["output_tokens"], 4096)

    def test_harness_tools_are_not_parent_supplement_tools(self):
        async def invoke(prompt, **kwargs):
            return {
                "ok": True,
                "answer": "# 核验报告\n\n当前材料不足，数据仍待补齐。",
                "tool_names": ["read_run_file"],
            }

        result = self.finalize(invoke=invoke, unresolved_gaps=[])
        self.assertEqual(result["supplement_tools"], [])
        self.assertEqual(result["report_tools"], ["read_run_file"])
        self.assertEqual(result["parent_supplement"]["skip_reason"], "no_blocking_gaps")

    def finalize(self, **changes):
        args = {
            "usable_results": [],
            "unresolved_gaps": self.gaps,
            "conflicts": [],
            "invoke": self.invoke,
            "user_id": 1,
            "context": self.context,
            "deadline_monotonic": time.monotonic() + 60,
            "usage": UsageAccumulator(),
            "reason": "children partial",
            "original_task_goal": "核验 price 与 news",
            "required_dimensions": ["price", "news"],
            "budget": self.budget,
        }
        args.update(changes)
        with patch(
            "app.automation_orchestrator_finalizer.automation_parent_tools_for",
            return_value=["agim_now"],
        ):
            return asyncio.run(orchestrator.force_finalize(**args))

    def test_parent_runtime_supplements_and_emergency_keeps_evidence(self):
        result = self.finalize()
        self.handler.assert_awaited_once()
        self.assertEqual(result["supplement_tools"], ["agim_now"])
        self.assertEqual(result["method"], "emergency")
        self.assertIn("补充核实数据", result["report"])
        self.assertIn("42 元", result["report"])
        self.assertEqual(
            [gap["dimension"] for gap in result["unresolved_gaps"]], ["news"]
        )
        self.assertFalse(self.budget.snapshot()["overrun"])

    def test_parent_borrows_half_fallback_when_regular_is_empty(self):
        self.budget = TokenBudget(
            40_000,
            8192,
            final_input_reserve=20_000,
            final_output_reserve=4096,
            fallback_input_reserve=20_000,
            fallback_output_reserve=4096,
        )
        result = self.finalize()
        self.handler.assert_awaited_once()
        self.assertEqual(result["supplement_tools"], ["agim_now"])
        self.assertTrue(result["parent_supplement"]["diagnostic"]["invoked"])
        self.assertEqual(
            result["parent_supplement"]["diagnostic"]["input_limit"], 10_000
        )
        self.assertFalse(self.budget.snapshot()["overrun"])

    def test_synthesis_and_distill_both_keep_parent_evidence_and_tool_audit(self):
        for method in ("harness_llm", "distill"):
            with self.subTest(method=method):

                async def invoke(prompt, _method=method, **kwargs):
                    if prompt.startswith("# 主代理补充证据"):
                        return await self.invoke(prompt, **kwargs)
                    if _method == "harness_llm" or kwargs.get("role") == "distill":
                        return {
                            "ok": True,
                            "answer": "# 核验报告\n\n价格已确认，新闻证据仍待补齐。",
                        }
                    return {"ok": False, "answer": ""}

                result = self.finalize(invoke=invoke)
                self.assertEqual(result["method"], method)
                self.assertEqual(result["supplement_tools"], ["agim_now"])
                self.assertIn("补充核实数据", result["report"])
                self.assertIn("42 元", result["report"])

    def test_parent_skips_when_final_time_reserve_would_be_borrowed(self):
        result = self.finalize(deadline_monotonic=time.monotonic() + 6)
        self.handler.assert_not_awaited()
        self.assertEqual(result["supplement_tools"], [])

    def test_parent_conflicts_remain_blocking(self):
        result = self.finalize(conflicts=[{"subject": "price", "metric": "price"}])
        self.assertEqual(len(result["unresolved_gaps"]), 2)
        self.assertIn("补充核实数据", result["report"])

    def test_unverified_parent_claim_keeps_gaps_and_audits_raw_evidence(self):
        self.fact_value = 999
        result = self.finalize()
        self.assertEqual(len(result["unresolved_gaps"]), 2)
        self.assertEqual(result["parent_supplement"]["facts"], [])
        self.assertEqual(result["parent_supplement"]["skip_reason"], "facts_unverified")
        self.assertEqual(
            result["parent_supplement"]["diagnostic"]["rejected_fact_count"], 1
        )
        self.assertIn("42", result["parent_supplement"]["evidence"][0]["preview"])
        self.assertIn("尚待确认", result["report"])
        self.assertNotIn("999", result["report"])

    def test_parent_runtime_exhausted_allowance_returns_candidates_with_reason(self):
        self.budget = TokenBudget(
            60_000,
            16_000,
            final_input_reserve=20_000,
            final_output_reserve=4096,
            fallback_input_reserve=20_000,
            fallback_output_reserve=4096,
        )
        self.first_input_tokens = 19_900
        result = self.finalize()
        self.handler.assert_awaited_once()
        self.assertEqual(result["parent_supplement"]["errors"], [])
        candidates = result["parent_supplement"]["fact_candidates"]
        self.assertTrue(candidates)
        self.assertTrue(candidates[0]["verification_reason"])
        self.assertEqual(candidates[0]["value"], 42)
        self.assertEqual(result["parent_supplement"]["usage"]["input_tokens"], 19_900)
        self.assertFalse(self.budget.snapshot()["overrun"])
        self.assertIn("42", result["parent_supplement"]["evidence"][0]["preview"])

    def test_timed_out_parent_retains_allowance_and_final_reserves(self):
        parent_stop = threading.Event()
        parent_fence = threading.Event()
        parent_fence.set()
        self.context.update({"_cancel_event": parent_stop, "_run_fence": parent_fence})

        async def timeout(prompt, **kwargs):
            if prompt.startswith("# 主代理补充证据"):
                kwargs["context"]["_cancel_event"].set()
                kwargs["context"]["_run_fence"].clear()
                raise asyncio.TimeoutError("provider still in flight")
            return {"ok": False, "answer": ""}

        result = self.finalize(invoke=timeout)
        self.assertIn("parent supplement", " ".join(result["errors"]))
        self.assertEqual(self.budget.snapshot()["reserved"]["input_tokens"], 80_000)
        self.assertFalse(self.budget.snapshot()["overrun"])
        self.assertFalse(parent_stop.is_set())
        self.assertTrue(parent_fence.is_set())

    def test_parent_supplements_two_partial_children_with_one_orchestration_round(self):
        from app.run_workspace import record_tool_output

        entry = record_tool_output(
            self.root, sequence=1, tool_name="web_quote", content='{"value":42}'
        )
        self.runtime_tools = ["read_run_file"]
        self.tool_name = "read_run_file"
        self.tool_args = {"path": entry["path"]}
        self.handler = AsyncMock(wraps=_run_handler)

        async def invoke(prompt, **kwargs):
            if "规划阶段" in prompt:
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {
                            "schema_version": 1,
                            "tasks": [
                                {
                                    "objective": dimension,
                                    "required_dimensions": [dimension],
                                    "target_gap_ids": ["initial:" + dimension],
                                }
                                for dimension in ("price", "news")
                            ],
                        }
                    ),
                }
            if "评估阶段" in prompt:
                return {
                    "ok": True,
                    "answer": json.dumps(
                        {
                            "schema_version": 1,
                            "action": "finalize_partial",
                            "reason": "children partial",
                        }
                    ),
                }
            return await self.invoke(prompt, **kwargs)

        children = []

        async def child(assignment, round_no, child_no, **kwargs):
            children.append((round_no, child_no))
            # Exhaust both child allowances and report an in-flight overrun.
            allowance = kwargs["child_budget"]
            budget = kwargs["budget"]
            reservation = budget.reserve(**allowance)
            self.assertIsNotNone(reservation)
            budget.commit(
                reservation,
                {
                    "input_tokens": allowance["input_tokens"] + 1000,
                    "output_tokens": allowance["output_tokens"] + 100,
                },
            )
            dimension = assignment["required_dimensions"][0]
            result = self.fixture._result(
                round_no=round_no,
                child_no=child_no,
                status="partial",
                fact=False,
                required=[dimension],
                gaps=[self.gap(dimension)],
                objective=assignment["objective"],
            )
            for key in ("subtask_id", "scope_hash", "target_gap_ids"):
                result[key] = assignment[key]
            return orchestrator._write_child_result(Path(result["_child_root"]), result)

        captured = []

        async def capture_supplement(**kwargs):
            value = await supplement_parent(**kwargs)
            # Unknown future fields must also survive finalizer persistence.
            value["audit_extension"] = {"nested": ["preserve", {"all": True}]}
            captured.append(value)
            return value

        with (
            patch(
                "app.automation_orchestrator_finalizer.automation_parent_tools_for",
                return_value=["read_run_file"],
            ),
            patch(
                "app.automation_orchestrator._record_advisory_report_quality",
                wraps=orchestrator._record_advisory_report_quality,
            ) as quality_spy,
            patch(
                "app.automation_parent_supplement.supplement_parent",
                side_effect=capture_supplement,
            ),
        ):
            result = asyncio.run(
                orchestrator.orchestrate_async(
                    {"id": 1},
                    {"data_plan": {}},
                    self.root,
                    "核验 price 与 news",
                    1,
                    {
                        "run_id": "run-1",
                        "task_id": "task-1",
                        "_cancel_event": threading.Event(),
                        "_automation_deadline_monotonic": time.monotonic() + 60,
                    },
                    config=self.fixture._config(
                        final_reserve_sec=5, child_timeout_soft=1, child_timeout_hard=2
                    ),
                    invoke=invoke,
                    child_runner=child,
                )
            )
        self.assertEqual(sorted(children), [(1, 1), (1, 2)])
        quality_facts = [
            fact
            for material in quality_spy.call_args.kwargs["usable_results"]
            for fact in material.get("facts", [])
        ]
        self.assertTrue(any(fact.get("value") == 42 for fact in quality_facts))
        self.assertEqual(len(result["orchestration"]["rounds"]), 1)
        self.handler.assert_awaited_once()
        self.assertIn("42 元", result["answer"])
        self.assertIn("补充核实数据", result["answer"])
        self.assertEqual(
            result["orchestration"]["finalization_supplement_tools"], ["read_run_file"]
        )
        manifest = json.loads((self.root / "manifest.json").read_text())
        self.assertEqual(
            manifest["orchestration"]["supplement_tools"], ["read_run_file"]
        )
        final = json.loads(
            (self.root / "derived/orchestration/finalization.json").read_text()
        )
        self.assertEqual(final["supplement_tools"], ["read_run_file"])
        supplement = final["parent_supplement"]
        self.assertEqual(supplement, captured[0])
        self.assertIsNone(supplement["skip_reason"])
        self.assertTrue(supplement["diagnostic"]["invoked"])
        self.assertEqual(supplement["diagnostic"]["allowance"]["output_tokens"], 4096)
        self.assertEqual(supplement["diagnostic"]["verified_fact_count"], 1)
        self.assertEqual(supplement["facts"][0]["value"], 42)
        self.assertTrue(supplement["evidence"])
        self.assertTrue(supplement["usage"])
        self.assertIn(supplement["section"], result["answer"])
        self.assertFalse(final["budget"]["overrun"])

    def run_935_fixture(self):
        return json.loads(
            (
                Path(__file__).parent / "fixtures/parent_supplement_run_935.json"
            ).read_text()
        )

    def replay_run_935_quote(self, *, production_budget=False, evaluation_time=None):
        fixture = self.run_935_fixture()
        (self.root / "inputs/price.json").write_text(json.dumps(fixture["quote"]))
        self.runtime_tools = ["read_run_file"]
        self.tool_name = "read_run_file"
        self.tool_args = {"path": "inputs/price.json"}
        self.handler = AsyncMock(wraps=_run_handler)
        # Only 100 input tokens remain after the first observed tool batch:
        # even a compact provider call cannot fit. Recover from the actual file.
        self.first_input_tokens = 19_900
        self.budget = TokenBudget(
            60_000,
            16_000,
            final_input_reserve=20_000,
            final_output_reserve=4096,
            fallback_input_reserve=20_000,
            fallback_output_reserve=4096,
        )
        if production_budget:
            snapshot = fixture["budget_before"]
            self.budget = TokenBudget(
                snapshot["limit"]["input_tokens"],
                snapshot["limit"]["output_tokens"],
                final_input_reserve=snapshot["final_reserve"]["input_tokens"],
                final_output_reserve=snapshot["final_reserve"]["output_tokens"],
                fallback_input_reserve=snapshot["fallback_reserve"]["input_tokens"],
                fallback_output_reserve=snapshot["fallback_reserve"]["output_tokens"],
            )
            self.budget.commit(
                self.budget.reserve(**snapshot["actual"]), snapshot["reported_actual"]
            )
            self.first_input_tokens = fixture["first_usage"]["input_tokens"]
            self.runtime_tools = automation_parent_tools_for()
            self.empty_model_facts = True
        with patch("app.automation_parent_supplement.datetime") as clock:
            clock.now.return_value = datetime.fromisoformat(
                evaluation_time or fixture["as_of"]
            )
            result = self.supplement(
                gaps=fixture["gaps"], run_files=[{"path": "inputs/price.json"}]
            )
        return fixture, result

    def test_run_935_recorded_allowance_and_usage_close_with_file_only_tools(self):
        _, result = self.replay_run_935_quote(production_budget=True)
        self.assertEqual(result["diagnostic"]["allowance"]["input_tokens"], 155_064)
        self.assertEqual(result["diagnostic"]["input_limit"], 80_000)
        self.assertEqual(result["diagnostic"]["tool_count"], 1)
        self.assertEqual(result["tool_names"], ["read_run_file"])
        self.assertEqual(len(result["facts"]), 4)
        self.assertEqual(result["usage"]["input_tokens"], 37_957)
        self.assertFalse(self.budget.snapshot()["overrun"])

    def test_budget_boundary_uses_small_facts_only_request(self):
        self.first_input_tokens = 75_000
        result = self.supplement()
        self.assertEqual(len(self.completion_requests), 2)
        messages, options = self.completion_requests[-1]
        self.assertIsNone(options["tools"])
        self.assertLessEqual(
            len(json.dumps([messages, None], ensure_ascii=False).encode()) + 1024, 5000
        )
        self.assertEqual(result["facts"][0]["value"], 42)
        self.assertEqual(
            result["diagnostic"]["facts_recovery_reason"],
            "supplement_budget_facts_only",
        )
        self.assertEqual(result["errors"], [])
        self.assertFalse(self.budget.snapshot()["overrun"])

    def test_facts_only_provider_cannot_reopen_tool_loop(self):
        self.first_input_tokens = 75_000
        self.tool_sequence = [("agim_now", {}), ("agim_now", {})]
        result = self.supplement()
        self.handler.assert_awaited_once()
        self.assertEqual(len(self.completion_requests), 2)
        self.assertEqual(result["errors"], [])
        self.assertTrue(result["fact_candidates"])
        self.assertFalse(self.budget.snapshot()["overrun"])

    def test_optional_section_cannot_force_emergency_on_valid_distill(self):
        fixture, supplement = self.replay_run_935_quote()
        supplement["section"] = (
            "## 主代理补充证据\n\n- evidence_path: derived/result.json"
        )

        async def invoke(prompt, **kwargs):
            if kwargs["role"] == "distill":
                return {"ok": True, "answer": fixture["baseline_report"]}
            return {"ok": False, "answer": ""}

        with patch(
            "app.automation_parent_supplement.supplement_parent",
            new=AsyncMock(return_value=supplement),
        ):
            result = self.finalize(invoke=invoke)
        self.assertEqual(result["method"], "distill")
        self.assertEqual(result["report"], fixture["baseline_report"])
        self.assertEqual(
            supplement["diagnostic"]["section_omitted_reason"], "artifact_validation"
        )

    def test_run_935_real_material_verifies_facts_when_no_request_fits(self):
        fixture, result = self.replay_run_935_quote()
        self.handler.assert_awaited_once()
        self.assertEqual(len(self.completion_requests), 1)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(result["facts"]), 4)
        fact = result["facts"][0]
        self.assertEqual(fact["value"], fixture["quote"]["items"][0]["last"])
        self.assertEqual(fact["as_of"], fixture["quote"]["items"][0]["time"])
        self.assertEqual(fact["evidence_locator"], "/items/0/last")
        self.assertTrue((self.root / fact["evidence_path"]).is_file())
        self.assertEqual(result["resolved_dimensions"], [])
        self.assertEqual(
            result["diagnostic"]["facts_recovery_reason"],
            "supplement_budget_facts_only",
        )
        self.assertEqual(self.budget.snapshot()["reserved"]["input_tokens"], 0)
        self.assertFalse(self.budget.snapshot()["overrun"])
        print(
            f"run935 replay: verified_facts={len(result['facts'])}, first_value={fact['value']}, errors={result['errors']}"
        )

    def test_recovered_stale_quotes_remain_candidates_with_reason(self):
        _, result = self.replay_run_935_quote(
            evaluation_time="2026-10-10T13:00:00+00:00"
        )
        self.assertEqual(result["facts"], [])
        self.assertTrue(result["fact_candidates"])
        self.assertTrue(
            all(
                c["verification_reason"] == "stale_beyond_freshness"
                for c in result["fact_candidates"]
            )
        )
        self.assertEqual(result["resolved_dimensions"], [])

    def test_run_935_section_is_bounded_deduplicated_and_has_complete_metadata(self):
        from app.report_quality import evaluate_report_quality

        fixture, result = self.replay_run_935_quote()
        facts = [
            {**result["facts"][0], "fact": f"产品{name}最新成交价"}
            for name in "ABCDEFGHIJKL"
        ] * 12
        evidence = [
            {"tool": tool, "preview": fixture["old_section"]}
            for tool in (
                "read_run_file",
                "web_quote",
                "news",
                "web_search",
                "other",
                "other",
            )
        ] * 10
        section = render_supplement_section(facts, evidence)
        lines = [line for line in section.splitlines() if line.startswith("- ")]
        self.assertLessEqual(len(lines), 6)
        self.assertEqual(len(lines), 6)
        self.assertEqual(len(lines), len(set(lines)))
        self.assertLess(len(section), 1600)
        self.assertNotIn("待核验，原缺口保留", section)
        self.assertNotIn('"source"', section)
        quality = evaluate_report_quality(
            section, "报价核验", [], {}, [{"facts": facts}], [], "distill"
        )
        warnings = quality["breakdown"]["data_presentation"]["warnings"]
        self.assertFalse(
            any(
                w.startswith(
                    (
                        "repeated_content",
                        "numeric_metadata_incomplete",
                        "numeric_traceability_low",
                    )
                )
                for w in warnings
            ),
            warnings,
        )
        pending = render_supplement_section([], evidence)
        lines = [line for line in pending.splitlines() if line.startswith("- ")]
        self.assertLessEqual(len(lines), 6)
        self.assertTrue(all(len(line) <= 120 for line in lines))
        self.assertEqual(len(lines), len(set(lines)))
        self.assertNotIn('"source"', pending)

    def test_run_935_distill_quality_beats_run_934_baseline_and_appends_once(self):
        from app.report_quality import evaluate_report_quality

        fixture, supplement = self.replay_run_935_quote()
        baseline = fixture["baseline_report"]
        calls = []

        async def invoke(prompt, **kwargs):
            calls.append((kwargs["role"], prompt))
            if kwargs["role"] == "distill":
                # Simulate a writer retaining the already present section.
                return {"ok": True, "answer": baseline + "\n\n" + supplement["section"]}
            return {"ok": False, "answer": ""}

        with patch(
            "app.automation_parent_supplement.supplement_parent",
            new=AsyncMock(return_value=supplement),
        ):
            result = self.finalize(invoke=invoke)
        self.assertEqual(result["method"], "distill")
        self.assertEqual(result["report"].count("## 补充核实数据"), 1)
        self.assertNotIn(fixture["old_section"], calls[0][1])
        args = fixture["quality_args"]
        before = evaluate_report_quality(baseline, **args)
        self.assertEqual(before["quality_score"], fixture["baseline_quality"])
        args["accepted_materials"].append({"facts": supplement["facts"]})
        after = evaluate_report_quality(result["report"], **args)
        self.assertGreaterEqual(after["quality_score"], before["quality_score"])
        self.assertEqual(after["band"], "pass")
        self.assertGreaterEqual(
            after["breakdown"]["data_presentation"]["score"],
            before["breakdown"]["data_presentation"]["score"],
        )
        self.assertFalse(
            any(
                w.startswith("repeated_content")
                for w in after["breakdown"]["data_presentation"]["warnings"]
            )
        )
        print(
            f"quality replay: baseline={before['quality_score']}/{before['band']}, supplemented={after['quality_score']}/{after['band']}, method={result['method']}"
        )


if __name__ == "__main__":
    unittest.main()
