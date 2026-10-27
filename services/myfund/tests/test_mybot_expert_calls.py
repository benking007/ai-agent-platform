# -*- coding: utf-8 -*-
"""Bot Management：expert-calls 列表与统计。"""
from __future__ import annotations

import json
import unittest

from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.main import app
from app.mybot_delivery import STATUS_IN_PROGRESS, record_message_delivery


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


def _user_id(bot_id: int) -> int:
    with get_conn() as conn:
        return int(
            conn.execute(
                "SELECT user_id FROM mybot WHERE id = ?",
                (int(bot_id),),
            ).fetchone()["user_id"]
        )


class ExpertCallsApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "expert_calls_alice")
        cls.bob = _register(cls.client, "expert_calls_bob")

    def _create_bot(self, headers: dict, name: str) -> int:
        created = self.client.post(
            "/api/mybots",
            headers=headers,
            json={"name": name, "persona": "测试"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        return int(created.json()["id"])

    def _seed_run(self, bot_id: int, user_message: str, *, status: str = "succeeded") -> int:
        user_id = _user_id(bot_id)
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, bot_id, status, user_message, "ok"),
            )
            return int(cur.lastrowid)

    def _seed_call(self, bot_id: int, run_id: int, call_id: str, status: str) -> None:
        user_id = _user_id(bot_id)
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO expert_call "
                "(id, user_id, bot_id, session_id, idempotency_key, request_hash, status, request_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    call_id,
                    user_id,
                    bot_id,
                    f"mybot:{bot_id}:{run_id}",
                    f"mybot:{bot_id}:{run_id}",
                    "hash",
                    status,
                    json.dumps({"user_text": "fallback title"}, ensure_ascii=False),
                ),
            )

    def test_empty_list_and_stats(self):
        bot_id = self._create_bot(self.alice, "空列表")
        listing = self.client.get(
            f"/api/mybots/{bot_id}/expert-calls",
            headers=self.alice,
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        body = listing.json()
        self.assertEqual(body["items"], [])
        self.assertFalse(body["has_more"])
        self.assertIsNone(body["next_cursor"])

        stats = self.client.get(
            f"/api/mybots/{bot_id}/expert-calls/stats",
            headers=self.alice,
        )
        self.assertEqual(stats.status_code, 200, stats.text)
        self.assertEqual(stats.json(), {"in_progress": 0, "completed": 0})

    def test_list_includes_peer_bot_and_counts(self):
        bot_id = self._create_bot(self.alice, "专家宿主")
        peer_id = self._create_bot(self.alice, "同行 bot")
        patched = self.client.patch(
            f"/api/mybots/{bot_id}",
            headers=self.alice,
            json={"delivery_peer_bot_id": peer_id},
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["delivery_peer_bot_id"], peer_id)
        run_done = self._seed_run(bot_id, "帮我深度分析 minimax")
        run_open = self._seed_run(bot_id, "帮我深度分析 xxxxx", status="running")
        done_id = "exp_calls_done"
        open_id = "exp_calls_open"
        self._seed_call(bot_id, run_done, done_id, "succeeded")
        self._seed_call(bot_id, run_open, open_id, "running")
        record_message_delivery(
            message_id=run_done,
            direction="to",
            expert_call_id=done_id,
            status=STATUS_IN_PROGRESS,
        )
        record_message_delivery(
            message_id=run_done,
            direction="from",
            expert_call_id=done_id,
            status="received",
        )
        record_message_delivery(
            message_id=run_open,
            direction="to",
            expert_call_id=open_id,
            status=STATUS_IN_PROGRESS,
        )

        listing = self.client.get(
            f"/api/mybots/{bot_id}/expert-calls?limit=10",
            headers=self.alice,
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        items = listing.json()["items"]
        self.assertEqual(len(items), 2)
        titles = {item["title"] for item in items}
        self.assertIn("帮我深度分析 minimax", titles)
        self.assertIn("帮我深度分析 xxxxx", titles)
        by_id = {item["call_id"]: item for item in items}
        self.assertEqual(by_id[open_id]["ui_status"], "in_progress")
        self.assertEqual(by_id[open_id]["status_label"], "正在工作")
        self.assertEqual(by_id[done_id]["ui_status"], "completed")
        self.assertEqual(by_id[done_id]["status_label"], "已完成")

        stats = self.client.get(
            f"/api/mybots/{bot_id}/expert-calls/stats",
            headers=self.alice,
        )
        self.assertEqual(stats.json(), {"in_progress": 1, "completed": 1})

    def test_patch_can_clear_delivery_peer_bot_id(self):
        first = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "源", "persona": ""},
        )
        second = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "目标", "persona": ""},
        )
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(second.status_code, 201, second.text)
        bot_id = first.json()["id"]
        peer_id = second.json()["id"]
        set_peer = self.client.patch(
            f"/api/mybots/{bot_id}",
            headers=self.alice,
            json={"delivery_peer_bot_id": peer_id},
        )
        self.assertEqual(set_peer.status_code, 200, set_peer.text)
        self.assertEqual(set_peer.json()["delivery_peer_bot_id"], peer_id)
        cleared = self.client.patch(
            f"/api/mybots/{bot_id}",
            headers=self.alice,
            json={"delivery_peer_bot_id": None},
        )
        self.assertEqual(cleared.status_code, 200, cleared.text)
        self.assertIsNone(cleared.json()["delivery_peer_bot_id"])

    def test_foreign_user_gets_404(self):
        bot_id = self._create_bot(self.alice, "隔离")
        denied = self.client.get(
            f"/api/mybots/{bot_id}/expert-calls",
            headers=self.bob,
        )
        self.assertEqual(denied.status_code, 404, denied.text)
        denied_stats = self.client.get(
            f"/api/mybots/{bot_id}/expert-calls/stats",
            headers=self.bob,
        )
        self.assertEqual(denied_stats.status_code, 404, denied_stats.text)
