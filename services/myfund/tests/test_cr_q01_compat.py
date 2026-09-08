# -*- coding: utf-8 -*-
"""CR-Q01 extraction compatibility and concurrency regression tests."""
from __future__ import annotations

import asyncio
import inspect
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

os.environ.setdefault("DB_ENGINE", "sqlite")
os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app import agent_orchestrator as facade  # noqa: E402
from app import agent_runtime as runtime_facade  # noqa: E402
from app import agent_runtime_context as runtime_implementation  # noqa: E402
from app import agent_tool_helpers as tool_helpers_implementation  # noqa: E402
from app import agent_tools as tools_facade  # noqa: E402
from app import agent_tools_web as web_implementation  # noqa: E402
from app import automation_orchestrator as automation_facade  # noqa: E402
from app import automation_orchestrator_rounds as rounds_implementation  # noqa: E402
from app import chat as chat_facade  # noqa: E402
from app import chat_ask_user as ask_user_implementation  # noqa: E402
from app import chat_auto_command as auto_command_implementation  # noqa: E402
from app import chat_event_parser as event_parser_implementation  # noqa: E402
from app import chat_persistence as persistence_implementation  # noqa: E402
from app import chat_orchestration_planning as planning  # noqa: E402
from app import deep_research as implementation  # noqa: E402
from app import orchestration_shared as shared  # noqa: E402
from app import automation_policy, orchestration_core, validation_contracts  # noqa: E402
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


