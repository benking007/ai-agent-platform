"""chat 终稿 humanizer：技能加载、结构保护、校验回退与 chat 链路接入。"""

from __future__ import annotations

import asyncio
import dataclasses
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import agent_prompts, agent_tools, answer_humanizer, config
from app.agent_harness import AgentHarnessResult
from app.agent_prompts import clean_answer
from app.agent_runtime import AgentResult
from app.answer_humanizer import (
    STATUS_APPLIED,
    STATUS_FALLBACK,
    STATUS_SKIPPED_MISSING_SKILL,
    HumanizerSkillMissing,
    hard_rules_excerpt,
    humanize_chat_answer,
    load_humanizer_skill,
    protect_blocks,
    restore_blocks,
    validate_humanized_answer,
)
from app.automation_config import AutomationEngineConfig
from app.chat import _humanize_final_answer, _run_chat_agent_job
from app.chat_gate_config import ChatGateConfig
from app.llm import LLMError
from app.workflow import harness as workflow_harness

DRAFT = (
    "## 结论\n"
    "值得注意的是，贵州茅台（600519.SH）在 2026-08-26 收盘价为 1500.5 元，"
    "较前一交易日上涨 1.2%。此外，可以说北向资金当日净流入 12 亿元，"
    "这在某种程度上彰显了市场对白酒龙头的信心，也标志着资金面的阶段性改善。\n\n"
    "| 指标 | 数值 |\n|---|---|\n| 市盈率 | 25.3 |\n| 股息率 | 2.1% |\n\n"
    "## 风险\n"
    "需要注意的是，消费复苏不及预期可能导致估值回落，详见 https://example.com/report 。\n\n"
    "## 数据来源\n腾讯行情接口（2026-08-26 16:14）、内部数据源。"
)
POLISHED = (
    "## 结论\n"
    "贵州茅台（600519.SH）2026-08-26 收盘 1500.5 元，比前一交易日涨 1.2%。"
    "北向资金当日净流入 12 亿元，资金面在改善，市场对白酒龙头的态度偏积极。\n\n"
    "| 指标 | 数值 |\n|---|---|\n| 市盈率 | 25.3 |\n| 股息率 | 2.1% |\n\n"
    "## 风险\n"
    "消费复苏不及预期，估值可能回落，详见 https://example.com/report 。\n\n"
    "## 数据来源\n腾讯行情接口（2026-08-26 16:14）、内部数据源。"
)


STAGE_TARGETS = (
    "app.answer_humanizer.load_humanizer_skill",
    "app.answer_humanizer.split_structured_tail",
    "app.answer_humanizer.protect_blocks",
    "app.answer_humanizer.hard_rules_excerpt",
    "app.answer_humanizer.build_humanizer_messages",
    "app.answer_humanizer.validate_humanized_answer",
    "app.answer_humanizer.restore_blocks",
    "app.agent_prompts.clean_answer",
)


def _response(content: str, *, finish_reason: str = "stop") -> dict:
    return {
        "content": content,
        "usage": {"input_tokens": 100, "output_tokens": 50},
        "finish_reason": finish_reason,
        "tool_calls": None,
    }


