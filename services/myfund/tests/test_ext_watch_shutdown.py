"""Bounded cooperative watch shutdown; fake blocked I/O always gets released."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

from myfund_legacy import ext_watch_engine as engine


def watch(index=1):
    return {"watch_id": f"watch-{index}", "install_id": "test-install", "symbol": "600570",
            "market": "A", "condition": {"type": "price_below", "value": 20},
            "condition_text": "price below 20", "notify": {"type": "qq"}}


class TickStopBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        self.connection = MagicMock()
        self.connection.execute.return_value.fetchone.return_value = (1,)
        @contextmanager
        def connection():
            yield self.connection
        self.db = patch.object(engine, "get_conn", side_effect=connection).start()
        self.due = patch.object(engine.store, "due_watches", return_value=[watch(1), watch(2)]).start()
        self.real_fetch_quotes = engine.fetch_quotes
        self.quotes = patch.object(engine, "fetch_quotes", return_value={("600570", "A"): {"price": 19}}).start()
        self.record = patch.object(engine.store, "record_check", return_value=(7, True)).start()
        self.send = patch.object(engine, "send_notification", return_value="ok").start()
        self.finish = patch.object(engine.store, "finish_notification").start()
        self.addCleanup(patch.stopall)

    def test_preexisting_stop_never_opens_database_or_feed(self):
        self.stop.set()
        self.assertEqual(engine.tick(stop=self.stop), 0)
        self.db.assert_not_called()
        self.quotes.assert_not_called()

    def test_stop_during_due_database_read_prevents_quote_request(self):
        def due(_now):
            self.stop.set()
            return [watch()]
        self.due.side_effect = due
        self.assertEqual(engine.tick(stop=self.stop), 0)
        self.quotes.assert_not_called()
        self.record.assert_not_called()
        self.connection.execute.assert_any_call("SELECT RELEASE_LOCK('myfund_ext_watch_tick')")

    def test_stop_during_lock_acquisition_only_releases_existing_lock(self):
        def execute(sql):
            if "GET_LOCK" in sql:
                self.stop.set()
            return MagicMock(fetchone=lambda: (1,))
        self.connection.execute.side_effect = execute
        self.assertEqual(engine.tick(stop=self.stop), 0)
        self.due.assert_not_called()
        self.connection.execute.assert_any_call("SELECT RELEASE_LOCK('myfund_ext_watch_tick')")

    def test_stop_during_quote_request_prevents_writes_and_notifications(self):
        def quotes(_keys, *, stop):
            stop.set()
            return {("600570", "A"): {"price": 19}}
        self.quotes.side_effect = quotes
        self.assertEqual(engine.tick(stop=self.stop), 0)
        self.record.assert_not_called()
        self.send.assert_not_called()

    def test_stop_after_committed_check_closes_reservation_without_sending(self):
        def record(*_args):
            self.stop.set()
            return 7, True
        self.record.side_effect = record
        self.assertEqual(engine.tick(stop=self.stop), 1)
        self.record.assert_called_once()
        self.send.assert_not_called()
        self.finish.assert_called_once_with("test-install", 7, "failed:shutdown")

    def test_stop_during_notification_keeps_its_receipt_but_starts_no_next_watch(self):
        def send(*_args, **_kwargs):
            self.stop.set()
            return "ok"
        self.send.side_effect = send
        self.assertEqual(engine.tick(stop=self.stop), 1)
        self.record.assert_called_once()
        self.finish.assert_called_once_with("test-install", 7, "ok")

    def test_no_stop_preserves_all_existing_watch_evaluations(self):
        self.assertEqual(engine.tick(datetime.now(engine.store.TZ)), 2)
        self.assertEqual(self.record.call_count, 2)
        self.assertEqual(self.send.call_count, 2)

    def test_feed_not_started_when_stop_arrives_while_loading_client(self):
        tech = MagicMock()
        def load():
            self.stop.set()
            return tech
        with patch.object(engine, "tech_module", side_effect=load):
            self.assertEqual(self.real_fetch_quotes([("600570", "A")], stop=self.stop), {})
        tech.fetch_json.assert_not_called()


class WatchEngineShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def wait_until(self, predicate):
        for _ in range(500):
            if predicate():
                return
            await asyncio.sleep(0.002)
        self.fail("fake watch worker did not reach its expected boundary")

    async def test_control_component_stops_engine_when_cancelled(self):
        with patch("app.background_tasks._ACCEPTING", True), \
             patch.dict("os.environ", {"MYFUND_EXT_WATCH_ENGINE": "on"}), \
             patch.object(engine, "tick") as tick, \
             patch.object(engine, "stop_engine", wraps=engine.stop_engine) as stop_engine:
            runner = asyncio.create_task(engine.run_engine())
            await asyncio.sleep(0)
            runner.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await runner
        stop_engine.assert_awaited_once()
        task = stop_engine.await_args.args[0]
        self.assertTrue(task._ext_watch_stop.is_set())
        self.assertTrue(task.done())
        tick.assert_not_called()

    async def test_started_engine_can_stop_before_coroutine_first_runs(self):
        with patch("app.background_tasks._ACCEPTING", True), \
             patch.dict("os.environ", {"MYFUND_EXT_WATCH_ENGINE": "off"}):
            self.assertIsNone(engine.start_engine())
            with patch.dict("os.environ", {"MYFUND_EXT_WATCH_ENGINE": "on"}), \
                 patch.object(engine, "tick") as tick:
                task = engine.start_engine()
                stop = task._ext_watch_stop
                await engine.stop_engine(task)
            self.assertTrue(stop.is_set())
            self.assertTrue(task.done())
            tick.assert_not_called()

    async def test_stop_sets_shared_event_before_cancelling_engine(self):
        stop = threading.Event()
        entered = asyncio.Event()
        observed = []
        async def engine_task():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                observed.append(stop.is_set())
        task = asyncio.create_task(engine_task())
        task._ext_watch_stop = stop
        await entered.wait()
        await engine.stop_engine(task)
        self.assertEqual(observed, [True])
        self.assertTrue(task.done())

    async def test_stop_engine_does_not_wait_for_cancellation_resistant_cleanup(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def resistant():
            entered.set()
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    pass
        task = asyncio.create_task(resistant())
        await entered.wait()
        try:
            with patch.object(engine, "STOP_TIMEOUT_SECONDS", 0.02):
                started = time.monotonic()
                await engine.stop_engine(task)
            self.assertLess(time.monotonic() - started, 0.2)
            self.assertFalse(task.done())
        finally:
            release.set()
            await task

    async def test_late_physical_worker_remains_referenced_until_released(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        stops = []
        def blocking_tick(*, stop):
            stops.append(stop)
            started.set()
            try:
                release.wait(timeout=3)
            finally:
                finished.set()
            return 0
        with patch.object(engine, "TICK_SECONDS", 0), \
             patch.object(engine, "WORKER_JOIN_TIMEOUT_SECONDS", 0.02), \
             patch.object(engine, "STOP_TIMEOUT_SECONDS", 0.06), \
             patch.object(engine, "tick", side_effect=blocking_tick):
            task = asyncio.create_task(engine.engine_loop())
            workers = []
            try:
                await self.wait_until(started.is_set)
                began = time.monotonic()
                await engine.stop_engine(task)
                self.assertLess(time.monotonic() - began, 0.2)
                self.assertTrue(stops[0].is_set())
                self.assertFalse(finished.is_set())
                with engine._WORKERS_LOCK:
                    workers = [worker for worker in engine._WORKERS if worker.stop is stops[0]]
                self.assertEqual(len(workers), 1)
                self.assertFalse(workers[0].finished.is_set())
                self.assertFalse(workers[0].task.done())
                # Event-loop shutdown may cancel the asyncio wrapper too. Its
                # cancelled state must not release a still-running thread.
                workers[0].task.cancel()
                await asyncio.sleep(0)
                self.assertTrue(workers[0].task.cancelled())
                self.assertFalse(workers[0].finished.is_set())
                with engine._WORKERS_LOCK:
                    self.assertIn(workers[0], engine._WORKERS)
            finally:
                release.set()
                await self.wait_until(finished.is_set)
                if workers:
                    await self.wait_until(lambda: workers[0].task.done())
                if not task.done():
                    task.cancel()
                    await asyncio.wait({task}, timeout=0.2)
            with engine._WORKERS_LOCK:
                self.assertNotIn(workers[0], engine._WORKERS)

    async def test_engine_finally_is_bounded_when_cancelled_directly(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        def blocked(*, stop):
            started.set()
            try:
                release.wait(timeout=3)
            finally:
                finished.set()
            return 0
        with patch.object(engine, "TICK_SECONDS", 0), \
             patch.object(engine, "WORKER_JOIN_TIMEOUT_SECONDS", 0.02), \
             patch.object(engine, "tick", side_effect=blocked):
            task = asyncio.create_task(engine.engine_loop())
            try:
                await self.wait_until(started.is_set)
                began = time.monotonic()
                task.cancel()
                done, _ = await asyncio.wait({task}, timeout=0.2)
                self.assertIn(task, done)
                self.assertLess(time.monotonic() - began, 0.2)
                self.assertFalse(finished.is_set())
            finally:
                release.set()
                await self.wait_until(finished.is_set)

    async def test_cooperative_tick_finishes_before_stop_returns(self):
        started, finished = threading.Event(), threading.Event()
        def cooperative(*, stop):
            started.set()
            stop.wait(timeout=1)
            finished.set()
            return 0
        with patch.object(engine, "TICK_SECONDS", 0), patch.object(engine, "tick", side_effect=cooperative):
            task = asyncio.create_task(engine.engine_loop())
            await self.wait_until(started.is_set)
            try:
                await engine.stop_engine(task)
                self.assertTrue(finished.is_set())
                self.assertTrue(task.done())
            finally:
                getattr(task, "_ext_watch_stop").set()
                await self.wait_until(finished.is_set)

    async def test_late_failure_is_reported_and_observed_after_engine_exits(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        def failing(*, stop):
            started.set()
            try:
                release.wait(timeout=3)
                raise ValueError("private error details")
            finally:
                finished.set()
        with patch.object(engine, "TICK_SECONDS", 0), \
             patch.object(engine, "WORKER_JOIN_TIMEOUT_SECONDS", 0.02), \
             patch.object(engine, "tick", side_effect=failing), \
             patch.object(engine, "_observe_worker", wraps=engine._observe_worker) as observed, \
             patch.object(engine.logger, "warning") as warning:
            task = asyncio.create_task(engine.engine_loop())
            try:
                await self.wait_until(started.is_set)
                await engine.stop_engine(task)
                self.assertFalse(finished.is_set())
            finally:
                release.set()
                await self.wait_until(finished.is_set)
                await self.wait_until(lambda: observed.call_count > 0)
            observed.assert_called_once()
            warning.assert_any_call("watch=engine result=error")
            self.assertNotIn("private error details", str(warning.call_args_list))


if __name__ == "__main__":
    unittest.main()
