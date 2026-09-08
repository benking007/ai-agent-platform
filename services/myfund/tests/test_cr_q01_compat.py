# -*- coding: utf-8 -*-
"""CR-Q01 extraction compatibility and concurrency regression tests."""
from __future__ import annotations

import asyncio
import inspect
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("DB_ENGINE", "sqlite")
os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import agent_orchestrator as facade  # noqa: E402
from app import chat_orchestration_planning as planning  # noqa: E402
from app import deep_research as implementation  # noqa: E402
from app import orchestration_shared as shared  # noqa: E402
from app.agent_child_registry import ChildExecutionRegistry  # noqa: E402
from app.agent_runtime import AgentResult  # noqa: E402
from app.orchestration_core import TokenBudget, UsageAccumulator  # noqa: E402


class DeepResearchFacadeTests(unittest.TestCase):
    def test_legacy_constants_remain_exported(self):
        for name in (
            "ASSET_RE",
            "DECOMPOSE_SYSTEM",
            "DEEP_INTENT_RE",
            "JUDGE_SYSTEM",
            "RESEARCH_CONTEXT_LIMIT",
        ):
            self.assertIs(getattr(facade, name), getattr(implementation, name))

    def test_legacy_dependency_patch_paths_still_apply(self):
        decompose = AsyncMock(
            return_value=[
                {"topic": "公告", "tools_hint": "announcements"},
                {"topic": "资金", "tools_hint": "moneyflow"},
            ]
        )
        run_agent = AsyncMock(
            return_value=AgentResult(
                answer="结论",
                usage={"prompt_tokens": 1, "completion_tokens": 1},
            )
        )
        judge = AsyncMock(return_value={"hit": True, "reason": "数字自洽"})

        with (
            patch.object(facade, "_decompose_subtasks", decompose),
            patch.object(facade, "run_agent", run_agent),
            patch.object(facade, "_judge_answer", judge),
        ):
            result = asyncio.run(
                facade.run_deep_research(
                    "flash",
                    "全面分析股票 600519",
                    context={},
                )
            )

        self.assertEqual(result.answer, "结论")
        decompose.assert_awaited_once()
        self.assertEqual(run_agent.await_count, 3)
        judge.assert_awaited_once()

    def test_implementation_dependency_patch_path_still_applies(self):
        completion = AsyncMock(
            return_value={
                "content": (
                    '[{"topic":"公告","tools_hint":"announcements"},'
                    '{"topic":"资金","tools_hint":"moneyflow"}]'
                ),
                "usage": {"prompt_tokens": 0, "completion_tokens": 0},
            }
        )
        with patch.object(implementation, "chat_completion", completion):
            subtasks = asyncio.run(
                implementation._decompose_subtasks(
                    "分析", facade._empty_usage(), None
                )
            )
        self.assertEqual([item["topic"] for item in subtasks], ["公告", "资金"])
        completion.assert_awaited_once()