class SkillLoaderTests(unittest.TestCase):
    def test_reads_admin_edited_skill_fresh_on_every_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill = Path(tmp) / "humanizer-zh" / "SKILL.md"
            skill.parent.mkdir()
            skill.write_text("第一版规则", encoding="utf-8")
            with patch.object(agent_tools, "SKILLS_DIR", Path(tmp)):
                self.assertEqual(load_humanizer_skill(), "第一版规则")
                skill.write_text("管理员改过的规则", encoding="utf-8")
                self.assertEqual(load_humanizer_skill(), "管理员改过的规则")

    def test_missing_skill_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(agent_tools, "SKILLS_DIR", Path(tmp)):
                with self.assertRaises(HumanizerSkillMissing):
                    load_humanizer_skill()

    def test_repo_skill_and_workflow_share_the_loader(self):
        self.assertIn("Humanizer-zh", load_humanizer_skill())
        self.assertIs(workflow_harness.load_humanizer_skill, load_humanizer_skill)

    def test_hard_rules_excerpt_keeps_only_shape_sections(self):
        excerpt = hard_rules_excerpt()
        self.assertIn("## 输出结构", excerpt)
        self.assertIn("## 对外表达禁令", excerpt)
        self.assertNotIn("## 硬禁止", excerpt)

    def _excerpt_from_file(self, content: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "HARD_RULES.md").write_text(content, encoding="utf-8")
            with patch.object(agent_prompts, "SERVICE_DIR", Path(tmp)):
                return hard_rules_excerpt()

    def test_hard_rules_file_starting_with_section_heading(self):
        excerpt = self._excerpt_from_file(
            "## 输出结构\n- 说人话\n\n## 硬禁止\n- 不许编数\n\n## 来源规则\n- 标注来源\n"
        )
        self.assertEqual(excerpt, "## 输出结构\n- 说人话\n\n## 来源规则\n- 标注来源")

    def test_hard_rules_empty_or_heading_only_file(self):
        for content in ("", "   \n\n", "##\n", "## 输出结构", "## \n\n## 来源规则\n"):
            with self.subTest(content=content):
                excerpt = self._excerpt_from_file(content)
                self.assertNotIn("硬禁止", excerpt)
        self.assertEqual(self._excerpt_from_file(""), "")
        self.assertEqual(self._excerpt_from_file("## 输出结构"), "## 输出结构")


class ValidationTests(unittest.TestCase):
    def test_accepts_wording_only_rewrite_and_unwraps_fence(self):
        self.assertEqual(validate_humanized_answer(DRAFT, POLISHED), POLISHED)
        wrapped = f"```markdown\n{POLISHED}\n```"
        self.assertEqual(validate_humanized_answer(DRAFT, wrapped), POLISHED)

    def test_rejects_lost_facts_and_structure(self):
        cases = {
            "数字": POLISHED.replace("1500.5", "约一千五"),
            "链接": POLISHED.replace("，详见 https://example.com/report", ""),
            "表格": POLISHED.replace("| 股息率 | 2.1% |\n", "股息率 2.1%。\n"),
            "数据来源": POLISHED.replace("## 数据来源\n", "## 出处\n"),
            "长度": POLISHED[:120],
            "口吻": "以下是改写后的内容：\n" + POLISHED,
        }
        for label, candidate in cases.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                validate_humanized_answer(DRAFT, candidate)

    def test_list_markers_may_be_merged_into_prose(self):
        draft = "要点：\n1. 估值偏高\n2. 资金流入"
        self.assertEqual(
            validate_humanized_answer(draft, "要点：估值偏高，资金在流入。"),
            "要点：估值偏高，资金在流入。",
        )

    def test_code_blocks_are_protected_by_placeholders(self):
        prose = "说明如下。\n```json\n{\"a\": 1}\n```\n结束。"
        protected, blocks = protect_blocks(prose)
        self.assertNotIn("```", protected)
        self.assertEqual(restore_blocks(protected, blocks), prose)
        with self.assertRaises(ValueError):
            validate_humanized_answer(protected, "说明如下。结束。", placeholder_count=1)


