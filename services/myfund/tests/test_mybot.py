# -*- coding: utf-8 -*-
"""mybot 注册表：用户隔离，以及消息只绑定路径上的 bot。"""
from __future__ import annotations

import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.main import app
from app.mybot_dispatch import DispatchBrief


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
    token = response.json()["token"]
    return {"Authorization": f"Bearer {token}"}


def _run_spawn(coro, *, name):
    error: list[BaseException] = []

    def go() -> None:
        try:
            asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 - surface worker failures
            error.append(exc)

    thread = threading.Thread(target=go, name=name)
    thread.start()
    thread.join(20)
    if error:
        raise error[0]


class MybotApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "mybot_alice")
        cls.bob = _register(cls.client, "mybot_bob")

    def test_user_cannot_see_another_users_bots(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "盯盘", "persona": "只看自选", "enabled": True},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = created.json()["id"]

        listing = self.client.get("/api/mybots", headers=self.bob)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertNotIn(bot_id, [item["id"] for item in listing.json()["bots"]])

        foreign = self.client.get(f"/api/mybots/{bot_id}", headers=self.bob)
        self.assertEqual(foreign.status_code, 404, foreign.text)
        runs = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.bob)
        self.assertEqual(runs.status_code, 404, runs.text)

    def test_message_run_uses_server_bot_id(self):
        first = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "甲", "persona": "看公告"},
        )
        second = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "乙", "persona": "看基金"},
        )
        self.assertEqual(first.status_code, 201, first.text)
        self.assertEqual(second.status_code, 201, second.text)
        bot_id = first.json()["id"]
        other_id = second.json()["id"]

        async def fake_agent(*_args, **kwargs):
            self.assertEqual(kwargs["context"]["bot_id"], bot_id)
            self.assertIsInstance(kwargs["context"]["user_id"], int)
            self.assertNotEqual(kwargs["context"]["bot_id"], other_id)
            return AgentResult(answer="盘前没有新公告。")

        with (
            patch("app.agent_runtime.run_agent", new=AsyncMock(side_effect=fake_agent)),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "帮我写一份深度研报", "bot_id": other_id},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        self.assertEqual(sent.json()["bot_id"], bot_id)
        self.assertNotEqual(sent.json()["bot_id"], other_id)

        with get_conn() as conn:
            row = conn.execute(
                "SELECT bot_id, user_id, status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(int(row["bot_id"]), bot_id)
        self.assertNotIn("events", row.keys())
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("公告", row["answer"])

        listed = self.client.get(
            f"/api/mybots/{bot_id}/runs", headers=self.alice
        )
        payload = listed.json()["runs"]
        self.assertTrue(payload)
        self.assertNotIn("events", payload[-1])
        self.assertNotIn("tool_calls", payload[-1])
        self.assertEqual(payload[-1]["bot_id"], bot_id)

    def test_everyday_quote_stays_local_and_skips_expert(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "行情助手", "persona": "只报价格"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = created.json()["id"]
        expert = AsyncMock(side_effect=AssertionError("should stay local"))
        light = AsyncMock(return_value=AgentResult(answer="600519 现价 1680。"))
        with (
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        expert.assert_not_called()
        light.assert_awaited()
        self.assertEqual(light.await_args.kwargs["max_iter"], 150)
        self.assertEqual(light.await_args.kwargs["context"]["surface"], "mybot_local")
        with get_conn() as conn:
            owner = conn.execute(
                "SELECT user_id FROM mybot WHERE id = ?", (bot_id,)
            ).fetchone()
            row = conn.execute(
                "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(
            light.await_args.kwargs["context"]["user_id"], int(owner["user_id"])
        )
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("1680", row["answer"])
        self.assertNotIn("行情\n", row["answer"])
        self.assertFalse(row["error"])
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        local_run = listed.json()["runs"][-1]
        self.assertIsNone(local_run.get("delivery"))
        self.assertEqual(local_run.get("execution"), "local")
        with get_conn() as conn:
            deliveries = conn.execute(
                "SELECT id FROM mybot_message_delivery WHERE message_id = ?",
                (sent.json()["run_id"],),
            ).fetchall()
        self.assertEqual(len(deliveries), 0)

    def test_holdings_stays_local_without_points_gate(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "仓位", "persona": "看持仓"},
        )
        bot_id = created.json()["id"]
        expert = AsyncMock(side_effect=AssertionError("should stay local"))
        light = AsyncMock(return_value=AgentResult(answer="当前没有持仓。"))
        with (
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "看仓位"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        expert.assert_not_called()
        light.assert_awaited()
        self.assertIn("myfunds_quotes", light.await_args.kwargs["tools_allowlist"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("持仓", row["answer"])

    def test_greeting_stays_local_light_chat(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "招呼", "persona": "短答"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = created.json()["id"]
        expert = AsyncMock(side_effect=AssertionError("greeting must not create ExpertCall"))
        light = AsyncMock(return_value=AgentResult(answer="你好，我是招呼。"))
        with (
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "你好"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        expert.assert_not_called()
        light.assert_awaited()
        self.assertEqual(light.await_args.kwargs["max_iter"], 150)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("招呼", row["answer"])
        self.assertNotIn("日常查行情、日线、持仓和自选我直接办", row["answer"])

    def test_unclassified_everyday_stays_local(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "闲聊", "persona": "短答"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = created.json()["id"]
        expert = AsyncMock(side_effect=AssertionError("should stay local"))
        light = AsyncMock(return_value=AgentResult(answer="嗯，还是先看自选。"))
        with (
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "再看一眼"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        expert.assert_not_called()
        light.assert_awaited()
        self.assertEqual(light.await_args.kwargs["max_iter"], 150)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("自选", row["answer"])

    def test_deep_analysis_stays_on_local_agent(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "研究", "persona": "写研报"},
        )
        bot_id = created.json()["id"]
        expert = AsyncMock(side_effect=AssertionError("deep work must not create ExpertCall"))
        light = AsyncMock(return_value=AgentResult(answer="这是一份深度研报摘要。"))
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_JEV_DEMOTED": "1",
                    "MYBOT_DECISION_ROUTING": "on",
                    "MYBOT_DECISION_CUTOVER": "on",
                },
                clear=False,
            ),
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "帮我写一份茅台深度研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        expert.assert_not_called()
        light.assert_awaited()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("研报", row["answer"])
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        run = listed.json()["runs"][-1]
        self.assertEqual(run.get("execution"), "local")
        self.assertIsNone(run.get("delivery"))

    def test_long_expert_answer_is_exposed_as_reader_card(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "长文研究", "persona": "写研报"},
        )
        bot_id = created.json()["id"]
        report = "\n".join(
            [
                "# 贵州茅台深度分析",
                "",
                "估值与资金面共振，短线观望为主，等待回调后再看多头接力。",
                "",
                "## 结论",
                "",
                "当前价位已经计入大部分乐观预期。量能没有同步放大，不宜追第一波。",
                "",
                "## 估值",
                "",
                "PE 仍在近三年中枢上沿。若盈利兑现不及预期，估值收缩会先于价格反映。",
            ]
        )

        async def fake_agent(*_args, **kwargs):
            return AgentResult(answer=report)

        async def fake_brief(**_kwargs):
            return DispatchBrief(
                text="## 需求内容\n研报\n\n## 交付要求\n中文。",
                fallback=True,
            )

        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_JEV_DEMOTED": "0",
                    "MYBOT_LLM_SHADOW": "off",
                    "MYBOT_EMBED_SHADOW": "off",
                    "MYBOT_DECISION_CUTOVER": "off",
                    "MYBOT_DECISION_ROUTING": "off",
                },
                clear=False,
            ),
            patch("app.mybot.compose_dispatch_brief", new=AsyncMock(side_effect=fake_brief)),
            patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "帮我写一份茅台深度研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("估值与资金面共振", row["answer"])
        self.assertNotIn("估值收缩", row["answer"])
        self.assertNotIn("## 估值", row["answer"])

        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        self.assertEqual(listed.status_code, 200, listed.text)
        run = listed.json()["runs"][-1]
        self.assertNotIn("events", run)
        self.assertNotIn("tool_calls", run)
        self.assertEqual(run.get("execution"), "expert")
        self.assertEqual(run["delivery"]["direction"], "from")
        cards = run["cards"]
        self.assertEqual(cards[0]["type"], "reader")
        self.assertEqual(cards[0]["kind"], "library")
        self.assertEqual(cards[0]["title"], "贵州茅台深度分析")
        self.assertIn("估值与资金面共振", cards[0]["excerpt"])
        self.assertEqual(cards[0]["toc"][:2], ["结论", "估值"])
        self.assertFalse(str(cards[0].get("markdown") or "").strip())
        item_id = int(cards[0]["library_item_id"])
        self.assertGreater(item_id, 0)
        self.assertLess(len(run["answer"]), len(report) + 400)
        self.assertTrue(run["answer"].strip())
        library = self.client.get(f"/api/mybots/{bot_id}/library", headers=self.alice)
        self.assertEqual(library.status_code, 200, library.text)
        matched = [item for item in library.json()["items"] if int(item["id"]) == item_id]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["source"], "bot")
        self.assertIn("贵州茅台深度分析", matched[0]["title"])
        preview = self.client.get(
            f"/api/mybots/{bot_id}/library/{item_id}",
            headers=self.alice,
        )
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertIn("估值收缩", preview.json()["preview"]["text"])

    def test_long_local_answer_stays_plain_without_reader_card(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "本地长答", "persona": "短答"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = created.json()["id"]
        report = "\n".join(
            [
                "# 贵州茅台深度分析",
                "",
                "估值与资金面共振，短线观望为主，等待回调后再看多头接力。",
                "",
                "## 结论",
                "",
                "当前价位已经计入大部分乐观预期。量能没有同步放大，不宜追第一波。",
                "",
                "## 估值",
                "",
                "PE 仍在近三年中枢上沿。若盈利兑现不及预期，估值收缩会先于价格反映。",
            ]
        )
        expert = AsyncMock(side_effect=AssertionError("local long answer must not create ExpertCall"))
        light = AsyncMock(return_value=AgentResult(answer=report))
        with (
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 趋势怎样"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        expert.assert_not_called()
        light.assert_awaited()
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        self.assertEqual(listed.status_code, 200, listed.text)
        run = listed.json()["runs"][-1]
        self.assertEqual(run.get("execution"), "local")
        self.assertIsNone(run.get("delivery"))
        self.assertEqual(run["answer"], report)
        self.assertFalse(
            any(card.get("type") == "reader" for card in (run.get("cards") or []))
        )

    def test_symbol_plus_question_stays_local_light_chat(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "半分析", "persona": "短答"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = created.json()["id"]
        expert = AsyncMock(side_effect=AssertionError("semi-analysis must not create ExpertCall"))
        light = AsyncMock(return_value=AgentResult(answer="趋势还要结合量能，要研报可以说请专家。"))
        with (
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600570 的趋势怎样"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        expert.assert_not_called()
        light.assert_awaited()
        self.assertEqual(light.await_args.kwargs["max_iter"], 150)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("量能", row["answer"])
        self.assertNotIn("行情\n", row["answer"])

    def test_local_routing_off_still_stays_on_agent(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "回退", "persona": "旧路径"},
        )
        bot_id = created.json()["id"]
        expert = AsyncMock(side_effect=AssertionError("demoted chat must not ExpertCall"))
        light = AsyncMock(return_value=AgentResult(answer="现价 1680。"))
        with (
            patch("app.mybot.local_routing_enabled", return_value=False),
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        expert.assert_not_called()
        light.assert_awaited()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("1680", row["answer"])

    def test_proposal_answer_is_persisted_and_approvable(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "盯盘提案", "persona": "盯价格"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = created.json()["id"]
        answer = (
            "可以按这个摘要规则跑。\n\n请回复确认后开始运行。\n\n"
            '{"proposal":{"name":"工作日持仓摘要","task_type":"W6_SCHEDULED_REPORT",'
            '"schedule_type":"daily","schedule_value":"09:00",'
            '"description":"总结持仓","symbols":["600519"],'
            '"timezone":"Asia/Shanghai"}}'
        )

        async def fake_agent(*_args, **kwargs):
            return AgentResult(answer=answer)

        with (
            patch("app.agent_runtime.run_agent", new=AsyncMock(side_effect=fake_agent)),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "请专家做一份工作日持仓摘要"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)

        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        self.assertEqual(listed.status_code, 200, listed.text)
        run = listed.json()["runs"][-1]
        self.assertTrue(run["proposal_id"])
        self.assertEqual(run["proposal_status"], "pending_approval")
        self.assertEqual(run["proposal"]["name"], "工作日持仓摘要")
        self.assertEqual(run["proposal"]["symbols"], ["600519"])

        approved = self.client.post(
            f"/api/automations/{run['proposal_id']}/approve",
            headers=self.alice,
            json={},
        )
        self.assertEqual(approved.status_code, 200, approved.text)
        self.assertEqual(approved.json()["status"], "building")

        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        run = listed.json()["runs"][-1]
        self.assertEqual(run["proposal_status"], "building")

        with get_conn() as conn:
            conn.execute(
                "UPDATE automation_task SET status = 'failed', enabled = 0, "
                "rejected_reason = ? WHERE id = ?",
                (
                    "任务契约质量检查失败：required_dimensions: 必答问题须与目标相关且可验证",
                    run["proposal_id"],
                ),
            )
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.alice)
        run = listed.json()["runs"][-1]
        self.assertEqual(run["proposal_status"], "failed")
        self.assertIn("任务契约质量检查失败", run["proposal"].get("rejected_reason") or "")
        listed_task = self.client.get("/api/automations", headers=self.alice)
        found = next(
            item for item in listed_task.json() if item["id"] == run["proposal_id"]
        )
        self.assertEqual(found["status"], "failed")
        self.assertIn("任务契约质量检查失败", found.get("rejected_reason") or "")


    def test_bot_icon_is_stored_and_can_be_patched(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={
                "name": "工程师",
                "persona": "写代码",
                "icon": {"shape": "squircle", "color": "#f97316", "extra": True},
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        body = created.json()
        self.assertEqual(body["icon"], {"shape": "squircle", "color": "#F97316"})

        listed = self.client.get("/api/mybots", headers=self.alice)
        found = next(item for item in listed.json()["bots"] if item["id"] == body["id"])
        self.assertEqual(found["icon"]["shape"], "squircle")

        patched = self.client.patch(
            f"/api/mybots/{body['id']}",
            headers=self.alice,
            json={"icon": {"shape": "circle", "color": "#3B82F6"}},
        )
        self.assertEqual(patched.status_code, 200, patched.text)
        self.assertEqual(patched.json()["icon"], {"shape": "circle", "color": "#3B82F6"})

        foreign = self.client.patch(
            f"/api/mybots/{body['id']}",
            headers=self.bob,
            json={"name": "抢"},
        )
        self.assertEqual(foreign.status_code, 404, foreign.text)

        for shape, color in (
            ("square", "#111418"),
            ("diamond", "#A855F7"),
            ("hexagon", "#22C55E"),
            ("capsule", "#0EA5E9"),
        ):
            saved = self.client.post(
                "/api/mybots",
                headers=self.alice,
                json={"name": shape, "icon": {"shape": shape, "color": color}},
            )
            self.assertEqual(saved.status_code, 201, saved.text)
            self.assertEqual(saved.json()["icon"], {"shape": shape, "color": color})

        junk = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "无脸", "icon": {"shape": "triangle", "color": "orange"}},
        )
        self.assertEqual(junk.status_code, 201, junk.text)
        self.assertEqual(junk.json()["icon"], {"shape": "circle"})

    def test_bot_list_exposes_latest_assistant_reply(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "卡片", "persona": "专门做技术分析"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = created.json()["id"]
        self.assertEqual(created.json()["latest_reply"], "")

        quiet = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "还没聊", "persona": ""},
        )
        self.assertEqual(quiet.status_code, 201, quiet.text)
        quiet_id = quiet.json()["id"]

        with get_conn() as conn:
            owner = conn.execute(
                "SELECT user_id FROM mybot WHERE id = ?",
                (bot_id,),
            ).fetchone()
            uid = int(owner["user_id"])
            conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer) "
                "VALUES (?, ?, 'succeeded', '旧问', '上一句')",
                (uid, bot_id),
            )
            conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer) "
                "VALUES (?, ?, 'succeeded', '新问', ?)",
                (uid, bot_id, "可以是具体产品、业务线，或你想让我答疑的范围。"),
            )
            conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer) "
                "VALUES (?, ?, 'running', '还在想', '   ')",
                (uid, bot_id),
            )

        listed = self.client.get("/api/mybots", headers=self.alice)
        self.assertEqual(listed.status_code, 200, listed.text)
        bots = {item["id"]: item for item in listed.json()["bots"]}
        self.assertEqual(
            bots[bot_id]["latest_reply"],
            "可以是具体产品、业务线，或你想让我答疑的范围。",
        )
        self.assertEqual(bots[quiet_id]["latest_reply"], "")

        one = self.client.get(f"/api/mybots/{bot_id}", headers=self.alice)
        self.assertEqual(one.status_code, 200, one.text)
        self.assertEqual(
            one.json()["latest_reply"],
            "可以是具体产品、业务线，或你想让我答疑的范围。",
        )


if __name__ == "__main__":
    unittest.main()