class BidirectionalMonkeypatchCompatibilityTests(unittest.TestCase):
    @staticmethod
    def _normalize_plan() -> dict:
        return planning._normalize_chat_plan(
            (
                '{"tasks":[{"public_label":"估值核验","objective":"核验估值",'
                '"named_dimensions":["估值"],"suggested_tools":[],'
                '"require_source_fallback":false}]}'
            ),
            SimpleNamespace(child={"input_tokens": 100, "output_tokens": 20}),
        )

    @staticmethod
    def _constrain_verdict() -> dict:
        return rounds_implementation.constrain_verdict(
            {},
            {},
            round_no=1,
            max_rounds=1,
            completed_scopes=set(),
            completed_gaps=set(),
            child_count=1,
        )

    def test_auto_command_regex_patch_is_bidirectional(self):
        facade_regex = Mock()
        facade_regex.match.return_value = None
        with patch.object(chat_facade, "_AUTO_COMMAND_RE", facade_regex):
            self.assertEqual(
                auto_command_implementation.parse_auto_command("@auto 分析"),
                ("@auto 分析", None),
            )
        facade_regex.match.assert_called_once_with("@auto 分析")

        implementation_regex = Mock()
        implementation_regex.match.return_value = None
        with patch.object(
            auto_command_implementation,
            "_AUTO_COMMAND_RE",
            implementation_regex,
        ):
            self.assertEqual(
                chat_facade.parse_auto_command("@auto 分析"),
                ("@auto 分析", None),
            )
        implementation_regex.match.assert_called_once_with("@auto 分析")

    def test_runtime_budget_cap_patch_is_bidirectional(self):
        with patch.object(runtime_facade, "_apply_budget_caps") as facade_caps:
            runtime_implementation._manage_context(
                [{"role": "user", "content": "facade"}],
                compress_limit=100,
                hard_limit=100,
            )
        facade_caps.assert_called_once()

        with patch.object(
            runtime_implementation,
            "_apply_budget_caps",
        ) as implementation_caps:
            runtime_facade._manage_context(
                [{"role": "user", "content": "implementation"}],
                compress_limit=100,
                hard_limit=100,
            )
        implementation_caps.assert_called_once()

    def test_runtime_message_size_patch_is_bidirectional(self):
        facade_messages = [{"role": "user", "content": "facade" * 40}]
        with patch.object(
            runtime_facade,
            "_messages_chars",
            return_value=0,
        ) as facade_size:
            runtime_implementation._manage_context(
                facade_messages,
                compress_limit=1,
                hard_limit=1,
            )
        facade_size.assert_called()
        self.assertEqual(facade_messages[0]["content"], "facade" * 40)

        implementation_messages = [
            {"role": "user", "content": "implementation" * 40}
        ]
        with patch.object(
            runtime_implementation,
            "_messages_chars",
            return_value=0,
        ) as implementation_size:
            runtime_facade._manage_context(
                implementation_messages,
                compress_limit=1,
                hard_limit=1,
            )
        implementation_size.assert_called()
        self.assertEqual(
            implementation_messages[0]["content"],
            "implementation" * 40,
        )

    def test_runtime_history_size_patch_is_bidirectional(self):
        history = [
            {"role": "user", "content": f"turn-{index}"}
            for index in range(4)
        ]
        with patch.object(
            runtime_facade,
            "_messages_chars",
            return_value=runtime_implementation.HISTORY_CHAR_LIMIT,
        ) as facade_size:
            prepared = runtime_implementation._prepare_history(history)
        facade_size.assert_called()
        self.assertEqual([item["content"] for item in prepared], ["turn-3"])

        with patch.object(
            runtime_implementation,
            "_messages_chars",
            return_value=runtime_implementation.HISTORY_CHAR_LIMIT,
        ) as implementation_size:
            prepared = runtime_facade._prepare_history(history)
        implementation_size.assert_called()
        self.assertEqual([item["content"] for item in prepared], ["turn-3"])

    def test_verdict_implementation_patch_is_bidirectional(self):
        facade_result = {"source": "facade"}
        with patch.object(
            automation_facade,
            "_constrain_verdict_impl",
            return_value=facade_result,
        ) as facade_impl:
            self.assertIs(self._constrain_verdict(), facade_result)
        facade_impl.assert_called_once()

        implementation_result = {"source": "implementation"}
        with patch.object(
            rounds_implementation,
            "_constrain_verdict_impl",
            return_value=implementation_result,
        ) as implementation_impl:
            result = automation_facade.constrain_verdict(
                {},
                {},
                round_no=1,
                max_rounds=1,
                completed_scopes=set(),
                completed_gaps=set(),
                child_count=1,
            )
        self.assertIs(result, implementation_result)
        implementation_impl.assert_called_once()

    def test_chat_child_tools_patch_is_bidirectional(self):
        with patch.object(
            facade,
            "_chat_child_tools",
            return_value=[],
        ) as facade_tools:
            self._normalize_plan()
        facade_tools.assert_called_once_with(None)

        with patch.object(
            planning,
            "_chat_child_tools",
            return_value=[],
        ) as implementation_tools:
            facade._normalize_chat_plan(
                (
                    '{"tasks":[{"public_label":"估值核验","objective":"核验估值",'
                    '"named_dimensions":["估值"],"suggested_tools":[],'
                    '"require_source_fallback":false}]}'
                ),
                SimpleNamespace(child={"input_tokens": 100, "output_tokens": 20}),
            )
        implementation_tools.assert_called_once_with(None)

    def test_artifact_parser_patch_is_bidirectional(self):
        artifact = {"title": "已有", "md_rel": "old.md", "html_rel": "old.html"}
        with patch.object(
            chat_facade,
            "_artifact_from_events",
            return_value=artifact,
        ) as facade_parser:
            self.assertIsNone(
                persistence_implementation._append_artifact_if_missing([], artifact)
            )
        facade_parser.assert_called_once_with([])

        with patch.object(
            persistence_implementation,
            "_artifact_from_events",
            return_value=artifact,
        ) as implementation_parser:
            self.assertIsNone(
                chat_facade._append_artifact_if_missing([], artifact)
            )
        implementation_parser.assert_called_once_with([])

    def test_web_search_patch_is_bidirectional(self):
        facade_wrapper = tools_facade._h_web_search
        facade_search = AsyncMock(return_value="facade")
        with patch.object(tools_facade, "_h_web_search", facade_search):
            self.assertEqual(
                asyncio.run(facade_wrapper({"query": "facade"})),
                "facade",
            )
        facade_search.assert_awaited_once_with({"query": "facade"})

        implementation_search = AsyncMock(return_value="implementation")
        with patch.object(
            web_implementation,
            "_h_web_search",
            implementation_search,
        ):
            self.assertEqual(
                asyncio.run(tools_facade._h_web_search({"query": "implementation"})),
                "implementation",
            )
        implementation_search.assert_awaited_once_with({"query": "implementation"})

    def test_agent_tools_round_nums_patch_affects_compact_json(self):
        patched_payload = {"patched": True}
        with patch(
            "app.agent_tools._round_nums",
            return_value=patched_payload,
        ) as round_nums:
            result = tools_facade.compact_json({"value": 1.123456789})

        self.assertEqual(result, '{"patched":true}')
        round_nums.assert_called_once_with({"value": 1.123456789})

        implementation_payload = {"implementation": True}
        with patch.object(
            tool_helpers_implementation,
            "_round_nums",
            return_value=implementation_payload,
        ) as implementation_round_nums:
            implementation_result = tools_facade.compact_json({"value": 2.0})

        self.assertEqual(implementation_result, '{"implementation":true}')
        implementation_round_nums.assert_called_once_with({"value": 2.0})

    def test_chat_ask_user_view_implementation_patch_not_shadowed_by_facade(self):
        patched_view = {"question": "implementation patched"}
        with patch.object(
            ask_user_implementation,
            "_ask_user_view",
            return_value=patched_view,
        ) as implementation_view:
            result = ask_user_implementation._ask_user_from_events(
                [{"kind": "ask_user", "question": "原问题"}]
            )

        self.assertIs(result, patched_view)
        implementation_view.assert_called_once_with(
            {
                "question": "原问题",
                "choices": [],
                "allow_custom": True,
                "answered": None,
            }
        )

        facade_view_result = {"question": "facade patched"}
        with patch.object(
            chat_facade,
            "_ask_user_view",
            return_value=facade_view_result,
        ) as facade_view:
            result = ask_user_implementation._ask_user_from_events(
                [{"kind": "ask_user", "question": "facade 原问题"}]
            )

        self.assertIs(result, facade_view_result)
        facade_view.assert_called_once()

    def test_agent_orchestrator_public_text_patch_affects_shared_public_label(self):
        with patch.object(
            facade,
            "_public_text",
            return_value="facade label",
        ) as facade_public_text:
            self.assertEqual(shared._public_label("原标签"), "facade label")

        facade_public_text.assert_called_once_with(
            "原标签",
            fallback="分项研究",
        )

        with patch.object(
            shared,
            "_public_text",
            return_value="implementation label",
        ) as implementation_public_text:
            self.assertEqual(facade._public_label("原标签"), "implementation label")

        implementation_public_text.assert_called_once_with(
            "原标签",
            fallback="分项研究",
        )

    def test_agent_tools_web_search_wraps_original_without_recursion(self):
        original = tools_facade._h_web_search
        implementation_search = AsyncMock(return_value="wrapped search")
        with (
            patch.object(
                web_implementation,
                "_h_web_search",
                implementation_search,
            ),
            patch.object(
                tools_facade,
                "_h_web_search",
                wraps=original,
            ) as wrapped_search,
        ):
            result = asyncio.run(
                tools_facade._h_web_search({"query": "wrap search"})
            )

        self.assertEqual(result, "wrapped search")
        wrapped_search.assert_awaited_once_with({"query": "wrap search"})
        implementation_search.assert_awaited_once_with({"query": "wrap search"})

    def test_agent_tools_web_fetch_wraps_original_without_recursion(self):
        original = tools_facade._h_web_fetch
        implementation_fetch = AsyncMock(return_value="wrapped fetch")
        with (
            patch.object(
                web_implementation,
                "_h_web_fetch",
                implementation_fetch,
            ),
            patch.object(
                tools_facade,
                "_h_web_fetch",
                wraps=original,
            ) as wrapped_fetch,
        ):
            result = asyncio.run(
                tools_facade._h_web_fetch({"url": "https://example.com"})
            )

        self.assertEqual(result, "wrapped fetch")
        wrapped_fetch.assert_awaited_once_with({"url": "https://example.com"})
        implementation_fetch.assert_awaited_once_with(
            {"url": "https://example.com"}
        )


