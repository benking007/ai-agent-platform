# -*- coding: utf-8 -*-
"""用户级 mybot 订阅：按 user 扇出，事件挂在 mybot_run 而不是 schedule 行。"""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import patch

from app.db import get_conn, init_db
from app.main import app
from app.mybot import _finish_run
from app.mybot_turn_context import bind_turn_controller, reset_turn_controller
from app.mybot_turn_controller import TurnController
from app.mybot_turn_store import claim_turn
from app.mybot_events import (
    backfill_running_runs,
    get_hub,
    iter_user_sse,
    publish_run_finished,
    publish_run_started,
    reset_user_event_hub,
)
from app.mybot_wake import prepare_wake
from fastapi.testclient import TestClient


def _parse_sse(chunk: str) -> dict | None:
    data = []
    for line in chunk.splitlines():
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
    if not data:
        return None
    return json.loads("\n".join(data))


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


class UserEventHubTests(unittest.TestCase):
    def setUp(self):
        reset_user_event_hub()

    def test_fanout_is_per_user_and_fields_have_no_answer_body(self):
        started = publish_run_started(
            user_id=7,
            bot_id=4,
            run_id=90,
            source="schedule",
            created_at="2026-10-27 09:00:00",
        )
        again = publish_run_started(
            user_id=7,
            bot_id=4,
            run_id=90,
            source="schedule",
            created_at="2026-10-27 09:00:00",
        )
        self.assertEqual(started["seq"], again["seq"])
        self.assertEqual(started["kind"], "run_started")
        self.assertEqual(started["bot_id"], 4)
        self.assertEqual(started["run_id"], 90)
        self.assertEqual(started["source"], "schedule")
        self.assertEqual(started["status"], "running")
        self.assertNotIn("answer", started)
        self.assertNotIn("user_message", started)
        publish_run_started(
            user_id=8,
            bot_id=5,
            run_id=91,
            source="wake",
            created_at="2026-10-27 09:01:00",
        )
        self.assertEqual([item["run_id"] for item in get_hub().history(7)], [90])
        self.assertEqual([item["run_id"] for item in get_hub().history(8)], [91])

        finished = publish_run_finished(
            user_id=7, bot_id=4, run_id=90, status="succeeded"
        )
        self.assertEqual(finished["kind"], "run_finished")
        self.assertEqual(finished["status"], "succeeded")
        self.assertEqual(finished["bot_id"], 4)
        self.assertIsNone(
            publish_run_finished(user_id=7, bot_id=4, run_id=90, status="succeeded")
        )
        kinds = [item["kind"] for item in get_hub().history(7)]
        self.assertEqual(kinds, ["run_started", "run_finished"])

    def test_two_subscribers_see_the_event_and_another_user_does_not(self):
        async def watch(user_id: int, ready: asyncio.Event, found: list):
            async for chunk in iter_user_sse(user_id, 0, ping_sec=30):
                if chunk.startswith(":"):
                    continue
                event = _parse_sse(chunk)
                if not event:
                    continue
                if event.get("kind") == "ping":
                    ready.set()
                    continue
                found.append(event)
                return

        async def scenario():
            ready_a = asyncio.Event()
            ready_b = asyncio.Event()
            ready_c = asyncio.Event()
            found_a: list = []
            found_b: list = []
            found_c: list = []
            task_a = asyncio.create_task(watch(1, ready_a, found_a))
            task_b = asyncio.create_task(watch(1, ready_b, found_b))
            task_c = asyncio.create_task(watch(2, ready_c, found_c))
            await asyncio.wait_for(
                asyncio.gather(ready_a.wait(), ready_b.wait(), ready_c.wait()),
                timeout=2,
            )
            self.assertEqual(get_hub().subscriber_count(1), 2)
            publish_run_started(
                user_id=1,
                bot_id=11,
                run_id=110,
                source="wake",
                created_at="2026-10-27 09:02:00",
            )
            await asyncio.wait_for(task_a, timeout=2)
            await asyncio.wait_for(task_b, timeout=2)
            await asyncio.sleep(0.05)
            task_c.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task_c
            return found_a, found_b, found_c

        found_a, found_b, found_c = asyncio.run(scenario())
        self.assertEqual(found_a[0]["run_id"], 110)
        self.assertEqual(found_a[0]["bot_id"], 11)
        self.assertEqual(found_a[0]["source"], "wake")
        self.assertEqual(found_b[0]["seq"], found_a[0]["seq"])
        self.assertEqual(found_c, [])

    def test_fresh_connection_replays_inflight_only_and_resume_keeps_the_tail(self):
        publish_run_started(
            user_id=3, bot_id=1, run_id=1, source="message", created_at="t0"
        )
        publish_run_finished(user_id=3, bot_id=1, run_id=1, status="failed")
        publish_run_started(
            user_id=3, bot_id=2, run_id=2, source="schedule", created_at="t1"
        )

        async def take(after: int) -> list[dict]:
            found = []
            async for chunk in iter_user_sse(3, after, ping_sec=30):
                if chunk.startswith(":"):
                    continue
                event = _parse_sse(chunk)
                if not event or event.get("kind") == "ping":
                    return found
                found.append(event)
            return found

        fresh = asyncio.run(take(0))
        self.assertEqual([item["kind"] for item in fresh], ["run_started"])
        self.assertEqual(fresh[0]["run_id"], 2)
        self.assertEqual(fresh[0]["bot_id"], 2)

        resumed = asyncio.run(take(1))
        self.assertEqual(
            [(item["kind"], item["run_id"]) for item in resumed],
            [("run_finished", 1), ("run_started", 2)],
        )
        gap, cursor = get_hub().peek(3, 0)
        self.assertFalse(gap)
        self.assertEqual(cursor, 3)
        ahead, ahead_cursor = get_hub().peek(3, 50)
        self.assertTrue(ahead)
        self.assertEqual(ahead_cursor, 3)
        reset_batch, reset_cursor, reset_gap = get_hub().open_batch(3, 50)
        self.assertTrue(reset_gap)
        self.assertEqual(reset_cursor, 3)
        self.assertEqual([item["run_id"] for item in reset_batch], [2])

        async def ping_then_next(after: int) -> list[tuple]:
            agen = iter_user_sse(3, after, ping_sec=30)
            found = []
            async for chunk in agen:
                if chunk.startswith(":"):
                    continue
                event = _parse_sse(chunk)
                if not event:
                    continue
                found.append((event.get("kind"), event.get("seq"), event.get("run_id")))
                if event.get("kind") == "ping":
                    publish_run_finished(
                        user_id=3, bot_id=2, run_id=2, status="succeeded"
                    )
                elif event.get("kind") == "run_finished":
                    break
            await agen.aclose()
            return found

        followed = asyncio.run(ping_then_next(50))
        self.assertEqual(followed[0][0], "run_started")
        self.assertEqual(followed[0][2], 2)
        self.assertIn(("ping", 3, None), followed)
        self.assertEqual(followed[-1][0], "run_finished")

    def test_trimmed_ring_reports_a_gap_and_still_seeds_inflight(self):
        for index in range(1, 301):
            publish_run_started(
                user_id=9,
                bot_id=index,
                run_id=index,
                source="wake",
                created_at="t",
            )
        gap, cursor = get_hub().peek(9, 1)
        self.assertTrue(gap)
        self.assertEqual(cursor, 300)
        batch, latest, flagged = get_hub().open_batch(9, 1)
        self.assertTrue(flagged)
        self.assertEqual(latest, 300)
        self.assertIn(300, {int(item["run_id"]) for item in batch})
        self.assertTrue(all(item.get("kind") == "run_started" for item in batch))


class UserEventRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(app)
        cls.alice = _register(cls.client, "mybot_events_alice")

    def setUp(self):
        reset_user_event_hub()

    def _uid(self, bot_id: int) -> int:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT user_id FROM mybot WHERE id = ?",
                (int(bot_id),),
            ).fetchone()
        self.assertIsNotNone(row)
        return int(row["user_id"])

    def test_events_route_requires_bearer_and_is_sse(self):
        missing = self.client.get("/api/mybots/events")
        self.assertEqual(missing.status_code, 401, missing.text)

        with self.client.stream(
            "GET", "/api/mybots/events", headers=self.alice
        ) as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn("text/event-stream", response.headers.get("content-type", ""))
            self.assertEqual(response.headers.get("x-mybot-events-gap"), "0")
            kinds = []
            for line in response.iter_lines():
                if line.startswith("event:"):
                    kinds.append(line.split(":", 1)[1].strip())
                if "ping" in kinds:
                    break
            self.assertIn("ping", kinds)

    def test_message_and_wake_runs_emit_after_commit(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "订阅", "persona": "短答"},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = int(created.json()["id"])
        uid = self._uid(bot_id)

        def _drop_spawn(coro, *, name=None):
            close = getattr(coro, "close", None)
            if close:
                close()

        with patch("app.mybot.spawn_background_task", _drop_spawn):
            sent = self.client.post(
                f"/api/mybots/{bot_id}/messages",
                headers=self.alice,
                json={"text": "在吗"},
            )
        self.assertEqual(sent.status_code, 202, sent.text)
        message_run = int(sent.json()["run_id"])
        started = [
            item
            for item in get_hub().history(uid)
            if int(item["run_id"]) == message_run
        ]
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0]["kind"], "run_started")
        self.assertEqual(started[0]["bot_id"], bot_id)
        self.assertEqual(started[0]["source"], "message")
        self.assertNotIn("answer", started[0])

        lease = claim_turn(uid, bot_id, message_run)
        self.assertIsNotNone(lease)
        controller = TurnController.from_lease(uid, bot_id, message_run, lease)
        token = bind_turn_controller(controller, user_id=uid, bot_id=bot_id, run_id=message_run)
        try:
            binding = controller.start_task("respond")
            controller.finish_task(binding, {"status": "completed"}, answer="在")
            _finish_run(message_run, status="succeeded", answer="在")
        finally:
            reset_turn_controller(token)
        finished = [
            item
            for item in get_hub().history(uid)
            if int(item["run_id"]) == message_run and item["kind"] == "run_finished"
        ]
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["status"], "succeeded")
        self.assertEqual(finished[0]["bot_id"], bot_id)
        self.assertNotIn("title", finished[0])
        self.assertNotIn("answer", finished[0])
        self.assertNotIn("user_message", finished[0])
        _finish_run(message_run, status="succeeded", answer="在")
        self.assertEqual(
            len(
                [
                    item
                    for item in get_hub().history(uid)
                    if int(item["run_id"]) == message_run
                ]
            ),
            2,
        )

        prepared = prepare_wake(
            user_id=uid,
            bot_id=bot_id,
            text="喝水提醒",
            origin="wake",
        )
        self.assertFalse(prepared.get("skipped"))
        wake_run = int(prepared["run_id"])
        wake_events = [
            item for item in get_hub().history(uid) if int(item["run_id"]) == wake_run
        ]
        self.assertEqual(wake_events[0]["kind"], "run_started")
        self.assertEqual(wake_events[0]["source"], "wake")
        self.assertEqual(wake_events[0]["bot_id"], bot_id)
        _finish_run(wake_run, status="failed", error="停")
        wake_done = [
            item
            for item in get_hub().history(uid)
            if int(item["run_id"]) == wake_run and item["kind"] == "run_finished"
        ]
        self.assertEqual(wake_done[0]["status"], "failed")
        self.assertNotIn("answer", wake_done[0])
        self.assertNotIn("user_message", wake_done[0])

    def test_schedule_finish_carries_task_title_not_answer(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "定时", "persona": ""},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = int(created.json()["id"])
        uid = self._uid(bot_id)
        with get_conn() as conn:
            task = conn.execute(
                "INSERT INTO automation_task "
                "(user_id, bot_id, name, description, task_type, schedule_type, "
                "schedule_value, symbols, proposal, clarification) "
                "VALUES (?, ?, '早盘喝水', '', 'custom', 'daily', '09:00', '[]', '{}', '[]')",
                (uid, bot_id),
            )
            task_id = int(task.lastrowid)
            cur = conn.execute(
                "INSERT INTO mybot_run ("
                "user_id, bot_id, status, user_message, origin, schedule_task_id, answer"
                ") VALUES (?, ?, 'running', '提醒喝水，把整段说明留在库里', 'schedule', ?, '')",
                (uid, bot_id, task_id),
            )
            run_id = int(cur.lastrowid)
        _finish_run(
            run_id,
            status="succeeded",
            answer="起来喝水。这段回答不能出现在订阅事件里。",
        )
        finished = [
            item
            for item in get_hub().history(uid)
            if int(item["run_id"]) == run_id and item["kind"] == "run_finished"
        ]
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["title"], "早盘喝水")
        self.assertEqual(finished[0]["status"], "succeeded")
        self.assertNotIn("answer", finished[0])
        self.assertNotIn("user_message", finished[0])
        self.assertNotIn("summary", finished[0])

    def test_backfill_reads_running_rows_the_hub_has_not_seen(self):
        created = self.client.post(
            "/api/mybots",
            headers=self.alice,
            json={"name": "补拉", "persona": ""},
        )
        self.assertEqual(created.status_code, 201, created.text)
        bot_id = int(created.json()["id"])
        uid = self._uid(bot_id)
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO mybot_run (user_id, bot_id, status, user_message, origin) "
                "VALUES (?, ?, 'running', '到点喝水', 'schedule')",
                (uid, bot_id),
            )
            run_id = int(cur.lastrowid)
        self.assertEqual(get_hub().history(uid), [])
        backfill_running_runs(uid)
        seeded = get_hub().history(uid)
        self.assertEqual(len(seeded), 1)
        self.assertEqual(seeded[0]["kind"], "run_started")
        self.assertEqual(seeded[0]["run_id"], run_id)
        self.assertEqual(seeded[0]["bot_id"], bot_id)
        self.assertEqual(seeded[0]["source"], "schedule")
        backfill_running_runs(uid)
        self.assertEqual(len(get_hub().history(uid)), 1)


if __name__ == "__main__":
    unittest.main()
