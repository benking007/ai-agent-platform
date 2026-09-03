# -*- coding: utf-8 -*-
"""H1b 用户记忆：upsert 去重、关键词检索、蒸馏 JSON 解析。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.agent_runtime import run_agent  # noqa: E402
from app.agent_tools import TOOL_REGISTRY, invoke_tool  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402
from app.memory import (  # noqa: E402
    DISTILL_SYSTEM,
    distill_turn_memory,
    extract_keywords,
    parse_distill_json,
    search_user_memory,
    upsert_user_memory,
)


def _usage() -> dict:
    return {
        "prompt_tokens": 8,
        "completion_tokens": 3,
        "total_tokens": 11,
        "input_tokens": 8,
        "output_tokens": 3,
    }


def _tool_resp(name: str, args: str, content: str = "记一下", call_id: str = "c1"):
    return {
        "content": content,
        "usage": _usage(),
        "finish_reason": "tool_calls",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": args},
            }
        ],
        "model": "fake",
        "key": "pro",
    }


def _answer_resp(text: str = "终答"):
    return {
        "content": text,
        "usage": _usage(),
        "finish_reason": "stop",
        "tool_calls": None,
        "model": "fake",
        "key": "pro",
    }


class MemoryStoreTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("mem_owner", "x"),
            )
            cls.uid = int(cur.lastrowid)
            cur2 = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("mem_other", "x"),
            )
            cls.other = int(cur2.lastrowid)

    def test_save_dedup_updates_same_what(self):
        first = upsert_user_memory(
            self.uid, "持仓-五粮液", "2 万股，成本 1100", source="manual"
        )
        self.assertFalse(first["updated"])
        second = upsert_user_memory(
            self.uid, "持仓-五粮液", "2 万股，成本 1200", source="job-2"
        )
        self.assertTrue(second["updated"])
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(second["detail"], "2 万股，成本 1200")
        with get_conn() as conn:
            n = conn.execute(
                "SELECT COUNT(*) FROM user_memory WHERE user_id = ? AND what = ?",
                (self.uid, "持仓-五粮液"),
            ).fetchone()[0]
        self.assertEqual(n, 1)

    async def test_memory_search_keyword_hit(self):
        upsert_user_memory(
            self.uid, "持仓-贵州茅台", "5 万股，成本 1100，长期持有", source="t"
        )
        upsert_user_memory(self.other, "持仓-贵州茅台", "别人的仓", source="t")
        rows = search_user_memory(self.uid, "我的持仓成本是多少")
        blob = " ".join(f"{r['what']} {r['detail']}" for r in rows)
        self.assertIn("1100", blob)
        self.assertIn("茅台", blob)
        self.assertNotIn("别人的仓", blob)
        text = await invoke_tool(
            "memory_search",
            {"query": "持仓成本"},
            context={"user_id": self.uid},
        )
        self.assertIn("1100", text)
        self.assertLessEqual(len(text), 4000)

    async def test_memory_save_via_tool(self):
        text = await invoke_tool(
            "memory_save",
            {"what": "风险偏好", "detail": "偏稳健，不追涨停"},
            context={"user_id": self.uid},
        )
        self.assertIn("风险偏好", text)
        again = await invoke_tool(
            "memory_save",
            {"what": "风险偏好", "detail": "可接受中等波动"},
            context={"user_id": self.uid},
        )
        self.assertIn('"updated":true', again.replace(" ", ""))
        missing = await invoke_tool("memory_save", {"what": "x", "detail": "y"})
        self.assertIn("缺少用户上下文", missing)

    def test_keywords_include_cn_bigrams(self):
        kws = extract_keywords("我的持仓成本是多少？")
        self.assertIn("持仓", kws)
        self.assertIn("成本", kws)


class DistillParseTests(unittest.IsolatedAsyncioTestCase):
    def test_parse_raw_array(self):
        facts = parse_distill_json(
            '[{"what":"持仓-贵州茅台","detail":"5万股成本1100"}]'
        )
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["what"], "持仓-贵州茅台")
        self.assertIn("1100", facts[0]["detail"])

    def test_parse_fenced_and_noise(self):
        text = (
            "如下：\n```json\n"
            '[{"what":"偏好","detail":"红利"},{"what":"关注","detail":"600519"}]\n'
            "```\n完"
        )
        facts = parse_distill_json(text)
        self.assertEqual(len(facts), 2)
        self.assertEqual(facts[0]["what"], "偏好")

    def test_parse_empty_and_invalid(self):
        self.assertEqual(parse_distill_json(""), [])
        self.assertEqual(parse_distill_json("[]"), [])
        self.assertEqual(parse_distill_json("不是 json"), [])
        self.assertEqual(parse_distill_json('{"what":"x"}'), [])

    def test_parse_caps_at_three(self):
        payload = [
            {"what": f"w{i}", "detail": str(i)} for i in range(6)
        ]
        import json as json_mod

        facts = parse_distill_json(json_mod.dumps(payload, ensure_ascii=False))
        self.assertEqual(len(facts), 3)

    async def test_distill_mocks_chat_completion(self):
        init_db()
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("mem_distill", "x"),
            )
            uid = int(cur.lastrowid)

        async def fake_chat(backend_key, messages, **kwargs):
            self.assertEqual(backend_key, "flash")
            self.assertFalse(kwargs.get("stream", False))
            self.assertEqual(messages[0]["content"], DISTILL_SYSTEM)
            self.assertIn("5 万股", messages[1]["content"])
            return {
                "content": (
                    '[{"what":"持仓-贵州茅台","detail":"5万股，成本1100，长期持有"}]'
                ),
                "usage": _usage(),
                "finish_reason": "stop",
            }

        with patch("app.llm.chat_completion", side_effect=fake_chat):
            saved = await distill_turn_memory(
                uid,
                "我持有 5 万股贵州茅台，成本 1100，长期持有",
                "已记下您的持仓事实。",
                source="job-distill",
            )
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["what"], "持仓-贵州茅台")
        rows = search_user_memory(uid, "茅台 成本")
        self.assertTrue(any("1100" in (r["detail"] or "") for r in rows))

    async def test_distill_failure_silent(self):
        async def boom(*_a, **_k):
            raise RuntimeError("upstream down")

        with patch("app.llm.chat_completion", side_effect=boom):
            out = await distill_turn_memory(1, "hi", "ans", source="x")
        self.assertEqual(out, [])


class ContextInjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_agent_injects_user_id(self):
        seen: dict = {}
        orig = TOOL_REGISTRY["memory_save"].handler

        async def capture(args):
            seen.update(args)
            return '{"ok":true}'

        TOOL_REGISTRY["memory_save"].handler = capture
        queue = [
            _tool_resp(
                "memory_save",
                '{"what":"偏好","detail":"偏爱红利"}',
            ),
            _answer_resp("结论：已记住你的红利偏好。"),
        ]

        async def fake_chat(_backend_key, _messages, **_kwargs):
            return queue.pop(0)

        try:
            with (
                patch("app.agent_runtime.chat_completion", side_effect=fake_chat),
                patch("app.points.get_balance", return_value=1),
            ):
                result = await run_agent(
                    "flash",
                    "记住我偏爱红利",
                    role="executor",
                    tools_allowlist=["memory_save"],
                    context={"user_id": 42},
                )
        finally:
            TOOL_REGISTRY["memory_save"].handler = orig
        self.assertIsNone(result.error)
        self.assertEqual(seen.get("_user_id"), 42)
        self.assertEqual(seen.get("what"), "偏好")


if __name__ == "__main__":
    unittest.main()
