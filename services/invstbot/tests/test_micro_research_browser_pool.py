import asyncio
import unittest
from unittest import mock

from app import micro_research_browser_pool as pool_module
from app import micro_research_validation as validation
from app.micro_research_browser_pool import (
    CIRCUIT_OPEN, POOL_EXHAUSTED, BrowserPool, BrowserPoolError, is_launch_failure, playwright_version_status,
    pool_failure,
)


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class AdmissionTests(unittest.TestCase):
    def test_bounded_concurrency_and_fifo_handoff(self):
        pool = BrowserPool(slots=2, queue_limit=10, wait_seconds=5)
        active = 0
        peak = 0
        order = []

        async def job(index):
            nonlocal active, peak
            async with pool.lease():
                active += 1
                peak = max(peak, active)
                order.append(index)
                await asyncio.sleep(0.01)
                active -= 1

        async def main():
            await asyncio.gather(*(job(i) for i in range(7)))

        asyncio.run(main())
        self.assertEqual(peak, 2)
        self.assertEqual(order, list(range(7)))
        snapshot = pool.snapshot()
        self.assertEqual(snapshot["in_use"], 0)
        self.assertEqual(snapshot["waiting"], 0)
        self.assertEqual(snapshot["leases"], 7)

    def test_queue_limit_rejects_immediately(self):
        pool = BrowserPool(slots=1, queue_limit=1, wait_seconds=5)

        async def main():
            release = asyncio.Event()

            async def holder():
                async with pool.lease():
                    await release.wait()

            first = asyncio.create_task(holder())
            await asyncio.sleep(0)
            second = asyncio.create_task(holder())
            await asyncio.sleep(0)
            with self.assertRaises(BrowserPoolError) as caught:
                async with pool.lease():
                    pass
            release.set()
            await asyncio.gather(first, second)
            return caught.exception.code

        self.assertEqual(asyncio.run(main()), POOL_EXHAUSTED)
        self.assertEqual(pool.counters["rejected_queue_full"], 1)
        self.assertEqual(pool.in_use, 0)

    def test_wait_timeout_does_not_leak_a_slot(self):
        pool = BrowserPool(slots=1, queue_limit=4, wait_seconds=0.02)

        async def main():
            release = asyncio.Event()

            async def holder():
                async with pool.lease():
                    await release.wait()

            task = asyncio.create_task(holder())
            await asyncio.sleep(0)
            with self.assertRaises(BrowserPoolError):
                async with pool.lease():
                    pass
            release.set()
            await task
            async with pool.lease():
                return pool.in_use

        self.assertEqual(asyncio.run(main()), 1)
        self.assertEqual(pool.in_use, 0)
        self.assertEqual(pool.counters["rejected_wait_timeout"], 1)

    def test_cancelled_waiter_releases_its_place(self):
        pool = BrowserPool(slots=1, queue_limit=4, wait_seconds=5)

        async def main():
            release = asyncio.Event()

            async def holder():
                async with pool.lease():
                    await release.wait()

            first = asyncio.create_task(holder())
            await asyncio.sleep(0)
            waiter = asyncio.create_task(holder())
            await asyncio.sleep(0)
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)
            release.set()
            await first

        asyncio.run(main())
        self.assertEqual(pool.in_use, 0)
        self.assertEqual(pool.snapshot()["waiting"], 0)

    def test_pool_is_usable_across_event_loops(self):
        pool = BrowserPool(slots=1, queue_limit=2, wait_seconds=1)

        async def twice():
            await asyncio.gather(*(self._lease(pool) for _ in range(2)))

        asyncio.run(twice())
        asyncio.run(twice())
        self.assertEqual(pool.counters["leases"], 4)

    @staticmethod
    async def _lease(pool):
        async with pool.lease():
            await asyncio.sleep(0)


