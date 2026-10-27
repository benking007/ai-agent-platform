# -*- coding: utf-8 -*-
"""关页 Web Push：订阅多设备，只在 run_finished 后旁路投递。"""
from __future__ import annotations

import base64
import json
import os
import re
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.main import app
from app.mybot import _finish_run
from app.mybot_events import (
    get_hub,
    publish_run_finished_for,
    publish_run_started_from_row,
    reset_user_event_hub,
)
from app.mybot_push import (
    build_push_payload,
    endpoint_hash,
    save_push_subscription,
    set_delivery_inline,
    set_push_sender,
    should_push_finish,
    valid_vapid_public_key,
    PushSubscriptionIn,
)
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


_P256 = _b64(b"\x04" + (b"\x11" * 64))
_AUTH = _b64(b"\x22" * 16)
_ANSWER = "机密回答原文不要出现在推送里"
_USER_TEXT = "用户原话不要推进离线通道"


def _vapid_pair() -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    numbers = key.public_key().public_numbers()
    raw = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    return _b64(raw), private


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


def _keys() -> dict:
    return {"p256dh": _P256, "auth": _AUTH}


class WebPushRuleTests(unittest.TestCase):
    def test_default_origins_and_all_finishes_flag(self):
        for origin in ("schedule", "wake", "once", " SCHEDULE "):
            self.assertTrue(should_push_finish(origin, all_finishes=False), origin)
        self.assertFalse(should_push_finish("message", all_finishes=False))
        self.assertFalse(should_push_finish("", all_finishes=False))
        self.assertTrue(should_push_finish("message", all_finishes=True))

    def test_payload_allowlist_has_no_answer_fields(self):
        payload = build_push_payload(
            bot_id=3,
            run_id=9,
            status="succeeded",
            title="早盘喝水",
            bot_name="助手",
        )
        self.assertEqual(
            set(payload),
            {"bot_id", "run_id", "status", "title", "summary"},
        )
        self.assertEqual(payload["title"], "早盘喝水")
        self.assertEqual(payload["summary"], "助手 · 已完成")
        self.assertNotIn("answer", payload)
        self.assertNotIn("user_message", payload)
        blob = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(_ANSWER, blob)
        self.assertNotIn(_USER_TEXT, blob)

    def test_schema_and_migration_are_create_only(self):
        self.assertIn("mybot_push_subscription", SCHEMA)
        self.assertIn("mybot_push_pref", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_push_subscription", MYSQL_SCHEMA)
        self.assertIn("mybot_push_subscription", MYSQL_TABLES)
        self.assertIn("mybot_push_pref", MYSQL_TABLES)
        self.assertLess(
            MYSQL_TABLES.index("mybot_push_subscription"),
            MYSQL_TABLES.index("mybot"),
        )
        path = (
            Path(__file__).resolve().parents[1]
            / "migrations"
            / "20261027_mybot_web_push.sql"
        )
        text = path.read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_push_subscription", text)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_push_pref", text)
        code = "\n".join(
            line for line in text.splitlines() if not line.strip().startswith("--")
        )
        scrubbed = code.upper().replace("ON UPDATE CURRENT_TIMESTAMP", "")
        self.assertIsNone(re.search(r"\bUPDATE\b", scrubbed))
        self.assertIsNone(re.search(r"\bINSERT\b", scrubbed))
        self.assertIsNone(re.search(r"\bDELETE\b", scrubbed))
        self.assertNotIn("MYBOT_DECISION_ROUTING=ON", scrubbed)
        self.assertNotIn("MYBOT_DECISION_CUTOVER=ON", scrubbed)


class WebPushDeliveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "mybot_push_alice")
        cls.bob = _register(cls.client, "mybot_push_bob")
        cls.public, cls.private = _vapid_pair()
        os.environ["MYBOT_VAPID_PUBLIC_KEY"] = cls.public
        os.environ["MYBOT_VAPID_PRIVATE_KEY"] = cls.private
        os.environ["MYBOT_VAPID_SUBJECT"] = "mailto:push-test@example.com"

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("MYBOT_VAPID_PUBLIC_KEY", None)
        os.environ.pop("MYBOT_VAPID_PRIVATE_KEY", None)
        os.environ.pop("MYBOT_VAPID_SUBJECT", None)

    def setUp(self):
        reset_user_event_hub()
        set_delivery_inline(True)
        with get_conn() as conn:
            conn.execute("DELETE FROM mybot_push_subscription")
            conn.execute("DELETE FROM mybot_push_pref")
        self.sent: list = []

        def capture(target, payload, plan):
            self.sent.append((target, dict(payload), plan))

        set_push_sender(capture)

    def tearDown(self):
        set_push_sender(None)
        set_delivery_inline(False)

    def _uid_for_bot(self, bot_id: int) -> int:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT user_id FROM mybot WHERE id = ?",
                (int(bot_id),),
            ).fetchone()
        self.assertIsNotNone(row)
        return int(row["user_id"])

    def _bot(self, headers, name="推送") -> tuple[int, int]:
        created = self.client.post(
            "/api/mybots",
            headers=headers,
            json={"name": name, "persona": ""},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = int(created.json()["id"])
        return bot_id, self._uid_for_bot(bot_id)

    def _run(self, uid: int, bot_id: int, origin: str, *, task_id: int | None = None) -> int:
        with get_conn() as conn:
            if task_id is None:
                cur = conn.execute(
                    "INSERT INTO mybot_run "
                    "(user_id, bot_id, status, user_message, origin, answer) "
                    "VALUES (?, ?, 'running', ?, ?, '')",
                    (uid, bot_id, _USER_TEXT, origin),
                )
            else:
                cur = conn.execute(
                    "INSERT INTO mybot_run "
                    "(user_id, bot_id, status, user_message, origin, "
                    "schedule_task_id, answer) "
                    "VALUES (?, ?, 'running', ?, ?, ?, '')",
                    (uid, bot_id, _USER_TEXT, origin, task_id),
                )
            return int(cur.lastrowid)

    def _subscribe(self, user_id: int, endpoint: str) -> None:
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mybot_push_subscription "
                "(user_id, endpoint, endpoint_hash, p256dh, auth) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, endpoint, endpoint_hash(endpoint), _P256, _AUTH),
            )

    def _assert_quiet(self, payload: dict) -> None:
        blob = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(_ANSWER, blob)
        self.assertNotIn(_USER_TEXT, blob)
        self.assertNotIn("answer", payload)
        self.assertNotIn("user_message", payload)
        self.assertEqual(
            set(payload) <= {"bot_id", "run_id", "status", "title", "summary"},
            True,
        )

    def test_schedule_finish_pushes_title_not_answer(self):
        bot_id, uid = self._bot(self.alice, "助手")
        with get_conn() as conn:
            task = conn.execute(
                "INSERT INTO automation_task "
                "(user_id, bot_id, name, description, task_type, schedule_type, "
                "schedule_value, symbols, proposal, clarification) "
                "VALUES (?, ?, '早盘喝水', '', 'custom', 'daily', '09:00', '[]', '{}', '[]')",
                (uid, bot_id),
            )
            task_id = int(task.lastrowid)
        run_id = self._run(uid, bot_id, "schedule", task_id=task_id)
        self._subscribe(uid, "https://push.example/alice-phone")
        _finish_run(run_id, status="succeeded", answer=_ANSWER)
        self.assertEqual(len(self.sent), 1)
        target, payload, _plan = self.sent[0]
        self.assertEqual(target.endpoint, "https://push.example/alice-phone")
        self.assertEqual(payload["bot_id"], bot_id)
        self.assertEqual(payload["run_id"], run_id)
        self.assertEqual(payload["status"], "succeeded")
        self.assertEqual(payload["title"], "早盘喝水")
        self.assertIn("助手", payload["summary"])
        self.assertIn("已完成", payload["summary"])
        self._assert_quiet(payload)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn(_ANSWER, row["answer"])
        finished = [
            item
            for item in get_hub().history(uid)
            if int(item["run_id"]) == run_id and item["kind"] == "run_finished"
        ]
        self.assertEqual(finished[0]["title"], "早盘喝水")
        self.assertNotIn("answer", finished[0])

    def test_message_finish_stays_quiet_until_all_finishes(self):
        bot_id, uid = self._bot(self.alice, "聊天")
        self._subscribe(uid, "https://push.example/alice-desk")
        run_id = self._run(uid, bot_id, "message")
        _finish_run(run_id, status="succeeded", answer=_ANSWER)
        self.assertEqual(self.sent, [])
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mybot_push_pref (user_id, all_finishes) VALUES (?, 1)",
                (uid,),
            )
            cur = conn.execute(
                "INSERT INTO mybot_run "
                "(user_id, bot_id, status, user_message, origin, answer) "
                "VALUES (?, ?, 'running', ?, 'message', '')",
                (uid, bot_id, _USER_TEXT),
            )
            second = int(cur.lastrowid)
        _finish_run(second, status="failed", error="停")
        self.assertEqual(len(self.sent), 1)
        payload = self.sent[0][1]
        self.assertNotIn("title", payload)
        self.assertIn("未完成", payload["summary"])
        self._assert_quiet(payload)

    def test_wake_and_once_push_without_schedule_title(self):
        bot_id, uid = self._bot(self.alice, "唤醒")
        self._subscribe(uid, "https://push.example/wake")
        for origin in ("wake", "once"):
            self.sent.clear()
            run_id = self._run(uid, bot_id, origin)
            publish_run_finished_for(
                run_id=run_id,
                user_id=uid,
                bot_id=bot_id,
                status="succeeded",
            )
            self.assertEqual(len(self.sent), 1, origin)
            self.assertNotIn("title", self.sent[0][1])
            self._assert_quiet(self.sent[0][1])

    def test_started_and_duplicate_finish_do_not_push(self):
        bot_id, uid = self._bot(self.alice, "一次")
        run_id = self._run(uid, bot_id, "schedule")
        self._subscribe(uid, "https://push.example/once-only")
        publish_run_started_from_row(run_id)
        self.assertEqual(self.sent, [])
        publish_run_finished_for(
            run_id=run_id,
            user_id=uid,
            bot_id=bot_id,
            status="succeeded",
        )
        publish_run_finished_for(
            run_id=run_id,
            user_id=uid,
            bot_id=bot_id,
            status="succeeded",
        )
        self.assertEqual(len(self.sent), 1)

    def test_two_devices_and_expired_endpoint_is_dropped(self):
        bot_id, uid = self._bot(self.alice, "多设备")
        self._subscribe(uid, "https://push.example/phone")
        self._subscribe(uid, "https://push.example/laptop")

        def flaky(target, payload, plan):
            self.sent.append((target, dict(payload), plan))
            if target.endpoint.endswith("/phone"):
                exc = RuntimeError("gone")
                exc.response = type("R", (), {"status_code": 410})()
                raise exc

        set_push_sender(flaky)
        run_id = self._run(uid, bot_id, "wake")
        publish_run_finished_for(
            run_id=run_id,
            user_id=uid,
            bot_id=bot_id,
            status="succeeded",
        )
        self.assertEqual(
            {item[0].endpoint for item in self.sent},
            {"https://push.example/phone", "https://push.example/laptop"},
        )
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT endpoint FROM mybot_push_subscription WHERE user_id = ?",
                (uid,),
            ).fetchall()
        self.assertEqual([row["endpoint"] for row in rows], ["https://push.example/laptop"])

    def test_sender_failure_does_not_block_terminal_row(self):
        bot_id, uid = self._bot(self.alice, "失败")
        self._subscribe(uid, "https://push.example/down")

        def boom(target, payload, plan):
            raise RuntimeError("push down")

        set_push_sender(boom)
        run_id = self._run(uid, bot_id, "once")
        _finish_run(run_id, status="succeeded", answer=_ANSWER)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status FROM mybot_run WHERE id = ?",
                (run_id,),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertTrue(
            any(
                item["kind"] == "run_finished" and int(item["run_id"]) == run_id
                for item in get_hub().history(uid)
            )
        )

    def test_no_subscription_does_not_send(self):
        bot_id, uid = self._bot(self.alice, "空")
        run_id = self._run(uid, bot_id, "schedule")
        publish_run_finished_for(
            run_id=run_id,
            user_id=uid,
            bot_id=bot_id,
            status="succeeded",
        )
        self.assertEqual(self.sent, [])

    def test_pem_loads_for_pywebpush(self):
        from py_vapid import Vapid

        self.assertTrue(valid_vapid_public_key(self.public))
        vapid = Vapid.from_pem(self.private.encode("utf-8"))
        headers = vapid.sign(
            {"sub": "mailto:push-test@example.com", "aud": "https://push.example"}
        )
        self.assertIn("Authorization", headers)

    def test_routes_require_auth_and_keep_subscriptions_per_user(self):
        missing = self.client.get("/api/mybots/push")
        self.assertEqual(missing.status_code, 401, missing.text)
        saved = os.environ.pop("MYBOT_VAPID_PUBLIC_KEY")
        try:
            bare = self.client.get("/api/mybots/push", headers=self.alice)
            self.assertEqual(bare.status_code, 200, bare.text)
            self.assertFalse(bare.json()["configured"])
            blocked = self.client.put(
                "/api/mybots/push/subscription",
                headers=self.alice,
                json={"endpoint": "https://push.example/nope", "keys": _keys()},
            )
            self.assertEqual(blocked.status_code, 503, blocked.text)
        finally:
            os.environ["MYBOT_VAPID_PUBLIC_KEY"] = saved

        bad = self.client.put(
            "/api/mybots/push/subscription",
            headers=self.alice,
            json={"endpoint": "http://evil.example/push", "keys": _keys()},
        )
        self.assertEqual(bad.status_code, 400, bad.text)

        alice_bot, alice_id = self._bot(self.alice, "甲")
        bob_bot, bob_id = self._bot(self.bob, "乙")
        self.assertNotEqual(alice_id, bob_id)
        first = self.client.put(
            "/api/mybots/push/subscription",
            headers=self.alice,
            json={"endpoint": "https://push.example/shared-browser", "keys": _keys()},
        )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["endpoints"], ["https://push.example/shared-browser"])
        self.assertTrue(first.json()["configured"])
        self.assertFalse(first.json()["all_finishes"])
        second = self.client.put(
            "/api/mybots/push/subscription",
            headers=self.alice,
            json={"endpoint": "https://push.example/alice-tablet", "keys": _keys()},
        )
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(len(second.json()["endpoints"]), 2)

        bob_view = self.client.get("/api/mybots/push", headers=self.bob)
        self.assertEqual(bob_view.json()["endpoints"], [])
        stolen = self.client.request(
            "DELETE",
            "/api/mybots/push/subscription",
            headers=self.bob,
            json={"endpoint": "https://push.example/alice-tablet"},
        )
        self.assertEqual(stolen.status_code, 200, stolen.text)
        still = self.client.get("/api/mybots/push", headers=self.alice)
        self.assertIn("https://push.example/alice-tablet", still.json()["endpoints"])

        moved = self.client.put(
            "/api/mybots/push/subscription",
            headers=self.bob,
            json={"endpoint": "https://push.example/shared-browser", "keys": _keys()},
        )
        self.assertEqual(moved.status_code, 200, moved.text)
        self.assertEqual(moved.json()["endpoints"], ["https://push.example/shared-browser"])
        alice_left = self.client.get("/api/mybots/push", headers=self.alice)
        self.assertNotIn("https://push.example/shared-browser", alice_left.json()["endpoints"])

        pref = self.client.patch(
            "/api/mybots/push",
            headers=self.bob,
            json={"all_finishes": True},
        )
        self.assertEqual(pref.status_code, 200, pref.text)
        self.assertTrue(pref.json()["all_finishes"])
        self.assertFalse(alice_left.json()["all_finishes"])
        alice_again = self.client.get("/api/mybots/push", headers=self.alice)
        self.assertFalse(alice_again.json()["all_finishes"])

        removed = self.client.request(
            "DELETE",
            "/api/mybots/push/subscription",
            headers=self.bob,
            json={"endpoint": "https://push.example/shared-browser"},
        )
        self.assertEqual(removed.json()["endpoints"], [])
        self.assertNotEqual(alice_bot, bob_bot)

    def test_device_cap_drops_oldest(self):
        _bot, uid = self._bot(self.alice, "上限")
        for index in range(21):
            body = PushSubscriptionIn.model_validate(
                {
                    "endpoint": f"https://push.example/cap-{uid}-{index}",
                    "keys": _keys(),
                }
            )
            save_push_subscription(uid, body)
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT endpoint FROM mybot_push_subscription WHERE user_id = ? "
                "AND endpoint LIKE ? ORDER BY id",
                (uid, f"https://push.example/cap-{uid}-%"),
            ).fetchall()
        endpoints = [row["endpoint"] for row in rows]
        self.assertEqual(len(endpoints), 20)
        self.assertNotIn(f"https://push.example/cap-{uid}-0", endpoints)
        self.assertIn(f"https://push.example/cap-{uid}-20", endpoints)


if __name__ == "__main__":
    unittest.main()