class HumanizeCallTests(unittest.IsolatedAsyncioTestCase):
    async def test_streams_deltas_and_returns_usage(self):
        deltas: list[str] = []

        async def fake_completion(_backend, messages, **kwargs):
            self.assertIn("Humanizer-zh", messages[0]["content"])
            self.assertTrue(messages[1]["content"].endswith(DRAFT))
            self.assertEqual(kwargs["role"], "summarize")
            kwargs["on_delta"](POLISHED[:20])
            kwargs["on_delta"](POLISHED[20:])
            return _response(POLISHED)

        outcome = await humanize_chat_answer(
            DRAFT,
            backend="flash",
            timeout_sec=5,
            max_output_tokens=4096,
            on_delta=deltas.append,
            completion=fake_completion,
        )
        self.assertEqual(outcome.status, STATUS_APPLIED)
        self.assertEqual(outcome.text, clean_answer(POLISHED))
        self.assertEqual("".join(deltas), POLISHED)
        self.assertEqual(outcome.usage["output_tokens"], 50)

    async def test_stream_failure_retries_without_stream(self):
        resets: list[bool] = []
        deltas: list[str] = []

        async def fake_completion(_backend, _messages, **kwargs):
            if "on_delta" in kwargs:
                kwargs["on_delta"]("半截")
                raise LLMError("stream rejected", status_code=400)
            return _response(POLISHED)

        outcome = await humanize_chat_answer(
            DRAFT,
            backend="flash",
            timeout_sec=5,
            max_output_tokens=4096,
            on_delta=deltas.append,
            on_reset=lambda: resets.append(True),
            completion=fake_completion,
        )
        self.assertEqual(outcome.status, STATUS_APPLIED)
        self.assertEqual(resets, [True])
        self.assertEqual(deltas, ["半截", POLISHED])

    async def test_failures_fall_back_to_draft(self):
        async def slow(*_args, **_kwargs):
            await asyncio.sleep(1)
            return _response(POLISHED)

        async def broken(*_args, **_kwargs):
            raise LLMError("upstream 503", status_code=503)

        async def truncated(*_args, **_kwargs):
            return _response(POLISHED, finish_reason="length")

        async def lossy(*_args, **_kwargs):
            return _response(POLISHED.replace("12 亿元", "大量资金"))

        for label, completion, timeout in (
            ("timeout", slow, 0.05),
            ("error", broken, 5),
            ("length", truncated, 5),
            ("validation", lossy, 5),
        ):
            with self.subTest(label=label):
                outcome = await humanize_chat_answer(
                    DRAFT,
                    backend="flash",
                    timeout_sec=timeout,
                    max_output_tokens=4096,
                    completion=completion,
                )
                self.assertEqual(outcome.status, STATUS_FALLBACK)
                self.assertEqual(outcome.text, DRAFT)
                self.assertTrue(outcome.reason)

    async def test_any_stage_raising_falls_back_to_draft(self):
        async def fake_completion(_backend, _messages, **_kwargs):
            return _response(POLISHED)

        for target in STAGE_TARGETS:
            with self.subTest(stage=target), patch(
                target, side_effect=RuntimeError(f"boom {target}")
            ):
                outcome = await humanize_chat_answer(
                    DRAFT,
                    backend="flash",
                    timeout_sec=5,
                    max_output_tokens=4096,
                    completion=fake_completion,
                )
                self.assertEqual(outcome.status, STATUS_FALLBACK)
                self.assertEqual(outcome.text, DRAFT)
                self.assertIn("RuntimeError", outcome.reason)

    async def test_hard_rules_starting_with_heading_still_polishes(self):
        seen: list[str] = []

        async def fake_completion(_backend, messages, **_kwargs):
            seen.append(messages[0]["content"])
            return _response(POLISHED)

        with patch.object(
            agent_prompts, "load_hard_rules", return_value="## 输出结构\n- 说人话\n\n## 硬禁止\n- x"
        ):
            outcome = await humanize_chat_answer(
                DRAFT,
                backend="flash",
                timeout_sec=5,
                max_output_tokens=4096,
                completion=fake_completion,
            )
        self.assertEqual(outcome.status, STATUS_APPLIED)
        self.assertIn("## 输出结构", seen[0])
        self.assertNotIn("## 硬禁止", seen[0])

    async def test_missing_skill_skips_without_calling_model(self):
        async def never(*_args, **_kwargs):
            raise AssertionError("model must not be called")

        with patch.object(
            answer_humanizer,
            "load_humanizer_skill",
            side_effect=HumanizerSkillMissing("gone"),
        ):
            outcome = await humanize_chat_answer(
                DRAFT,
                backend="flash",
                timeout_sec=5,
                max_output_tokens=4096,
                completion=never,
            )
        self.assertEqual(outcome.status, STATUS_SKIPPED_MISSING_SKILL)
        self.assertEqual(outcome.text, DRAFT)

    async def test_ask_user_tail_is_not_sent_and_is_preserved(self):
        tail = '\n\n{"ask_user": {"question": "持有多久？", "choices": ["1年", "3年"]}}'
        draft = "你的仓位集中在白酒，值得注意的是估值已经不低。" + tail
        seen: list[str] = []

        async def fake_completion(_backend, messages, **_kwargs):
            seen.append(messages[1]["content"])
            return _response("你的仓位集中在白酒，估值已经不低。")

        outcome = await humanize_chat_answer(
            draft,
            backend="flash",
            timeout_sec=5,
            max_output_tokens=4096,
            completion=fake_completion,
        )
        self.assertEqual(outcome.status, STATUS_APPLIED)
        self.assertNotIn("ask_user", seen[0])
        self.assertTrue(outcome.text.endswith(tail.strip()))


class ChatJobHumanizerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root_patch = patch.object(config, "ARTIFACTS_ROOT", Path(self.tmp.name))
        root_patch.start()
        self.addCleanup(root_patch.stop)
        progress_patch = patch("app.chat.publish_job_progress")
        progress_patch.start()
        self.addCleanup(progress_patch.stop)
        self.contexts: list[dict] = []

    def _handle(self, name: str) -> SimpleNamespace:
        return SimpleNamespace(
            job_id=f"job-humanize-{name}",
            log_path=Path(self.tmp.name) / f"{name}.log",
            events=[],
        )

    async def _run(self, handle, *, answer=DRAFT, error=None, gate=None, mode="single"):
        async def fake_execute(spec, **_kwargs):
            self.contexts.append(spec.context)
            result = AgentResult(
                answer=answer,
                error=error,
                usage={"input_tokens": 30, "output_tokens": 8},
                finish_reason="error" if error else "stop",
            )
            result.trace_id = spec.identity.trace_id
            return AgentHarnessResult(
                identity=spec.identity, result=result, context=spec.context
            )

        with patch("app.chat.execute_async_agent_run", side_effect=fake_execute), patch(
            "app.chat.asyncio.sleep", return_value=None
        ):
            return await _run_chat_agent_job(
                handle,
                message="茅台怎么样",
                symbols=None,
                model="flash",
                persona=None,
                user_id=None,
                image_paths=None,
                mode=mode,
                gate_config=gate or ChatGateConfig.defaults(),
                automation_config=AutomationEngineConfig.defaults().to_dict(),
                session_key="myfund-session-humanize",
            )

    @staticmethod
    def _live_answer(events: list[dict]) -> str:
        text = ""
        for event in events:
            if event.get("kind") == "answer_reset":
                text = ""
            elif event.get("kind") == "answer_delta":
                text += event.get("text") or ""
        return text

    async def test_every_route_delivers_the_humanized_answer(self):
        async def fake_completion(_backend, _messages, **kwargs):
            kwargs["on_delta"](POLISHED)
            return _response(POLISHED)

        for mode in ("single", "deep_research", "orchestrated"):
            with self.subTest(mode=mode), patch(
                "app.llm.chat_completion", side_effect=fake_completion
            ):
                handle = self._handle(mode)
                outcome = await self._run(handle, mode=mode)
                payload = outcome.payload
                self.assertEqual(payload["answer"], clean_answer(POLISHED))
                self.assertEqual(payload["humanize"]["status"], STATUS_APPLIED)
                self.assertEqual(payload["usage"]["input_tokens"], 130)
                self.assertEqual(payload["usage"]["output_tokens"], 58)
                self.assertEqual(
                    self.contexts[-1]["_answer_stream_phase"], "draft_hidden"
                )
                resets = [
                    e.get("reason") for e in handle.events if e["kind"] == "answer_reset"
                ]
                self.assertEqual(resets, ["humanize"])
                self.assertEqual(self._live_answer(handle.events), POLISHED)
                persisted_kinds = {e["kind"] for e in payload["events"]}
                self.assertNotIn("answer_delta", persisted_kinds)

    async def test_humanizer_failure_delivers_draft_without_partial(self):
        async def broken(*_args, **_kwargs):
            raise LLMError("upstream 503", status_code=503)

        handle = self._handle("fallback")
        with patch("app.llm.chat_completion", side_effect=broken):
            outcome = await self._run(handle)
        payload = outcome.payload
        self.assertEqual(payload["answer"], DRAFT)
        self.assertEqual(payload["humanize"]["status"], STATUS_FALLBACK)
        self.assertFalse(payload.get("partial"))
        self.assertEqual(payload["agent_run"]["status"], "completed")
        self.assertEqual(self._live_answer(handle.events), DRAFT)
        self.assertIn("humanizer fallback_draft", handle.log_path.read_text("utf-8"))

    def _assert_full_draft_delivered(self, handle, payload) -> None:
        self.assertEqual(payload["answer"], DRAFT)
        self.assertEqual(payload["humanize"]["status"], STATUS_FALLBACK)
        self.assertFalse(payload.get("partial"))
        self.assertNotEqual(payload["finish_reason"], "boundary_partial")
        self.assertEqual(payload["agent_run"]["status"], "completed")
        self.assertEqual(self._live_answer(handle.events), DRAFT)

    async def test_hard_rules_starting_with_heading_keeps_full_answer(self):
        async def fake_completion(_backend, messages, **kwargs):
            self.assertIn("## 输出结构", messages[0]["content"])
            kwargs["on_delta"](POLISHED)
            return _response(POLISHED)

        with tempfile.TemporaryDirectory() as rules_dir:
            Path(rules_dir, "HARD_RULES.md").write_text(
                "## 输出结构\n- 说人话\n\n## 来源规则\n- 标注来源\n", encoding="utf-8"
            )
            handle = self._handle("rules-heading")
            with patch.object(agent_prompts, "SERVICE_DIR", Path(rules_dir)), patch(
                "app.llm.chat_completion", side_effect=fake_completion
            ):
                outcome = await self._run(handle)
        self.assertEqual(outcome.payload["answer"], clean_answer(POLISHED))
        self.assertEqual(outcome.payload["humanize"]["status"], STATUS_APPLIED)

    async def test_humanizer_stage_crash_delivers_full_draft(self):
        async def fake_completion(_backend, _messages, **kwargs):
            kwargs["on_delta"](POLISHED)
            return _response(POLISHED)

        for target in STAGE_TARGETS[:-1]:
            with self.subTest(stage=target), patch(
                target, side_effect=IndexError("list index out of range")
            ), patch("app.llm.chat_completion", side_effect=fake_completion):
                handle = self._handle(target.rsplit(".", 1)[-1])
                outcome = await self._run(handle)
                self._assert_full_draft_delivered(handle, outcome.payload)

    async def test_humanizer_entrypoint_crash_delivers_full_draft(self):
        handle = self._handle("entry-crash")
        with patch(
            "app.answer_humanizer.humanize_chat_answer",
            side_effect=RuntimeError("humanizer exploded"),
        ), self.assertLogs("app.chat", level="ERROR"):
            outcome = await self._run(handle)
        self._assert_full_draft_delivered(handle, outcome.payload)
        self.assertIn("humanizer exploded", outcome.payload["humanize"]["reason"])
        self.assertIn("humanizer fallback_draft", handle.log_path.read_text("utf-8"))

    async def test_humanizer_cancellation_still_propagates(self):
        events: list = []
        with patch(
            "app.answer_humanizer.humanize_chat_answer",
            side_effect=asyncio.CancelledError(),
        ), self.assertRaises(asyncio.CancelledError):
            await _humanize_final_answer(
                DRAFT,
                backend="flash",
                gate_config=ChatGateConfig.defaults(),
                on_event=events.append,
                log_path=Path(self.tmp.name) / "cancel.log",
            )
        self.assertEqual(
            [e.metadata.get("reason") for e in events if e.kind == "answer_reset"],
            ["humanize", "humanize_cancelled"],
        )
        self.assertEqual(events[-1].text, DRAFT)

    async def test_disabled_switch_restores_live_draft_streaming(self):
        gate = dataclasses.replace(ChatGateConfig.defaults(), humanizer_enabled=0)
        handle = self._handle("disabled")
        with patch("app.llm.chat_completion") as completion:
            outcome = await self._run(handle, gate=gate)
        completion.assert_not_called()
        self.assertEqual(outcome.payload["answer"], DRAFT)
        self.assertNotIn("humanize", outcome.payload)
        self.assertNotIn("_answer_stream_phase", self.contexts[-1])

    async def test_degraded_template_is_not_humanized(self):
        handle = self._handle("degraded")
        with patch("app.llm.chat_completion") as completion, patch(
            "app.chat.config.CHAT_RETRY_MAX", 1
        ):
            outcome = await self._run(
                handle,
                answer="",
                error="LLMError 400: invalid protocol",
                gate=dataclasses.replace(
                    ChatGateConfig.defaults(), llm_error_400_max_attempts=1
                ),
            )
        completion.assert_not_called()
        self.assertTrue(outcome.payload["partial"])
        self.assertNotIn("humanize", outcome.payload)


if __name__ == "__main__":
    unittest.main()
