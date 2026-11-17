# -*- coding: utf-8 -*-
"""Peer bot 投递：to/from 落库、幂等、跨用户隐藏、本地回合不写、历史专家行不出站。"""
from __future__ import annotations

import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.main import app
from app.mybot_delivery import (
    AGENT_KIND_PEER_BOT,
    STATUS_IN_PROGRESS,
    STATUS_RECEIVED,
    deliveries_for_run,
    delivery_for_run,
    ensure_mybot_delivery_schema,
    ensure_peer_bot_agent,
    load_deliveries_for_messages,
    record_message_delivery,
)
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA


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


def _run_spawn(coro, *, name):
    error: list[BaseException] = []

    def go() -> None:
        try:
            asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001
            error.append(exc)

    thread = threading.Thread(target=go, name=name)
    thread.start()
    thread.join(20)
    if error:
        raise error[0]


def _delivery_rows(message_id: int):
    with get_conn() as conn:
        return conn.execute(
            "SELECT direction, expert_call_id, status FROM mybot_message_delivery "
            "WHERE message_id = ? ORDER BY id",
            (int(message_id),),
        ).fetchall()


def _peer_agent_id(*, user_id: int, bot_id: int, name: str = "研究助手") -> int:
    ensure_mybot_delivery_schema()
    with get_conn() as conn:
        row = ensure_peer_bot_agent(
            conn,
            user_id=user_id,
            bot_id=bot_id,
            display_name=name,
            icon_url="https://invstbot.com/favicon.svg",
        )
    return int(row["id"])


class DeliverySchemaTests(unittest.TestCase):
    def test_schema_registered(self):
        self.assertIn("mybot_agent", MYSQL_TABLES)
        self.assertIn("mybot_message_delivery", MYSQL_TABLES)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_agent", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_message_delivery", MYSQL_SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_agent", SCHEMA)
        self.assertIn("CREATE TABLE IF NOT EXISTS mybot_message_delivery", SCHEMA)
        self.assertLess(
            MYSQL_TABLES.index("mybot_message_delivery"),
            MYSQL_TABLES.index("mybot_agent"),
        )


class DeliveryStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def test_record_without_agent_is_skipped(self):
        self.assertFalse(
            record_message_delivery(
                message_id=9000, direction="to", expert_call_id="peer_none", agent_id=None
            )
        )
        self.assertEqual(_delivery_rows(9000), [])

    def test_record_to_from_is_idempotent_on_call_and_direction(self):
        agent_id = _peer_agent_id(user_id=7, bot_id=4201)
        call_id = "peer_delivery_idem_1"
        for direction in ("to", "to", "from", "from"):
            record_message_delivery(
                message_id=9001,
                direction=direction,
                expert_call_id=call_id,
                agent_id=agent_id,
            )
        rows = _delivery_rows(9001)
        self.assertEqual([row["direction"] for row in rows], ["to", "from"])
        self.assertEqual({row["expert_call_id"] for row in rows}, {call_id})

    def test_api_shape_from_preferred_and_to_selected_while_running(self):
        agent_id = _peer_agent_id(user_id=7, bot_id=4202)
        call_id = "peer_delivery_shape_1"
        record_message_delivery(
            message_id=9002, direction="to", expert_call_id=call_id, agent_id=agent_id
        )
        in_flight = delivery_for_run(9002, "running")
        self.assertEqual(in_flight["direction"], "to")
        self.assertTrue(in_flight["selected"])
        self.assertEqual(in_flight["status"], STATUS_IN_PROGRESS)
        self.assertEqual(in_flight["call_id"], call_id)
        self.assertEqual(in_flight["agent"]["kind"], AGENT_KIND_PEER_BOT)
        record_message_delivery(
            message_id=9002, direction="from", expert_call_id=call_id, agent_id=agent_id
        )
        done = delivery_for_run(9002, "succeeded")
        self.assertEqual(done["direction"], "from")
        self.assertFalse(done["selected"])
        self.assertEqual(done["status"], STATUS_RECEIVED)
        hops = deliveries_for_run(9002, "succeeded")
        self.assertEqual([item["direction"] for item in hops], ["to", "from"])
        self.assertEqual(hops[0]["status"], "sent")

    def test_peer_bot_drives_name_icon_and_bot_page_url(self):
        agent_id = _peer_agent_id(user_id=7, bot_id=42)
        record_message_delivery(
            message_id=9101,
            direction="to",
            expert_call_id="peer_fix_1",
            agent_id=agent_id,
        )
        payload = delivery_for_run(9101, "running")
        self.assertEqual(payload["agent"]["kind"], AGENT_KIND_PEER_BOT)
        self.assertEqual(payload["agent"]["name"], "研究助手")
        self.assertEqual(payload["agent"]["icon"], "https://invstbot.com/favicon.svg")
        self.assertEqual(payload["agent"]["open_url"], "https://invstbot.com/42")
        self.assertNotIn("expert_call_id", payload["agent"]["open_url"])
        self.assertIsNone(load_deliveries_for_messages([9101], viewer_user_id=8).get(9101))
        same = load_deliveries_for_messages([9101], viewer_user_id=7)
        self.assertEqual(same[9101][0]["display_name"], "研究助手")

    def test_historical_expert_rows_are_not_exposed(self):
        ensure_mybot_delivery_schema()
        with get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO mybot_agent (kind, display_name, icon_url, open_url, enabled) "
                "VALUES ('myfund_expert', '麦复AI专家', '', 'https://myfund.work', 1)"
            )
            agent = conn.execute(
                "SELECT id FROM mybot_agent WHERE kind = 'myfund_expert'"
            ).fetchone()
            conn.execute(
                "INSERT OR IGNORE INTO mybot_message_delivery "
                "(message_id, direction, agent_id, expert_call_id, status) "
                "VALUES (9201, 'to', ?, 'exp_legacy_1', 'sent')",
                (int(agent["id"]),),
            )
        self.assertIsNone(delivery_for_run(9201, "succeeded"))
        self.assertEqual(deliveries_for_run(9201, "succeeded"), [])


class DeliveryApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "delivery_alice")

    def test_local_path_has_no_delivery(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "本地行情", "persona": "测试"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = int(created.json()["id"])
        light = AsyncMock(return_value=AgentResult(answer="600519 现价 10。"))
        with (
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        run_id = int(sent.json()["run_id"])
        self.assertEqual(_delivery_rows(run_id), [])
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        self.assertEqual(listed.status_code, 200, listed.text)
        payload = listed.json()["runs"][-1]
        self.assertIsNone(payload.get("delivery"))
        self.assertNotIn("expert_mounted", created.json())
        self.assertNotIn("delivery_peer_bot_id", created.json())


if __name__ == "__main__":
    unittest.main()
