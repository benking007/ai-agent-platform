"""日常 Bot 终稿接入 chat 同一套 humanizer 门控。"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.agent_types import AgentResult
from app.answer_humanizer import (
    STATUS_APPLIED,
    STATUS_FALLBACK,
    STATUS_SKIPPED_MISSING_SKILL,
    HumanizeResult,
)
from app.chat_gate_config import ChatGateConfig
from app.mybot_local import _execute_light_chat
from app.mybot_public_response import NEUTRAL_UNAVAILABLE_RESPONSE
from app.tests import patch_mybot_local_billing


DRAFT = "贵州茅台当前估值约 30 倍，需求还在，但估值不便宜。"
POLISHED = "茅台现在大概 30 倍估值，需求还在，价格不算便宜。"


def _gate(*, enabled: int) -> ChatGateConfig:
    return dataclasses.replace(
        ChatGateConfig.defaults(),
        humanizer_enabled=enabled,
        humanizer_timeout_sec=180.0,
        humanizer_max_output_tokens=12_000,
    )


class LocalHumanizerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.events: list = []

    async def _run(
        self,
        answer: str,
        *,
        gate: ChatGateConfig | None = None,
        humanize: AsyncMock | None = None,
        gate_error: BaseException | None = None,
        research: bool = False,
        finish_reason: str = "stop",
        deterministic_fallback: bool = False,
        error: str | None = None,
    ):
        async def agent(*_args, **kwargs):
            if research:
                kwargs["context"]["_mybot_research"] = True
            if deterministic_fallback:
                kwargs["context"]["_mybot_deterministic_fallback"] = True
            return AgentResult(answer=answer, finish_reason=finish_reason, error=error)

        humanize = humanize or AsyncMock(
            return_value=HumanizeResult(
                text=POLISHED, status=STATUS_APPLIED, duration_ms=42
            )
        )
        gate_patch = (
            patch(
                "app.chat_gate_config.get_chat_gate_config",
                side_effect=gate_error,
            )
            if gate_error is not None
            else patch(
                "app.chat_gate_config.get_chat_gate_config",
                return_value=gate or _gate(enabled=1),
            )
        )
        with ExitStack() as stack:
            for target in (
                "app.mybot_local._mybot_local_system_base",
                "app.mybot_messaging.messaging_runtime_hint",
                "app.mybot_mentions.load_turn_mention_hint",
                "app.mybot_memo.memo_injection_text",
                "app.skill_service.runtime_hint",
                "app.mybot_work_agreement.runtime_agreement",
            ):
                stack.enter_context(patch(target, return_value=""))
            stack.enter_context(patch("app.mybot_local.bot_chat_tool_allowlist", return_value=[]))
            stack.enter_context(patch("app.skill_service.filter_tools", side_effect=lambda _u, _b, names: names))
            stack.enter_context(patch(
                "app.mybot_models.resolve_mybot_model",
                return_value=SimpleNamespace(key="mybot_pro", thinking_level="max"),
            ))
            stack.enter_context(patch(
                "app.mybot_session.render_transcript_messages_for_prompt",
                return_value=[],
            ))
            stack.enter_context(patch(
                "app.mybot_research.classify_research_intent",
                return_value=SimpleNamespace(requires_research=research),
            ))
            stack.enter_context(patch_mybot_local_billing())
            stack.enter_context(gate_patch)
            stack.enter_context(patch("app.answer_humanizer.humanize_chat_answer", new=humanize))
            runner = (
                patch("app.mybot_research.run_mybot_research", side_effect=agent)
                if research
                else patch("app.agent_runtime.run_agent", side_effect=agent)
            )
            stack.enter_context(runner)
            if research:
                stack.enter_context(patch("app.mybot_local.research_enabled_for_bot", return_value=True))
            persist = stack.enter_context(
                patch("app.mybot_local._persist_research_result", return_value=True)
            )
            delivered = await _execute_light_chat(
                user_id=1,
                bot_id=2,
                run_id=3,
                text="茅台怎么样",
                symbols=["600519"],
                persona="",
                bot_name="盯盘",
                on_event=self.events.append,
            )
        return delivered, humanize, persist

    async def test_gate_on_publishes_humanized_answer(self):
        with self.assertLogs("app.mybot_local", level="INFO") as logs:
            answer, humanize, persist = await self._run(DRAFT, research=True)
        self.assertEqual(str(answer), POLISHED)
        self.assertEqual(
            [(event.kind, event.text) for event in self.events],
            [("thinking", "正文已成稿，正在去 AI 味润色"), ("answer", POLISHED)],
        )
        humanize.assert_awaited_once()
        draft, kwargs = humanize.await_args.args[0], humanize.await_args.kwargs
        self.assertEqual(draft, DRAFT)
        self.assertEqual(kwargs["backend"], "mybot_pro")
        self.assertEqual(kwargs["timeout_sec"], 180.0)
        self.assertEqual(kwargs["max_output_tokens"], 12_000)
        self.assertEqual(persist.call_args.args[2], POLISHED)
        self.assertTrue(any("humanizer applied" in line for line in logs.output))
        self.assertTrue(any("draft_chars=" in line and "duration_ms=42" in line for line in logs.output))

    async def test_gate_off_keeps_draft(self):
        answer, humanize, persist = await self._run(DRAFT, gate=_gate(enabled=0))
        self.assertEqual(str(answer), DRAFT)
        humanize.assert_not_awaited()
        persist.assert_not_called()
        self.assertEqual(
            [(event.kind, event.text) for event in self.events],
            [("answer", DRAFT)],
        )

    async def test_failure_keeps_draft_and_logs_status(self):
        cases = (
            (STATUS_FALLBACK, "润色超时（>180 秒）"),
            (STATUS_SKIPPED_MISSING_SKILL, "未找到 skill: humanizer-zh"),
        )
        for status, reason in cases:
            with self.subTest(status=status):
                self.events.clear()
                humanize = AsyncMock(
                    return_value=HumanizeResult(text=DRAFT, status=status, reason=reason)
                )
                with self.assertLogs("app.mybot_local", level="WARNING") as logs:
                    answer, used, _persist = await self._run(DRAFT, humanize=humanize)
                self.assertIs(used, humanize)
                self.assertEqual(str(answer), DRAFT)
                self.assertEqual(self.events[-1].kind, "answer")
                self.assertEqual(self.events[-1].text, DRAFT)
                self.assertTrue(
                    any(
                        f"humanizer {status}" in line and reason in line
                        for line in logs.output
                    )
                )

    async def test_gate_read_failure_keeps_draft(self):
        humanize = AsyncMock()
        with self.assertLogs("app.mybot_local", level="WARNING") as logs:
            answer, used, _persist = await self._run(
                DRAFT,
                humanize=humanize,
                gate_error=RuntimeError("db down"),
            )
        self.assertIs(used, humanize)
        humanize.assert_not_awaited()
        self.assertEqual(str(answer), DRAFT)
        self.assertTrue(any("门控读取失败" in line for line in logs.output))
        self.assertEqual(
            [(event.kind, event.text) for event in self.events],
            [("answer", DRAFT)],
        )

    async def test_neutral_unavailable_copy_is_not_rewritten(self):
        humanize = AsyncMock()
        answer, used, _persist = await self._run(
            NEUTRAL_UNAVAILABLE_RESPONSE, humanize=humanize
        )
        humanize.assert_not_awaited()
        self.assertEqual(str(answer), NEUTRAL_UNAVAILABLE_RESPONSE)

    async def test_failure_and_deterministic_fallback_never_emit_draft_ready_or_humanize(self):
        for changes in ({"error": "failed finalization"},
                        {"deterministic_fallback": True}):
            with self.subTest(changes=changes):
                self.events.clear()
                answer, humanize, _persist = await self._run(DRAFT, **changes)
                self.assertEqual(str(answer), DRAFT)
                humanize.assert_not_awaited()
                self.assertEqual([event.kind for event in self.events], ["answer"])

    async def test_library_marker_is_kept_and_not_sent_to_humanizer(self):
        marker = {"id": 9, "title": "茅台", "summary": "估值 30 倍"}
        suffix = "<!--library_page " + json.dumps(marker, ensure_ascii=False) + "-->"
        raw = f"{DRAFT}\n\n{suffix}"

        async def fake(draft, **_kwargs):
            self.assertNotIn("library_page", draft)
            return HumanizeResult(text=POLISHED, status=STATUS_APPLIED, duration_ms=7)

        answer, humanize, _persist = await self._run(raw, humanize=AsyncMock(side_effect=fake))
        humanize.assert_awaited_once()
        self.assertIn(POLISHED, str(answer))
        self.assertIn("library_page", str(answer))
        self.assertIn('"id":9', str(answer).replace(" ", ""))
        self.assertTrue(str(answer).rstrip().endswith("-->"))

    async def test_cancellation_is_not_swallowed(self):
        humanize = AsyncMock(side_effect=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            await self._run(DRAFT, humanize=humanize)
        self.assertEqual([event.kind for event in self.events], ["thinking"])
