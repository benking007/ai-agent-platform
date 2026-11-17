# -*- coding: utf-8 -*-
"""H4 体验层：ask_user 解析/落库/回传 + todo 计划事件（不打真实上游）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_tmpdir = tempfile.mkdtemp(prefix="myfund-h4-")
_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["MYFUND_JOB_DATA_DIR"] = _tmpdir
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"
os.environ["MYFUND_PROPOSAL_ENABLED"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.agent_runtime import (  # noqa: E402
    EVENT_KINDS,
    AgentEvent,
    AgentResult,
    parse_todo_items,
    plan_todo_items,
    run_agent,
)
from app.chat import (  # noqa: E402
    ASK_USER_ANSWER_PREFIX,
    extract_ask_user,
    format_ask_user_reply,
    mark_ask_user_answered,
    strip_ask_user_json,
    strip_display_json,
)
from app.db import init_db  # noqa: E402
from myfund_legacy.main import app  # noqa: E402

config.MYFUND_JOB_DATA_DIR = Path(_tmpdir)

ASK_ANSWER = (
    "创建监控前需要确认触发条件。\n"
    '{"ask_user":{"question":"跌破多少提醒？",'
    '"choices":["跌破1000","跌破1200","「未设定」"],'
    '"allow_custom":true}}'
)


def _usage() -> dict:
    return {
        "prompt_tokens": 8,
        "completion_tokens": 4,
        "total_tokens": 12,
        "input_tokens": 8,
        "output_tokens": 4,
    }


def _fake_result(answer: str, events=None):
    evs = list(events or [])
    evs.append(AgentEvent(kind="thinking", text="先确认监控阈值再落任务"))
    evs.append(AgentEvent(kind="answer", text=answer))
    return AgentResult(
        answer=answer,
        events=evs,
        usage=_usage(),
        tool_calls=[],
        finish_reason="stop",
        error=None,
    )


async def _fake_run_agent(_backend, _prompt, **kwargs):
    result = _fake_result(ASK_ANSWER)
    on_event = kwargs.get("on_event")
    if on_event:
        for ev in result.events:
            on_event(ev)
    return result


class AskUserParseTests(unittest.TestCase):
    def test_extract_and_strip_ask_user(self):
        parsed = extract_ask_user(ASK_ANSWER)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["question"], "跌破多少提醒？")
        self.assertEqual(parsed["choices"], ["跌破1000", "跌破1200", "「未设定」"])
        self.assertTrue(parsed["allow_custom"])
        text = strip_ask_user_json(ASK_ANSWER)
        self.assertIn("创建监控前需要确认", text)
        self.assertNotIn("ask_user", text)
        self.assertNotIn("ask_user", strip_display_json(ASK_ANSWER))

    def test_format_ask_user_reply_prefix(self):
        wrapped = format_ask_user_reply("跌破1000")
        self.assertTrue(wrapped.startswith(ASK_USER_ANSWER_PREFIX))
        self.assertIn("跌破1000", wrapped)
        both = format_ask_user_reply("跌破1000", "顺便看下现价")
        self.assertIn("顺便看下现价", both)
        self.assertTrue(both.startswith(ASK_USER_ANSWER_PREFIX))


class AskUserApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        res = cls.client.post(
            "/api/auth/register",
            json={"username": "h4_ask_user", "password": "pass1234"},
        )
        if res.status_code >= 400:
            res = cls.client.post(
                "/api/auth/login",
                json={"username": "h4_ask_user", "password": "pass1234"},
            )
        cls.headers = {"Authorization": f"Bearer {res.json()['token']}"}

    def _poll_done(self, job_id: str, timeout: float = 5.0) -> dict:
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            res = self.client.get(f"/api/chat/jobs/{job_id}", headers=self.headers)
            if res.status_code == 200:
                last = res.json()
                if last.get("status") in {"done", "failed"}:
                    return last
            time.sleep(0.05)
        self.fail(f"job {job_id} 未结束: {last}")

    def test_status_returns_ask_user_and_strips_json(self):
        with patch("app.agent_runtime.run_agent", side_effect=_fake_run_agent):
            created = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "帮我建一个监控任务，当茅台跌破1000提醒我"},
            )
        self.assertEqual(created.status_code, 202, created.text)
        session_id = created.json()["session_id"]
        status = self._poll_done(created.json()["job_id"])
        self.assertEqual(status["status"], "done")
        self.assertNotIn('{"ask_user"', status.get("answer") or "")
        ask = status.get("ask_user")
        self.assertIsInstance(ask, dict)
        self.assertEqual(ask["question"], "跌破多少提醒？")
        self.assertEqual(ask["choices"][0], "跌破1000")
        self.assertTrue(ask["allow_custom"])
        self.assertFalse(ask["answered"])
        kinds = [e.get("kind") for e in (status.get("events") or [])]
        self.assertIn("clarification", kinds)

        hist = self.client.get(f"/api/chat/sessions/{session_id}", headers=self.headers)
        self.assertEqual(hist.status_code, 200)
        assistant = [m for m in hist.json()["messages"] if m["role"] == "assistant"]
        self.assertTrue(assistant)
        evs = assistant[-1].get("events") or []
        self.assertTrue(
            any(isinstance(e, dict) and e.get("kind") == "clarification" for e in evs)
        )

    def test_ask_user_answer_wraps_and_marks_answered(self):
        with patch("app.agent_runtime.run_agent", side_effect=_fake_run_agent):
            created = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "盯住茅台跌破提醒"},
            )
        self.assertEqual(created.status_code, 202, created.text)
        session_id = created.json()["session_id"]
        first = self._poll_done(created.json()["job_id"])
        self.assertFalse(first["ask_user"]["answered"])

        captured = {}

        async def capture_run(_backend, prompt, **kwargs):
            captured["prompt"] = prompt
            result = _fake_result("已记录阈值，继续确认频率。")
            on_event = kwargs.get("on_event")
            if on_event:
                for ev in result.events:
                    on_event(ev)
            return result

        with patch("app.agent_runtime.run_agent", side_effect=capture_run):
            follow = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={
                    "session_id": session_id,
                    "ask_user_answer": "跌破1000",
                },
            )
        self.assertEqual(follow.status_code, 202, follow.text)
        self._poll_done(follow.json()["job_id"])
        self.assertIn(ASK_USER_ANSWER_PREFIX, captured.get("prompt") or "")
        self.assertIn("跌破1000", captured.get("prompt") or "")

        hist = self.client.get(f"/api/chat/sessions/{session_id}", headers=self.headers)
        self.assertEqual(hist.status_code, 200)
        users = [m for m in hist.json()["messages"] if m["role"] == "user"]
        self.assertTrue(any(ASK_USER_ANSWER_PREFIX in (m.get("content") or "") for m in users))
        assistant = [m for m in hist.json()["messages"] if m["role"] == "assistant"]
        clar = None
        for msg in assistant:
            for ev in msg.get("events") or []:
                if isinstance(ev, dict) and ev.get("kind") == "clarification":
                    clar = ev
                    break
        self.assertIsNotNone(clar)
        self.assertTrue(clar.get("answered"))

        marked = mark_ask_user_answered(session_id, "跌破1000")
        self.assertTrue(marked)

    def test_second_ask_user_does_not_inherit_answered(self):
        """第二轮新 ask_user 不得继承上一轮已答标记；两条助理消息各自独立。"""
        q1 = (
            "先确认目标。\n"
            '{"ask_user":{"question":"目标事件是什么？",'
            '"choices":["下一次财报","产品发布","「未设定」"],'
            '"allow_custom":true}}'
        )
        q2 = (
            "再确认持有理由。\n"
            '{"ask_user":{"question":"持有理由是什么？",'
            '"choices":["基本面","交易","「未设定」"],'
            '"allow_custom":true}}'
        )

        async def first_run(_backend, _prompt, **kwargs):
            result = _fake_result(q1)
            on_event = kwargs.get("on_event")
            if on_event:
                for ev in result.events:
                    on_event(ev)
            return result

        async def second_run(_backend, _prompt, **kwargs):
            result = _fake_result(q2)
            on_event = kwargs.get("on_event")
            if on_event:
                for ev in result.events:
                    on_event(ev)
            return result

        with patch("app.agent_runtime.run_agent", side_effect=first_run):
            created = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={"message": "盯住恒生电子，一直盯到目标事件发生"},
            )
        self.assertEqual(created.status_code, 202, created.text)
        session_id = created.json()["session_id"]
        first = self._poll_done(created.json()["job_id"])
        self.assertEqual(first["ask_user"]["question"], "目标事件是什么？")
        self.assertFalse(first["ask_user"]["answered"])

        with patch("app.agent_runtime.run_agent", side_effect=second_run):
            follow = self.client.post(
                "/api/chat",
                headers=self.headers,
                json={
                    "session_id": session_id,
                    "ask_user_answer": "下一次财报",
                },
            )
        self.assertEqual(follow.status_code, 202, follow.text)
        second = self._poll_done(follow.json()["job_id"])
        self.assertEqual(second["ask_user"]["question"], "持有理由是什么？")
        self.assertFalse(
            second["ask_user"]["answered"],
            "新一轮 ask_user 不应被会话级 answered 泄漏为已答",
        )
        clar_kinds = [
            e for e in (second.get("events") or [])
            if isinstance(e, dict) and e.get("kind") == "clarification"
        ]
        self.assertTrue(clar_kinds)
        self.assertEqual(clar_kinds[-1].get("question"), "持有理由是什么？")
        self.assertFalse(clar_kinds[-1].get("answered"))

        hist = self.client.get(f"/api/chat/sessions/{session_id}", headers=self.headers)
        self.assertEqual(hist.status_code, 200)
        assistants = [m for m in hist.json()["messages"] if m["role"] == "assistant"]
        self.assertGreaterEqual(len(assistants), 2)
        flags = []
        for msg in assistants:
            for ev in msg.get("events") or []:
                if isinstance(ev, dict) and ev.get("kind") == "clarification":
                    flags.append((ev.get("question"), bool(ev.get("answered"))))
        self.assertEqual(
            flags,
            [
                ("目标事件是什么？", True),
                ("持有理由是什么？", False),
            ],
        )


class TodoPlanTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_todo_items_json_array(self):
        items = parse_todo_items('["确认标的","核对阈值","生成监控提案"]')
        self.assertEqual(items, ["确认标的", "核对阈值", "生成监控提案"])

    def test_parse_todo_items_fenced_and_object(self):
        raw = '```json\n{"steps":["A","B","C","D"]}\n```'
        self.assertEqual(parse_todo_items(raw), ["A", "B", "C", "D"])

    def test_parse_todo_items_invalid_returns_none(self):
        self.assertIsNone(parse_todo_items(""))
        self.assertIsNone(parse_todo_items("不是 JSON"))
        self.assertIsNone(parse_todo_items('["只有一步"]'))

    async def test_plan_todo_items_uses_flash_and_parses(self):
        async def fake_chat(backend_key, messages, **kwargs):
            self.assertEqual(backend_key, "flash")
            self.assertFalse(kwargs.get("stream"))
            self.assertIsNone(kwargs.get("tools"))
            return {
                "content": '["查现价","比阈值","写提醒规则","给出下一步"]',
                "usage": _usage(),
                "finish_reason": "stop",
            }

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            items = await plan_todo_items("帮我盯茅台跌破1000")
        self.assertEqual(items[0], "查现价")
        self.assertEqual(len(items), 4)

    async def test_run_agent_emits_todo_before_loop(self):
        calls = []

        async def fake_chat(backend_key, messages, **kwargs):
            calls.append(backend_key)
            if backend_key == "flash" and kwargs.get("tools") is None and len(calls) == 1:
                return {
                    "content": '["规划1","规划2","规划3"]',
                    "usage": _usage(),
                    "finish_reason": "stop",
                }
            return {
                "content": "## 结论\n茅台现价约1400。",
                "usage": _usage(),
                "finish_reason": "stop",
                "tool_calls": None,
            }

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent("pro", "茅台现价多少", role="invest", tools_allowlist=[])
        self.assertIsNone(result.error)
        todo = [e for e in result.events if e.kind == "todo"]
        self.assertEqual(len(todo), 1)
        self.assertEqual(todo[0].items, ["规划1", "规划2", "规划3"])
        self.assertIn("规划1", todo[0].text)
        self.assertEqual(todo[0].as_dict()["items"], ["规划1", "规划2", "规划3"])
        self.assertIn("todo", EVENT_KINDS)
        self.assertEqual(result.events[0].kind, "todo")
        # 纯对话轮未执行工具：只落计划，不发 N+1 全完成
        self.assertFalse(any(e.kind == "todo_step" for e in result.events))

    async def test_dialogue_round_does_not_emit_todo_complete(self):
        """纯对话轮（tool_names 为空）事件序列不得含 index=N+1 的 todo_step。"""
        calls = []

        async def fake_chat(backend_key, messages, **kwargs):
            calls.append(backend_key)
            if backend_key == "flash" and kwargs.get("tools") is None and len(calls) == 1:
                return {
                    "content": '["确认标的","核对阈值","写结论"]',
                    "usage": _usage(),
                    "finish_reason": "stop",
                }
            return {
                "content": (
                    "先确认目标事件。\n"
                    '{"ask_user":{"question":"目标事件是什么？",'
                    '"choices":["下一次财报","「未设定」"],"allow_custom":true}}'
                ),
                "usage": _usage(),
                "finish_reason": "stop",
                "tool_calls": None,
            }

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro",
                "盯住恒生电子",
                role="invest",
                tools_allowlist=[],
            )
        self.assertIsNone(result.error)
        self.assertEqual(result.tool_calls, [])
        todo = [e for e in result.events if e.kind == "todo"]
        self.assertEqual(len(todo), 1)
        self.assertEqual(len(todo[0].items), 3)
        steps = [e for e in result.events if e.kind == "todo_step"]
        self.assertEqual(steps, [], "无工具轮不应发射任何 todo_step")
        self.assertEqual(result.events[-1].kind, "answer")

    async def test_run_agent_emits_todo_step_after_each_tool(self):
        calls = []

        async def fake_chat(backend_key, _messages, **kwargs):
            has_tools = bool(kwargs.get("tools"))
            calls.append((backend_key, has_tools))
            if backend_key == "flash" and not has_tools:
                return {
                    "content": '["查现价","核对比价","写结论"]',
                    "usage": _usage(),
                    "finish_reason": "stop",
                }
            tool_n = sum(1 for _, flagged in calls if flagged)
            if has_tools and tool_n <= 2:
                return {
                    "content": f"第{tool_n}轮",
                    "usage": _usage(),
                    "finish_reason": "tool_calls",
                    "tool_calls": [
                        {
                            "id": f"call_{tool_n}",
                            "type": "function",
                            "function": {"name": "agim_now", "arguments": "{}"},
                        }
                    ],
                }
            return {
                "content": "## 结论\n白银短线震荡。",
                "usage": _usage(),
                "finish_reason": "stop",
                "tool_calls": None,
            }

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro",
                "分析下白银",
                role="invest",
                tools_allowlist=["agim_now"],
            )
        self.assertIsNone(result.error)
        steps = [e for e in result.events if e.kind == "todo_step"]
        self.assertEqual([e.index for e in steps], [1, 2])
        self.assertTrue(all(e.total == 3 for e in steps))
        self.assertTrue(all(1 <= e.index <= e.total for e in steps))
        self.assertEqual(steps[0].as_dict()["kind"], "todo_step")
        self.assertEqual(steps[0].as_dict()["index"], 1)
        tool_events = [e for e in result.events if e.kind == "tool"]
        self.assertTrue(all(isinstance(e.duration_ms, int) for e in tool_events))
        self.assertEqual(result.events[-1].kind, "answer")
        self.assertIn("todo", [e.kind for e in result.events])
        self.assertIn("todo_step", EVENT_KINDS)

    async def test_ask_user_answer_skips_todo_complete_even_after_tools(self):
        calls = []

        async def fake_chat(backend_key, _messages, **kwargs):
            has_tools = bool(kwargs.get("tools"))
            calls.append((backend_key, has_tools))
            if backend_key == "flash" and not has_tools:
                return {
                    "content": '["确认标的","核对阈值","写结论"]',
                    "usage": _usage(),
                    "finish_reason": "stop",
                }
            if has_tools and sum(1 for _, flagged in calls if flagged) == 1:
                return {
                    "content": "查记忆",
                    "usage": _usage(),
                    "finish_reason": "tool_calls",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "agim_now", "arguments": "{}"},
                        }
                    ],
                }
            return {
                "content": (
                    "再确认持有理由。\n"
                    '{"ask_user":{"question":"持有理由是什么？",'
                    '"choices":["基本面","「未设定」"],"allow_custom":true}}'
                ),
                "usage": _usage(),
                "finish_reason": "stop",
                "tool_calls": None,
            }

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent(
                "pro",
                "盯住恒生电子",
                role="invest",
                tools_allowlist=["agim_now"],
            )
        self.assertIsNone(result.error)
        steps = [e for e in result.events if e.kind == "todo_step"]
        self.assertEqual([e.index for e in steps], [1])
        self.assertFalse(any(e.index == 4 for e in steps))

    async def test_todo_plan_failure_is_silent(self):
        calls = {"n": 0}

        async def fake_chat(_backend_key, _messages, **_kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("flash down")
            return {
                "content": "## 结论\n茅台现价约1400。",
                "usage": _usage(),
                "finish_reason": "stop",
                "tool_calls": None,
            }

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent("pro", "茅台现价多少", role="invest", tools_allowlist=[])
        self.assertIsNone(result.error)
        self.assertEqual(result.answer, "## 结论\n茅台现价约1400。")
        self.assertFalse(any(e.kind == "todo" for e in result.events))
        self.assertFalse(any(e.kind == "todo_step" for e in result.events))

    async def test_executor_does_not_plan_todo(self):
        async def fake_chat(_backend_key, _messages, **_kwargs):
            return {
                "content": "## 结论\n执行完毕。",
                "usage": _usage(),
                "finish_reason": "stop",
                "tool_calls": None,
            }

        with patch("app.agent_runtime.chat_completion", side_effect=fake_chat):
            result = await run_agent("flash", "执行任务", role="executor", tools_allowlist=[])
        self.assertFalse(any(e.kind == "todo" for e in result.events))


if __name__ == "__main__":
    unittest.main()
