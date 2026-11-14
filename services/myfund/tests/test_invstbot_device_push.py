# -*- coding: utf-8 -*-
"""InvstBot 移动端原生推送：设备登记、终态旁路投递、失效令牌清理。"""
from __future__ import annotations

import json
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.invstbot_device_push import (
    EXPO_PUSH_URL,
    build_messages,
    set_delivery_inline,
    set_device_sender,
    token_hash,
    valid_device_token,
)
from app.main import app
from app.mybot import _finish_run
from app.mybot_events import reset_user_event_hub
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA

_ANSWER = "机密回答原文不要出现在推送里"
_USER_TEXT = "用户原话不要推进离线通道"
_PHONE = "ExponentPushToken[alicePhone_0123456789]"
_TABLET = "ExponentPushToken[aliceTablet_0123456789]"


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


class DeviceTokenRuleTests(unittest.TestCase):
    def test_only_expo_push_tokens_are_accepted(self):
        for token in (_PHONE, "ExpoPushToken[abcdefgh_ij-kl]"):
            self.assertTrue(valid_device_token(token), token)
        for token in (
            "",
            "https://fcm.googleapis.com/wp/token",
            "ExponentPushToken[]",
            "ExponentPushToken[short]",
            "ExponentPushToken[abc def ghij]",
            "xExponentPushToken[abcdefghij]",
        ):
            self.assertFalse(valid_device_token(token), repr(token))

    def test_messages_carry_only_the_allowlisted_payload(self):
        payload = {"bot_id": 3, "run_id": 9, "status": "succeeded", "title": "早盘简报", "summary": "助手 · 已完成"}
        [message] = build_messages([_PHONE], payload)
        self.assertEqual(message["to"], _PHONE)
        self.assertEqual(message["title"], "早盘简报")
        self.assertEqual(message["body"], "助手 · 已完成")
        self.assertEqual(message["data"], {"bot_id": 3, "run_id": 9, "status": "succeeded"})
        [untitled] = build_messages([_PHONE], {"bot_id": 1, "run_id": 2, "status": "failed"})
        self.assertEqual(untitled["title"], "InvstBot")
        self.assertTrue(EXPO_PUSH_URL.startswith("https://exp.host/"))

    def test_schema_and_migration_are_create_only(self):
        self.assertIn("invstbot_push_device", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS invstbot_push_device", MYSQL_SCHEMA)
        self.assertIn("invstbot_push_device", MYSQL_TABLES)
        path = Path(__file__).resolve().parents[1] / "migrations" / "20261115_invstbot_push_device.sql"
        text = path.read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS invstbot_push_device", text)
        code = "\n".join(line for line in text.splitlines() if not line.strip().startswith("--")).upper()
        for verb in ("UPDATE", "INSERT", "DELETE", "DROP"):
            self.assertIsNone(re.search(rf"\b{verb}\b", code), verb)


class DevicePushDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "invstbot_device_alice")
        cls.bob = _register(cls.client, "invstbot_device_bob")

    def setUp(self):
        reset_user_event_hub()
        set_delivery_inline(True)
        with get_conn() as conn:
            conn.execute("DELETE FROM invstbot_push_device")
            conn.execute("DELETE FROM mybot_push_pref")
        self.batches: list[list[dict]] = []
        self.tickets: dict[str, dict] = {}

        def capture(messages):
            self.batches.append([dict(item) for item in messages])
            return [self.tickets.get(item["to"], {"status": "ok", "id": "t"}) for item in messages]

        set_device_sender(capture)

    def tearDown(self):
        set_device_sender(None)
        set_delivery_inline(False)

    def _bot(self, headers, name="推送") -> tuple[int, int]:
        created = self.client.post("/api/mybots", headers=headers, json={"name": name, "persona": ""})
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = int(created.json()["id"])
        with get_conn() as conn:
            row = conn.execute("SELECT user_id FROM mybot WHERE id = ?", (bot_id,)).fetchone()
        return bot_id, int(row["user_id"])

    def _run(self, uid: int, bot_id: int, origin: str) -> int:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, origin, answer) "
                "VALUES (?, ?, 'running', ?, ?, '')",
                (uid, bot_id, _USER_TEXT, origin),
            )
            return int(cur.lastrowid)

    def _device(self, headers, token, platform="ios"):
        return self.client.put("/api/v1/bots/push/device", headers=headers, json={"token": token, "platform": platform})

    def test_routes_require_auth_and_keep_devices_per_user(self):
        self.assertEqual(self.client.get("/api/v1/bots/push/device").status_code, 401)
        self.assertEqual(self._device({}, _PHONE).status_code, 401)
        saved = self._device(self.alice, _PHONE)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["device_count"], 1)
        self.assertTrue(saved.json()["registered"])
        self.assertEqual(self._device(self.alice, "https://evil.example/push").status_code, 400)
        state = self.client.get("/api/v1/bots/push/device", headers=self.bob, params={"token": _PHONE}).json()
        self.assertEqual(state["device_count"], 0)
        self.assertFalse(state["registered"])
        # The same phone signed in as Bob now belongs to Bob only.
        self.assertEqual(self._device(self.bob, _PHONE, "android").json()["device_count"], 1)
        self.assertEqual(self.client.get("/api/mybots/push/device", headers=self.alice).json()["device_count"], 0)
        removed = self.client.request("DELETE", "/api/v1/bots/push/device", headers=self.bob, json={"token": _PHONE})
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.json()["device_count"], 0)

    def test_schedule_finish_pushes_to_every_device_without_answer(self):
        bot_id, uid = self._bot(self.alice, "助手")
        self._device(self.alice, _PHONE)
        self._device(self.alice, _TABLET, "android")
        run_id = self._run(uid, bot_id, "schedule")
        _finish_run(run_id, status="succeeded", answer=_ANSWER)
        self.assertEqual(len(self.batches), 1)
        self.assertEqual({item["to"] for item in self.batches[0]}, {_PHONE, _TABLET})
        for message in self.batches[0]:
            self.assertEqual(message["data"], {"bot_id": bot_id, "run_id": run_id, "status": "succeeded"})
            self.assertIn("助手", message["body"])
            blob = json.dumps(message, ensure_ascii=False)
            self.assertNotIn(_ANSWER, blob)
            self.assertNotIn(_USER_TEXT, blob)

    def test_message_finish_needs_all_finishes(self):
        bot_id, uid = self._bot(self.alice, "聊天")
        self._device(self.alice, _PHONE)
        _finish_run(self._run(uid, bot_id, "message"), status="succeeded", answer=_ANSWER)
        self.assertEqual(self.batches, [])
        self.assertEqual(
            self.client.patch("/api/v1/bots/push", headers=self.alice, json={"all_finishes": True}).status_code, 200,
        )
        _finish_run(self._run(uid, bot_id, "message"), status="succeeded", answer=_ANSWER)
        self.assertEqual(len(self.batches), 1)

    def test_unregistered_device_is_dropped_and_others_kept(self):
        bot_id, uid = self._bot(self.alice, "清理")
        self._device(self.alice, _PHONE)
        self._device(self.alice, _TABLET)
        self.tickets[_TABLET] = {"status": "error", "details": {"error": "DeviceNotRegistered"}}
        _finish_run(self._run(uid, bot_id, "wake"), status="failed", answer="")
        with get_conn() as conn:
            rows = conn.execute("SELECT token_hash FROM invstbot_push_device WHERE user_id = ?", (uid,)).fetchall()
        self.assertEqual({row["token_hash"] for row in rows}, {token_hash(_PHONE)})

    def test_sender_failure_and_disabled_flag_never_block_the_terminal_row(self):
        bot_id, uid = self._bot(self.alice, "失败")
        self._device(self.alice, _PHONE)

        def boom(_messages):
            raise RuntimeError("expo down")

        set_device_sender(boom)
        run_id = self._run(uid, bot_id, "schedule")
        _finish_run(run_id, status="succeeded", answer=_ANSWER)
        with get_conn() as conn:
            self.assertEqual(conn.execute("SELECT status FROM mybot_run WHERE id = ?", (run_id,)).fetchone()["status"], "succeeded")
        set_device_sender(lambda messages: self.batches.append(messages) or [])
        with patch.dict(os.environ, {"INVSTBOT_NATIVE_PUSH": "0"}):
            _finish_run(self._run(uid, bot_id, "schedule"), status="succeeded", answer=_ANSWER)
            self.assertEqual(self._device(self.alice, _TABLET).status_code, 503)
        self.assertEqual(self.batches, [])


if __name__ == "__main__":
    unittest.main()
