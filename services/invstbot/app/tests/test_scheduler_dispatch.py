# -*- coding: utf-8 -*-
"""调度扫描与长任务解耦。

2026-10-27 东京：task 125 跑了约 546s，``_tick`` 的 gather 不返回，
18:05 的 bot 唤醒拖到该任务结束再睡一拍，实际 18:10:02 才写入 mybot_run。
"""
from __future__ import annotations

import asyncio
import time
import unittest
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

from app.scheduler import (
    _tick,
    join_scheduler_dispatches,
    reset_scheduler_dispatch_for_tests,
    scheduler_loop,
)


@contextmanager
def _patched_scan(collect, run_task, wake):
    poll = AsyncMock(return_value=None)
    with (
        patch("app.automation_runner.sweep_dead_automation_runs", return_value=0),
        patch("app.build_service.expire_stale_builds", return_value=None),
        patch("app.automation_runner.collect_due_tasks", side_effect=collect),
        patch("app.workflow_signals.poll_watches", new=poll),
        patch("app.automation_runner.run_automation_task_async", new=run_task),
        patch("app.mybot_wake.wake_scheduled_bot", new=wake),
        # These synthetic scan rows model prompt tasks; saved workflow routing
        # is covered by the bot editor integration tests with real task rows.
        patch("app.scheduler._bot_task_uses_workflow", return_value=False),
    ):
        yield poll


