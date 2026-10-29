# -*- coding: utf-8 -*-
"""L2 expert call v1: mount, gate, idempotency, identity, mybot wiring."""
from __future__ import annotations

import asyncio
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from app import config
from app.agent_types import AgentEvent, AgentResult
from app.answer_cards import ensure_reader_report_body
from app.db import get_conn, init_db
from app.expert import _expert_max_iter
from app.main import app
from app.mybot_library import library_preview, list_library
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

    def test_success_path_still_writes_tool_trace_summary(self):
        bot_id = _create_bot(self.client, self.alice, "成功轨迹")

        async def fake_agent(*_args, **_kwargs):
            return AgentResult(answer="盘面平稳。", tool_calls=["quote_daily"])

        with patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)):
            response = self._call(
                self.alice,
                self._text_payload(bot_id, "今天怎么走", "trace-ok-1"),
            )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "succeeded")
        self.assertEqual(
            body["tool_trace"],
            {
                "summary": [{"skill": None, "name": "quote_daily", "ok": True}],
                "truncated": False,
            },
        )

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
        self.assertEqual(cards[0]["markdown"], ensure_reader_report_body(report))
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

    def test_unmounted_deep_report_stays_local(self):
        bot_id = _create_bot(
            self.client, self.alice, "L1未挂载", expert_mounted=False
        )
        agent = AsyncMock(side_effect=AssertionError("unmounted chat must not ExpertCall"))
        light = AsyncMock(return_value=AgentResult(answer="先在本地看要点。"))
        with (
            patch("app.expert.run_agent", new=agent),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "帮我写一份深度研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        agent.assert_not_called()
        light.assert_awaited()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("要点", row["answer"])
        self.assertFalse(row["error"])

    def test_unmounted_everyday_stays_local(self):
        bot_id = _create_bot(
            self.client, self.alice, "未挂载闲聊", expert_mounted=False
        )
        expert = AsyncMock(side_effect=AssertionError("should stay local"))
        light = AsyncMock(return_value=AgentResult(answer="先看自选就行。"))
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
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("自选", row["answer"])
        self.assertFalse(row["error"])

    def test_deep_report_stays_local_and_skips_points_gate(self):
        bot_id = _create_bot(self.client, self.alice, "L1接线")
        captured: list[dict] = []

        async def fake_agent(*_args, **kwargs):
            captured.append(kwargs)
            return AgentResult(answer="本地先看基本面。")

        gate = Mock(wraps=ensure_points_for_run)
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
            patch("app.agent_runtime.run_agent", new=AsyncMock(side_effect=fake_agent)),
            patch("app.expert.ensure_points_for_run", new=gate),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "深度分析一下茅台基本面并写一份研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        gate.assert_not_called()
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["context"]["user_id"], self.alice_id)
        self.assertEqual(captured[0]["context"]["bot_id"], bot_id)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("基本面", row["answer"])

    def test_mybot_quote_skips_expert_gate(self):
        bot_id = _create_bot(self.client, self.alice, "本地行情")
        agent = AsyncMock(return_value=AgentResult(answer="不该跑"))
        gate = Mock(wraps=ensure_points_for_run)
        light = AsyncMock(return_value=AgentResult(answer="600519 现价 10。"))
        with (
            patch("app.expert.run_agent", new=agent),
            patch("app.expert.ensure_points_for_run", new=gate),
            patch("app.agent_runtime.run_agent", new=light),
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
        light.assert_awaited()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertIn("现价", row["answer"])

    def test_unmounted_quote_stays_local(self):
        bot_id = _create_bot(
            self.client, self.alice, "未挂载行情", expert_mounted=False
        )
        agent = AsyncMock(return_value=AgentResult(answer="不该跑"))
        light = AsyncMock(return_value=AgentResult(answer="600519 现价 10。"))
        with (
            patch("app.expert.run_agent", new=agent),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        agent.assert_not_called()
        light.assert_awaited()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")

    def test_demoted_unmounted_accepts_chat_without_expert(self):
        bot_id = _create_bot(
            self.client, self.alice, "回退未挂载", expert_mounted=False
        )
        light = AsyncMock(return_value=AgentResult(answer="600519 现价 10。"))
        with (
            patch("app.mybot.local_routing_enabled", return_value=False),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        light.assert_awaited()

    def test_rollback_unmounted_without_local_routing_is_409(self):
        bot_id = _create_bot(
            self.client, self.alice, "回滚未挂载", expert_mounted=False
        )
        with (
            patch.dict("os.environ", {"MYBOT_JEV_DEMOTED": "0"}, clear=False),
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

    def test_deep_report_does_not_spend_expert_points(self):
        bot_id = _create_bot(self.client, self.alice, "L1欠费")
        set_points_balance(self.alice_id, 0)
        agent = AsyncMock(side_effect=AssertionError("demoted chat must not ExpertCall"))
        light = AsyncMock(return_value=AgentResult(answer="本地短答，不扣专家点数。"))
        try:
            with (
                patch("app.expert.run_agent", new=agent),
                patch("app.agent_runtime.run_agent", new=light),
                patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            ):
                sent = self.client.post(
                    f"/api/mybots/{bot_id}/messages",
                    headers=self.alice,
                    json={"text": "帮我写一份深度研报"},
                )
            self.assertEqual(sent.status_code, 202, sent.text)
            agent.assert_not_called()
            light.assert_awaited()
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                    (sent.json()["run_id"],),
                ).fetchone()
            self.assertEqual(row["status"], "succeeded")
            self.assertIn("不扣专家点数", row["answer"])
            self.assertFalse(row["error"])
        finally:
            set_points_balance(self.alice_id, 10_000)

    def test_unclassified_local_skips_expert_points_gate(self):
        bot_id = _create_bot(self.client, self.alice, "日常零点")
        set_points_balance(self.alice_id, 0)
        expert = AsyncMock(side_effect=AssertionError("should stay local"))
        light = AsyncMock(return_value=AgentResult(answer="先看自选。"))
        try:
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
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                    (sent.json()["run_id"],),
                ).fetchone()
            self.assertEqual(row["status"], "succeeded")
            self.assertIn("自选", row["answer"])
            self.assertFalse(row["error"])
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

    def test_expert_uses_chat_gate_max_rounds_not_hardcoded_eight(self):
        self.assertNotEqual(config.CHAT_MAX_ITER, 8)
        self.assertGreaterEqual(_expert_max_iter(), 1)
        self.assertNotEqual(_expert_max_iter(), 8)
        captured: list[dict] = []

        async def fake_agent(*_args, **kwargs):
            captured.append(kwargs)
            return AgentResult(answer="预算来自 chat 门控。")

        bot_id = _create_bot(self.client, self.alice, "预算")
        with (
            patch(
                "app.expert.get_chat_gate_config",
                return_value=SimpleNamespace(max_rounds=77),
            ),
            patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)),
        ):
            response = self._call(
                self.alice,
                self._text_payload(bot_id, "写一份研报", "max-iter-cfg-1"),
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(captured[0]["max_iter"], 77)
        self.assertEqual(captured[0]["context"]["surface"], "expert")

    def test_expert_max_iter_falls_back_to_chat_max_iter(self):
        with (
            patch("app.expert.get_chat_gate_config", side_effect=RuntimeError("no gate")),
            patch("app.expert.config.CHAT_MAX_ITER", 55),
        ):
            self.assertEqual(_expert_max_iter(), 55)

    def test_rounds_exhausted_with_partial_content_returns_nonempty_answer(self):
        bot_id = _create_bot(self.client, self.alice, "轮次降级")
        result = AgentResult(
            answer="",
            error="轮次耗尽且未产出有效报告",
            finish_reason="max_iter",
            tool_calls=["quote_daily", "flow_trade"],
            events=[
                AgentEvent(
                    kind="tool",
                    text="PE=18.2 收盘 1480 名称=贵州茅台",
                    label="quote_daily",
                    status="completed",
                ),
                AgentEvent(
                    kind="tool",
                    text="缺少必填参数 trade_date",
                    label="flow_trade",
                    status="failed",
                ),
            ],
        )

        with patch("app.expert.run_agent", new=AsyncMock(return_value=result)):
            response = self._call(
                self.alice,
                self._text_payload(bot_id, "写一份茅台深度研报", "partial-1"),
            )
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "partial")
        self.assertTrue(body["answer"]["text"])
        self.assertNotEqual(body["answer"]["text"].strip(), "")
        self.assertIsNone(body.get("error") or body.get("code"))
        self.assertIn("部分报告", body["answer"]["text"] + str(body["answer"].get("cards")))
        cards = body["answer"]["cards"]
        if cards:
            self.assertEqual(cards[0]["type"], "reader")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer_json, error_json, tool_trace_json FROM expert_call "
                "WHERE id = ?",
                (body["call_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "partial")
        self.assertTrue(row["answer_json"])
        self.assertIsNone(row["error_json"])
        trace = json.loads(row["tool_trace_json"])
        names = [item["name"] for item in trace["summary"]]
        self.assertIn("quote_daily", names)
        self.assertIn("flow_trade", names)
        self.assertEqual(trace["finish_reason"], "max_iter")

    def test_failure_path_still_writes_tool_trace(self):
        bot_id = _create_bot(self.client, self.alice, "失败轨迹")
        result = AgentResult(
            answer="",
            error="轮次耗尽且未产出有效报告",
            finish_reason="max_iter",
            tool_calls=[],
            events=[],
        )

        with patch("app.expert.run_agent", new=AsyncMock(return_value=result)):
            response = self._call(
                self.alice,
                self._text_payload(bot_id, "写一份研报", "fail-trace-1"),
            )
        self.assertEqual(response.status_code, 500, response.text)
        body = response.json()
        self.assertEqual(body["status"], "failed")
        self.assertEqual(body["code"], "expert_internal")
        self.assertIsNone(body.get("answer"))
        self.assertEqual(body["tool_trace"]["summary"], [])
        self.assertEqual(body["tool_trace"]["finish_reason"], "max_iter")
        self.assertIn("轮次耗尽", body["tool_trace"]["error"])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, tool_trace_json FROM expert_call WHERE id = ?",
                (body["call_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "failed")
        stored = json.loads(row["tool_trace_json"])
        self.assertEqual(stored["finish_reason"], "max_iter")
        self.assertEqual(stored["summary"], [])

    def test_exception_path_writes_empty_tool_trace(self):
        bot_id = _create_bot(self.client, self.alice, "异常轨迹")
        with patch(
            "app.expert.run_agent",
            new=AsyncMock(side_effect=RuntimeError("boom-internal")),
        ):
            response = self._call(
                self.alice,
                self._text_payload(bot_id, "再看一眼", "fail-trace-exc"),
            )
        self.assertEqual(response.status_code, 500, response.text)
        body = response.json()
        self.assertEqual(body["code"], "expert_internal")
        self.assertEqual(body["tool_trace"]["summary"], [])
        self.assertEqual(body["tool_trace"]["finish_reason"], "error")
        self.assertIn("boom-internal", body["tool_trace"]["error"])

    def test_mybot_partial_expert_answer_finishes_succeeded(self):
        bot_id = _create_bot(self.client, self.alice, "部分收成")
        report = (
            "# 部分报告（未完成）\n\n"
            "## 估值\nPE 18.2，短线观望。\n\n"
            "## 资金\n主力净流入数据未取到。\n\n"
            "## 结论\n已有估值材料，资金面待补。\n"
        )
        result = AgentResult(
            answer=report,
            finish_reason="max_iter_partial",
            tool_calls=["quote_daily"],
        )
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_JEV_DEMOTED": "0",
                    "MYBOT_DECISION_ROUTING": "off",
                    "MYBOT_DECISION_CUTOVER": "off",
                    "MYBOT_LLM_SHADOW": "off",
                    "MYBOT_EMBED_SHADOW": "off",
                },
                clear=False,
            ),
            patch("app.expert.run_agent", new=AsyncMock(return_value=result)),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "深度分析一下茅台基本面并写一份研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT status, answer, error FROM mybot_run WHERE id = ?",
                (sent.json()["run_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "succeeded")
        self.assertFalse(row["error"])
        self.assertIn("<!--library_page", row["answer"])
        self.assertIn("PE 18.2", row["answer"])
        self.assertNotIn("## 估值", row["answer"])
        with get_conn() as conn:
            items = list_library(conn, self.alice_id, bot_id)["items"]
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["source"], "bot")
            preview = library_preview(conn, self.alice_id, bot_id, int(items[0]["id"]))
        self.assertIn("资金面待补", preview["preview"]["text"])


if __name__ == "__main__":
    unittest.main()
