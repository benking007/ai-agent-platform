# -*- coding: utf-8 -*-
"""P4：pill 对话流只读 API。失败不伪造 from，不跳工作台。"""
from __future__ import annotations

import json
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.expert import create_expert_call
from app.main import app
from app.mybot_delivery import (
    AGENT_KIND_PEER_BOT,
    STATUS_FAILED,
    STATUS_IN_PROGRESS,
    peer_bot_open_url,
    record_message_delivery,
)
from app.mybot_peer_thread import FAILED_THREAD_TEXT, build_peer_thread, load_peer_thread
from app.tests import set_points_balance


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


class PeerThreadBuildTests(unittest.TestCase):
    def test_order_is_brief_progress_reply_then_complete(self):
        report = "# 茅台深度\n\n结论先行，估值中性。\n\n## 估值\n\n" + ("数字 " * 40)
        thread = build_peer_thread(
            call_id="exp_order",
            bot_id=3,
            run_id=9,
            session_id="mybot:3:9",
            call_status="succeeded",
            run_status="succeeded",
            request_json={"input_text": "## 需求背景\n看茅台", "user_text": "原话"},
            answer_json=None,
            progress_json={
                "dispatch": {"text": "分析任务已发给麦复AI专家。", "fallback": 1},
                "complete": {"text": "麦复AI专家已经完成。", "fallback": 1},
            },
            run_answer=report,
            to_status="in_progress",
            has_from=True,
            agent={"id": 1, "kind": "myfund_expert", "name": "麦复AI专家", "icon": "", "open_url": "https://myfund.work/"},
        )
        self.assertFalse(thread["continuable"])
        self.assertTrue(thread["readonly"])
        self.assertEqual(thread["status"], "succeeded")
        kinds = [item["kind"] for item in thread["messages"]]
        self.assertEqual(kinds, ["brief", "progress", "reply", "progress"])
        self.assertEqual(thread["messages"][0]["text"], "## 需求背景\n看茅台")
        self.assertEqual(thread["messages"][0]["brief_source"], "input_text")
        reply = thread["messages"][2]
        self.assertEqual(reply["role"], "agent")
        self.assertEqual(reply["text"], "")
        self.assertNotIn("数字 数字", reply["summary"])
        # 旧 reader 用 request 里的 user_text 当标题（#158），不取正文 H1。
        self.assertEqual(reply["reader"]["title"], "原话")
        self.assertIn("数字 数字", reply["reader"]["markdown"])
        self.assertEqual(thread["messages"][3]["phase"], "complete")

    def test_readout_replaces_the_complete_progress_line(self):
        thread = build_peer_thread(
            call_id="exp_readout",
            bot_id=3,
            run_id=9,
            session_id="mybot:3:9",
            call_status="succeeded",
            run_status="succeeded",
            request_json={"input_text": "简报"},
            progress_json={
                "dispatch": {"text": "已发给麦复AI专家。", "fallback": 0},
                "complete": {
                    "text": "我看完了，估值中性，你可以接着问分红。",
                    "fallback": 0,
                    "kind": "readout",
                },
            },
            run_answer="短结论：中性。",
            has_from=True,
            agent={"id": 1, "kind": "myfund_expert", "name": "麦复AI专家", "icon": "", "open_url": ""},
        )
        self.assertEqual(
            [item["kind"] for item in thread["messages"]],
            ["brief", "progress", "reply", "readout"],
        )
        readout = thread["messages"][3]
        self.assertEqual(readout["role"], "bot")
        self.assertEqual(readout["id"], "readout")
        self.assertNotIn("phase", readout)
        self.assertIn("分红", readout["text"])
        self.assertEqual(thread["messages"][2]["text"], "短结论：中性。")

    def test_failed_thread_has_no_agent_message(self):
        thread = build_peer_thread(
            call_id="exp_fail",
            bot_id=1,
            run_id=2,
            session_id="mybot:1:2",
            call_status="failed",
            run_status="failed",
            request_json={"exec_text": "交给专家的原话"},
            answer_json={"text": "不该出现的回包"},
            progress_json={"dispatch": {"text": "已发出。", "fallback": 1}},
            run_answer="boom: 不该出现",
            to_status=STATUS_FAILED,
            has_from=True,
            agent={"id": 1, "kind": "myfund_expert", "name": "麦复AI专家", "icon": "", "open_url": ""},
        )
        self.assertEqual(thread["status"], "failed")
        self.assertEqual(thread["messages"][0]["brief_source"], "exec_text")
        roles = [item["role"] for item in thread["messages"]]
        self.assertNotIn("agent", roles)
        self.assertEqual(thread["messages"][-1]["text"], FAILED_THREAD_TEXT)
        blob = json.dumps(thread["messages"], ensure_ascii=False)
        self.assertNotIn("不该出现", blob)

    def test_in_progress_stops_before_reply(self):
        thread = build_peer_thread(
            call_id="exp_run",
            bot_id=1,
            run_id=2,
            session_id="mybot:1:2",
            call_status="running",
            run_status="running",
            request_json={"input_text": "简报"},
            answer_json={"text": "半成品"},
            progress_json={"dispatch": {"text": "正在交给专家。", "fallback": 0}},
            to_status=STATUS_IN_PROGRESS,
            has_from=False,
            agent={"name": "麦复AI专家"},
        )
        self.assertEqual(thread["status"], "in_progress")
        self.assertEqual([item["kind"] for item in thread["messages"]], ["brief", "progress"])
        self.assertTrue(thread["continuable"] is False)


class PeerThreadApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "peer_thread_alice")
        cls.bob = _register(cls.client, "peer_thread_bob")

    def _create_bot(self, headers: dict, name: str, **extra) -> int:
        created = self.client.post(
            "/api/mybots",
            headers=headers,
            json={"name": name, "persona": "测试", **extra},
        )
        self.assertEqual(created.status_code, 201, created.text)
        return int(created.json()["id"])

    def _seed_run(self, bot_id: int, *, status: str, answer: str = "", error: str = "", progress=None) -> int:
        user_id = _user_id(bot_id)
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, answer, error, progress_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    user_id,
                    bot_id,
                    status,
                    "帮我写一份茅台深度研报",
                    answer,
                    error,
                    json.dumps(progress, ensure_ascii=False) if progress else None,
                ),
            )
            return int(cur.lastrowid)

    def _seed_call(
        self,
        *,
        bot_id: int,
        run_id: int,
        call_id: str,
        status: str,
        request: dict,
        answer=None,
    ) -> None:
        user_id = _user_id(bot_id)
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO expert_call "
                "(id, user_id, bot_id, session_id, idempotency_key, request_hash, status, "
                "request_json, answer_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    call_id,
                    user_id,
                    bot_id,
                    f"mybot:{bot_id}:{run_id}",
                    f"mybot:{bot_id}:{run_id}",
                    "hash",
                    status,
                    json.dumps(request, ensure_ascii=False),
                    json.dumps(answer, ensure_ascii=False) if answer is not None else None,
                ),
            )

    def test_owner_reads_thread_other_user_and_bot_are_404(self):
        bot_id = self._create_bot(self.alice, "对话流宿主")
        other = self._create_bot(self.alice, "另一只")
        run_id = self._seed_run(
            bot_id,
            status="succeeded",
            answer="短结论：中性。",
            progress={
                "dispatch": {"text": "已发给麦复AI专家。", "fallback": 1},
                "complete": {"text": "已经完成。", "fallback": 1},
            },
        )
        call_id = "exp_peer_thread_ok"
        self._seed_call(
            bot_id=bot_id,
            run_id=run_id,
            call_id=call_id,
            status="succeeded",
            request={
                "user_text": "原话",
                "exec_text": "原话",
                "input_text": "## 需求背景\n写茅台简报",
            },
            answer={"text": "短结论：中性。", "cards": []},
        )
        record_message_delivery(
            message_id=run_id,
            direction="to",
            expert_call_id=call_id,
            status=STATUS_IN_PROGRESS,
        )
        record_message_delivery(
            message_id=run_id,
            direction="from",
            expert_call_id=call_id,
            status="received",
        )
        got = self.client.get(
            f"/api/mybots/{bot_id}/deliveries/{call_id}/thread",
            headers=self.alice,
        )
        self.assertEqual(got.status_code, 200, got.text)
        body = got.json()
        self.assertEqual(body["call_id"], call_id)
        self.assertFalse(body["continuable"])
        self.assertEqual([item["kind"] for item in body["messages"]], ["brief", "progress", "reply", "progress"])
        self.assertEqual(body["messages"][2]["text"], "短结论：中性。")
        self.assertEqual(body["agent"]["name"], "麦复AI专家")
        self.assertTrue(str(body["agent"]["open_url"]).startswith("https://myfund.work/"))
        denied = self.client.get(
            f"/api/mybots/{bot_id}/deliveries/{call_id}/thread",
            headers=self.bob,
        )
        self.assertEqual(denied.status_code, 404, denied.text)
        wrong_bot = self.client.get(
            f"/api/mybots/{other}/deliveries/{call_id}/thread",
            headers=self.alice,
        )
        self.assertEqual(wrong_bot.status_code, 404, wrong_bot.text)
        junk = self.client.get(
            f"/api/mybots/{bot_id}/deliveries/nope!id/thread",
            headers=self.alice,
        )
        self.assertEqual(junk.status_code, 404, junk.text)

    def test_failed_delivery_omits_from_and_error_body(self):
        bot_id = self._create_bot(self.alice, "失败对话")
        run_id = self._seed_run(
            bot_id,
            status="failed",
            error="expert_internal: boom",
            progress={"dispatch": {"text": "已尝试投递。", "fallback": 1}},
        )
        call_id = "exp_peer_thread_fail"
        self._seed_call(
            bot_id=bot_id,
            run_id=run_id,
            call_id=call_id,
            status="failed",
            request={"input_text": "失败前的简报"},
            answer={"text": "伪造回包"},
        )
        record_message_delivery(
            message_id=run_id,
            direction="to",
            expert_call_id=call_id,
            status=STATUS_FAILED,
        )
        got = self.client.get(
            f"/api/mybots/{bot_id}/deliveries/{call_id}/thread",
            headers=self.alice,
        )
        self.assertEqual(got.status_code, 200, got.text)
        body = got.json()
        self.assertEqual(body["status"], "failed")
        self.assertNotIn("agent", [item["role"] for item in body["messages"]])
        self.assertEqual(body["messages"][-1]["text"], "投递未完成")
        blob = json.dumps(body["messages"], ensure_ascii=False)
        self.assertNotIn("boom", blob)
        self.assertNotIn("伪造回包", blob)

    def test_peer_bot_keeps_catalog_name_icon_and_open_url(self):
        peer_id = self._create_bot(self.alice, "研究助手")
        host_id = self._create_bot(
            self.alice, "宿主", delivery_peer_bot_id=peer_id
        )
        run_id = self._seed_run(host_id, status="running")
        call_id = "exp_peer_thread_peer"
        self._seed_call(
            bot_id=host_id,
            run_id=run_id,
            call_id=call_id,
            status="running",
            request={"input_text": "请研究助手看一眼"},
        )
        self.assertTrue(
            record_message_delivery(
                message_id=run_id,
                direction="to",
                expert_call_id=call_id,
                status=STATUS_IN_PROGRESS,
            )
        )
        with get_conn() as conn:
            conn.execute(
                "UPDATE mybot_agent SET icon_url = ? WHERE ref_bot_id = ?",
                ("https://invstbot.com/icon-peer.svg", peer_id),
            )
        got = self.client.get(
            f"/api/mybots/{host_id}/deliveries/{call_id}/thread",
            headers=self.alice,
        )
        self.assertEqual(got.status_code, 200, got.text)
        agent = got.json()["agent"]
        self.assertEqual(agent["kind"], AGENT_KIND_PEER_BOT)
        self.assertEqual(agent["name"], "研究助手")
        self.assertEqual(agent["icon"], "https://invstbot.com/icon-peer.svg")
        self.assertEqual(agent["open_url"], peer_bot_open_url(peer_id))
        self.assertNotIn("expert_call_id", agent["open_url"])
        self.assertEqual(got.json()["messages"][0]["text"], "请研究助手看一眼")
        self.assertNotIn("agent", [item["role"] for item in got.json()["messages"]])
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id FROM mybot_agent WHERE ref_bot_id = ?",
                (peer_id,),
            ).fetchone()
            conn.execute(
                "UPDATE mybot_agent SET owner_user_id = ? WHERE id = ?",
                (_user_id(peer_id) + 1000, int(row["id"])),
            )
        hidden = load_peer_thread(
            user_id=_user_id(host_id), bot_id=host_id, call_id=call_id
        )
        self.assertIsNone(hidden)

    def test_legacy_request_falls_back_to_exec_text(self):
        bot_id = self._create_bot(self.alice, "旧简报")
        run_id = self._seed_run(bot_id, status="succeeded", answer="完成")
        call_id = "exp_peer_thread_legacy"
        self._seed_call(
            bot_id=bot_id,
            run_id=run_id,
            call_id=call_id,
            status="succeeded",
            request={"user_text": "用户原话", "exec_text": "改写后的任务", "brief_fallback": 1},
            answer={"text": "完成", "cards": []},
        )
        record_message_delivery(message_id=run_id, direction="to", expert_call_id=call_id)
        record_message_delivery(
            message_id=run_id, direction="from", expert_call_id=call_id, status="received"
        )
        got = self.client.get(
            f"/api/mybots/{bot_id}/deliveries/{call_id}/thread",
            headers=self.alice,
        )
        self.assertEqual(got.status_code, 200, got.text)
        brief = got.json()["messages"][0]
        self.assertEqual(brief["text"], "改写后的任务")
        self.assertEqual(brief["brief_source"], "exec_text")


class PeerThreadPersistTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    async def test_create_expert_call_stores_input_text_for_the_thread(self):
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("peer_thread_store", "unused"),
            )
            user_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
                "VALUES (?, ?, ?, 1, 1)",
                (user_id, "存储", "测"),
            )
            bot_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message) "
                "VALUES (?, ?, 'running', ?)",
                (user_id, bot_id, "原话"),
            )
            run_id = int(cur.lastrowid)
        set_points_balance(user_id, 10_000)
        brief = "## 需求背景\n无\n\n## 目标\n写一段\n\n## 需求内容\n原话\n\n## 实现指引\n禁止编造\n\n## 交付要求\n中文"
        with patch(
            "app.expert.run_agent",
            new=AsyncMock(return_value=AgentResult(answer="专家短回复")),
        ):
            await create_expert_call(
                user_id=user_id,
                bot_id=bot_id,
                idempotency_key=f"mybot:{bot_id}:{run_id}",
                input_kind="text",
                input_text=brief,
                session_id=f"mybot:{bot_id}:{run_id}",
                message_id=run_id,
                request_meta={"user_text": "原话", "brief_version": "v1", "brief_fallback": 0},
            )
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id, request_json FROM expert_call WHERE user_id = ? AND idempotency_key = ?",
                (user_id, f"mybot:{bot_id}:{run_id}"),
            ).fetchone()
        stored = json.loads(row["request_json"])
        self.assertEqual(stored["input_text"], brief)
        self.assertEqual(stored["user_text"], "原话")
        thread = load_peer_thread(user_id=user_id, bot_id=bot_id, call_id=str(row["id"]))
        self.assertIsNotNone(thread)
        self.assertEqual(thread["messages"][0]["text"], brief)
        self.assertEqual(thread["messages"][0]["role"], "bot")
        self.assertEqual(thread["status"], "succeeded")
        self.assertEqual(thread["messages"][-1]["text"], "专家短回复")
