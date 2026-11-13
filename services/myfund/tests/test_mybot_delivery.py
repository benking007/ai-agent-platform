# -*- coding: utf-8 -*-
"""专家投递：to/from 落库、幂等、local 不写、API 出站形状。"""
from __future__ import annotations

import os


def setUpModule() -> None:
    """这些用例覆盖 Jev 回滚后的分流或专家接线。默认降级见 test_mybot_jev_demote.py。"""
    os.environ["MYBOT_JEV_DEMOTED"] = "0"


def tearDownModule() -> None:
    os.environ.pop("MYBOT_JEV_DEMOTED", None)


import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.invest_session import is_formal_invest_session_id
from app.main import app
from app.mybot_delivery import (
    AGENT_KIND_MYFUND_EXPERT,
    AGENT_KIND_PEER_BOT,
    DEFAULT_AGENT_NAME,
    DEFAULT_AGENT_OPEN_URL,
    DEFAULT_PEER_BOT_OPEN_ORIGIN,
    STATUS_FAILED,
    STATUS_IN_PROGRESS,
    STATUS_RECEIVED,
    deliveries_for_run,
    delivery_for_run,
    ensure_mybot_delivery_schema,
    load_deliveries_for_messages,
    peer_agent_kind,
    peer_bot_open_url,
    record_expert_delivery,
    record_message_delivery,
    workbench_open_url,
)
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA


def _expert_session_id(call_id: str) -> str:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT session_id FROM expert_call WHERE id = ?",
            (call_id,),
        ).fetchone()
    assert row is not None
    return str(row["session_id"] or "")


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


