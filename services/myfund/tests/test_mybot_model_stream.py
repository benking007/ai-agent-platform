# -*- coding: utf-8 -*-
"""MyBot 模型目录与本地回合 SSE：不跟 MyFund is_default，步骤先于正文增量。"""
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
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.agent_types import AgentEvent, AgentResult
from app.mybot_turn_context import current_turn_controller
from app.db import get_conn, init_db
from app.main import app
from app.model_routing import _configured_model, resolve_model_route
from app.mybot_models import resolve_mybot_model, set_selected_mybot_key
from app.mybot_stream import AdaptState, adapt_agent_event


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
        except BaseException as exc:  # noqa: BLE001 - surface worker failures
            error.append(exc)

    thread = threading.Thread(target=go, name=name)
    thread.start()
    thread.join(20)
    if error:
        raise error[0]


def _events(body: str) -> list[dict]:
    found = []
    for block in body.split("\n\n"):
        data = []
        for line in block.splitlines():
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
        if not data:
            continue
        found.append(json.loads("\n".join(data)))
    return found


class AdaptTests(unittest.TestCase):
    def test_steps_interleave_and_final_dump_is_not_repeated(self):
        state = AdaptState()
        emitted: list[dict] = []
        script = [
            AgentEvent(kind="todo", text="[]", items=["查现价", "写短答"], label="计划"),
            AgentEvent(kind="thinking", text="先", metadata={"partial": True}),
            AgentEvent(kind="thinking", text="看价", metadata={"partial": True}),
            AgentEvent(kind="tool", text="600519", label="quote_a_realtime", status="completed"),
            AgentEvent(kind="todo_step", text="1/2", index=1, total=2),
            AgentEvent(kind="answer_delta", text="现价 ", metadata={"stream_id": "a"}),
            AgentEvent(kind="answer_delta", text="1680", metadata={"stream_id": "a"}),
            AgentEvent(kind="thinking", text="现价 1680"),
            AgentEvent(kind="answer", text="现价 1680"),
        ]
        for event in script:
            emitted.extend(adapt_agent_event(state, event))
        kinds = [(item.get("kind"), item.get("step"), item.get("text")) for item in emitted]
        self.assertEqual(kinds[0][0], "step")
        self.assertEqual(kinds[0][1], "plan")
        self.assertEqual(emitted[0]["items"], ["查现价", "写短答"])
        self.assertIn(("step", "think", "先"), kinds)
        self.assertIn(("step", "think", "看价"), kinds)
        self.assertIn(("step", "tool", "quote_a_realtime：600519"), kinds)
        self.assertIn(("step", "todo", "查现价"), kinds)
        self.assertEqual(
            [item["text"] for item in emitted if item["kind"] == "answer_delta"],
            ["现价 ", "1680"],
        )
        self.assertFalse(any(item.get("kind") == "answer" for item in emitted))
        self.assertNotIn(("step", "think", "现价 1680"), kinds)


class MybotModelIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.admin = _register(cls.client, "mybot_model_admin")
        cls.user = _register(cls.client, "mybot_model_user")
        with get_conn() as conn:
            conn.execute(
                "UPDATE user SET role = 'admin' WHERE username = ?",
                ("mybot_model_admin",),
            )

    def test_myfund_default_does_not_move_mybot(self):
        self.assertEqual(resolve_mybot_model(None).key, "mybot_flash")
        self.assertEqual(resolve_model_route("auto").key, "flash")
        with get_conn() as conn:
            conn.execute(
                "UPDATE model SET is_default = 0 "
                "WHERE catalog IS NULL OR catalog = '' OR catalog = 'myfund'"
            )
            conn.execute(
                "UPDATE model SET is_default = 1 WHERE `key` = ?",
                ("mybot_flash",),
            )
            conn.execute("UPDATE model SET is_default = 1 WHERE `key` = ?", ("pro",))
        try:
            self.assertEqual(resolve_model_route("auto").key, "pro")
            self.assertEqual(_configured_model("deepseek-v4-flash")["key"], "flash")
            self.assertEqual(resolve_mybot_model(None).key, "mybot_flash")
            self.assertEqual(set_selected_mybot_key("mybot_pro"), "mybot_pro")
            self.assertEqual(resolve_mybot_model("auto").key, "mybot_pro")
            self.assertEqual(resolve_model_route("auto").key, "pro")
            with patch(
                "app.model_routing.resolve_default_backend",
                side_effect=AssertionError("mybot must not read myfund default"),
            ):
                self.assertEqual(resolve_mybot_model(None).key, "mybot_pro")
        finally:
            set_selected_mybot_key("mybot_flash")
            with get_conn() as conn:
                conn.execute("UPDATE model SET is_default = 0")
                conn.execute("UPDATE model SET is_default = 1 WHERE `key` = ?", ("flash",))

    def test_admin_catalog_is_separate(self):
        denied = self.client.get("/api/admin/mybot-models", headers=self.user)
        self.assertEqual(denied.status_code, 403, denied.text)
        listing = self.client.get("/api/admin/mybot-models", headers=self.admin)
        self.assertEqual(listing.status_code, 200, listing.text)
        body = listing.json()
        keys = [item["key"] for item in body["items"]]
        self.assertIn("mybot_flash", keys)
        self.assertIn("mybot_pro", keys)
        self.assertEqual(body["catalog"], "mybot")
        myfund = self.client.get("/api/models", headers=self.admin)
        self.assertEqual(myfund.status_code, 200, myfund.text)
        myfund_keys = [item["key"] for item in myfund.json()["items"]]
        self.assertIn("flash", myfund_keys)
        self.assertNotIn("mybot_flash", myfund_keys)
        mybot_id = next(item["id"] for item in body["items"] if item["key"] == "mybot_flash")
        hidden = self.client.put(
            f"/api/models/{mybot_id}",
            headers=self.admin,
            json={"name": "不应走 MyFund 入口"},
        )
        self.assertEqual(hidden.status_code, 404, hidden.text)
        selected = self.client.put(
            "/api/admin/mybot-models/selection",
            headers=self.admin,
            json={"key": "mybot_pro"},
        )
        self.assertEqual(selected.status_code, 200, selected.text)
        self.assertEqual(selected.json()["selected_key"], "mybot_pro")
        self.assertEqual(resolve_model_route("auto").key, "flash")
        set_selected_mybot_key("mybot_flash")


class MybotStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.user = _register(cls.client, "mybot_stream_user")
        set_selected_mybot_key("mybot_flash")

    def test_local_stream_emits_steps_then_deltas(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.user,
            json={"name": "流式", "persona": "短答"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = created.json()["id"]

        async def fake_agent(*args, **kwargs):
            self.assertEqual(args[0], "mybot_flash")
            self.assertNotEqual(args[0], "auto")
            self.assertTrue(kwargs["context"]["_answer_streaming_enabled"])
            self.assertTrue(kwargs["context"]["_reasoning_streaming_enabled"])
            self.assertEqual(kwargs["context"]["_todo_plan_model"], "mybot_flash")
            on_event = kwargs["on_event"]
            self.assertTrue(callable(on_event))
            on_event(AgentEvent(kind="todo", text="[]", items=["查现价", "写短答"], label="计划"))
            on_event(AgentEvent(kind="thinking", text="先看", metadata={"partial": True}))
            on_event(AgentEvent(kind="tool", text="1680", label="quote_a_realtime", status="completed"))
            on_event(AgentEvent(kind="answer_delta", text="现价 ", metadata={"stream_id": "a"}))
            on_event(AgentEvent(kind="answer_delta", text="1680", metadata={"stream_id": "a"}))
            on_event(AgentEvent(kind="thinking", text="现价 1680"))
            on_event(AgentEvent(kind="answer", text="现价 1680"))
            controller = current_turn_controller()
            binding = controller.start_task("respond")
            controller.finish_task(binding, {"status": "completed"}, answer="现价 1680")
            return AgentResult(answer="现价 1680")

        with (
            patch("app.agent_runtime.run_agent", new=AsyncMock(side_effect=fake_agent)),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.user,
                json={"text": "600519 现在多少钱"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        run_id = sent.json()["run_id"]
        streamed = self.client.get(
            f"/api/mybots/{bot_id}/runs/{run_id}/stream",
            headers=self.user,
        )
        self.assertEqual(streamed.status_code, 200, streamed.text)
        self.assertIn("text/event-stream", streamed.headers["content-type"])
        events = _events(streamed.text)
        kinds = [item["kind"] for item in events]
        self.assertEqual(kinds[0], "meta")
        self.assertEqual(events[0]["execution"], "local")
        self.assertIn("step", kinds)
        self.assertLess(kinds.index("step"), kinds.index("answer_delta"))
        plan = next(item for item in events if item.get("step") == "plan")
        self.assertEqual(plan["items"], ["查现价", "写短答"])
        self.assertIn("tool", [item.get("step") for item in events])
        self.assertIn("think", [item.get("step") for item in events])
        deltas = "".join(item["text"] for item in events if item["kind"] == "answer_delta")
        self.assertEqual(deltas, "现价 1680")
        self.assertEqual(events[-1]["kind"], "done")
        self.assertEqual(events[-1]["status"], "succeeded")
        # WorkTurn plan frames carry their own cursor; the answer stream stays contiguous.
        answer_stream = [item for item in events if item["kind"] != "turn_plan"]
        self.assertTrue(all(item["seq"] == index for index, item in enumerate(answer_stream, 1)))
        listed = self.client.get(f"/api/mybots/{bot_id}/runs", headers=self.user)
        saved = listed.json()["runs"][-1]
        self.assertEqual(saved["answer"], "现价 1680")
        self.assertNotIn("events", saved)

    def test_expert_stream_stops_at_stage_not_report_tokens(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.user,
            json={"name": "专家", "persona": "研报"},
        )
        bot_id = created.json()["id"]
        expert = AsyncMock(
            return_value=SimpleNamespace(
                envelope={
                    "status": "succeeded",
                    "answer": {"text": "这是一份完整研报", "cards": []},
                }
            )
        )
        with (
            patch("app.mybot.create_expert_call", new=expert),
            patch("app.mybot.emit_progress_ack", new=AsyncMock(return_value=None)),
            patch("app.mybot.spawn_background_task", side_effect=_run_spawn),
            patch("app.mybot.execute_mybot_run", new=_routing_branch),
        ):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.user,
                json={"text": "帮我写一份深度研报"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        run_id = sent.json()["run_id"]
        streamed = self.client.get(
            f"/api/mybots/{bot_id}/runs/{run_id}/stream",
            headers=self.user,
        )
        self.assertEqual(streamed.status_code, 200, streamed.text)
        events = _events(streamed.text)
        self.assertTrue(events)
        self.assertEqual(events[0]["execution"], "expert")
        self.assertNotIn("answer_delta", [item["kind"] for item in events])
        self.assertEqual(events[-1]["kind"], "done")
        self.assertEqual(events[-1]["status"], "succeeded")
