"""Chat screen-routing retirement regression tests."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import app.chat as chat_module
from app.agent_runtime import AgentResult
from app.chat import _resolve_session_mode, _run_chat_agent_job
from app.chat_gate_config import ChatGateConfig
from app.jobs import JobHandle


class ChatScreenRoutingRetirementTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _handle(root: Path, job_id: str) -> JobHandle:
        return JobHandle(
            job_id=job_id,
            log_path=root / f"{job_id}.log",
            status_path=root / f"{job_id}.json",
        )

    def test_screen_like_free_text_stays_single_without_routing_api(self):
        with patch("app.chat.get_latest_chat_job", return_value=None):
            mode, extra, decision = _resolve_session_mode(
                object(),
                None,
                "扫描全市场均线多头开花",
            )

        self.assertEqual(mode, "adaptive")
        self.assertEqual(extra, "")
        self.assertEqual(decision.effective_mode.value, "single")
        self.assertEqual(decision.depth.value, "quick")
        self.assertFalse(decision.asset_research)
        self.assertFalse(hasattr(chat_module, "match_free_text_screen"))
        self.assertFalse(hasattr(chat_module, "_active_screen_routing_decision"))
        self.assertFalse(hasattr(chat_module, "_screen_continuation_decision"))

    def test_old_screen_continuation_text_stays_single(self):
        with (
            patch(
                "app.chat.get_latest_chat_job",
                return_value={"job_id": "old-job", "error": None},
            ),
            patch("app.chat._read_status_json_error", return_value=None),
            patch("app.chat._load_continue_events_text", return_value="上轮已完成"),
        ):
            mode, extra, decision = _resolve_session_mode(
                object(),
                "session-1",
                "继续分析刚才前三只",
            )

        self.assertEqual(mode, "adaptive")
        self.assertEqual(decision.effective_mode.value, "single")
        self.assertIn("【上次事件摘要】", extra)

    async def test_screen_like_job_has_no_routing_decision_and_keeps_symbols(self):
        captured: dict = {}
        progress_payloads: list[dict] = []

        async def fake_single(*args, **kwargs):
            captured["prompt"] = args[1]
            captured["symbols"] = kwargs.get("symbols")
            captured["routing_decision"] = kwargs["context"].get("_routing_decision")
            return AgentResult(
                answer="single-ok",
                usage={"input_tokens": 1, "output_tokens": 1},
                finish_reason="stop",
            )

        orchestrated = AsyncMock(
            side_effect=AssertionError("screen-like free text must stay single")
        )
        with tempfile.TemporaryDirectory(prefix="chat-screen-retired-") as temp_dir:
            root = Path(temp_dir)
            with (
                patch("app.agent_runtime.run_agent", side_effect=fake_single),
                patch(
                    "app.agent_orchestrator.run_orchestrated_chat",
                    new=orchestrated,
                ),
                patch(
                    "app.chat.publish_job_progress",
                    side_effect=lambda _handle, payload: progress_payloads.append(
                        payload
                    ),
                ),
            ):
                outcome = await _run_chat_agent_job(
                    self._handle(root, "screen-retired-job"),
                    message="扫描全市场均线多头开花",
                    symbols=[" 600519.sh ", "600519.SH", "bad symbol!", "aapl"],
                    model="flash",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                    gate_config=ChatGateConfig.defaults(),
                    automation_config={},
                )

        orchestrated.assert_not_awaited()
        self.assertEqual(outcome.payload["agent_run"]["mode"], "single")
        self.assertIsNone(captured["routing_decision"])
        self.assertEqual(captured["symbols"], ["600519.SH", "AAPL"])
        self.assertIn("关联标的: 600519.SH, AAPL", captured["prompt"])
        self.assertNotIn("routing_decision", outcome.payload)
        self.assertTrue(progress_payloads)
        self.assertTrue(
            all("routing_decision" not in payload for payload in progress_payloads)
        )

    async def test_screen_execution_profile_in_auto_meta_is_not_used_for_chat_routing(
        self,
    ):
        captured: dict = {}

        async def fake_single(*args, **kwargs):
            captured["prompt"] = args[1]
            captured["context"] = kwargs["context"]
            return AgentResult(
                answer="single-ok",
                usage={"input_tokens": 1, "output_tokens": 1},
                finish_reason="stop",
            )

        auto_meta = {
            "schedule_type": "daily",
            "schedule_value": "09:30",
            "timezone": "Asia/Shanghai",
            "execution_profile": {
                "execution_kind": "screen_then_analyze",
                "analysis_topk": 3,
            },
            "universe": {"mode": "screening", "asset_type": "stock"},
            "conditions": {"preset": "breakout_20d"},
        }
        with tempfile.TemporaryDirectory(prefix="chat-profile-retired-") as temp_dir:
            root = Path(temp_dir)
            with patch("app.agent_runtime.run_agent", side_effect=fake_single):
                outcome = await _run_chat_agent_job(
                    self._handle(root, "profile-retired-job"),
                    message="运行模板并分析候选",
                    symbols=None,
                    model="flash",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                    auto_meta=auto_meta,
                    gate_config=ChatGateConfig.defaults(),
                    automation_config={},
                )

        self.assertEqual(outcome.payload["agent_run"]["mode"], "single")
        self.assertIsNone(captured["context"].get("_routing_decision"))
        self.assertNotIn("routing_decision", outcome.payload)
        self.assertNotIn("TaskDraft 草案", captured["prompt"])
        self.assertNotIn('"execution_profile"', captured["prompt"])


if __name__ == "__main__":
    unittest.main()
