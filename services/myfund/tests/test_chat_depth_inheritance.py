"""Retired chat depth inheritance and explicit-decision compatibility."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.agent_runtime import AgentResult
from app.chat import _resolve_session_mode, _run_chat_agent_job
from app.db import ensure_chat_job_table, insert_chat_job
from app.jobs import JobHandle
from app.orchestration_core import (
    ResearchDepth,
    decide_adaptive_research,
    detect_explicit_research_depth,
    retarget_research_decision,
)


def _usage() -> dict[str, int]:
    return {
        "input_tokens": 1,
        "output_tokens": 1,
        "cached_input_tokens": 0,
        "prompt_cache_miss_tokens": 1,
    }


class SessionDepthRetirementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        ensure_chat_job_table(self.conn, _force=True)
        self.session_id = "depth-session"
        self.job_number = 0

    def tearDown(self) -> None:
        self.conn.close()

    def _store(self, decision) -> None:
        self.job_number += 1
        insert_chat_job(
            self.conn,
            self.session_id,
            f"depth-job-{self.job_number}",
            "prior prompt",
            "flash",
            "adaptive",
            research_decision=decision.as_dict(),
        )

    def _resolve(self, message: str, **kwargs):
        return _resolve_session_mode(self.conn, self.session_id, message, **kwargs)[2]

    def test_continue_never_inherits_prior_research_depth(self) -> None:
        focused = decide_adaptive_research("分析股票 600519 的基本面和主要风险")
        comprehensive = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面和风险"
        )

        for prior in (focused, comprehensive):
            with self.subTest(prior_depth=prior.depth.value):
                self._store(prior)
                resolved = self._resolve("继续")
                self.assertEqual(resolved.depth, ResearchDepth.QUICK)
                self.assertEqual(resolved.effective_mode.value, "single")
                self.assertFalse(resolved.asset_research)
                self.assertEqual(
                    resolved.reasons,
                    ("adaptive_goal:chat_single_after_retirement",),
                )

    def test_explicit_depth_language_no_longer_retargets_prior_research(self) -> None:
        comprehensive = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面"
        )
        self._store(comprehensive)
        for message in ("深入分析", "简单回答"):
            with self.subTest(message=message):
                resolved = self._resolve(message)
                self.assertEqual(resolved.depth, ResearchDepth.QUICK)
                self.assertEqual(resolved.effective_mode.value, "single")
                self.assertFalse(
                    any(
                        reason.startswith("continuation_depth_")
                        for reason in resolved.reasons
                    )
                )

    def test_explicit_subagent_turn_does_not_inherit_prior_depth(self) -> None:
        prior = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面和主要风险"
        )
        self._store(prior)

        resolved = self._resolve(
            "@news_sentinel 核验今天公告",
        )

        self.assertEqual(resolved.depth, ResearchDepth.QUICK)
        self.assertEqual(resolved.effective_mode.value, "single")
        self.assertFalse(resolved.asset_research)

    def test_first_request_does_not_call_adaptive_classifier(self) -> None:
        with patch("app.orchestration_core.decide_adaptive_research") as classifier:
            _mode, _extra, resolved = _resolve_session_mode(
                self.conn,
                None,
                "分析股票 600519 的基本面和主要风险",
                symbols=["600519"],
            )
        classifier.assert_not_called()
        self.assertEqual(resolved.depth, ResearchDepth.QUICK)
        self.assertEqual(resolved.effective_mode.value, "single")
        self.assertFalse(resolved.asset_research)

    def test_explicit_factor_lookup_stays_single_even_when_asking_for_conclusion(
        self,
    ) -> None:
        resolved = self._resolve(
            "查 600519 的 #PEG5Y因子 #EP因子，给数值与分位结论",
            symbols=["600519"],
        )

        self.assertEqual(resolved.effective_mode.value, "single")
        self.assertEqual(resolved.depth, ResearchDepth.QUICK)
        self.assertIn("adaptive_goal:chat_single_after_retirement", resolved.reasons)

    def test_pre_migration_orchestrated_job_is_ignored(self) -> None:
        prior = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面"
        )
        self._store(prior)
        resolved = self._resolve("继续")

        self.assertEqual(resolved.depth, ResearchDepth.QUICK)
        self.assertEqual(resolved.effective_mode.value, "single")
        self.assertFalse(resolved.asset_research)

    def test_automation_dispatch_ignores_session_depth(self) -> None:
        self._store(
            decide_adaptive_research("深度分析股票 600519，并用多源数据交叉验证基本面")
        )

        resolved = self._resolve("继续", auto_task=True)

        self.assertFalse(resolved.asset_research)
        self.assertIn("adaptive_goal:chat_single_after_retirement", resolved.reasons)

        natural_language = self._resolve("继续创建自动化提醒")
        self.assertFalse(
            any(
                reason.startswith("continuation_depth_")
                for reason in natural_language.reasons
            )
        )


class ResearchDepthHelperCompatibilityTests(unittest.TestCase):
    def test_core_depth_helpers_remain_available_outside_chat(self) -> None:
        prior = decide_adaptive_research(
            "分析股票 600519 的基本面和主要风险"
        )
        self.assertEqual(
            detect_explicit_research_depth("深入分析"),
            ResearchDepth.COMPREHENSIVE,
        )

        quick = retarget_research_decision(
            prior,
            ResearchDepth.QUICK,
            explicit=True,
        )

        self.assertIsNotNone(quick)
        assert quick is not None
        self.assertEqual(quick.effective_mode.value, "single")
        self.assertIn("continuation_depth_override:quick", quick.reasons)


class ChatHarnessExplicitDecisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_explicit_comprehensive_decision_reaches_harness_unchanged(self) -> None:
        explicit = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面和风险"
        )
        captured: dict = {}

        async def fake_orchestrated(*_args, **kwargs):
            captured.update(kwargs["context"]["_research_decision"])
            kwargs["context"]["_orchestration_summary"] = {
                "effective_mode": "orchestrated",
                "partial": False,
                "research_decision": dict(captured),
            }
            return AgentResult(
                answer="comprehensive-ok", usage=_usage(), finish_reason="stop"
            )

        async def unexpected_single(*_args, **_kwargs):
            self.fail("comprehensive continuation was silently downgraded to single")

        with tempfile.TemporaryDirectory(prefix="depth-harness-") as temp_dir:
            root = Path(temp_dir)
            handle = JobHandle(
                job_id="depth-harness-current",
                log_path=root / "log.txt",
                status_path=root / "status.json",
            )
            with (
                patch(
                    "app.agent_orchestrator.run_orchestrated_chat",
                    side_effect=fake_orchestrated,
                ),
                patch("app.agent_runtime.run_agent", side_effect=unexpected_single),
            ):
                outcome = await _run_chat_agent_job(
                    handle,
                    message="继续",
                    symbols=None,
                    model="flash",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                    mode="adaptive",
                    research_decision=explicit,
                )

        self.assertEqual(captured["depth"], "comprehensive")
        self.assertEqual(captured["initial_child_count"], 2)
        self.assertEqual(outcome.payload["agent_run"]["mode"], "orchestrated")
        self.assertEqual(
            outcome.payload["agent_run"]["research_depth"], "comprehensive"
        )
        self.assertEqual(outcome.payload["research_decision"]["depth"], "comprehensive")


if __name__ == "__main__":
    unittest.main()