class OrchestrationSplitCompatibilityTests(unittest.TestCase):
    @staticmethod
    def _run_planner() -> dict:
        context = {
            "_automation_config": {"child_cap": 1},
            "_research_decision": {
                "required_dimensions": ["估值"],
                "initial_child_count": 1,
            },
            "_feasibility_estimate": {},
        }
        budget = TokenBudget(
            100_000,
            20_000,
            final_input_reserve=0,
            final_output_reserve=0,
        )
        allocation = SimpleNamespace(
            child={"input_tokens": 10_000, "output_tokens": 2_000}
        )
        return asyncio.run(
            planning._plan_orchestrated_chat(
                "分析 600519 的估值",
                ["600519"],
                context=context,
                budget=budget,
                usage=facade._empty_usage(),
                usage_ledger=UsageAccumulator(),
                allocation=allocation,
                tool_groups={},
            )
        )

    def test_facade_reexports_shared_and_planning_boundaries(self):
        for name in (
            "_assess_child_result",
            "_child_material_contract",
            "_context_phase_timeout",
            "_emit_child_complete_card",
            "_emit_child_started_card",
            "_extract_json_object",
            "_public_label",
            "_public_text",
            "_summarize_backend",
            "_with_specialist_terminal_counts",
        ):
            self.assertIs(getattr(facade, name), getattr(shared, name))
            self.assertIs(getattr(implementation, name), getattr(shared, name))
        for name in (
            "ORCHESTRATED_PLANNER_SYSTEM",
            "_chat_acceptance_contract",
            "_normalize_chat_plan",
            "_plan_orchestrated_chat",
            "_single_fast_path_eligible",
        ):
            self.assertIs(getattr(facade, name), getattr(planning, name))

    def test_extracted_modules_do_not_depend_on_orchestrator_facades(self):
        shared_source = inspect.getsource(shared)
        planning_source = inspect.getsource(planning)
        deep_source = inspect.getsource(implementation)

        self.assertNotIn("from .agent_orchestrator", shared_source)
        self.assertNotIn("from .deep_research", shared_source)
        self.assertNotIn("from .agent_orchestrator", planning_source)
        self.assertNotIn("from .deep_research", planning_source)
        self.assertNotIn("from .agent_orchestrator", deep_source)
        self.assertNotIn("from .chat_orchestration_planning", deep_source)

    def test_planner_honors_facade_and_implementation_patch_paths(self):
        response = {
            "content": (
                '{"tasks":[{"public_label":"估值核验","objective":"核验估值",'
                '"named_dimensions":["估值"],"suggested_tools":[]}]}'
            ),
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        facade_completion = AsyncMock(return_value=response)
        with patch.object(facade, "chat_completion", facade_completion):
            facade_plan = self._run_planner()
        facade_completion.assert_awaited_once()

        direct_completion = AsyncMock(return_value=response)
        with patch.object(planning, "chat_completion", direct_completion):
            direct_plan = self._run_planner()
        direct_completion.assert_awaited_once()

        self.assertEqual(facade_plan["tasks"], direct_plan["tasks"])
        self.assertEqual(facade_plan["packet_coverage"]["missing_dimensions"], [])

    def test_facade_source_stays_below_three_thousand_lines(self):
        with open(facade.__file__, encoding="utf-8") as handle:
            self.assertLess(len(handle.readlines()), 3_000)


class DeepResearchSemaphoreTests(unittest.TestCase):
    @staticmethod
    def _exercise_loop() -> tuple[asyncio.Semaphore, int]:
        async def run() -> tuple[asyncio.Semaphore, int]:
            sem = implementation._deep_sub_sem()
            active = 0
            maximum = 0

            async def worker() -> None:
                nonlocal active, maximum
                async with sem:
                    active += 1
                    maximum = max(maximum, active)
                    await asyncio.sleep(0.01)
                    active -= 1

            await asyncio.gather(*(worker() for _ in range(3)))
            return sem, maximum

        return asyncio.run(run())

    def test_semaphore_is_reused_per_loop_but_not_across_loops(self):
        first, first_max = self._exercise_loop()
        second, second_max = self._exercise_loop()
        self.assertIsNot(first, second)
        self.assertEqual(first_max, 2)
        self.assertEqual(second_max, 2)


class ChildExecutionRegistryTests(unittest.TestCase):
    def test_cancel_all_stops_and_joins_registered_thread(self):
        registry = ChildExecutionRegistry()
        stop = threading.Event()
        thread = threading.Thread(target=stop.wait, daemon=True)
        registry.register_thread(thread, stop)
        thread.start()
        self.assertEqual(registry.snapshot()["active_threads"], 1)

        snapshot = registry.cancel_all(join_timeout=0.5)

        self.assertTrue(stop.is_set())
        self.assertEqual(snapshot["active_threads"], 0)
        registry.unregister_thread(thread)

    def test_cancel_all_cancels_registered_task(self):
        async def run() -> None:
            registry = ChildExecutionRegistry()
            task = registry.register_task(asyncio.create_task(asyncio.Event().wait()))
            await asyncio.sleep(0)
            registry.cancel_all()
            with self.assertRaises(asyncio.CancelledError):
                await task
            registry.unregister_task(task)
            self.assertEqual(registry.snapshot()["active_tasks"], 0)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
