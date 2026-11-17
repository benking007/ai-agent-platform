# -*- coding: utf-8 -*-
"""Pill 对话流只读组装与 API。失败不伪造 from，不跳工作台。"""
from __future__ import annotations

import json
import unittest

from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.main import app
from app.mybot_delivery import AGENT_KIND_PEER_BOT, STATUS_FAILED, STATUS_IN_PROGRESS
from app.mybot_peer_thread import FAILED_THREAD_TEXT, build_peer_thread

_PEER = {"id": 1, "kind": AGENT_KIND_PEER_BOT, "name": "研究助手", "icon": "", "open_url": "https://invstbot.com/42"}


def _register(client: TestClient, username: str) -> dict:
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pass1234"},
    )
    if response.status_code >= 400:
        response = client.post(
            "/api/auth/login",
            json={"email": f"{username}@example.com", "password": "pass1234"},
        )
    assert response.status_code < 400, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


class PeerThreadBuildTests(unittest.TestCase):
    def test_order_is_brief_then_reply(self):
        report = "# 茅台深度\n\n结论先行，估值中性。\n\n## 估值\n\n" + ("数字 " * 40)
        thread = build_peer_thread(
            call_id="peer_order",
            bot_id=3,
            run_id=9,
            session_id="peer:3:9",
            call_status="succeeded",
            run_status="succeeded",
            request_json={"input_text": "## 需求背景\n看茅台", "user_text": "原话"},
            run_answer=report,
            to_status="in_progress",
            has_from=True,
            agent=_PEER,
        )
        self.assertFalse(thread["continuable"])
        self.assertTrue(thread["readonly"])
        self.assertEqual(thread["status"], "succeeded")
        self.assertEqual([item["kind"] for item in thread["messages"]], ["brief", "reply"])
        self.assertEqual(thread["messages"][0]["text"], "## 需求背景\n看茅台")
        self.assertEqual(thread["messages"][0]["brief_source"], "input_text")
        reply = thread["messages"][1]
        self.assertEqual(reply["role"], "agent")
        self.assertEqual(reply["text"], "")
        self.assertNotIn("数字 数字", reply["summary"])
        self.assertEqual(reply["reader"]["title"], "原话")
        self.assertIn("数字 数字", reply["reader"]["markdown"])
        self.assertEqual(thread["agent"]["kind"], AGENT_KIND_PEER_BOT)

    def test_failed_thread_has_no_agent_message(self):
        thread = build_peer_thread(
            call_id="peer_fail",
            bot_id=1,
            run_id=2,
            session_id="peer:1:2",
            call_status="failed",
            run_status="failed",
            request_json={"exec_text": "交给助手的原话"},
            answer_json={"text": "不该出现的回包"},
            run_answer="boom: 不该出现",
            to_status=STATUS_FAILED,
            has_from=True,
            agent=_PEER,
        )
        self.assertEqual(thread["status"], "failed")
        self.assertEqual(thread["messages"][0]["brief_source"], "exec_text")
        self.assertNotIn("agent", [item["role"] for item in thread["messages"]])
        self.assertEqual(thread["messages"][-1]["text"], FAILED_THREAD_TEXT)
        self.assertNotIn("不该出现", json.dumps(thread["messages"], ensure_ascii=False))

    def test_in_progress_stops_before_reply(self):
        thread = build_peer_thread(
            call_id="peer_run",
            bot_id=1,
            run_id=2,
            session_id="peer:1:2",
            call_status="running",
            run_status="running",
            request_json={"input_text": "简报"},
            answer_json={"text": "半成品"},
            to_status=STATUS_IN_PROGRESS,
            has_from=False,
            agent={},
        )
        self.assertEqual(thread["status"], "in_progress")
        self.assertEqual([item["kind"] for item in thread["messages"]], ["brief"])
        self.assertEqual(thread["agent"]["kind"], AGENT_KIND_PEER_BOT)


class PeerThreadApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "peer_thread_alice")

    def test_historical_expert_call_and_junk_ids_are_404(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "对话流宿主", "persona": "测试"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = int(created.json()["id"])
        with get_conn() as conn:
            user_id = int(conn.execute("SELECT user_id FROM mybot WHERE id = ?", (bot_id,)).fetchone()["user_id"])
            conn.execute(
                "INSERT INTO expert_call "
                "(id, user_id, bot_id, session_id, idempotency_key, request_hash, status, request_json) "
                "VALUES (?, ?, ?, ?, ?, 'hash', 'succeeded', ?)",
                ("exp_legacy_thread", user_id, bot_id, f"mybot:{bot_id}:1", f"mybot:{bot_id}:1",
                 json.dumps({"input_text": "旧简报"}, ensure_ascii=False)),
            )
        for call_id in ("exp_legacy_thread", "nope!id"):
            got = self.client.get(
                f"/api/mybots/{bot_id}/deliveries/{call_id}/thread",
                headers=self.alice,
            )
            self.assertEqual(got.status_code, 404, got.text)


if __name__ == "__main__":
    unittest.main()
