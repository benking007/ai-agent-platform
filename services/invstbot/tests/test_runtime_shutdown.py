"""Signal ownership and real SSE coroutine shutdown without sockets or DB I/O."""
from __future__ import annotations

import asyncio
import signal
import threading
import unittest
from unittest.mock import Mock, patch

import uvicorn

from app import runtime_shutdown as shutdown
from app.background_tasks import drain_background_tasks, set_background_tasks_accepting, spawn_background_task
from app.mybot_events import get_hub, iter_user_sse, reset_user_event_hub
from app import mybot_stream as stream


class RuntimeShutdownTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        shutdown.reset_shutdown_state()
        self.addCleanup(shutdown.reset_shutdown_state)
        reset_user_event_hub()

    async def test_shutdown_wakes_existing_and_new_waiters_and_is_idempotent(self):
        waiter = asyncio.Event()
        with shutdown.wake_on_shutdown(waiter):
            self.assertTrue(await asyncio.to_thread(shutdown.begin_shutdown, "test"))
            await asyncio.wait_for(waiter.wait(), .5)
            self.assertFalse(shutdown.begin_shutdown("again"))
        later = asyncio.Event()
        with shutdown.wake_on_shutdown(later):
            self.assertTrue(later.is_set())
        self.assertFalse(shutdown._WAITERS)

    async def test_chain_notifies_before_drain_and_keeps_uvicorn_signal_policy(self):
        server = uvicorn.Server(uvicorn.Config("unused:app"))
        handlers = {signal.SIGTERM: server.handle_exit, signal.SIGINT: server.handle_exit}
        original = dict(handlers)
        admitted = []
        with patch.object(signal, "getsignal", side_effect=handlers.get), patch.object(signal, "signal", side_effect=lambda sig, handler: handlers.__setitem__(sig, handler)):
            restore = shutdown.install_shutdown_signal_handlers(lambda: admitted.append("stopped"))
            installed = handlers[signal.SIGTERM]
            installed(signal.SIGTERM, None)
            self.assertTrue(server.should_exit)
            self.assertEqual(admitted, [])  # No callbacks/locks run in the signal frame.
            await asyncio.sleep(0)
            self.assertTrue(shutdown.is_shutting_down())
            self.assertEqual(admitted, ["stopped"])
            handlers[signal.SIGINT](signal.SIGINT, None)
            self.assertTrue(server.force_exit)
            await asyncio.sleep(0)
            self.assertEqual(admitted, ["stopped"])
            restore()
            self.assertEqual(handlers, original)

    async def test_does_not_override_default_ignored_or_other_signal_handlers(self):
        other = Mock()
        for previous in (signal.SIG_DFL, signal.SIG_IGN, other):
            with self.subTest(previous=previous), patch.object(signal, "getsignal", return_value=previous), patch.object(signal, "signal") as install:
                shutdown.install_shutdown_signal_handlers()()
                install.assert_not_called()

    async def test_restore_does_not_clobber_handler_installed_later(self):
        server = uvicorn.Server(uvicorn.Config("unused:app"))
        handlers = {signal.SIGTERM: server.handle_exit, signal.SIGINT: signal.SIG_IGN}
        with patch.object(signal, "getsignal", side_effect=handlers.get), patch.object(signal, "signal", side_effect=lambda sig, handler: handlers.__setitem__(sig, handler)):
            restore = shutdown.install_shutdown_signal_handlers()
            replacement = Mock()
            handlers[signal.SIGTERM] = replacement
            restore()
            self.assertIs(handlers[signal.SIGTERM], replacement)

    async def test_non_main_thread_does_not_install_handlers(self):
        fake_thread = Mock()
        with patch.object(threading, "current_thread", return_value=fake_thread), patch.object(signal, "signal") as install:
            shutdown.install_shutdown_signal_handlers()()
            install.assert_not_called()

    async def test_idle_user_stream_exits_without_waiting_for_180_second_ping(self):
        with patch("app.mybot_events.backfill_running_runs"):
            events = iter_user_sse(99, ping_sec=180)
            self.assertIn("ping", await anext(events))
            waiting = asyncio.create_task(anext(events))
            await asyncio.sleep(.01)
            shutdown.begin_shutdown("test-sigterm")
            with self.assertRaises(StopAsyncIteration):
                await asyncio.wait_for(waiting, .5)
            await events.aclose()
        self.assertFalse(shutdown._WAITERS)

    async def test_idle_run_stream_exits_without_marking_analysis_finished(self):
        meta = {"seq": 1, "kind": "meta", "execution": "local"}
        with patch.object(stream, "_load_public_stream_snapshot", return_value=([meta], False, [])), patch.object(stream, "_public_initial_stream_plan", return_value=(None, None)), patch.object(stream, "_persist") as write:
            events = stream.iter_run_sse(99)
            self.assertIn("meta", await anext(events))
            waiting = asyncio.create_task(anext(events))
            await asyncio.sleep(.01)
            shutdown.begin_shutdown("test-sigterm")
            with self.assertRaises(StopAsyncIteration):
                await asyncio.wait_for(waiting, .5)
            await events.aclose()
            write.assert_not_called()
        self.assertNotIn(99, stream._WAITERS)
        self.assertFalse(shutdown._WAITERS)

    async def test_draining_streams_do_not_start_database_reads(self):
        shutdown.begin_shutdown("already-stopping")
        with patch("app.mybot_events.backfill_running_runs") as backfill, patch.object(stream, "_load_public_stream_snapshot") as load:
            for events in (iter_user_sse(99), stream.iter_run_sse(99)):
                with self.assertRaises(StopAsyncIteration):
                    await anext(events)
            backfill.assert_not_called()
            load.assert_not_called()

    async def test_stream_cancellation_removes_shutdown_and_hub_waiters(self):
        with patch("app.mybot_events.backfill_running_runs"):
            events = iter_user_sse(99, ping_sec=180)
            await anext(events)
            waiting = asyncio.create_task(anext(events))
            await asyncio.sleep(.01)
            waiting.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await waiting
            await events.aclose()
        self.assertFalse(shutdown._WAITERS)

    async def test_background_drain_does_not_cancel_cleanup_twice(self):
        set_background_tasks_accepting(True)
        self.addCleanup(set_background_tasks_accepting, True)
        started, cleaning, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def worker():
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await finish.wait()
        task = spawn_background_task(worker(), name="shutdown-cleanup-test")
        await started.wait()
        task.cancel()
        await cleaning.wait()
        try:
            result = await drain_background_tasks(timeout=.01)
            self.assertEqual(result["timed_out"], 1)
            self.assertEqual(task.cancelling(), 1)
            self.assertFalse(task.done())
        finally:
            finish.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
