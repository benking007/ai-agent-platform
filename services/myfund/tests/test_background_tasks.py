# -*- coding: utf-8 -*-
"""进程内 fire-and-forget 协程必须可观测且能在停机时收敛。"""
from __future__ import annotations

import asyncio
import threading
import unittest
from unittest.mock import patch

from app.background_tasks import (
    BackgroundTaskRejected,
    active_background_task_count,
    drain_background_tasks,
    set_background_tasks_accepting,
    spawn_background_task,
)


class BackgroundTaskTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        set_background_tasks_accepting(True)

    async def asyncTearDown(self) -> None:
        await drain_background_tasks(timeout=1.0)
        set_background_tasks_accepting(True)

    async def test_completed_task_is_removed_from_registry(self) -> None:
        async def worker() -> int:
            await asyncio.sleep(0)
            return 7

        task = spawn_background_task(worker(), name="test-complete")
        self.assertEqual(await task, 7)
        await asyncio.sleep(0)
        self.assertEqual(active_background_task_count(), 0)

    async def test_drain_cancels_task_and_runs_finally(self) -> None:
        started = asyncio.Event()
        finalized = asyncio.Event()

        async def worker() -> None:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                finalized.set()

        spawn_background_task(worker(), name="test-drain")
        await started.wait()
        result = await drain_background_tasks(timeout=1.0)

        self.assertEqual(result, {"requested": 1, "completed": 1, "timed_out": 0})
        self.assertTrue(finalized.is_set())
        self.assertEqual(active_background_task_count(), 0)

    async def test_shutdown_rejects_and_closes_new_coroutine(self) -> None:
        async def worker() -> None:
            return None

        set_background_tasks_accepting(False)
        with self.assertRaises(BackgroundTaskRejected):
            spawn_background_task(worker(), name="test-rejected")
        self.assertEqual(active_background_task_count(), 0)

    async def test_automation_thread_receives_cooperative_cancel_signal(self) -> None:
        from app.automation_runner import run_automation_task_async

        worker_started = threading.Event()
        worker_stopped = threading.Event()

        def worker(_task_id, _trigger, _prompt, _user_id, cancel_event):
            worker_started.set()
            cancel_event.wait(2.0)
            worker_stopped.set()
            return {"skipped": True}

        with patch("app.automation_runner.run_automation_task", side_effect=worker):
            task = asyncio.create_task(run_automation_task_async(7, "manual"))
            started = await asyncio.to_thread(worker_started.wait, 1.0)
            self.assertTrue(started)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            stopped = await asyncio.to_thread(worker_stopped.wait, 1.0)
            self.assertTrue(stopped)


if __name__ == "__main__":
    unittest.main()
