# -*- coding: utf-8 -*-
"""Bot Management：按 bot 列出定时任务并切换 enabled。"""
from __future__ import annotations

import json
import sqlite3
import unittest

from fastapi.testclient import TestClient

from app.automation import insert_automation
from app.chat_proposal import persist_proposal_from_answer
from app.db import ensure_automation_task_bot_id, get_conn, init_db
from app.main import app

SAMPLE_PROPOSAL = (
    '{"proposal":{"name":"早报","task_type":"W6_SCHEDULED_REPORT",'
    '"schedule_type":"daily","schedule_value":"09:00",'
    '"description":"每个交易日早报","symbols":["600519"],'
    '"timezone":"Asia/Shanghai"}}'
)


def _register(client: TestClient, username: str) -> tuple[dict, int]:
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pass1234"},
    )
    assert response.status_code < 400, response.text
    body = response.json()
    return {"Authorization": f"Bearer {body['token']}"}, int(body["id"])


class ScheduleSchemaTests(unittest.TestCase):
    def test_migrate_adds_nullable_bot_id_and_index(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE automation_task ("
            "id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT)"
        )
        ensure_automation_task_bot_id(conn)
        cols = {
            row[1] for row in conn.execute("PRAGMA table_info(automation_task)")
        }
        self.assertIn("bot_id", cols)
        indexes = {
            row[1]
            for row in conn.execute("PRAGMA index_list(automation_task)")
        }
        self.assertIn("idx_automation_task_user_bot", indexes)
        ensure_automation_task_bot_id(conn)
        conn.close()


class ScheduleApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice, cls.alice_id = _register(cls.client, "sched_alice")
        cls.bob, cls.bob_id = _register(cls.client, "sched_bob")

    def _create_bot(self, headers: dict, name: str) -> int:
        created = self.client.post(
            "/api/mybots",
            headers=headers,
            json={"name": name, "persona": "测试"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        return int(created.json()["id"])

    def _task(self, user_id: int, *, bot_id=None, enabled=True, status=None, name="早报"):
        resolved = status
        if resolved is None:
            resolved = "active" if enabled else "paused"
        return insert_automation(
            user_id,
            name=name,
            description="每个交易日开盘前",
            task_type="W6_SCHEDULED_REPORT",
            schedule_type="daily",
            schedule_value="09:00",
            symbols=["600519"],
            enabled=enabled,
            status=resolved,
            timezone="Asia/Shanghai",
            prompt="请写一段开盘前提示",
            bot_id=bot_id,
        )

    def test_empty_list_and_missing_bot_404(self):
        bot_id = self._create_bot(self.alice, "空定时")
        listing = self.client.get(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        body = listing.json()
        self.assertEqual(body["items"], [])
        self.assertEqual(body["enabled_count"], 0)
        self.assertIsInstance(body["notify_channels"], list)

        missing = self.client.get(
            "/api/mybots/999999/schedules",
            headers=self.alice,
        )
        self.assertEqual(missing.status_code, 404, missing.text)

    def test_foreign_bot_is_404(self):
        bot_id = self._create_bot(self.alice, "隔离定时")
        denied = self.client.get(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.bob,
        )
        self.assertEqual(denied.status_code, 404, denied.text)
        task = self._task(self.alice_id, bot_id=bot_id)
        denied_patch = self.client.patch(
            f"/api/mybots/{bot_id}/schedules/{task['id']}",
            headers=self.bob,
            json={"enabled": False},
        )
        self.assertEqual(denied_patch.status_code, 404, denied_patch.text)

    def test_list_is_scoped_to_bot_and_toggle_flips_enabled(self):
        bot_id = self._create_bot(self.alice, "本 bot")
        other_id = self._create_bot(self.alice, "另一个 bot")
        own = self._task(self.alice_id, bot_id=bot_id, name="本 bot 早报")
        self._task(self.alice_id, bot_id=other_id, name="别的 bot")
        self._task(self.alice_id, bot_id=None, name="未打标", enabled=True)
        self._task(self.bob_id, bot_id=self._create_bot(self.bob, "bob"), name="别人的")

        listing = self.client.get(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        body = listing.json()
        self.assertEqual([item["id"] for item in body["items"]], [own["id"]])
        self.assertEqual(body["enabled_count"], 1)
        self.assertEqual(body["items"][0]["schedule_type"], "daily")
        self.assertEqual(body["items"][0]["schedule_value"], "09:00")
        self.assertTrue(body["items"][0]["enabled"])

        paused = self.client.patch(
            f"/api/mybots/{bot_id}/schedules/{own['id']}",
            headers=self.alice,
            json={"enabled": False},
        )
        self.assertEqual(paused.status_code, 200, paused.text)
        self.assertFalse(paused.json()["enabled"])
        self.assertEqual(paused.json()["status"], "paused")

        wrong_bot = self.client.patch(
            f"/api/mybots/{other_id}/schedules/{own['id']}",
            headers=self.alice,
            json={"enabled": True},
        )
        self.assertEqual(wrong_bot.status_code, 404, wrong_bot.text)

        resumed = self.client.patch(
            f"/api/mybots/{bot_id}/schedules/{own['id']}",
            headers=self.alice,
            json={"enabled": True},
        )
        self.assertEqual(resumed.status_code, 200, resumed.text)
        self.assertTrue(resumed.json()["enabled"])
        self.assertEqual(resumed.json()["status"], "active")

        counted = self.client.get(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
        )
        self.assertEqual(counted.json()["enabled_count"], 1)

    def test_pending_approval_toggle_is_conflict(self):
        bot_id = self._create_bot(self.alice, "待批准")
        task = self._task(
            self.alice_id,
            bot_id=bot_id,
            enabled=False,
            status="pending_approval",
            name="待批准",
        )
        patched = self.client.patch(
            f"/api/mybots/{bot_id}/schedules/{task['id']}",
            headers=self.alice,
            json={"enabled": True},
        )
        self.assertEqual(patched.status_code, 409, patched.text)

    def test_create_and_proposal_stamp_bot_id(self):
        bot_id = self._create_bot(self.alice, "提案 bot")
        foreign = self._create_bot(self.bob, "别人的 bot")
        created = self.client.post(
            "/api/automations",
            headers=self.alice,
            json={
                "name": "收盘提醒",
                "task_type": "W1_WATCH_TIME",
                "schedule_type": "daily",
                "schedule_value": "15:00",
                "status": "pending_approval",
                "enabled": False,
                "bot_id": bot_id,
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        self.assertEqual(created.json()["bot_id"], bot_id)
        listed = self.client.get(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
        )
        self.assertIn(created.json()["id"], [item["id"] for item in listed.json()["items"]])

        denied = self.client.post(
            "/api/automations",
            headers=self.alice,
            json={
                "name": "越权",
                "task_type": "W1_WATCH_TIME",
                "schedule_type": "daily",
                "schedule_value": "15:00",
                "status": "pending_approval",
                "enabled": False,
                "bot_id": foreign,
            },
        )
        self.assertEqual(denied.status_code, 404, denied.text)

        stamped = persist_proposal_from_answer(
            self.alice_id, SAMPLE_PROPOSAL, bot_id=bot_id
        )
        self.assertIsNotNone(stamped)
        self.assertEqual(stamped["bot_id"], bot_id)
        plain = persist_proposal_from_answer(
            self.alice_id,
            SAMPLE_PROPOSAL.replace("早报", "未归属早报"),
        )
        self.assertIsNotNone(plain)
        self.assertIsNone(plain["bot_id"])

    def test_run_list_stamps_existing_unscoped_proposal(self):
        bot_id = self._create_bot(self.alice, "补打标")
        task = self._task(
            self.alice_id,
            bot_id=None,
            enabled=False,
            status="pending_approval",
            name="补打标任务",
        )
        self.assertIsNone(task["bot_id"])
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer, proposal_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (self.alice_id, bot_id, "succeeded", "设个提醒", "好", task["id"]),
            )
        runs = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        self.assertEqual(runs.status_code, 200, runs.text)
        listed = self.client.get(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
        )
        ids = [item["id"] for item in listed.json()["items"]]
        self.assertIn(task["id"], ids)

    def test_notify_channels_reuse_im_webhook_without_secrets(self):
        bot_id = self._create_bot(self.alice, "渠道")
        secret = "super-secret-webhook-token"
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO notification_channel (user_id, platform, enabled, config) "
                "VALUES (?, ?, ?, ?)",
                (
                    self.alice_id,
                    "feishu",
                    1,
                    json.dumps({"webhook": f"https://example.com/{secret}", "secret": secret}),
                ),
            )
            conn.execute(
                "INSERT INTO notification_channel (user_id, platform, enabled, config) "
                "VALUES (?, ?, ?, ?)",
                (self.alice_id, "email", 1, "{}"),
            )
        listing = self.client.get(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.alice,
        )
        self.assertEqual(listing.status_code, 200, listing.text)
        raw = listing.text
        self.assertNotIn(secret, raw)
        channels = listing.json()["notify_channels"]
        self.assertEqual(len(channels), 1)
        self.assertEqual(channels[0]["platform"], "feishu")
        self.assertEqual(channels[0]["kind"], "webhook")
        self.assertEqual(channels[0]["label"], "飞书")
        self.assertNotIn("config", channels[0])
