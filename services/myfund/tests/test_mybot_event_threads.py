"""Threaded recovery must wake SSE on its owning loop, not touch futures cross-thread."""
import asyncio
import time
import threading
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from starlette.requests import Request

from app.mybot_events import UserEventHub, iter_user_sse, reset_user_event_hub


class EventThreadTests(unittest.IsolatedAsyncioTestCase):
    async def test_expert_success_delivery_and_badcase_work_stay_off_loop(self):
        from app import mybot
        loop_thread = threading.get_ident()
        seen = []
        def finish(_rid, **kwargs):
            seen.append((threading.get_ident(), kwargs))
            time.sleep(.05)
        with patch.object(mybot, "_expert_visible_answer", return_value="合成分析正文"), \
                patch.object(mybot, "_finish_run", side_effect=finish):
            pending = asyncio.create_task(mybot._finish_from_expert_async(7, {"status": "partial"}))
            ticks = 0
            while not pending.done():
                ticks += 1
                await asyncio.sleep(.003)
            await pending
        self.assertGreaterEqual(ticks, 5)
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0][0], loop_thread)
        self.assertEqual(seen[0][1]["status"], "partial")
        self.assertIn("_loop_callbacks", seen[0][1])

    async def test_user_event_headers_backfill_database_off_loop(self):
        from app.mybot import stream_user_events
        reset_user_event_hub()
        loop_thread = threading.get_ident()
        seen = []
        def backfill(_uid):
            seen.append(threading.get_ident())
            time.sleep(.05)
        request = Request({"type": "http", "headers": [], "query_string": b""})
        ticks = 0
        with patch("app.mybot_events.backfill_running_runs", side_effect=backfill):
            pending = asyncio.create_task(stream_user_events(request, {"id": 1}))
            while not pending.done():
                ticks += 1
                await asyncio.sleep(.003)
            response = await pending
        self.assertEqual(response.media_type, "text/event-stream")
        self.assertGreaterEqual(ticks, 5)
        self.assertEqual(len(seen), 1)
        self.assertNotIn(loop_thread, seen)

    async def test_real_asgi_health_responds_while_recovery_sql_is_blocked(self):
        from app.main import app
        from app.mybot_turn_worker import recover_and_drain
        entered, release = threading.Event(), threading.Event()
        def blocked_recovery():
            entered.set()
            if not release.wait(2):
                raise AssertionError("unreleased isolated SQL barrier")
        with patch("app.mybot_turn_worker._recover_work_turns", side_effect=blocked_recovery), patch("app.mybot_turn_worker.drain_queue", new_callable=AsyncMock):
            recovering = asyncio.create_task(recover_and_drain())
            try:
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.005)
                self.assertTrue(entered.is_set())
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://isolated.test") as client:
                    response = await asyncio.wait_for(client.get("/api/health"), timeout=.5)
                self.assertEqual(response.status_code, 200)
                self.assertIn("status", response.json())
                self.assertNotIn("<html", response.text)
                self.assertFalse(recovering.done())
            finally:
                release.set()
                await recovering

    async def test_background_publish_wakes_owner_loop_under_debug_checks(self):
        loop = asyncio.get_running_loop()
        loop.set_debug(True)
        hub = UserEventHub()
        waiter = asyncio.Event()
        hub.add_waiter(1, waiter)
        waiting = asyncio.create_task(waiter.wait())
        await asyncio.sleep(0)
        await asyncio.to_thread(hub.publish, 1, "run_finished", bot_id=2, run_id=3, status="partial")
        await asyncio.wait_for(waiting, timeout=1)
        self.assertEqual(hub.history(1)[0]["status"], "partial")
        hub.remove_waiter(1, waiter)
        self.assertEqual(hub.subscriber_count(1), 0)

    async def test_slow_subscription_backfill_does_not_block_loop(self):
        reset_user_event_hub()
        ticks = []
        async def tick():
            for _ in range(5):
                await asyncio.sleep(0.01)
                ticks.append(time.monotonic())
        def slow_backfill(_uid):
            time.sleep(0.1)
        stream = iter_user_sse(1)
        start = time.monotonic()
        with patch("app.mybot_events.backfill_running_runs", side_effect=slow_backfill):
            heartbeat = asyncio.create_task(tick())
            first = await anext(stream)
            await heartbeat
        await stream.aclose()
        self.assertIn('"ping"', first)
        self.assertLess(ticks[0] - start, 0.07)
