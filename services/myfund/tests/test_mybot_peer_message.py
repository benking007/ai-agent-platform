# -*- coding: utf-8 -*-
"""bot↔bot：同一来源运行只投一次，新的一轮仍再投。回复不改写已发，另追加来自。"""
from __future__ import annotations

import json
import unittest

from fastapi.testclient import TestClient

from app.db import get_conn, init_db
from app.main import app
from app.mybot_delivery import deliveries_for_run
from app.mybot_peer_message import (
    deliver_peer_message,
    dispatch_explicit_mentions,
    mentioned_bots,
    reply_peer_to_sender,
)
from app.mybot_peer_thread import load_peer_thread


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


class MentionParseTests(unittest.TestCase):
    def test_skips_email_and_prefers_longer_name(self):
        bots = [
            {"id": 2, "name": "研究助手"},
            {"id": 3, "name": "研究"},
        ]
        hits = mentioned_bots("邮箱 ops@example.com，请 @研究助手帮我", bots, source_id=1)
        self.assertEqual([item["id"] for item in hits], [2])


class PeerAppendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.headers = _register(cls.client, "peer_append_owner")

    def _bot(self, name: str, icon: dict | None = None) -> int:
        body = {"name": name, "persona": "短答"}
        if icon:
            body["icon"] = icon
        response = self.client.post("/api/mybots", headers=self.headers, json=body)
        self.assertEqual(response.status_code, 201, response.text)
        return int(response.json()["id"])

    def _run(self, bot_id: int, text: str) -> int:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT user_id FROM mybot WHERE id = ?",
                (int(bot_id),),
            ).fetchone()
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, origin) "
                "VALUES (?, ?, 'succeeded', ?, 'message')",
                (int(row["user_id"]), int(bot_id), text),
            )
            return int(cur.lastrowid)

    def test_reply_appends_from_tip_and_leaves_the_send_tip(self):
        sender = self._bot("宿主", {"shape": "circle", "color": "#3B82F6"})
        receiver = self._bot("研究助手", {"shape": "hexagon", "color": "#111418"})
        run_id = self._run(sender, "@研究助手 看一下茅台")
        sent = deliver_peer_message(
            user_id=self._user(sender),
            bot_id=sender,
            run_id=run_id,
            bot="研究助手",
            message="看一下茅台",
            spawn=False,
        )
        self.assertTrue(sent["ok"], sent)
        self.assertFalse(sent["duplicate"])
        call_id = sent["call_id"]
        before = deliveries_for_run(run_id, "succeeded")
        self.assertEqual([item["direction"] for item in before], ["to"])
        self.assertEqual(before[0]["agent"]["name"], "研究助手")
        self.assertEqual(before[0]["agent"]["bot"]["id"], receiver)
        self.assertEqual(before[0]["agent"]["bot"]["icon"]["shape"], "hexagon")

        with get_conn() as conn:
            peer = conn.execute(
                "SELECT id, origin, user_message, status FROM mybot_run "
                "WHERE peer_call_id = ? AND origin = 'peer'",
                (call_id,),
            ).fetchone()
        self.assertIsNotNone(peer)
        self.assertEqual(peer["user_message"], "看一下茅台")
        self.assertNotIn("来自「", peer["user_message"])

        self.assertTrue(reply_peer_to_sender(int(peer["id"]), "茅台看完了"))
        after = deliveries_for_run(run_id, "succeeded")
        self.assertEqual([item["direction"] for item in after], ["to"])
        self.assertEqual(after[0]["status"], before[0]["status"])
        self.assertEqual(after[0]["agent"]["name"], "研究助手")

        listed = self.client.get(f"/api/mybots/{sender}/runs", headers=self.headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        runs = listed.json()["runs"]
        original = next(item for item in runs if item["id"] == run_id)
        self.assertEqual([item["direction"] for item in original["deliveries"]], ["to"])
        self.assertEqual(original["delivery"]["direction"], "to")
        reply = next(item for item in runs if item["origin"] == "peer_reply")
        self.assertEqual(reply["user_message"], "")
        self.assertEqual(reply["answer"], "茅台看完了")
        self.assertEqual([item["direction"] for item in reply["deliveries"]], ["from"])
        self.assertEqual(reply["deliveries"][0]["agent"]["name"], "研究助手")
        self.assertNotEqual(reply["id"], run_id)

        receiver_listed = self.client.get(
            f"/api/mybots/{receiver}/runs",
            headers=self.headers,
        )
        inbound = receiver_listed.json()["runs"][-1]
        self.assertEqual(inbound["origin"], "peer")
        self.assertEqual(inbound["user_message"], "")
        self.assertEqual(peer["user_message"], "看一下茅台")
        self.assertEqual(inbound["peer"]["role"], "inbound")
        self.assertEqual(inbound["peer"]["agent"]["name"], "宿主")
        self.assertEqual(inbound["peer"]["call_id"], call_id)

        sender_thread = load_peer_thread(
            user_id=self._user(sender),
            bot_id=sender,
            call_id=call_id,
        )
        receiver_thread = load_peer_thread(
            user_id=self._user(receiver),
            bot_id=receiver,
            call_id=call_id,
        )
        self.assertIsNotNone(sender_thread)
        self.assertIsNotNone(receiver_thread)
        self.assertEqual(sender_thread["call_id"], receiver_thread["call_id"])
        self.assertEqual(sender_thread["agent"]["name"], "研究助手")
        self.assertEqual(receiver_thread["agent"]["name"], "宿主")
        self.assertEqual(sender_thread["messages"][0]["text"], "看一下茅台")
        self.assertIn("茅台看完了", sender_thread["messages"][1]["text"])

        again = deliver_peer_message(
            user_id=self._user(sender),
            bot_id=sender,
            run_id=run_id,
            bot="研究助手",
            message="再看一次",
            spawn=False,
        )
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["call_id"], call_id)
        with get_conn() as conn:
            peers = conn.execute(
                "SELECT id FROM mybot_run WHERE origin = 'peer' AND peer_call_id = ?",
                (call_id,),
            ).fetchall()
        self.assertEqual(len(peers), 1)

    def test_explicit_mention_sends_once(self):
        sender = self._bot("提及宿主")
        self._bot("连接器")
        run_id = self._run(sender, "请 @连接器 改一下授权")
        sent = dispatch_explicit_mentions(
            user_id=self._user(sender),
            bot_id=sender,
            run_id=run_id,
            text="请 @连接器 改一下授权",
            spawn=False,
        )
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0]["ok"], sent)
        self.assertEqual(sent[0]["bot_name"], "连接器")
        with get_conn() as conn:
            row = conn.execute(
                "SELECT user_message FROM mybot_run WHERE origin = 'peer' AND peer_bot_id = ?",
                (sender,),
            ).fetchone()
        self.assertEqual(row["user_message"], "请 改一下授权")

    def test_tool_receipt_does_not_open_a_second_receiver(self):
        sender = self._bot("牛马")
        self._bot("行情助手")
        run_id = self._run(sender, "@行情助手 查下恒生电子的行情给我")
        text = "@行情助手 查下恒生电子的行情给我"
        sent = dispatch_explicit_mentions(
            user_id=self._user(sender),
            bot_id=sender,
            run_id=run_id,
            text=text,
            spawn=False,
        )
        self.assertEqual(len(sent), 1)
        self.assertTrue(sent[0]["ok"], sent)
        again = deliver_peer_message(
            user_id=self._user(sender),
            source_bot_id=sender,
            source_run_id=run_id,
            target="行情助手",
            message="查下恒生电子的行情给我",
            enqueue=False,
        )
        payload = json.loads(again)
        self.assertTrue(payload["delivered"])
        self.assertTrue(payload["duplicate"])
        self.assertEqual(payload["call_id"], sent[0]["call_id"])
        with get_conn() as conn:
            peers = conn.execute(
                "SELECT user_message FROM mybot_run WHERE origin = 'peer' AND peer_bot_id = ?",
                (sender,),
            ).fetchall()
            tips = conn.execute(
                "SELECT expert_call_id FROM mybot_message_delivery "
                "WHERE message_id = ? AND direction = 'to'",
                (run_id,),
            ).fetchall()
        self.assertEqual(len(peers), 1)
        self.assertNotIn("来自「", peers[0]["user_message"])
        self.assertEqual(len(tips), 1)
        self.assertEqual(tips[0]["expert_call_id"], sent[0]["call_id"])

    def test_a_later_round_delivers_again_but_the_same_run_does_not(self):
        sender = self._bot("续聊宿主")
        self._bot("续聊助手")
        first_run = self._run(sender, "@续聊助手 第一轮")
        first = deliver_peer_message(
            user_id=self._user(sender),
            bot_id=sender,
            run_id=first_run,
            bot="续聊助手",
            message="第一轮",
            spawn=False,
        )
        self.assertTrue(first["ok"], first)
        self.assertFalse(first["duplicate"])
        second_run = self._run(sender, "@续聊助手 第二轮")
        second = deliver_peer_message(
            user_id=self._user(sender),
            bot_id=sender,
            run_id=second_run,
            bot="续聊助手",
            message="第二轮",
            spawn=False,
        )
        self.assertTrue(second["ok"], second)
        self.assertFalse(second["duplicate"])
        self.assertNotEqual(second["call_id"], first["call_id"])
        again = deliver_peer_message(
            user_id=self._user(sender),
            bot_id=sender,
            run_id=second_run,
            bot="续聊助手",
            message="第二轮再说一次",
            spawn=False,
        )
        self.assertTrue(again["duplicate"])
        self.assertEqual(again["call_id"], second["call_id"])
        with get_conn() as conn:
            peers = conn.execute(
                "SELECT user_message FROM mybot_run WHERE origin = 'peer' AND peer_bot_id = ?",
                (sender,),
            ).fetchall()
            tips = conn.execute(
                "SELECT message_id, expert_call_id FROM mybot_message_delivery "
                "WHERE direction = 'to' AND message_id IN (?, ?)",
                (first_run, second_run),
            ).fetchall()
        self.assertEqual(sorted(row["user_message"] for row in peers), ["第一轮", "第二轮"])
        self.assertEqual(len(tips), 2)
        self.assertEqual(
            {row["expert_call_id"] for row in tips},
            {first["call_id"], second["call_id"]},
        )

    def _user(self, bot_id: int) -> int:
        with get_conn() as conn:
            return int(
                conn.execute(
                    "SELECT user_id FROM mybot WHERE id = ?",
                    (int(bot_id),),
                ).fetchone()["user_id"]
            )
