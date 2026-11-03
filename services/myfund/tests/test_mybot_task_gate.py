# -*- coding: utf-8 -*-
"""自动化任务写入硬闸：自唤醒不能建，未审批不能建，审批后才能建或复用。"""
from __future__ import annotations

import json
import unittest
import uuid

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.agent_tool_registry import bind_tool_context_args
from app.agent_tools import (
    _h_create_bot_price_alert,
    _h_create_bot_schedule,
    _h_migrate_prompt_price_watch,
)
from app.automation import insert_automation
from app.db import get_conn, init_db
from app.main import app
from app.mybot_schedules import create_bot_schedule
from app.mybot_task_gate import (
    USER_TURN,
    ApprovalRequired,
    SelfTalkDenied,
    approval_card_view,
    describe_turn,
)
from app.price_alert_compile import (
    _price_payload,
    apply_schedule_price_route,
    create_bot_price_alert,
    fulfill_price_alert_turn,
    humanize_stored_price_alert_card,
    interpret_price_alert,
)
from app.price_alert_migrate import migrate_prompt_price_watch

_DAILY = "每天早上 9 点看自选"
_GOLDEN = "盯伦敦金低于4000高于4200提醒我"


def _register(client: TestClient, username: str) -> tuple[dict, int]:
    response = client.post(
        "/api/auth/register",
        json={"username": username, "password": "pass1234"},
    )
    assert response.status_code < 400, response.text
    body = response.json()
    return {"Authorization": f"Bearer {body['token']}"}, int(body["id"])


def _count(sql: str, params: tuple) -> int:
    with get_conn() as conn:
        row = conn.execute(sql, params).fetchone()
    return int(row[0])


class TurnClassificationTests(unittest.TestCase):
    def test_only_plain_message_is_a_user_turn(self):
        self.assertTrue(describe_turn(origin="message").user_message)
        for origin in (
            "",
            "schedule",
            "wake",
            "peer",
            "peer_reply",
            "workflow_notify",
            "retry",
            "system",
            "system_retry",
            "requeue",
            "schedule_requeue",
            "untrusted",
        ):
            self.assertFalse(
                describe_turn(origin=origin).user_message,
                origin or "<blank>",
            )
        self.assertFalse(
            describe_turn(origin="message", schedule_wake=True).user_message
        )
        self.assertFalse(
            describe_turn(origin="message", peer_message=True).user_message
        )
        self.assertFalse(
            describe_turn(origin="message", schedule_requeue=True).user_message
        )

    def test_bind_drops_model_forged_user_turn(self):
        forged = bind_tool_context_args(
            "create_bot_schedule",
            {
                "text": _DAILY,
                "_user_turn": True,
                "_turn_trusted": True,
                "_turn_origin": "message",
            },
            {
                "user_id": 7,
                "bot_id": 3,
                "surface": "mybot_local",
                "turn_origin": "message",
                "schedule_wake": True,
            },
        )
        self.assertTrue(forged["_turn_trusted"])
        self.assertFalse(forged["_user_turn"])
        self.assertTrue(forged["_schedule_wake"])

        unstamped = bind_tool_context_args(
            "create_bot_schedule",
            {"text": _DAILY, "_user_turn": True, "_turn_trusted": True},
            {"user_id": 7, "bot_id": 3, "surface": "mybot_local"},
        )
        self.assertNotIn("_turn_trusted", unstamped)
        self.assertNotIn("_user_turn", unstamped)


class TaskWriteGateTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        tag = uuid.uuid4().hex[:8]
        cls.headers, cls.user_id = _register(cls.client, f"gate_{tag}")

    def _bot(self, name: str = "闸门") -> int:
        created = self.client.post(
            "/api/mybots",
            headers=self.headers,
            json={"name": name, "persona": "测试"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        return int(created.json()["id"])

    def _tasks(self, bot_id: int) -> int:
        return _count(
            "SELECT COUNT(*) FROM automation_task WHERE user_id = ? AND bot_id = ?",
            (self.user_id, bot_id),
        )

    def _approvals(self, bot_id: int) -> int:
        return _count(
            "SELECT COUNT(*) FROM mybot_task_approval WHERE user_id = ? AND bot_id = ?",
            (self.user_id, bot_id),
        )

    def _bind(self, name: str, arguments: dict, bot_id: int, **turn):
        context = {
            "user_id": self.user_id,
            "bot_id": bot_id,
            "surface": "mybot_local",
            "turn_origin": "message",
        }
        context.update(turn)
        return bind_tool_context_args(name, arguments, context)

    async def test_schedule_wake_cannot_create_schedule_or_price_alert(self):
        bot_id = self._bot("唤醒拒写")
        for name, handler, arguments in (
            (
                "create_bot_schedule",
                _h_create_bot_schedule,
                {"text": _DAILY},
            ),
            (
                "create_bot_price_alert",
                _h_create_bot_price_alert,
                {"text": _GOLDEN},
            ),
        ):
            bound = self._bind(
                name,
                arguments,
                bot_id,
                turn_origin="schedule",
                schedule_wake=True,
            )
            raw = await handler(bound)
            payload = json.loads(raw)
            self.assertEqual(payload["code"], "self_talk_forbidden", name)
            self.assertFalse(payload["created"])
        self.assertEqual(self._tasks(bot_id), 0)
        self.assertEqual(self._approvals(bot_id), 0)

        for origin, flags in (
            ("peer", {"peer_message": True}),
            ("workflow_notify", {}),
            ("message", {"schedule_requeue": True}),
        ):
            bound = self._bind(
                "create_bot_schedule",
                {"text": _DAILY},
                bot_id,
                turn_origin=origin,
                **flags,
            )
            payload = json.loads(await _h_create_bot_schedule(bound))
            self.assertEqual(payload["code"], "self_talk_forbidden", origin)
        self.assertEqual(self._tasks(bot_id), 0)
        self.assertEqual(self._approvals(bot_id), 0)

    async def test_user_turn_without_approval_does_not_insert(self):
        bot_id = self._bot("未审批")
        bound = self._bind("create_bot_schedule", {"text": _DAILY}, bot_id)
        payload = json.loads(await _h_create_bot_schedule(bound))
        self.assertEqual(payload["code"], "approval_required")
        self.assertFalse(payload["ok"])
        self.assertEqual(self._tasks(bot_id), 0)
        self.assertEqual(self._approvals(bot_id), 1)
        with self.assertRaises(ApprovalRequired):
            create_bot_schedule(
                self.user_id,
                bot_id,
                text=_DAILY,
                turn=USER_TURN,
                stage=False,
                commit=True,
            )
        self.assertEqual(self._tasks(bot_id), 0)

        price = self._bind("create_bot_price_alert", {"text": _GOLDEN}, bot_id)
        price_payload = json.loads(await _h_create_bot_price_alert(price))
        self.assertEqual(price_payload["code"], "approval_required")
        self.assertEqual(self._tasks(bot_id), 0)

    async def test_approved_schedule_is_created_then_reused(self):
        from app.mybot_task_gate import open_user_approval

        bot_id = self._bot("定时复用")
        bound = self._bind("create_bot_schedule", {"text": _DAILY}, bot_id)
        pending = json.loads(await _h_create_bot_schedule(bound))
        open_user_approval(self.user_id, bot_id, int(pending["approval_id"]))
        created = json.loads(await _h_create_bot_schedule(bound))
        self.assertTrue(created["ok"])
        task_id = int(created["id"])
        self.assertEqual(created["plan_type"], "repeat")
        self.assertEqual(self._tasks(bot_id), 1)

        paused = self.client.patch(
            f"/api/mybots/{bot_id}/schedules/{task_id}",
            headers=self.headers,
            json={"enabled": False},
        )
        self.assertEqual(paused.status_code, 200, paused.text)
        renamed = self._bind(
            "create_bot_schedule",
            {"text": _DAILY, "name": "改过的早报"},
            bot_id,
        )
        again = json.loads(await _h_create_bot_schedule(renamed))
        self.assertEqual(again["code"], "approval_required")
        self.assertEqual(again["reuse_task_id"], task_id)
        self.assertIn(f"#{task_id}", again["message"])
        self.assertIn("重新启用", again["message"])
        self.assertEqual(self._tasks(bot_id), 1)
        with get_conn() as conn:
            before = conn.execute(
                "SELECT name, enabled FROM automation_task WHERE id = ?",
                (task_id,),
            ).fetchone()
        self.assertNotEqual(before["name"], "改过的早报")
        self.assertEqual(int(before["enabled"]), 0)

        confirmed = self.client.post(
            f"/api/mybots/{bot_id}/task-approvals/{int(again['approval_id'])}/confirm",
            headers=self.headers,
        )
        self.assertEqual(confirmed.status_code, 201, confirmed.text)
        body = confirmed.json()
        self.assertEqual(body["id"], task_id)
        self.assertTrue(body["reused"])
        self.assertEqual(body["name"], "改过的早报")
        self.assertTrue(body["enabled"])
        self.assertIn("重新启用", body["message"])
        self.assertEqual(self._tasks(bot_id), 1)

    async def test_approved_price_alert_is_created_then_reused(self):
        from app.mybot_task_gate import open_user_approval

        bot_id = self._bot("到价复用")
        bound = self._bind("create_bot_price_alert", {"text": _GOLDEN}, bot_id)
        pending = json.loads(await _h_create_bot_price_alert(bound))
        self.assertEqual(self._tasks(bot_id), 0)
        open_user_approval(self.user_id, bot_id, int(pending["approval_id"]))
        created = json.loads(await _h_create_bot_price_alert(bound))
        self.assertTrue(created["ok"])
        task_id = int(created["id"])
        self.assertEqual(created["kind"], "workflow")
        self.assertEqual(self._tasks(bot_id), 1)

        paused = self.client.patch(
            f"/api/mybots/{bot_id}/schedules/{task_id}",
            headers=self.headers,
            json={"enabled": False},
        )
        self.assertEqual(paused.status_code, 200, paused.text)
        renamed = self._bind(
            "create_bot_price_alert",
            {"text": _GOLDEN, "name": "改名盯盘", "interval_sec": 120},
            bot_id,
        )
        again = json.loads(await _h_create_bot_price_alert(renamed))
        self.assertEqual(again["reuse_task_id"], task_id)
        self.assertIn("已经有了", again["message"])
        self.assertIn("重新启用", again["message"])
        self.assertNotIn("不调用模型", again["message"])
        self.assertEqual(self._tasks(bot_id), 1)
        confirmed = self.client.post(
            f"/api/mybots/{bot_id}/task-approvals/{int(again['approval_id'])}/confirm",
            headers=self.headers,
        )
        self.assertEqual(confirmed.status_code, 201, confirmed.text)
        self.assertEqual(confirmed.json()["id"], task_id)
        self.assertTrue(confirmed.json()["reused"])
        self.assertTrue(confirmed.json()["enabled"])
        self.assertIn("重新启用", confirmed.json()["message"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT name, enabled, definition FROM automation_task WHERE id = ?",
                (task_id,),
            ).fetchone()
        self.assertEqual(row["name"], "改名盯盘")
        self.assertEqual(int(row["enabled"]), 1)
        definition = row["definition"]
        if isinstance(definition, str):
            definition = json.loads(definition)
        nodes = definition["params"]["workflow"]["nodes"]
        trigger = next(node for node in nodes if node["type"] == "trigger")
        self.assertEqual(trigger["data"]["intervalSec"], 120)
        self.assertEqual(self._tasks(bot_id), 1)

    def test_self_talk_and_boolean_cannot_migrate(self):
        bot_id = self._bot("迁移闸")
        created = insert_automation(
            self.user_id,
            name="盯伦敦金",
            description="半小时看看价格",
            task_type="W6_SCHEDULED_REPORT",
            schedule_type="cron",
            schedule_value="0,30 * * * *",
            prompt=_GOLDEN,
            source="mybot_schedule",
            bot_id=bot_id,
            enabled=True,
            status="active",
            plan_type="repeat",
        )
        task_id = int(created["id"])
        wake = describe_turn(origin="schedule", schedule_wake=True)
        with self.assertRaises(SelfTalkDenied):
            migrate_prompt_price_watch(
                self.user_id,
                bot_id,
                task_id,
                confirm=True,
                stage=True,
                turn=wake,
            )
        with self.assertRaises(ApprovalRequired):
            migrate_prompt_price_watch(
                self.user_id,
                bot_id,
                task_id,
                confirm=True,
                turn=USER_TURN,
            )
        with get_conn() as conn:
            row = conn.execute(
                "SELECT enabled, status FROM automation_task WHERE id = ?",
                (task_id,),
            ).fetchone()
        self.assertEqual(int(row["enabled"]), 1)
        self.assertEqual(row["status"], "active")
        self.assertEqual(self._tasks(bot_id), 1)
        self.assertEqual(self._approvals(bot_id), 0)

    async def test_migrate_tool_confirm_boolean_only_stages(self):
        bot_id = self._bot("迁移工具")
        created = insert_automation(
            self.user_id,
            name="盯伦敦金",
            description="半小时看看价格",
            task_type="W6_SCHEDULED_REPORT",
            schedule_type="cron",
            schedule_value="0,30 * * * *",
            prompt=_GOLDEN,
            source="mybot_schedule",
            bot_id=bot_id,
            enabled=True,
            status="active",
            plan_type="repeat",
        )
        task_id = int(created["id"])
        wake = self._bind(
            "migrate_prompt_price_watch",
            {"task_id": task_id, "confirm": True},
            bot_id,
            turn_origin="schedule",
            schedule_wake=True,
        )
        refused = json.loads(await _h_migrate_prompt_price_watch(wake))
        self.assertEqual(refused["code"], "self_talk_forbidden")
        self.assertEqual(self._approvals(bot_id), 0)

        bound = self._bind(
            "migrate_prompt_price_watch",
            {"task_id": task_id, "confirm": True},
            bot_id,
        )
        staged = json.loads(await _h_migrate_prompt_price_watch(bound))
        self.assertFalse(staged["applied"])
        self.assertEqual(staged["code"], "approval_required")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT enabled FROM automation_task WHERE id = ?",
                (task_id,),
            ).fetchone()
        self.assertEqual(int(row["enabled"]), 1)
        self.assertEqual(self._tasks(bot_id), 1)

        confirmed = self.client.post(
            f"/api/mybots/{bot_id}/task-approvals/{int(staged['approval_id'])}/confirm",
            headers=self.headers,
        )
        self.assertEqual(confirmed.status_code, 201, confirmed.text)
        self.assertTrue(confirmed.json()["applied"])
        with get_conn() as conn:
            old = conn.execute(
                "SELECT enabled, status FROM automation_task WHERE id = ?",
                (task_id,),
            ).fetchone()
        self.assertEqual(int(old["enabled"]), 0)
        self.assertEqual(old["status"], "paused")
        self.assertEqual(self._tasks(bot_id), 2)

    def test_http_schedule_and_bypass_do_not_insert_before_confirm(self):
        bot_id = self._bot("旁路")
        proposed = self.client.post(
            f"/api/mybots/{bot_id}/schedules",
            headers=self.headers,
            json={"text": _DAILY},
        )
        self.assertEqual(proposed.status_code, 202, proposed.text)
        self.assertTrue(proposed.json()["approval_required"])
        listed = self.client.get(
            f"/api/mybots/{bot_id}/schedules", headers=self.headers
        )
        self.assertEqual(listed.json()["items"], [])

        with self.assertRaises(HTTPException) as ctx:
            apply_schedule_price_route(self.user_id, bot_id, text=_GOLDEN)
        self.assertEqual(ctx.exception.status_code, 409)
        answer = fulfill_price_alert_turn(self.user_id, bot_id, _GOLDEN)
        self.assertIn("时提醒你", answer["answer"])
        self.assertNotIn("到价工作流", answer["answer"])
        self.assertEqual(self._tasks(bot_id), 0)

        with self.assertRaises(SelfTalkDenied):
            create_bot_price_alert(
                self.user_id,
                bot_id,
                text=_GOLDEN,
                turn=describe_turn(origin="workflow_notify"),
                stage=True,
                commit=True,
            )
        self.assertEqual(self._tasks(bot_id), 0)

    def _insert_run(self, bot_id: int, text: str, *, status: str = "succeeded") -> int:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer) "
                "VALUES (?, ?, ?, ?, ?)",
                (self.user_id, bot_id, status, text, "已记下"),
            )
            return int(cur.lastrowid)

    async def test_chat_card_follows_the_latest_run_and_cancel_does_not_create(self):
        from app.mybot_stream import load_run_stream, publish_run_event

        bot_id = self._bot("聊天卡")
        # A tool emits an approval while its run is executing, not after a
        # terminal result has been committed by a now-fenced old worker.
        first_id = self._insert_run(bot_id, "帮我设每天提醒", status="running")
        first = self._bind(
            "create_bot_schedule",
            {"text": _DAILY},
            bot_id,
            run_id=first_id,
        )
        pending = json.loads(await _h_create_bot_schedule(first))
        self.assertEqual(pending["type"], "task_approval")
        self.assertEqual(pending["title"], "定时任务")
        self.assertTrue(pending["actions"])
        approval_id = int(pending["approval_id"])
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status='succeeded' WHERE id=?", (first_id,))
        second_id = self._insert_run(bot_id, "再设一次", status="running")
        publish_run_event(second_id, {"kind": "meta", "execution": "local"})
        moved = self._bind(
            "create_bot_schedule",
            {"text": _DAILY},
            bot_id,
            run_id=second_id,
        )
        reused = json.loads(await _h_create_bot_schedule(moved))
        self.assertEqual(int(reused["approval_id"]), approval_id)
        json.loads(await _h_create_bot_schedule(moved))
        events, _closed = load_run_stream(second_id)
        cards = [event for event in events if event.get("kind") == "task_approval"]
        self.assertEqual(len(cards), 1)
        self.assertEqual(int(cards[0]["card"]["approval_id"]), approval_id)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET status='succeeded' WHERE id=?", (second_id,))
        completed_events, closed = load_run_stream(second_id)
        self.assertTrue(closed)
        self.assertEqual(len([event for event in completed_events if event.get("kind") == "task_approval"]), 1)

        listed = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.headers,
        )
        self.assertEqual(listed.status_code, 200, listed.text)
        by_id = {int(item["id"]): item for item in listed.json()["runs"]}
        self.assertEqual(by_id[first_id]["task_approvals"], [])
        shown = by_id[second_id]["task_approvals"]
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0]["approval_id"], approval_id)
        self.assertEqual(shown[0]["status"], "pending")

        cancelled = self.client.post(
            f"/api/mybots/{bot_id}/task-approvals/{approval_id}/cancel",
            headers=self.headers,
        )
        self.assertEqual(cancelled.status_code, 200, cancelled.text)
        self.assertEqual(cancelled.json()["status"], "rejected")
        self.assertEqual(cancelled.json()["actions"], [])
        again = self.client.post(
            f"/api/mybots/{bot_id}/task-approvals/{approval_id}/cancel",
            headers=self.headers,
        )
        self.assertEqual(again.status_code, 200, again.text)
        confirmed = self.client.post(
            f"/api/mybots/{bot_id}/task-approvals/{approval_id}/confirm",
            headers=self.headers,
        )
        self.assertEqual(confirmed.status_code, 409, confirmed.text)
        self.assertEqual(self._tasks(bot_id), 0)
        refreshed = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.headers,
        )
        card = next(
            item for item in refreshed.json()["runs"] if int(item["id"]) == second_id
        )
        self.assertEqual(card["task_approvals"][0]["status"], "rejected")

    async def test_two_price_alerts_are_two_cards_on_the_same_run(self):
        bot_id = self._bot("两张到价卡")
        run_id = self._insert_run(bot_id, "帮我设到价提醒")
        low = json.loads(
            await _h_create_bot_price_alert(
                self._bind(
                    "create_bot_price_alert",
                    {"text": "盯伦敦金低于3900提醒我"},
                    bot_id,
                    run_id=run_id,
                )
            )
        )
        high = json.loads(
            await _h_create_bot_price_alert(
                self._bind(
                    "create_bot_price_alert",
                    {"text": "盯伦敦金高于4100提醒我"},
                    bot_id,
                    run_id=run_id,
                )
            )
        )
        self.assertEqual(low["type"], "task_approval")
        self.assertEqual(high["kind"], "price_alert")
        self.assertNotEqual(int(low["approval_id"]), int(high["approval_id"]))
        self.assertEqual(self._tasks(bot_id), 0)
        listed = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.headers,
        )
        run = next(item for item in listed.json()["runs"] if int(item["id"]) == run_id)
        ids = [int(card["approval_id"]) for card in run["task_approvals"]]
        self.assertEqual(ids, [int(low["approval_id"]), int(high["approval_id"])])
        confirmed = self.client.post(
            f"/api/mybots/{bot_id}/task-approvals/{int(low['approval_id'])}/confirm",
            headers=self.headers,
        )
        self.assertEqual(confirmed.status_code, 201, confirmed.text)
        self.assertEqual(self._tasks(bot_id), 1)
        blocked = self.client.post(
            f"/api/mybots/{bot_id}/task-approvals/{int(low['approval_id'])}/cancel",
            headers=self.headers,
        )
        self.assertEqual(blocked.status_code, 409, blocked.text)
        self.assertEqual(self._tasks(bot_id), 1)

    async def test_unlinked_pending_card_appears_once_on_the_latest_run(self):
        bot_id = self._bot("旧卡")
        older = self._insert_run(bot_id, "更早")
        newer = self._insert_run(bot_id, "最新")
        pending = json.loads(
            await _h_create_bot_schedule(
                self._bind("create_bot_schedule", {"text": _DAILY}, bot_id)
            )
        )
        tail = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.headers,
        )
        by_id = {int(item["id"]): item for item in tail.json()["runs"]}
        self.assertEqual(by_id[older]["task_approvals"], [])
        self.assertEqual(
            int(by_id[newer]["task_approvals"][0]["approval_id"]),
            int(pending["approval_id"]),
        )
        page = self.client.get(
            f"/api/mybots/{bot_id}/runs",
            headers=self.headers,
            params={"before_id": newer},
        )
        self.assertEqual(page.status_code, 200, page.text)
        older_page = page.json()["runs"]
        self.assertTrue(older_page)
        self.assertTrue(
            all(not item["task_approvals"] for item in older_page)
        )


