# -*- coding: utf-8 -*-
"""可选组件启动/关闭必须故障隔离，健康接口必须暴露降级。"""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from app.main import (
    _RUNTIME_COMPONENTS,
    _RUNTIME_COMPONENTS_LOCK,
    health,
    lifespan,
    monitor_runtime_task,
    start_optional_components,
    stop_optional_components,
)


class RuntimeComponentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        from app import background_tasks, runtime_shutdown
        from app.jobs import chat_jobs_accepting, set_chat_jobs_accepting
        # Startup failure now performs real shutdown as well. Restore these
        # process-wide gates so this fixture cannot stop later test modules.
        self.addCleanup(background_tasks.set_background_tasks_accepting, background_tasks._ACCEPTING)
        self.addCleanup(set_chat_jobs_accepting, chat_jobs_accepting())
        self.addCleanup(runtime_shutdown.reset_shutdown_state)
        runtime_shutdown.reset_shutdown_state()
        with _RUNTIME_COMPONENTS_LOCK:
            _RUNTIME_COMPONENTS.clear()

    async def test_start_failure_does_not_skip_next_component(self) -> None:
        called: list[str] = []

        async def failed() -> bool:
            called.append("failed")
            raise RuntimeError("boom")

        async def ready() -> bool:
            called.append("ready")
            return True

        result = await start_optional_components(
            [("first", failed), ("second", ready)]
        )

        self.assertEqual(called, ["failed", "ready"])
        self.assertEqual(result, {"first": "degraded", "second": "ready"})
        payload = health()
        self.assertEqual(payload["status"], "degraded")
        self.assertEqual(payload["components"], result)

    async def test_lifespan_warms_mysql_pool_before_database_init(self) -> None:
        calls: list[str] = []

        def stop_after_init() -> None:
            calls.append("init")
            raise RuntimeError("stop after database init")

        with (
            patch("app.main.config.DB_ENGINE", "mysql"),
            patch(
                "app.main.config.validate_runtime_config",
                side_effect=lambda: calls.append("validate"),
            ),
            patch("app.main.warm_pool", side_effect=lambda _cfg: calls.append("warm")),
            patch("app.main.init_db", side_effect=stop_after_init),
        ):
            with self.assertRaisesRegex(RuntimeError, "stop after database init"):
                async with lifespan(None):
                    self.fail("lifespan should stop at the stubbed init_db")

        self.assertEqual(calls, ["validate", "warm", "init"])

    async def test_shutdown_failure_does_not_skip_next_component(self) -> None:
        called: list[str] = []

        async def failed() -> None:
            called.append("failed")
            raise RuntimeError("boom")

        async def stopped() -> None:
            called.append("stopped")

        await stop_optional_components(
            [("first", failed), ("second", stopped)]
        )

        self.assertEqual(called, ["failed", "stopped"])

    async def test_runtime_task_crash_is_visible_in_health(self) -> None:
        async def crashed() -> None:
            raise RuntimeError("scheduler boom")

        task = monitor_runtime_task(
            asyncio.create_task(crashed()),
            "scheduler",
        )
        with self.assertRaises(RuntimeError):
            await task
        await asyncio.sleep(0)

        payload = health()
        self.assertEqual(payload["status"], "degraded")
        self.assertEqual(payload["components"]["scheduler"], "degraded")


if __name__ == "__main__":
    unittest.main()