class HistoricalFacadeSymbolTests(unittest.TestCase):
    def test_chat_reexports_historical_low_risk_helpers(self):
        for name in (
            "_AUTO_COMMAND_PREFIX_RE",
            "_AUTO_META_CRON_RE",
            "_AUTO_META_DAILY_RE",
            "_AUTO_META_FIELDS",
            "_AUTO_META_INTERVAL_RE",
            "_AUTO_META_SCHEDULE_TYPES",
        ):
            self.assertIs(
                getattr(chat_facade, name),
                getattr(auto_command_implementation, name),
                name,
            )
        for name in (
            "_MEANINGFUL_CHAR_RE",
            "_MODEL_LOG_RE",
            "_PLACEHOLDER_REASON_RE",
            "_TRACE_ICON_RE",
            "_TRACE_PREFIX_RE",
            "_is_meaningful_reason_text",
            "_is_placeholder_event",
            "_merge_reason_event",
            "_reason_core_text",
            "_reason_texts_related",
        ):
            self.assertIs(
                getattr(chat_facade, name),
                getattr(event_parser_implementation, name),
                name,
            )

    def test_orchestrator_facades_reexport_historical_low_risk_symbols(self):
        for name in (
            "_CHILD_DATA_FAILURE_RULES",
            "_CHILD_DIAGNOSTIC_IGNORED_TOOLS",
            "_CHILD_GENERIC_COMPLETION_RE",
            "_CHILD_OPERATIONAL_TEXT_RE",
            "_CHILD_RESULT_SIGNAL_RE",
            "_FINANCIAL_METRIC_RE",
            "_INFERENCE_DISCLOSURE_RE",
            "_JSON_OBJECT_RE",
            "_PUBLIC_INTERNAL_RE",
            "_child_diagnostic_text",
            "_is_substantive_child_finding",
            "_strip_fence",
        ):
            self.assertIs(getattr(facade, name), getattr(shared, name), name)
        for name in (
            "_JSON_ARRAY_RE",
            "_build_research_block",
            "_deep_sub_sem",
            "_forward_event",
            "_prefixed_label",
        ):
            self.assertIs(getattr(facade, name), getattr(implementation, name), name)

        automation_exports = {
            "ARTIFACT_TYPES": validation_contracts.ARTIFACT_TYPES,
            "AUTOMATION_FRESHNESS_DAYS": automation_policy.AUTOMATION_FRESHNESS_DAYS,
            "VERDICT_ACTIONS": orchestration_core.VERDICT_ACTIONS,
            "decide_adaptive_research": orchestration_core.decide_adaptive_research,
        }
        for name, value in automation_exports.items():
            self.assertIs(getattr(automation_facade, name), value, name)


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