class CircuitTests(unittest.TestCase):
    def test_only_runtime_failures_trip_the_circuit(self):
        clock = FakeClock()
        pool = BrowserPool(slots=1, failure_threshold=2, cooldown_seconds=30, clock=clock)
        page_fault = {"ok": False, "errors": ["browser_console_or_script_error", "browser_runner_timeout"]}
        launch = {"ok": False, "errors": ["browser_check_failed:BrowserLaunchError"]}
        for _ in range(5):
            pool.record(page_fault)
        self.assertEqual(pool.snapshot()["circuit"], "closed")
        pool.record(launch)
        pool.record({"ok": True})
        pool.record(launch)
        self.assertEqual(pool.snapshot()["circuit"], "closed")
        pool.record(launch)
        self.assertEqual(pool.snapshot()["circuit"], "open")

        async def attempt():
            async with pool.lease():
                pass

        with self.assertRaises(BrowserPoolError) as caught:
            asyncio.run(attempt())
        self.assertEqual(caught.exception.code, CIRCUIT_OPEN)
        clock.now += 31
        self.assertEqual(pool.snapshot()["circuit"], "half_open")
        asyncio.run(attempt())
        pool.record(launch)
        self.assertEqual(pool.snapshot()["circuit"], "open")
        clock.now += 31
        pool.record({"ok": True})
        self.assertEqual(pool.snapshot()["circuit"], "closed")
        self.assertEqual(pool.counters["circuit_opened"], 2)

    def test_launch_failure_classification(self):
        self.assertTrue(is_launch_failure({"ok": False, "errors": ["browser_runner_unavailable"]}))
        self.assertTrue(is_launch_failure({"ok": False, "errors": ["browser_runner_unavailable:install_playwright_and_chromium"]}))
        self.assertTrue(is_launch_failure({"ok": False, "errors": ["business_browser_unavailable:BrowserLaunchError"]}))
        self.assertFalse(is_launch_failure({"ok": False, "errors": ["browser_check_failed:TimeoutError"]}))
        self.assertFalse(is_launch_failure({"ok": True, "errors": ["browser_runner_unavailable"]}))
        self.assertEqual(pool_failure({"ok": True}, {"errors": [POOL_EXHAUSTED]}), POOL_EXHAUSTED)
        self.assertIsNone(pool_failure({"errors": ["browser_runner_timeout"]}, None))


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.pool = BrowserPool(slots=1, queue_limit=0, wait_seconds=1, failure_threshold=1, cooldown_seconds=60)
        patcher = mock.patch.object(pool_module, "POOL", self.pool)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_runner_goes_through_the_pool_and_reports_rejections(self):
        calls = []

        async def runner(payload, timeout, *, max_output_bytes):
            calls.append(payload["mode"])
            return {"ok": False, "errors": ["browser_runner_unavailable"]}

        with mock.patch.object(validation, "_spawn_browser_runner", runner):
            first = asyncio.run(validation.run_browser_check("<main></main>", mode="test"))
            second = asyncio.run(validation.run_browser_check("<main></main>", mode="test"))
        self.assertEqual(first["errors"], ["browser_runner_unavailable"])
        self.assertEqual(second, {"ok": False, "errors": [CIRCUIT_OPEN]})
        self.assertEqual(calls, ["test"])

    def test_launch_errors_are_marked_for_the_pool(self):
        async def broken_launch(**_kwargs):
            raise OSError("no sandbox")

        playwright = mock.Mock()
        playwright.chromium.launch = broken_launch
        with mock.patch.object(validation, "browser_ws_endpoint", return_value=""), \
                mock.patch.object(validation.os, "geteuid", return_value=1000):
            with self.assertRaises(validation.BrowserLaunchError) as caught:
                asyncio.run(validation.launch_micro_browser(playwright))
        self.assertEqual(str(caught.exception), "OSError")


class VersionPinTests(unittest.TestCase):
    def test_pin_matches_requirements(self):
        import pathlib
        requirements = (pathlib.Path(__file__).resolve().parents[1] / "requirements.txt").read_text()
        self.assertIn(f"playwright=={pool_module.PINNED_PLAYWRIGHT_VERSION}", requirements)

    def test_mismatch_is_reported(self):
        with mock.patch("importlib.metadata.version", return_value="1.40.0"):
            status = playwright_version_status()
        self.assertEqual(status["reason"], "playwright_version_mismatch")
        self.assertFalse(status["ok"])


class GenerationTreatsPoolErrorsAsInfrastructure(unittest.TestCase):
    def test_pool_codes_are_retryable_failures(self):
        from app.micro_research_state import classify_failure
        for code in (POOL_EXHAUSTED, CIRCUIT_OPEN):
            info = classify_failure(code)
            self.assertTrue(info.retryable)
            self.assertEqual(info.action, "retry")


if __name__ == "__main__":
    unittest.main()