class SchedulerDispatchDecoupleTests(unittest.TestCase):
    def tearDown(self) -> None:
        reset_scheduler_dispatch_for_tests()

    def test_slow_due_task_does_not_block_later_bot_wake(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        wakes: list[dict] = []
        scans = {"n": 0}

        async def slow(task_id, trigger, *_args, **_kwargs):
            self.assertEqual((task_id, trigger), (125, "schedule"))
            started.set()
            await release.wait()
            return {"status": "success", "user_id": 7}

        async def wake(**kwargs):
            self.assertTrue(started.is_set())
            self.assertFalse(release.is_set())
            wakes.append(kwargs)
            return {
                "skipped": False,
                "run_id": 1460,
                "status": "running",
                "user_id": 7,
            }

        def collect(now=None):
            scans["n"] += 1
            if scans["n"] == 1:
                return [{"id": 125, "user_id": 7}]
            if scans["n"] == 2:
                return [{"id": 146, "user_id": 7, "bot_id": 9}]
            return []

        async def scenario() -> None:
            with _patched_scan(collect, slow, wake):
                await _tick()
                await asyncio.wait_for(started.wait(), timeout=2)
                started_at = time.monotonic()
                await _tick()
                elapsed = time.monotonic() - started_at
                await asyncio.wait_for(asyncio.sleep(0), timeout=1)
                # 生产节拍至少 5s，这里要求下一拍扫描本身远短于一拍。
                from app import config

                interval = max(5, int(getattr(config, "SCHEDULER_INTERVAL_SEC", 30)))
                self.assertLess(elapsed, interval)
                self.assertEqual(wakes, [{"user_id": 7, "bot_id": 9, "task_id": 146}])
                release.set()
                await join_scheduler_dispatches()

        asyncio.run(scenario())

    def test_loop_scans_again_while_long_task_still_running(self) -> None:
        release = asyncio.Event()
        started = asyncio.Event()
        wakes: list[bool] = []
        scans = {"n": 0}
        real_sleep = asyncio.sleep

        async def slow(task_id, _trigger, *_args, **_kwargs):
            started.set()
            await release.wait()
            return {"status": "success", "user_id": 1}

        async def wake(**_kwargs):
            wakes.append(started.is_set() and not release.is_set())
            return {"skipped": False, "run_id": 1, "status": "running", "user_id": 1}

        def collect(now=None):
            scans["n"] += 1
            if scans["n"] == 1:
                return [{"id": 125, "user_id": 1}]
            if scans["n"] == 2:
                return [{"id": 146, "user_id": 1, "bot_id": 3}]
            return []

        async def fast_sleep(_interval):
            await real_sleep(0)
            if scans["n"] >= 2 and wakes:
                raise asyncio.CancelledError

        async def scenario() -> None:
            with (
                _patched_scan(collect, slow, wake),
                patch("app.scheduler.asyncio.sleep", new=fast_sleep),
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await scheduler_loop()
            self.assertEqual(wakes, [True])
            release.set()
            await join_scheduler_dispatches()

        asyncio.run(scenario())

    def test_same_slot_is_not_dispatched_twice_while_running(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        calls: list[int] = []

        async def slow(task_id, _trigger, *_args, **_kwargs):
            calls.append(int(task_id))
            started.set()
            await release.wait()
            return {"status": "success", "user_id": 1}

        def collect(now=None):
            return [{"id": 125, "user_id": 1}]

        async def scenario() -> None:
            with _patched_scan(collect, slow, AsyncMock()):
                await _tick()
                await asyncio.wait_for(started.wait(), timeout=2)
                await _tick()
                await real_yield()
                self.assertEqual(calls, [125])
                release.set()
                await join_scheduler_dispatches()

        async def real_yield() -> None:
            await asyncio.sleep(0.05)

        asyncio.run(scenario())

    def test_user_concurrency_still_limits_automation(self) -> None:
        entered = asyncio.Event()
        release = asyncio.Event()
        active = {"n": 0, "max": 0}
        finished: list[int] = []

        async def slow(task_id, _trigger, *_args, **_kwargs):
            active["n"] += 1
            active["max"] = max(active["max"], active["n"])
            entered.set()
            try:
                await release.wait()
            finally:
                active["n"] -= 1
                finished.append(int(task_id))
            return {"status": "success", "user_id": 4}

        def collect(now=None):
            return [{"id": 1, "user_id": 4}, {"id": 2, "user_id": 4}]

        async def scenario() -> None:
            with (
                _patched_scan(collect, slow, AsyncMock()),
                patch("app.scheduler.config.AUTOMATION_USER_CONCURRENCY", 1),
                patch("app.scheduler.config.AUTOMATION_TICK_CONCURRENCY", 4),
            ):
                tick = asyncio.create_task(_tick())
                await asyncio.wait_for(entered.wait(), timeout=2)
                await asyncio.wait_for(tick, timeout=1)
                await asyncio.sleep(0.05)
                self.assertEqual(active["max"], 1)
                self.assertEqual(finished, [])
                release.set()
                await join_scheduler_dispatches()
            self.assertEqual(sorted(finished), [1, 2])
            self.assertEqual(active["max"], 1)

        asyncio.run(scenario())

    def test_bot_wake_is_not_queued_behind_user_automation_slot(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()
        woke = asyncio.Event()

        async def slow(_task_id, _trigger, *_args, **_kwargs):
            started.set()
            await release.wait()
            return {"status": "success", "user_id": 4}

        async def wake(**_kwargs):
            woke.set()
            return {"skipped": False, "run_id": 9, "status": "running", "user_id": 4}

        def collect(now=None):
            if not started.is_set():
                return [{"id": 125, "user_id": 4}]
            return [{"id": 146, "user_id": 4, "bot_id": 8}]

        async def scenario() -> None:
            with (
                _patched_scan(collect, slow, wake),
                patch("app.scheduler.config.AUTOMATION_USER_CONCURRENCY", 1),
                patch("app.scheduler.config.AUTOMATION_TICK_CONCURRENCY", 1),
            ):
                await _tick()
                await asyncio.wait_for(started.wait(), timeout=2)
                await _tick()
                await asyncio.wait_for(woke.wait(), timeout=1)
                self.assertFalse(release.is_set())
                release.set()
                await join_scheduler_dispatches()

        asyncio.run(scenario())

    def test_breaker_skip_does_not_stick_the_slot(self) -> None:
        calls: list[int] = []
        state = {"open": True}

        async def run_task(task_id, _trigger, *_args, **_kwargs):
            calls.append(int(task_id))
            return {"status": "success", "user_id": 1}

        def collect(now=None):
            return [{"id": 125, "user_id": 1}]

        def breaker(_user_id=None):
            return state["open"]

        async def scenario() -> None:
            with (
                _patched_scan(collect, run_task, AsyncMock()),
                patch("app.scheduler.breaker_is_open", side_effect=breaker),
            ):
                await _tick()
                await join_scheduler_dispatches()
                self.assertEqual(calls, [])
                state["open"] = False
                await _tick()
                await join_scheduler_dispatches()
            self.assertEqual(calls, [125])

        asyncio.run(scenario())
