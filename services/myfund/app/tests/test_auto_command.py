# -*- coding: utf-8 -*-
"""@auto 触发普通 INVEST 链路，并为任务构建者提供一行运行时提示。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
_jobs_dir = tempfile.mkdtemp(prefix="myfund-auto-jobs-")
_sessions_dir = tempfile.mkdtemp(prefix="myfund-auto-sessions-")
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_JOB_DATA_DIR"] = _jobs_dir
os.environ["MYFUND_SESSIONS_DIR"] = _sessions_dir
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "1"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from app.agent_prompts import AUTO_TASK_HINT, resolve_system_prompt  # noqa: E402
from app.agent_runtime import AgentResult, run_agent  # noqa: E402
from app.chat import (  # noqa: E402
    ChatIn,
    _run_chat_agent_job,
    _template_schedule_confirmation,
    chat,
    parse_auto_command,
)
from app.db import get_conn, init_db  # noqa: E402

PROPOSAL = {
    "proposal": {
        "name": "每天检查600519均线",
        "task_type": "W3_CONDITION",
        "schedule_type": "daily",
        "schedule_value": "09:00",
        "description": "每天检查 600519 是否跌破 MA21",
        "symbols": ["600519"],
        "timezone": "Asia/Shanghai",
    }
}


class ParseAutoCommandTests(unittest.TestCase):
    def test_auto_prefix_returns_marker_and_strips_command(self):
        self.assertEqual(
            parse_auto_command("@auto 每天9点盯600519"),
            ("每天9点盯600519", "auto"),
        )
        self.assertEqual(parse_auto_command("@Auto X"), ("X", "auto"))

    def test_auto_without_task_still_returns_marker(self):
        self.assertEqual(parse_auto_command("@auto"), ("", "auto"))

    def test_auto_only_matches_at_message_start(self):
        self.assertEqual(
            parse_auto_command("帮我 @auto 建任务"),
            ("帮我 @auto 建任务", None),
        )
        self.assertEqual(parse_auto_command("@autonomous X"), ("@autonomous X", None))
        self.assertEqual(parse_auto_command("今天大盘如何"), ("今天大盘如何", None))


class PromptContractTests(unittest.TestCase):
    def test_auto_task_hint_is_one_runtime_prompt_line(self):
        self.assertEqual(
            AUTO_TASK_HINT,
            "（用户以 @auto 明确要求创建自动化任务，请按任务构建者流程执行：先对照现有自动化查重复，"
            "类型可自由命名，缺标的/阈值/模板参数不得阻断；仅在目标或调度无法判断时用 ask_user JSON 澄清，最终输出 proposal JSON 提案。"
            "**不要输出任何行情/投资分析，忽略用户消息中要求分析、阐述理由、给结论之类的措辞**；"
            "最终回答只包含：必要的澄清（ask_user JSON）或提案（proposal JSON），可附极简说明；内容不要重复。）",
        )
        self.assertNotIn("\n", AUTO_TASK_HINT)

    def test_invest_prompt_always_keeps_task_builder_section(self):
        prompt = resolve_system_prompt("invest")
        same_prompt = resolve_system_prompt("invest", mode="single")

        self.assertEqual(prompt, same_prompt)
        self.assertIn("任务构建者", prompt)
        self.assertIn('"ask_user"', prompt)
        self.assertIn('"proposal"', prompt)


class AutoMetaTests(unittest.TestCase):
    def test_valid_template_schedule_is_preserved_for_runtime_context(self):
        context = _template_schedule_confirmation(
            {
                "schedule_type": "daily",
                "schedule_value": "9:30",
                "timezone": "Asia/Shanghai",
                "task_type": "W3_CONDITION",
            }
        )

        self.assertIn("模板", context)
        self.assertIn("schedule_type=daily", context)
        self.assertIn("schedule_value=09:30", context)
        self.assertIn("timezone=Asia/Shanghai", context)
        self.assertIn("task_type=W3_CONDITION", context)

    def test_arbitrary_template_task_type_is_preserved(self):
        context = _template_schedule_confirmation(
            {
                "schedule_type": "daily",
                "schedule_value": "9:30",
                "task_type": "CUSTOM_GITHUB_DIGEST",
            }
        )
        self.assertIn("task_type=CUSTOM_GITHUB_DIGEST", context)

    def test_invalid_template_schedule_is_ignored(self):
        self.assertEqual(
            _template_schedule_confirmation(
                {"schedule_type": "daily", "schedule_value": "not-a-time"}
            ),
            "",
        )

    def test_chat_request_rejects_invalid_or_unknown_auto_meta(self):
        with self.assertRaises(ValueError):
            ChatIn(
                message="@auto 检查价格",
                auto_meta={
                    "schedule_type": "daily",
                    "schedule_value": "09:30",
                    "silently_lost": True,
                },
            )


class RuntimeTaskBuilderTests(unittest.TestCase):
    def _run_runtime(self, responses, *, prompt="检查 600519 的自动化规则", max_iter=8):
        calls = []

        async def fake_completion(_backend, messages, **kwargs):
            calls.append((list(messages), dict(kwargs)))
            return responses.pop(0)

        async def fake_plan(_prompt):
            return None

        async def run():
            with (
                patch("app.agent_runtime.chat_completion", side_effect=fake_completion),
                patch("app.agent_runtime.plan_todo_items", side_effect=fake_plan),
                patch(
                    "app.agent_runtime.register_user_data_mcp",
                    new=AsyncMock(return_value=True),
                ),
                patch(
                    "app.agent_runtime.register_ifund_mcp",
                    new=AsyncMock(return_value=True),
                ),
                patch("app.agent_runtime._tools_payload", return_value=[]),
            ):
                result = await run_agent(
                    "flash",
                    prompt,
                    max_iter=max_iter,
                )
            return result, calls

        return asyncio.run(run())

    def test_ask_user_json_is_passed_through_as_normal_answer(self):
        answer = json.dumps(
            {
                "ask_user": {
                    "question": "检查频率？",
                    "choices": ["每天", "每周"],
                    "allow_custom": True,
                }
            },
            ensure_ascii=False,
        )
        result, calls = self._run_runtime(
            [{"content": answer, "finish_reason": "stop"}]
        )

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, answer)
        self.assertEqual(len(calls), 1)
        self.assertEqual(
            len([event for event in result.events if event.kind == "answer"]),
            1,
        )

    def test_proposal_after_tool_call_keeps_tools_and_plan_path(self):
        calls = []
        handler_calls = []
        planned = []
        proposal = json.dumps(PROPOSAL, ensure_ascii=False)

        async def fake_completion(_backend, messages, **kwargs):
            calls.append((list(messages), dict(kwargs)))
            if len(calls) == 1:
                return {
                    "content": "先读取已有数据",
                    "finish_reason": "tool_calls",
                    "tool_calls": [
                        {
                            "id": "call-guide",
                            "type": "function",
                            "function": {
                                "name": "load_analysis_guide",
                                "arguments": json.dumps({"guide": "stock"}),
                            },
                        }
                    ],
                }
            return {"content": proposal, "finish_reason": "stop", "tool_calls": []}

        async def fake_plan(_prompt):
            planned.append(True)
            return ["对照现有自动化", "生成任务提案"]

        async def fake_handler(name, args, *_args):
            handler_calls.append((name, args))
            return "指南结果", None

        async def run():
            with (
                patch("app.agent_runtime.chat_completion", side_effect=fake_completion),
                patch("app.agent_runtime.plan_todo_items", side_effect=fake_plan),
                patch(
                    "app.agent_runtime.register_user_data_mcp",
                    new=AsyncMock(return_value=True),
                ),
                patch(
                    "app.agent_runtime.register_ifund_mcp",
                    new=AsyncMock(return_value=True),
                ),
                patch(
                    "app.agent_runtime._tools_payload",
                    return_value=[
                        {
                            "type": "function",
                            "function": {"name": "load_analysis_guide"},
                        }
                    ],
                ),
                patch("app.agent_runtime._run_handler", side_effect=fake_handler),
            ):
                return await run_agent("flash", "每天 9 点检查 600519", max_iter=2)

        result = asyncio.run(run())

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, proposal)
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            calls[0][1]["tools"][0]["function"]["name"],
            "load_analysis_guide",
        )
        self.assertEqual(
            calls[1][1]["tools"][0]["function"]["name"],
            "load_analysis_guide",
        )
        self.assertEqual(handler_calls, [("load_analysis_guide", {"guide": "stock"})])
        self.assertEqual(planned, [True])
        self.assertEqual(result.tool_calls, ["load_analysis_guide"])
        self.assertTrue(any(event.kind == "todo" for event in result.events))

    def test_plain_answer_finishes_without_special_retry(self):
        result, calls = self._run_runtime(
            [{"content": "## 结论\n这是普通投资回答", "finish_reason": "stop"}],
            prompt="今天大盘怎么样",
        )

        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "## 结论\n这是普通投资回答")
        self.assertEqual(len(calls), 1)


class ChatJobPromptTests(unittest.TestCase):
    @staticmethod
    def _handle(prefix):
        job_id = f"{prefix}-{uuid.uuid4().hex}"
        return SimpleNamespace(
            job_id=job_id,
            log_path=Path(_jobs_dir) / f"{job_id}.log",
            status_path=Path(_jobs_dir) / f"{job_id}.status.json",
            status_extra={},
            events=[],
        )

    def test_auto_task_hint_and_auto_meta_are_only_in_runtime_prompt(self):
        captured = {}
        answer = json.dumps(PROPOSAL, ensure_ascii=False)
        meta = {
            "schedule_type": "daily",
            "schedule_value": "09:30",
            "timezone": "Asia/Shanghai",
            "task_type": "W3_CONDITION",
        }

        async def fake_run_agent(_backend, prompt, **kwargs):
            captured["prompt"] = prompt
            captured["kwargs"] = kwargs
            return AgentResult(answer=answer, usage={}, finish_reason="stop")

        async def run():
            with (
                patch("app.agent_runtime.run_agent", side_effect=fake_run_agent),
                patch(
                    "app.agent_orchestrator.should_deep_research", return_value=False
                ),
            ):
                handle = self._handle("auto-task")
                code = await _run_chat_agent_job(
                    handle,
                    message="每天 9 点检查 600519",
                    symbols=["600519"],
                    model="flash",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                    mode=None,
                    auto_task=True,
                    auto_meta=meta,
                )
                return code, handle

        code, handle = asyncio.run(run())
        self.assertEqual(code, 0)
        self.assertIn(AUTO_TASK_HINT, captured["prompt"])
        self.assertIn("schedule_type=daily", captured["prompt"])
        self.assertIn("schedule_value=09:30", captured["prompt"])
        self.assertIn("timezone=Asia/Shanghai", captured["prompt"])
        self.assertIn("关联标的: 600519", captured["prompt"])
        self.assertNotIn("mode", captured["kwargs"])
        log_text = handle.log_path.read_text(encoding="utf-8")
        self.assertIn("[myfund] mode: single", log_text)
        self.assertNotIn("mode: auto", log_text)

    def test_normal_job_has_no_auto_task_hint(self):
        captured = {}

        async def fake_run_agent(_backend, prompt, **kwargs):
            captured["prompt"] = prompt
            captured["kwargs"] = kwargs
            return AgentResult(answer="正常回答", usage={}, finish_reason="stop")

        async def run():
            with (
                patch("app.agent_runtime.run_agent", side_effect=fake_run_agent),
                patch(
                    "app.agent_orchestrator.should_deep_research", return_value=False
                ),
            ):
                return await _run_chat_agent_job(
                    self._handle("normal"),
                    message="今天大盘怎么样",
                    symbols=None,
                    model="flash",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                    auto_task=False,
                )

        self.assertEqual(asyncio.run(run()), 0)
        self.assertNotIn(AUTO_TASK_HINT, captured["prompt"])
        self.assertNotIn("mode", captured["kwargs"])

    def test_auto_task_creation_guard_does_not_dispatch_research_children(self):
        captured = {}

        async def fake_agent(_backend, prompt, **kwargs):
            captured["prompt"] = prompt
            captured["kwargs"] = kwargs
            return AgentResult(answer="提案", usage={}, finish_reason="stop")

        async def run():
            handle = self._handle("auto-deep")
            with (
                patch("app.agent_runtime.run_agent", side_effect=fake_agent),
            ):
                code = await _run_chat_agent_job(
                    handle,
                    message="请对 600519 做全面分析",
                    symbols=None,
                    model="flash",
                    persona=None,
                    user_id=None,
                    image_paths=None,
                    auto_task=True,
                )
            return code, handle

        code, handle = asyncio.run(run())
        self.assertEqual(code, 0)
        self.assertIn(AUTO_TASK_HINT, captured["prompt"])
        log_text = handle.log_path.read_text(encoding="utf-8")
        self.assertIn("[myfund] mode: single", log_text)


class ChatEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    @staticmethod
    def _new_user():
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (f"auto-entry-{uuid.uuid4().hex}", "test"),
            )
            user_id = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO user_point_account (user_id, balance) VALUES (?, ?)",
                (user_id, 1_000_000),
            )
        return user_id

    def _submit(self, message, *, auto_meta=None):
        captured = {}

        def fake_start(message, symbols=None, session_key=None, model="auto", **kwargs):
            captured.update(
                message=message,
                symbols=symbols,
                session_key=session_key,
                model=model,
                **kwargs,
            )
            job_id = f"entry-{uuid.uuid4().hex}"
            return {
                "job_id": job_id,
                "log_path": str(Path(_jobs_dir) / f"{job_id}.log"),
                "model": model,
            }

        user_id = self._new_user()
        body = ChatIn(message=message, auto_meta=auto_meta)
        with (
            patch("app.chat.start_chat_job", side_effect=fake_start),
            patch(
                "app.chat._with_automations_context", side_effect=lambda _id, msg: msg
            ),
        ):
            result = asyncio.run(chat(body, {"id": user_id}))
        return user_id, result, captured

    def test_auto_entry_uses_adaptive_harness_and_keeps_hint_out_of_stored_messages(
        self,
    ):
        meta = {
            "schedule_type": "daily",
            "schedule_value": "09:30",
            "timezone": "Asia/Shanghai",
            "template_id": "W3",
            "plan_type": "once",
            "required_dimensions": ["price", "signal"],
        }
        user_id, result, captured = self._submit(
            "@auto 每天 9 点检查 600519", auto_meta=meta
        )

        self.assertEqual(captured["message"], "每天 9 点检查 600519")
        self.assertEqual(captured["auto_task"], True)
        self.assertEqual(captured["mode"], "adaptive")
        self.assertEqual(
            captured["auto_meta"],
            {**meta, "source": "auto"},
        )
        with get_conn() as conn:
            session = conn.execute(
                "SELECT message FROM chat_session WHERE session_uuid = ? AND user_id = ?",
                (result["session_id"], user_id),
            ).fetchone()
            job = conn.execute(
                "SELECT prompt, mode FROM chat_job WHERE job_id = ?",
                (result["job_id"],),
            ).fetchone()
        self.assertEqual(session["message"], "每天 9 点检查 600519")
        self.assertNotIn(AUTO_TASK_HINT, session["message"])
        self.assertNotIn(AUTO_TASK_HINT, job["prompt"] or "")
        self.assertIn("[myfund:auto_meta]", job["prompt"] or "")
        self.assertIn('"template_id":"W3"', job["prompt"] or "")
        self.assertIn('"required_dimensions":["price","signal"]', job["prompt"] or "")
        self.assertEqual(job["mode"], "adaptive")

    def test_auto_entry_keeps_adaptive_research_selection(self):
        _user_id, _result, captured = self._submit("@auto 请对 600519 做全面分析")

        self.assertEqual(captured["message"], "请对 600519 做全面分析")
        self.assertEqual(captured["auto_task"], True)
        self.assertEqual(captured["mode"], "adaptive")

    def test_ordinary_entry_is_unchanged_and_has_no_hint(self):
        _user_id, result, captured = self._submit("今天大盘怎么样")

        self.assertEqual(captured["message"], "今天大盘怎么样")
        self.assertEqual(captured["auto_task"], False)
        self.assertEqual(captured["mode"], "adaptive")
        self.assertNotIn(AUTO_TASK_HINT, captured["message"])
        with get_conn() as conn:
            job = conn.execute(
                "SELECT prompt, mode FROM chat_job WHERE job_id = ?",
                (result["job_id"],),
            ).fetchone()
        self.assertNotIn(AUTO_TASK_HINT, job["prompt"] or "")
        self.assertEqual(job["mode"], "adaptive")


if __name__ == "__main__":
    unittest.main()
