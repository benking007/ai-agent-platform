# -*- coding: utf-8 -*-
"""专家派发要落成首页投资会话，同时保住 ExpertCall / pill / 解读。"""
from __future__ import annotations

import os


def setUpModule() -> None:
    """这些用例覆盖 Jev 回滚后的分流或专家接线。默认降级见 test_mybot_jev_demote.py。"""
    os.environ["MYBOT_JEV_DEMOTED"] = "0"


def tearDownModule() -> None:
    os.environ.pop("MYBOT_JEV_DEMOTED", None)


import asyncio
import json
import threading
import unittest
import uuid
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.agent_types import AgentResult
from app.db import get_conn, init_db
from app.expert import create_expert_call
from app.invest_session import (
    finish_dispatch_invest_session,
    is_formal_invest_session_id,
    release_unlinked_invest_session,
    resolve_dispatch_invest_session,
    session_messages,
)
from app.main import app
from app.mybot_dispatch import DispatchBrief
from app.mybot_progress import KIND_READOUT, PHASE_COMPLETE, PHASE_DISPATCH, ProgressNote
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
        except BaseException as exc:  # noqa: BLE001 - surface worker failures
            error.append(exc)

    thread = threading.Thread(target=go, name=name)
    thread.start()
    thread.join(20)
    if error:
        raise error[0]


def _progress(run_id: int) -> dict:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT progress_json FROM mybot_run WHERE id = ?",
            (int(run_id),),
        ).fetchone()
    raw = row["progress_json"] if row is not None else None
    if not raw:
        return {}
    return json.loads(raw)


def _session_rows(user_id: int, message: str) -> list:
    with get_conn() as conn:
        return conn.execute(
            "SELECT session_uuid, status, symbols, is_archived, name "
            "FROM chat_session WHERE user_id = ? AND message = ?",
            (int(user_id), message),
        ).fetchall()


class ExpertInvestSessionApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.headers, cls.user_id = _register(cls.client, f"invest_sess_{uuid.uuid4().hex[:8]}")
        set_points_balance(cls.user_id, 10_000)

    def _create_bot(self, name: str) -> int:
        created = self.client.post(
            "/api/mybots",
            headers=self.headers,
            json={"name": name, "persona": "写研报"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        return int(created.json()["id"])

    def test_deep_dispatch_creates_history_session_and_keeps_peer_thread(self):
        question = "帮我写一份茅台深度研报"
        report = "这是一份深度研报摘要。估值偏高，先别按专家原文复读。"
        readout = "我看过专家的结论了，先别追。"
        bot_id = self._create_bot("投资会话")
        seen: dict = {}

        async def fake_agent(*_args, **kwargs):
            seen["role"] = kwargs.get("role")
            seen["surface"] = (kwargs.get("context") or {}).get("surface")
            seen["prompt"] = _args[1] if len(_args) > 1 else kwargs.get("user_prompt")
            return AgentResult(answer=report)

        async def polish(*, phase, **_kwargs):
            if phase == PHASE_COMPLETE:
                return ProgressNote(
                    text=readout,
                    fallback=False,
                    phase=PHASE_COMPLETE,
                    agent_name="麦复AI专家",
                    kind=KIND_READOUT,
                )
            return ProgressNote(
                text="分析已经交给麦复AI专家。",
                fallback=False,
                phase=PHASE_DISPATCH,
                agent_name="麦复AI专家",
            )

        brief = DispatchBrief(
            text="## 需求内容\n写茅台研报\n\n## 交付要求\n中文。",
            fallback=False,
            user_text=question,
            exec_text=question,
            symbols=("600519.SH",),
        )
        light = AsyncMock(side_effect=AssertionError("expert path must stay on expert.run_agent"))
        with (
            patch.dict(
                "os.environ",
                {
                    "MYBOT_DECISION_ROUTING": "off",
                    "MYBOT_DECISION_CUTOVER": "off",
                },
            ),
            patch("app.mybot.compose_dispatch_brief", new=AsyncMock(return_value=brief)),
            patch("app.mybot_progress.compose_progress_note", new=polish),
            patch("app.expert.run_agent", new=AsyncMock(side_effect=fake_agent)),
            patch("app.agent_runtime.run_agent", new=light),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            patch("app.mybot.execute_mybot_run", new=_routing_branch),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.headers,
                json={"text": question},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        light.assert_not_called()
        self.assertEqual(seen["role"], "invest")
        self.assertEqual(seen["surface"], "expert")
        self.assertIn("需求内容", seen["prompt"])
        run_id = int(sent.json()["run_id"])

        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        run = listed.json()["runs"][-1]
        delivery = run["delivery"]
        self.assertTrue(str(delivery["call_id"]).startswith("exp_"))
        self.assertEqual(delivery["direction"], "from")
        query = parse_qs(urlparse(delivery["agent"]["open_url"]).query)
        session_id = query["session_id"][0]
        self.assertTrue(is_formal_invest_session_id(session_id))
        self.assertEqual(query["expert_call_id"], [delivery["call_id"]])
        self.assertNotIn("session", query)
        self.assertIn("深度研报摘要", run["answer"])
        self.assertNotIn(readout, run["answer"])

        progress = _progress(run_id)
        self.assertEqual(progress["complete"]["kind"], "readout")
        self.assertEqual(progress["complete"]["text"], readout)

        history = self.client.get("/api/chat/sessions", headers=self.headers)
        self.assertEqual(history.status_code, 200, history.text)
        item = next(row for row in history.json() if row["id"] == session_id)
        self.assertEqual(item["status"], "done")
        self.assertFalse(item["is_archived"])
        self.assertIn("茅台", item["title"])

        detail = self.client.get(
            f"/api/chat/sessions/{session_id}", headers=self.headers
        )
        self.assertEqual(detail.status_code, 200, detail.text)
        messages = detail.json()["messages"]
        self.assertEqual([row["role"] for row in messages], ["user", "assistant"])
        self.assertEqual(messages[0]["content"], question)
        self.assertEqual(messages[1]["content"], report)
        self.assertNotIn(readout, messages[1]["content"])

        with get_conn() as conn:
            stored = conn.execute(
                "SELECT session_id, idempotency_key FROM expert_call WHERE id = ?",
                (delivery["call_id"],),
            ).fetchone()
            chat = conn.execute(
                "SELECT symbols, status FROM chat_session "
                "WHERE session_uuid = ? AND user_id = ?",
                (session_id, self.user_id),
            ).fetchone()
        self.assertEqual(stored["session_id"], session_id)
        self.assertEqual(stored["idempotency_key"], f"mybot:{bot_id}:{run_id}")
        self.assertEqual(chat["status"], "done")
        self.assertEqual(chat["symbols"], "600519.SH")

        thread = self.client.get(
            f"/api/mybots/{bot_id}/deliveries/{delivery['call_id']}/thread",
            headers=self.headers,
        )
        self.assertEqual(thread.status_code, 200, thread.text)
        body = thread.json()
        self.assertEqual(body["call_id"], delivery["call_id"])
        self.assertEqual(body["session_id"], session_id)
        self.assertEqual(body["run_id"], run_id)
        self.assertFalse(body["continuable"])

        reused, minted = resolve_dispatch_invest_session(
            user_id=self.user_id,
            bot_id=bot_id,
            run_id=run_id,
            title=question,
            idempotency_key=f"mybot:{bot_id}:{run_id}",
        )
        self.assertEqual(reused, session_id)
        self.assertEqual(minted, "")
        self.assertEqual(
            [row["role"] for row in session_messages(session_id)],
            ["user", "assistant"],
        )

    def test_failed_expert_still_lists_the_question(self):
        question = "帮我写一份失败也要留档的深度研报"
        bot_id = self._create_bot("失败留档")
        brief = DispatchBrief(
            text="## 需求内容\n会失败",
            fallback=True,
            user_text=question,
            exec_text=question,
        )
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off", "MYBOT_DECISION_CUTOVER": "off"}),
            patch("app.mybot.compose_dispatch_brief", new=AsyncMock(return_value=brief)),
            patch("app.mybot_progress.compose_progress_note", new=AsyncMock(
                return_value=ProgressNote(
                    text="已经交给专家。",
                    fallback=True,
                    phase=PHASE_DISPATCH,
                    agent_name="麦复AI专家",
                )
            )),
            patch("app.expert.run_agent", new=AsyncMock(side_effect=RuntimeError("boom"))),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            patch("app.mybot.execute_mybot_run", new=_routing_branch),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.headers,
                json={"text": question},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        rows = _session_rows(self.user_id, question)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "failed")
        self.assertTrue(is_formal_invest_session_id(rows[0]["session_uuid"]))
        messages = session_messages(rows[0]["session_uuid"])
        self.assertEqual([item["role"] for item in messages], ["user"])
        listed = self.client.get("/api/chat/sessions", headers=self.headers)
        ids = {item["id"] for item in listed.json()}
        self.assertIn(rows[0]["session_uuid"], ids)

    def test_local_turn_and_raw_expert_api_do_not_open_a_history_session(self):
        local_text = "600519 现在多少钱"
        bot_id = self._create_bot("本地不问会话")
        with (
            patch.dict("os.environ", {"MYBOT_DECISION_ROUTING": "off", "MYBOT_DECISION_CUTOVER": "off"}),
            patch("app.agent_runtime.run_agent", new=AsyncMock(return_value=AgentResult(answer="600519 现价 10。"))),
            patch("app.mybot.create_expert_call", new=AsyncMock(side_effect=AssertionError("local"))),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            patch("app.mybot.execute_mybot_run", new=_routing_branch),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.headers,
                json={"text": local_text},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        self.assertEqual(_session_rows(self.user_id, local_text), [])

        api_text = "直接打专家接口的今天怎么走"
        with patch(
            "app.expert.run_agent",
            new=AsyncMock(return_value=AgentResult(answer="盘面平稳。")),
        ):
            response = self.client.post(
                "/api/v1/expert/calls",
                headers=self.headers,
                json={
                    "bot_id": bot_id,
                    "idempotency_key": f"raw-{uuid.uuid4().hex}",
                    "input": {"kind": "text", "text": api_text},
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(is_formal_invest_session_id(response.json().get("session_id")))
        self.assertEqual(_session_rows(self.user_id, api_text), [])


class ExpertInvestSessionUnitTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def _seed(self) -> tuple[int, int, int]:
        name = f"unit_{uuid.uuid4().hex[:8]}"
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                (name, "unused"),
            )
            user_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot (user_id, name, persona, enabled, expert_mounted) "
                "VALUES (?, ?, ?, 1, 1)",
                (user_id, "单元", "稳"),
            )
            bot_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message) "
                "VALUES (?, ?, 'running', ?)",
                (user_id, bot_id, "深度复盘"),
            )
            run_id = int(cur.lastrowid)
        set_points_balance(user_id, 10_000)
        return user_id, bot_id, run_id

    async def test_replay_reuses_the_same_session_without_duplicating_turns(self):
        user_id, bot_id, run_id = self._seed()
        key = f"mybot:{bot_id}:{run_id}"
        question = "深度复盘贵州茅台"
        report = "复盘正文。"
        session_id, minted = resolve_dispatch_invest_session(
            user_id=user_id,
            bot_id=bot_id,
            run_id=run_id,
            title=question,
            symbols=["600519.SH"],
            idempotency_key=key,
        )
        self.assertEqual(session_id, minted)
        self.assertTrue(is_formal_invest_session_id(session_id))
        with patch(
            "app.expert.run_agent",
            new=AsyncMock(return_value=AgentResult(answer=report)),
        ) as agent:
            first = await create_expert_call(
                user_id=user_id,
                bot_id=bot_id,
                idempotency_key=key,
                input_kind="text",
                input_text="简报正文",
                session_id=session_id,
                message_id=run_id,
            )
            finish_dispatch_invest_session(
                user_id=user_id,
                session_id=first.envelope["session_id"],
                user_text=question,
                answer=report,
                ok=True,
            )
            reused, minted_again = resolve_dispatch_invest_session(
                user_id=user_id,
                bot_id=bot_id,
                run_id=run_id,
                title=question,
                idempotency_key=key,
            )
            second = await create_expert_call(
                user_id=user_id,
                bot_id=bot_id,
                idempotency_key=key,
                input_kind="text",
                input_text="简报正文",
                session_id=reused,
                message_id=run_id,
            )
            finish_dispatch_invest_session(
                user_id=user_id,
                session_id=second.envelope["session_id"],
                user_text=question,
                answer=report,
                ok=True,
            )
        self.assertEqual(agent.await_count, 1)
        self.assertTrue(second.replayed)
        self.assertEqual(reused, session_id)
        self.assertEqual(minted_again, "")
        self.assertEqual(second.envelope["session_id"], session_id)
        self.assertEqual(
            [item["role"] for item in session_messages(session_id)],
            ["user", "assistant"],
        )
        self.assertEqual(session_messages(session_id)[1]["content"], report)

    def test_legacy_mybot_key_is_not_replaced_on_replay(self):
        user_id, bot_id, run_id = self._seed()
        key = f"mybot:{bot_id}:{run_id}"
        legacy = f"mybot:{bot_id}:{run_id}"
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO expert_call "
                "(id, user_id, bot_id, session_id, idempotency_key, request_hash, status) "
                "VALUES (?, ?, ?, ?, ?, ?, 'succeeded')",
                ("exp_legacy_1", user_id, bot_id, legacy, key, "abc"),
            )
        before = _session_rows(user_id, "旧行不新建")
        session_id, minted = resolve_dispatch_invest_session(
            user_id=user_id,
            bot_id=bot_id,
            run_id=run_id,
            title="旧行不新建",
            idempotency_key=key,
        )
        self.assertEqual(session_id, legacy)
        self.assertEqual(minted, "")
        self.assertEqual(_session_rows(user_id, "旧行不新建"), before)

    def test_unlinked_mint_is_removed_from_history(self):
        user_id, bot_id, run_id = self._seed()
        kept, minted_kept = resolve_dispatch_invest_session(
            user_id=user_id,
            bot_id=bot_id,
            run_id=run_id,
            title="留下的问题",
            idempotency_key=f"keep-{run_id}",
        )
        other, minted_other = resolve_dispatch_invest_session(
            user_id=user_id,
            bot_id=bot_id,
            run_id=run_id,
            title="丢掉的问题",
            idempotency_key=f"drop-{run_id}",
        )
        self.assertEqual(kept, minted_kept)
        self.assertEqual(other, minted_other)
        release_unlinked_invest_session(user_id=user_id, minted=other, kept=kept)
        with get_conn() as conn:
            gone = conn.execute(
                "SELECT id FROM chat_session WHERE session_uuid = ? AND user_id = ?",
                (other, user_id),
            ).fetchone()
            stayed = conn.execute(
                "SELECT id FROM chat_session WHERE session_uuid = ? AND user_id = ?",
                (kept, user_id),
            ).fetchone()
        self.assertIsNone(gone)
        self.assertIsNotNone(stayed)
        self.assertEqual(session_messages(other), [])
