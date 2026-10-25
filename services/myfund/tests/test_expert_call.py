# -*- coding: utf-8 -*-
"""L2 expert call v1: mount, gate, idempotency, identity, mybot wiring."""
from __future__ import annotations

import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.main import app
from app.points import InsufficientPointsError, ensure_points_for_run
from app.tests import set_points_balance


def _register(client: TestClient, username: str) -> tuple[dict, int]:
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
    headers = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200, me.text
    return headers, int(me.json()["id"])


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


def _create_bot(client: TestClient, headers: dict, name: str, **extra) -> int:
    payload = {"name": name, "persona": "只看自选", "enabled": True}
    payload.update(extra)
    created = client.post("/api/mybots", headers=headers, json=payload)
    assert created.status_code == 201, created.text
    return int(created.json()["id"])


class ExpertCallApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice, cls.alice_id = _register(cls.client, "expert_alice")
        cls.bob, cls.bob_id = _register(cls.client, "expert_bob")

    def _call(self, headers, payload, extra_headers=None):
        merged = dict(headers)
        if extra_headers:
            merged.update(extra_headers)
        return self.client.post("/api/v1/expert/calls", headers=merged, json=payload)

    def _text_payload(self, bot_id: int, text: str, key: str, **extra) -> dict:
        body = {
            "bot_id": bot_id,
            "idempotency_key": key,
            "input": {"kind": "text", "text": text},
        }
        body.update(extra)
        return body

    def test_unmounted_bot_returns_expert_not_mounted(self):
        bot_id = _create_bot(
            self.client, self.alice, "未挂载", expert_mounted=False
        )
        agent = AsyncMock(return_value=AgentResult(answer="不该跑"))
        with patch("app.expert.run_agent", new=agent):
            response = self._call(
                self.alice,
                self._text_payload(bot_id, "茅台怎么走", "mount-off-1"),
            )
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["code"], "expert_not_mounted")
        agent.assert_not_called()

    def test_insufficient_points_402_skips_agent(self):
        bot_id = _create_bot(self.client, self.alice, "欠费")
        set_points_balance(self.alice_id, 0)
        agent = AsyncMock(return_value=AgentResult(answer="不该跑"))
        try:
            with patch("app.expert.run_agent", new=agent):
                response = self._call(
                    self.alice,
                    self._text_payload(bot_id, "看一下估值", "no-points-1"),
                )
            self.assertEqual(response.status_code, 402, response.text)
            body = response.json()
            self.assertEqual(body["code"], "insufficient_points")
            self.assertEqual(body["surface"], "expert")
            self.assertEqual(body["status"], "insufficient_points")
            self.assertFalse(body["billing"]["charged"])
            agent.assert_not_called()
        finally:
            set_points_balance(self.alice_id, 10_000)

    def test_happy_path_injects_user_id(self):
        bot_id = _create_bot(self.client, self.alice, "身份")
        captured: list[dict] = []

        async def fake_agent(*_args, **kwargs):
            captured.append(kwargs)
            return AgentResult(answer="盘面平稳。")

        with patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)):
            response = self._call(
                self.alice,
                self._text_payload(bot_id, "今天怎么走", "happy-1"),
            )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "succeeded")
        self.assertEqual(body["bot_id"], bot_id)
        self.assertTrue(body["call_id"].startswith("exp_"))
        self.assertEqual(body["answer"]["text"], "盘面平稳。")
        self.assertEqual(body["answer"]["cards"], [])
        self.assertEqual(body["billing"]["surface"], "expert")
        self.assertEqual(len(captured), 1)
        context = captured[0]["context"]
        self.assertEqual(context["user_id"], self.alice_id)
        self.assertEqual(context["_user_id"], self.alice_id)
        self.assertEqual(context["_mybot_id"], bot_id)
        self.assertEqual(context["bot_id"], bot_id)

    def test_long_markdown_answer_emits_reader_card(self):
        bot_id = _create_bot(self.client, self.alice, "长文")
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

        with patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)):
            response = self._call(
                self.alice,
                self._text_payload(bot_id, "写一份茅台深度研报", "reader-1"),
            )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "succeeded")
        cards = body["answer"]["cards"]
        self.assertEqual(cards[0]["type"], "reader")
        self.assertEqual(cards[0]["title"], "贵州茅台深度分析")
        self.assertEqual(cards[0]["markdown"], report)
        self.assertLess(len(body["answer"]["text"]), len(report))
        self.assertIn("估值与资金面共振", body["answer"]["text"])

    def test_idempotent_replay_same_payload_does_not_reenter_gate(self):
        bot_id = _create_bot(self.client, self.alice, "幂等")
        agent = AsyncMock(return_value=AgentResult(answer="第一次答案"))
        with (
            patch("app.expert.run_agent", new=agent),
            patch(
                "app.expert.ensure_points_for_run",
                wraps=ensure_points_for_run,
            ) as gate,
        ):
            first = self._call(
                self.alice,
                self._text_payload(bot_id, "复盘一下", "replay-1"),
            )
            second = self._call(
                self.alice,
                self._text_payload(bot_id, "复盘一下", "replay-1"),
            )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual(first.json()["call_id"], second.json()["call_id"])
        self.assertEqual(first.json()["answer"]["text"], second.json()["answer"]["text"])
        self.assertEqual(agent.await_count, 1)
        self.assertEqual(gate.call_count, 1)

    def test_idempotent_conflict_different_payload(self):
        bot_id = _create_bot(self.client, self.alice, "冲突")
        agent = AsyncMock(return_value=AgentResult(answer="先答"))
        with patch("app.expert.run_agent", new=agent):
            first = self._call(
                self.alice,
                self._text_payload(bot_id, "问A", "conflict-1"),
            )
            second = self._call(
                self.alice,
                self._text_payload(bot_id, "问B", "conflict-1"),
            )
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 409, second.text)
        self.assertEqual(second.json()["code"], "idempotency_conflict")
        self.assertEqual(agent.await_count, 1)

    def test_header_and_body_key_mismatch(self):
        bot_id = _create_bot(self.client, self.alice, "键不一致")
        response = self._call(
            self.alice,
            self._text_payload(bot_id, "hello", "body-key"),
            extra_headers={"Idempotency-Key": "header-key"},
        )
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(response.json()["code"], "invalid_request")

    def test_spoofed_user_id_is_forbidden(self):
        bot_id = _create_bot(self.client, self.alice, "冒充")
        response = self._call(
            self.alice,
            self._text_payload(
                bot_id,
                "hello",
                "spoof-1",
                user_id=self.bob_id,
            ),
        )
        self.assertEqual(response.status_code, 403, response.text)
        self.assertEqual(response.json()["code"], "auth_forbidden")

    def test_mybot_unmounted_does_not_call_invest(self):
        bot_id = _create_bot(
            self.client, self.alice, "L1未挂载", expert_mounted=False
        )
        agent = AsyncMock(return_value=AgentResult(answer="不该跑"))
        with (
            patch("app.expert.run_agent", new=agent),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "今天有公告吗"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        agent.assert_not_called()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, error FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertIn("expert_not_mounted", row["error"])

    def test_mybot_path_uses_expert_gate_and_identity(self):
        bot_id = _create_bot(self.client, self.alice, "L1接线")
        captured: list[dict] = []

        async def fake_agent(*_args, **kwargs):
            captured.append(kwargs)
            return AgentResult(answer="经专家门面。")

        gate = Mock(wraps=ensure_points_for_run)
        with (
            patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)),
            patch("app.expert.ensure_points_for_run", new=gate),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "深度分析一下茅台基本面并写一份研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        self.assertTrue(gate.called)
        self.assertEqual(gate.call_args.args[1], "expert")
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["context"]["user_id"], self.alice_id)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("专家", row["answer"])

    def test_mybot_quote_skips_expert_gate(self):
        bot_id = _create_bot(self.client, self.alice, "本地行情")
        agent = AsyncMock(return_value=AgentResult(answer="不该跑"))
        gate = Mock(wraps=ensure_points_for_run)
        tool = AsyncMock(return_value='{"ok":true,"last":10}')
        with (
            patch("app.expert.run_agent", new=agent),
            patch("app.expert.ensure_points_for_run", new=gate),
            patch("app.mybot_local.invoke_tool", new=tool),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        agent.assert_not_called()
        gate.assert_not_called()
        tool.assert_awaited()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("行情", row["answer"])

    def test_unmounted_quote_stays_local(self):
        bot_id = _create_bot(
            self.client, self.alice, "未挂载行情", expert_mounted=False
        )
        agent = AsyncMock(return_value=AgentResult(answer="不该跑"))
        tool = AsyncMock(return_value='{"ok":true,"last":10}')
        with (
            patch("app.expert.run_agent", new=agent),
            patch("app.mybot_local.invoke_tool", new=tool),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        agent.assert_not_called()
        tool.assert_awaited()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")

    def test_flag_off_unmounted_still_409(self):
        bot_id = _create_bot(
            self.client, self.alice, "回退未挂载", expert_mounted=False
        )
        with (
            patch("app.mybot.local_routing_enabled", return_value=False),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 409, sent.text)
        self.assertIn("专家", sent.json()["detail"])

    def test_mybot_insufficient_points_does_not_bypass_gate(self):
        bot_id = _create_bot(self.client, self.alice, "L1欠费")
        set_points_balance(self.alice_id, 0)
        agent = AsyncMock(return_value=AgentResult(answer="不该跑"))
        try:
            with (
                patch("app.expert.run_agent", new=agent),
                patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            ):
                sent = self.client.post(
                    f"/api/mybots/{bot_id}/messages",
                    headers=self.alice,
                    json={"text": "再看一眼"},
                )
            self.assertEqual(sent.status_code, 202, sent.text)
            agent.assert_not_called()
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT status, error FROM mybot_run WHERE id = ?",
                    (sent.json()["run_id"],),
                ).fetchone()
            self.assertEqual(row["status"], "failed")
            self.assertIn("insufficient_points", row["error"])
        finally:
            set_points_balance(self.alice_id, 10_000)

    def test_insufficient_replay_does_not_recharge(self):
        bot_id = _create_bot(self.client, self.alice, "402重放")
        set_points_balance(self.alice_id, 0)
        try:
            with patch(
                "app.expert.ensure_points_for_run",
                side_effect=InsufficientPointsError(
                    "点数不足：需要 800，余额 0"
                ),
            ) as gate:
                first = self._call(
                    self.alice,
                    self._text_payload(bot_id, "再试", "402-replay"),
                )
                second = self._call(
                    self.alice,
                    self._text_payload(bot_id, "再试", "402-replay"),
                )
            self.assertEqual(first.status_code, 402, first.text)
            self.assertEqual(second.status_code, 402, second.text)
            self.assertEqual(first.json()["call_id"], second.json()["call_id"])
            self.assertEqual(gate.call_count, 1)
        finally:
            set_points_balance(self.alice_id, 10_000)


if __name__ == "__main__":
    unittest.main()