_STORED_LEGACY = (
    "请确认后才会创建任务。确认前不会写入。将建成到价工作流，不是定时提示词："
    "600988.SH（600988.SH）现价低于 27.7 元。每 300 秒检查，冷却 14400 秒。"
    "未命中不写提醒。命中后直接发提醒到当前 bot（mybot），不调用模型。只在交易时段检查。"
)
_STORED_HUMAN = "600988 现价跌破 27.7 元时提醒你，只在交易时段、约每 5 分钟看一次，触发后 4 小时内不再响。"


class StoredPriceAlertCardTests(unittest.TestCase):
    def test_consumed_card_reads_back_as_the_human_sentence(self):
        decision = interpret_price_alert(
            "600988跌破27.7提醒我",
            interval_sec=300,
            cooldown_sec=14400,
        )
        payload = _price_payload("600988跌破27.7提醒我", decision.spec)
        card = approval_card_view(
            {
                "id": 9,
                "status": "consumed",
                "kind": "price_alert",
                "card_text": _STORED_LEGACY,
                "payload_json": payload,
                "task_id": 42,
            }
        )
        self.assertEqual(card["summary"], _STORED_HUMAN)
        self.assertEqual(card["message"], _STORED_HUMAN)
        self.assertEqual(card["actions"], [])
        self.assertTrue(card["created"])
        self.assertFalse(card["approval_required"])
        for banned in ("确认", "当前 bot", "秒检查", "冷却", "mybot"):
            self.assertNotIn(banned, card["summary"])

        plain = approval_card_view(
            {
                "id": 10,
                "status": "consumed",
                "kind": "price_alert",
                "card_text": _STORED_LEGACY,
            }
        )
        self.assertEqual(plain["summary"], _STORED_HUMAN)
        self.assertEqual(plain["actions"], [])

        fresh = approval_card_view(
            {
                "id": 11,
                "status": "pending",
                "kind": "price_alert",
                "card_text": _STORED_HUMAN,
            }
        )
        self.assertEqual(fresh["summary"], _STORED_HUMAN)
        self.assertTrue(fresh["actions"])
        self.assertEqual(
            humanize_stored_price_alert_card(_STORED_HUMAN, status="consumed"),
            _STORED_HUMAN,
        )
