"""Continuation research-depth inheritance across chat, storage and Harness."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import config
from app.agent_runtime import AgentResult
from app.chat import _resolve_session_mode, _run_chat_agent_job
from app.db import ensure_chat_job_table, insert_chat_job
from app.jobs import JobHandle
from app.orchestration_core import (
    ResearchDepth,
    decide_adaptive_research,
    retarget_research_decision,
)


def _usage() -> dict[str, int]:
    return {
        "input_tokens": 1,
        "output_tokens": 1,
        "cached_input_tokens": 0,
        "prompt_cache_miss_tokens": 1,
    }


class SessionDepthResolutionTests(unittest.TestCase):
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
        return _resolve_session_mode(
            self.conn, self.session_id, message, routing_message=message, **kwargs
        )[2]

    def test_continue_inherits_comprehensive_focused_and_quick_depth(self) -> None:
        focused = decide_adaptive_research("分析股票 600519 的基本面和主要风险")
        comprehensive = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面和风险"
        )
        quick = retarget_research_decision(focused, ResearchDepth.QUICK, explicit=True)
        assert quick is not None

        for expected, prior in (
            (ResearchDepth.COMPREHENSIVE, comprehensive),
            (ResearchDepth.FOCUSED, focused),
            (ResearchDepth.QUICK, quick),
        ):
            with self.subTest(depth=expected.value):
                self._store(prior)
                resolved = self._resolve("继续")
                self.assertEqual(resolved.depth, expected)
                self.assertEqual(
                    resolved.effective_mode.value,
                    "single" if expected is ResearchDepth.QUICK else "orchestrated",
                )
                self.assertIn(
                    f"continuation_depth_inherited:{expected.value}", resolved.reasons
                )

    def test_explicit_depth_overrides_prior_research(self) -> None:
        focused = decide_adaptive_research("分析股票 600519 的基本面和主要风险")
        self._store(focused)
        upgraded = self._resolve("深入分析")
        self.assertEqual(upgraded.depth, ResearchDepth.COMPREHENSIVE)
        self.assertEqual(upgraded.effective_mode.value, "orchestrated")
        self.assertIn("continuation_depth_override:comprehensive", upgraded.reasons)

        comprehensive = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面"
        )
        self._store(comprehensive)
        downgraded = self._resolve("简单回答")
        self.assertEqual(downgraded.depth, ResearchDepth.QUICK)
        self.assertEqual(downgraded.effective_mode.value, "single")
        self.assertTrue(downgraded.asset_research)
        self.assertIn("continuation_depth_override:quick", downgraded.reasons)

    def test_explicit_subagent_turn_inherits_prior_research_depth(self) -> None:
        prior = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面和主要风险"
        )
        self._store(prior)

        resolved = self._resolve(
            "@news_sentinel 核验今天公告",
            explicit_subagents=True,
        )

        self.assertEqual(resolved.depth, ResearchDepth.COMPREHENSIVE)
        self.assertEqual(resolved.effective_mode.value, "orchestrated")
        self.assertIn("continuation_depth_inherited:comprehensive", resolved.reasons)

    def test_first_request_without_history_uses_adaptive_classifier(self) -> None:
        with patch(
            "app.chat.decide_adaptive_research", wraps=decide_adaptive_research
        ) as classifier:
            _mode, _extra, resolved = _resolve_session_mode(
                self.conn,
                None,
                "分析股票 600519 的基本面和主要风险",
                symbols=["600519"],
            )
        classifier.assert_called_once()
        self.assertEqual(resolved.depth, ResearchDepth.FOCUSED)

    def test_explicit_factor_lookup_stays_single_even_when_asking_for_conclusion(
        self,
    ) -> None:
        resolved = self._resolve(
            "查 600519 的 #PEG5Y因子 #EP因子，给数值与分位结论",
            symbols=["600519"],
        )

        self.assertEqual(resolved.effective_mode.value, "single")
        self.assertEqual(resolved.depth, ResearchDepth.QUICK)
        self.assertIn("explicit_factor_lookup:single", resolved.reasons)

    def test_normal_chat_continuation_does_not_inherit_research_depth(self) -> None:
        ordinary = decide_adaptive_research("你好，帮我写一句问候")
        self.assertFalse(ordinary.asset_research)
        self._store(ordinary)

        resolved = self._resolve("继续")

        self.assertFalse(resolved.asset_research)
        self.assertFalse(
            any(reason.startswith("continuation_depth_") for reason in resolved.reasons)
        )

    def test_pre_migration_job_falls_back_to_status_metadata(self) -> None:
        prior = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面"
        )
        self.job_number += 1
        job_id = f"depth-job-{self.job_number}"
        insert_chat_job(
            self.conn,
            self.session_id,
            job_id,
            "legacy prior prompt",
            "flash",
            "adaptive",
        )
        with tempfile.TemporaryDirectory(prefix="depth-status-") as temp_dir:
            job_dir = Path(temp_dir) / job_id
            job_dir.mkdir()
            (job_dir / "status.json").write_text(
                json.dumps({"research_decision": prior.as_dict()}), encoding="utf-8"
            )
            with patch.object(config, "MYFUND_JOB_DATA_DIR", Path(temp_dir)):
                resolved = self._resolve("继续")

        self.assertEqual(resolved.depth, ResearchDepth.COMPREHENSIVE)
        self.assertIn("continuation_depth_inherited:comprehensive", resolved.reasons)

    def test_automation_dispatch_ignores_session_depth(self) -> None:
        self._store(
            decide_adaptive_research("深度分析股票 600519，并用多源数据交叉验证基本面")
        )

        resolved = self._resolve("继续", auto_task=True)

        self.assertFalse(resolved.asset_research)
        self.assertIn("task_creation_guard:single", resolved.reasons)

        natural_language = self._resolve("继续创建自动化提醒")
        self.assertFalse(
            any(
                reason.startswith("continuation_depth_")
                for reason in natural_language.reasons
            )
        )


class ChatHarnessDepthInheritanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_comprehensive_continue_reaches_harness_unchanged(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        ensure_chat_job_table(conn, _force=True)
        prior = decide_adaptive_research(
            "深度分析股票 600519，并用多源数据交叉验证基本面和风险"
        )
        insert_chat_job(
            conn,
            "harness-depth-session",
            "harness-prior",
            "prior prompt",
            "flash",
            "adaptive",
            research_decision=prior.as_dict(),
        )
        _mode, _extra, inherited = _resolve_session_mode(
            conn, "harness-depth-session", "继续"
        )
        conn.close()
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
                    research_decision=inherited,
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
