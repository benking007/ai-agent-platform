# -*- coding: utf-8 -*-
"""可选组件启动/关闭必须故障隔离，健康接口必须暴露降级。"""
from __future__ import annotations

import asyncio
import unittest

from app.main import (
    _RUNTIME_COMPONENTS,
    _RUNTIME_COMPONENTS_LOCK,
    health,
    monitor_runtime_task,
    start_optional_components,
    stop_optional_components,
)


class RuntimeComponentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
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