async def _routing_branch(run_id):
    """Drive the MYBOT_JEV_DEMOTED=0 routing branch as an unpinned run; WorkTurn always runs local."""
    from app import mybot
    from app.mybot_stream import RunEventSink
    with get_conn() as conn:
        for table in ("mybot_turn_checkpoint", "mybot_turn_action", "mybot_turn_item", "mybot_turn_task",
                      "mybot_turn_plan_revision", "mybot_turn_state"):
            conn.execute(f"DELETE FROM {table} WHERE run_id=?", (int(run_id),))
        conn.execute("UPDATE mybot_run SET status='running' WHERE id=?", (int(run_id),))
    await mybot._execute_mybot_run(int(run_id), RunEventSink(int(run_id)))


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

    def test_seed_myfund_expert_once(self):
        ensure_mybot_delivery_schema()
        ensure_mybot_delivery_schema()
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT kind, display_name, open_url, enabled FROM mybot_agent "
                "WHERE kind = ?",
                (AGENT_KIND_MYFUND_EXPERT,),
            ).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["display_name"], DEFAULT_AGENT_NAME)
        self.assertEqual(rows[0]["open_url"], DEFAULT_AGENT_OPEN_URL)
        self.assertTrue(int(rows[0]["enabled"]))

    def test_record_to_from_is_idempotent_on_call_and_direction(self):
        ensure_mybot_delivery_schema()
        call_id = "exp_delivery_idem_1"
        record_message_delivery(
            message_id=9001, direction="to", expert_call_id=call_id
        )
        record_message_delivery(
            message_id=9001, direction="to", expert_call_id=call_id
        )
        record_message_delivery(
            message_id=9001, direction="from", expert_call_id=call_id
        )
        record_message_delivery(
            message_id=9001, direction="from", expert_call_id=call_id
        )
        rows = _delivery_rows(9001)
        self.assertEqual([row["direction"] for row in rows], ["to", "from"])
        self.assertEqual({row["expert_call_id"] for row in rows}, {call_id})

    def test_api_shape_from_preferred_and_to_selected_while_running(self):
        ensure_mybot_delivery_schema()
        call_id = "exp_delivery_shape_1"
        record_message_delivery(
            message_id=9002, direction="to", expert_call_id=call_id
        )
        in_flight = delivery_for_run(9002, "running")
        self.assertIsNotNone(in_flight)
        self.assertEqual(in_flight["direction"], "to")
        self.assertTrue(in_flight["selected"])
        self.assertEqual(in_flight["status"], STATUS_IN_PROGRESS)
        self.assertEqual(in_flight["call_id"], call_id)
        self.assertEqual(in_flight["agent"]["name"], DEFAULT_AGENT_NAME)
        self.assertEqual(in_flight["agent"]["kind"], AGENT_KIND_MYFUND_EXPERT)
        self.assertEqual(
            in_flight["agent"]["open_url"],
            workbench_open_url(DEFAULT_AGENT_OPEN_URL, expert_call_id=call_id),
        )
        self.assertIn("icon", in_flight["agent"])
        self.assertIn("id", in_flight["agent"])
        record_message_delivery(
            message_id=9002, direction="from", expert_call_id=call_id
        )
        done = delivery_for_run(
            9002,
            "succeeded",
            session_id="mybot:1:9002",
        )
        self.assertEqual(done["direction"], "from")
        self.assertFalse(done["selected"])
        self.assertEqual(done["status"], STATUS_RECEIVED)
        hops = deliveries_for_run(9002, "succeeded", session_id="mybot:1:9002")
        self.assertEqual([item["direction"] for item in hops], ["to", "from"])
        self.assertEqual(hops[0]["call_id"], call_id)
        self.assertNotEqual(hops[0]["direction"], "from")
        self.assertEqual(hops[0]["status"], "sent")
        self.assertEqual(done["call_id"], call_id)
        self.assertEqual(
            done["agent"]["open_url"],
            workbench_open_url(
                DEFAULT_AGENT_OPEN_URL,
                expert_call_id=call_id,
                session_id="mybot:1:9002",
            ),
        )

    def test_workbench_open_url_stays_on_home_with_call_and_session(self):
        url = workbench_open_url(
            DEFAULT_AGENT_OPEN_URL,
            expert_call_id="exp_1",
            session_id="mybot:2:3",
        )
        self.assertEqual(
            url,
            "https://myfund.work/?expert_call_id=exp_1&session_id=mybot%3A2%3A3",
        )
        from urllib.parse import parse_qs, urlparse

        query = parse_qs(urlparse(url).query)
        self.assertNotIn("session", query)
        self.assertEqual(query["expert_call_id"], ["exp_1"])
        self.assertEqual(query["session_id"], ["mybot:2:3"])

    def test_failed_to_has_no_from_and_is_not_selected(self):
        ensure_mybot_delivery_schema()
        call_id = "exp_delivery_fail_1"
        record_message_delivery(
            message_id=9003,
            direction="to",
            expert_call_id=call_id,
            status=STATUS_IN_PROGRESS,
        )
        self.assertFalse(
            record_expert_delivery(
                call_id=call_id,
                direction="from",
                envelope_status="failed",
                message_id=9003,
            )
        )
        record_expert_delivery(
            call_id=call_id,
            direction="to",
            envelope_status="failed",
            message_id=9003,
        )
        rows = _delivery_rows(9003)
        self.assertEqual([row["direction"] for row in rows], ["to"])
        self.assertEqual(rows[0]["status"], STATUS_FAILED)
        failed = delivery_for_run(9003, "failed", session_id="mybot:8:9003")
        self.assertEqual(failed["direction"], "to")
        self.assertEqual(failed["status"], STATUS_FAILED)
        self.assertFalse(failed["selected"])
        self.assertIn("expert_call_id=exp_delivery_fail_1", failed["agent"]["open_url"])
        self.assertIn("session_id=mybot%3A8%3A9003", failed["agent"]["open_url"])
        self.assertTrue(failed["agent"]["open_url"].startswith(DEFAULT_AGENT_OPEN_URL))

    def test_peer_bot_fixture_drives_name_icon_and_bot_page_url(self):
        ensure_mybot_delivery_schema()
        with get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO mybot_agent "
                "(kind, display_name, icon_url, open_url, enabled, owner_user_id, ref_bot_id) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (
                    AGENT_KIND_PEER_BOT,
                    "研究助手",
                    "https://invstbot.com/favicon.svg",
                    "https://invstbot.com/42",
                    7,
                    42,
                ),
            )
        record_message_delivery(
            message_id=9101,
            direction="to",
            expert_call_id="exp_peer_fix_1",
            agent_kind=AGENT_KIND_PEER_BOT,
        )
        payload = delivery_for_run(9101, "running")
        self.assertEqual(payload["direction"], "to")
        self.assertEqual(payload["agent"]["kind"], AGENT_KIND_PEER_BOT)
        self.assertEqual(payload["agent"]["name"], "研究助手")
        self.assertEqual(payload["agent"]["icon"], "https://invstbot.com/favicon.svg")
        self.assertEqual(payload["agent"]["open_url"], "https://invstbot.com/42")
        self.assertNotIn("expert_call_id", payload["agent"]["open_url"])
        hidden = load_deliveries_for_messages([9101], viewer_user_id=8)
        self.assertEqual(hidden.get(9101), None)
        same = load_deliveries_for_messages([9101], viewer_user_id=7)
        self.assertEqual(same[9101][0]["display_name"], "研究助手")


class DeliveryApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "delivery_alice")

    def _create_bot(self, name: str) -> int:
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": name, "persona": "测试"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        return int(created.json()["id"])

    def test_local_path_has_no_delivery(self):
        bot_id = self._create_bot("本地行情")
        expert = AsyncMock(side_effect=AssertionError("local must not ExpertCall"))
        light = AsyncMock(return_value=AgentResult(answer="600519 现价 10。"))
        with (
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            patch("app.mybot.execute_mybot_run", new=_routing_branch),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        expert.assert_not_called()
        run_id = int(sent.json()["run_id"])
        self.assertEqual(_delivery_rows(run_id), [])
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        self.assertEqual(listed.status_code, 200, listed.text)
        payload = listed.json()["runs"][-1]
        self.assertIsNone(payload.get("delivery"))

    def test_expert_path_writes_to_then_from_with_call_id(self):
        bot_id = self._create_bot("专家研报")
        seen = {"to_before_return": False, "in_progress": False}

        async def fake_agent(*_args, **kwargs):
            with get_conn() as conn:
                running = conn.execute(
                    "SELECT id FROM mybot_run WHERE bot_id = ? AND status = 'running' "
                    "ORDER BY id DESC LIMIT 1",
                    (bot_id,),
                ).fetchone()
                rows = conn.execute(
                    "SELECT direction, status FROM mybot_message_delivery "
                    "WHERE message_id = ?",
                    (int(running["id"]),),
                ).fetchall()
            seen["to_before_return"] = [row["direction"] for row in rows] == ["to"]
            seen["in_progress"] = [row["status"] for row in rows] == [STATUS_IN_PROGRESS]
            return AgentResult(answer="这是一份深度研报摘要。")

        light = AsyncMock(side_effect=AssertionError("expert must not local"))
        with (
            patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            patch("app.mybot.execute_mybot_run", new=_routing_branch),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "帮我写一份茅台深度研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        self.assertTrue(seen["to_before_return"])
        self.assertTrue(seen["in_progress"])
        run_id = int(sent.json()["run_id"])
        rows = _delivery_rows(run_id)
        self.assertEqual([row["direction"] for row in rows], ["to", "from"])
        self.assertEqual(rows[0]["expert_call_id"], rows[1]["expert_call_id"])
        self.assertTrue(str(rows[0]["expert_call_id"]).startswith("exp_"))
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        delivery = listed.json()["runs"][-1]["delivery"]
        self.assertEqual(delivery["direction"], "from")
        self.assertEqual(delivery["call_id"], rows[0]["expert_call_id"])
        self.assertFalse(delivery["selected"])
        self.assertEqual(delivery["status"], STATUS_RECEIVED)
        self.assertEqual(delivery["agent"]["name"], DEFAULT_AGENT_NAME)
        self.assertEqual(delivery["agent"]["kind"], AGENT_KIND_MYFUND_EXPERT)
        session_id = _expert_session_id(rows[0]["expert_call_id"])
        self.assertTrue(is_formal_invest_session_id(session_id))
        self.assertEqual(
            delivery["agent"]["open_url"],
            workbench_open_url(
                DEFAULT_AGENT_OPEN_URL,
                expert_call_id=rows[0]["expert_call_id"],
                session_id=session_id,
            ),
        )
        self.assertIn("icon", delivery["agent"])
        self.assertIn("id", delivery["agent"])
        bundled = load_deliveries_for_messages([run_id])[run_id]
        self.assertEqual([item["direction"] for item in bundled], ["to", "from"])
        self.assertEqual(rows[0]["status"], STATUS_IN_PROGRESS)
        self.assertEqual(rows[1]["status"], "received")

    def test_expert_failure_keeps_failed_to_without_from(self):
        bot_id = self._create_bot("专家失败")
        light = AsyncMock(side_effect=AssertionError("expert must not local"))
        with (
            patch(
                "app.expert.run_agent",
                new=AsyncMock(side_effect=RuntimeError("boom")),
            ),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            patch("app.mybot.execute_mybot_run", new=_routing_branch),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "帮我写一份茅台深度研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        run_id = int(sent.json()["run_id"])
        rows = _delivery_rows(run_id)
        self.assertEqual([row["direction"] for row in rows], ["to"])
        self.assertEqual(rows[0]["status"], STATUS_FAILED)
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        payload = listed.json()["runs"][-1]
        self.assertEqual(payload["status"], "failed")
        delivery = payload["delivery"]
        self.assertEqual(delivery["direction"], "to")
        self.assertEqual(delivery["status"], STATUS_FAILED)
        self.assertFalse(delivery["selected"])
        session_id = _expert_session_id(rows[0]["expert_call_id"])
        self.assertTrue(is_formal_invest_session_id(session_id))
        self.assertEqual(
            delivery["agent"]["open_url"],
            workbench_open_url(
                DEFAULT_AGENT_OPEN_URL,
                expert_call_id=rows[0]["expert_call_id"],
                session_id=session_id,
            ),
        )
        self.assertNotEqual(delivery["direction"], "from")

    def test_insufficient_points_is_failed_to_without_from(self):
        from app.tests import set_points_balance

        bot_id = self._create_bot("专家欠费")
        with get_conn() as conn:
            user_id = int(
                conn.execute(
                    "SELECT user_id FROM mybot WHERE id = ?",
                    (bot_id,),
                ).fetchone()["user_id"]
            )
        set_points_balance(user_id, 0)
        light = AsyncMock(side_effect=AssertionError("expert must not local"))
        try:
            with (
                patch("app.expert.run_agent", new=AsyncMock(return_value=AgentResult(answer="不该跑"))),
                patch("app.agent_runtime.run_agent", new=light),
                patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
                patch("app.mybot.execute_mybot_run", new=_routing_branch),
            ):
                sent = self.client.post(
                    f"/api/mybots/{bot_id}/messages",
                    headers=self.alice,
                    json={"text": "帮我写一份茅台深度研报"},
                )
            self.assertEqual(sent.status_code, 202, sent.text)
            run_id = int(sent.json()["run_id"])
            rows = _delivery_rows(run_id)
            self.assertEqual([row["direction"] for row in rows], ["to"])
            self.assertEqual(rows[0]["status"], STATUS_FAILED)
            listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
            delivery = listed.json()["runs"][-1]["delivery"]
            self.assertEqual(delivery["status"], STATUS_FAILED)
            self.assertEqual(delivery["direction"], "to")
            self.assertFalse(delivery["selected"])
        finally:
            set_points_balance(user_id, 10_000)

    def test_http_expert_without_mybot_session_skips_delivery(self):
        bot_id = self._create_bot("HTTP专家")
        with patch(
            "app.expert.run_agent",
            new=AsyncMock(return_value=AgentResult(answer="盘面平稳。")),
        ):
            response = self.client.post(
                "/api/v1/expert/calls",
                headers=self.alice,
                json={
                    "bot_id": bot_id,
                    "idempotency_key": "delivery-http-1",
                    "input": {"kind": "text", "text": "今天怎么走"},
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        call_id = response.json()["call_id"]
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT id FROM mybot_message_delivery WHERE expert_call_id = ?",
                (call_id,),
            ).fetchall()
        self.assertEqual(len(rows), 0)

    def test_peer_bot_config_reuses_pills_with_that_bot_identity(self):
        peer = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "研究助手", "persona": "只看研报"},
        )
        self.assertEqual(peer.status_code, 201, peer.text)
        peer_id = int(peer.json()["id"])
        self.assertIsNone(peer.json().get("delivery_peer_bot_id"))
        source = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={
                "name": "投递给研究助手",
                "persona": "测试",
                "delivery_peer_bot_id": peer_id,
            },
        )
        self.assertEqual(source.status_code, 201, source.text)
        bot_id = int(source.json()["id"])
        self.assertEqual(source.json()["delivery_peer_bot_id"], peer_id)

        async def fake_agent(*_args, **_kwargs):
            return AgentResult(answer="这是一份深度研报摘要。")

        light = AsyncMock(side_effect=AssertionError("expert must not local"))
        with (
            patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            patch("app.mybot.execute_mybot_run", new=_routing_branch),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "帮我写一份茅台深度研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        run_id = int(sent.json()["run_id"])
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        delivery = listed.json()["runs"][-1]["delivery"]
        self.assertEqual(delivery["direction"], "from")
        self.assertEqual(delivery["agent"]["kind"], AGENT_KIND_PEER_BOT)
        self.assertEqual(delivery["agent"]["name"], "研究助手")
        self.assertEqual(delivery["agent"]["icon"], "")
        self.assertEqual(DEFAULT_PEER_BOT_OPEN_ORIGIN, "https://invstbot.com")
        self.assertEqual(delivery["agent"]["open_url"], peer_bot_open_url(peer_id))
        self.assertTrue(
            delivery["agent"]["open_url"].startswith("https://invstbot.com/")
        )
        self.assertNotIn("expert_call_id", delivery["agent"]["open_url"])
        with get_conn() as conn:
            agent = conn.execute(
                "SELECT kind, owner_user_id, ref_bot_id FROM mybot_agent WHERE kind = ?",
                (peer_agent_kind(peer_id),),
            ).fetchone()
        self.assertIsNotNone(agent)
        self.assertEqual(int(agent["ref_bot_id"]), peer_id)
        self.assertEqual(int(agent["owner_user_id"]), _user_id(self.alice, bot_id))

    def test_foreign_peer_bot_is_rejected_and_unconfigured_stays_expert(self):
        bob = _register(self.client, "delivery_bob")
        foreign = self.client.post(
            "/api/mybots",
            headers=bob,
            json={"name": "Bob的助手", "persona": "别人的"},
        )
        self.assertEqual(foreign.status_code, 201, foreign.text)
        rejected = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={
                "name": "不该看见",
                "persona": "测试",
                "delivery_peer_bot_id": int(foreign.json()["id"]),
            },
        )
        self.assertEqual(rejected.status_code, 400, rejected.text)
        defaulted = self._create_bot("默认专家")
        light = AsyncMock(side_effect=AssertionError("expert must not local"))
        with (
            patch(
                "app.expert.run_agent",
                new=AsyncMock(return_value=AgentResult(answer="这是一份深度研报摘要。")),
            ),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            patch("app.mybot.execute_mybot_run", new=_routing_branch),
        ):
            sent = self.client.post(
                f"/api/mybots/{defaulted}/messages",
                headers=self.alice,
                json={"text": "帮我写一份茅台深度研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        listed = self.client.get(f"/api/mybots/{defaulted}/runs", headers=self.alice)
        delivery = listed.json()["runs"][-1]["delivery"]
        self.assertEqual(delivery["agent"]["name"], DEFAULT_AGENT_NAME)
        self.assertEqual(delivery["agent"]["kind"], AGENT_KIND_MYFUND_EXPERT)
        self.assertIn("expert_call_id=", delivery["agent"]["open_url"])


def _user_id(headers: dict, bot_id: int) -> int:
    with get_conn() as conn:
        return int(
            conn.execute(
                "SELECT user_id FROM mybot WHERE id = ?",
                (bot_id,),
            ).fetchone()["user_id"]
        )
