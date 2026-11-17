"""Exit-path contract of the shared run-lease supervisor."""
from __future__ import annotations

import asyncio
import unittest

from app.agent_lease import LeaseLost, claim_shielded, heartbeat_loop, supervise_run


class _Conflict(Exception):
    pass


class _Lease:
    run_id = 1
    label = "test-lease"
    interval_sec = 0.01
    renew_every_sec = 0.02

    def __init__(self, checks=None, *, failed_exc: BaseException | None = None):
        self.checks = list(checks or [])
        self.failed_exc = failed_exc
        self.calls: list = []

    def check(self, renew: bool) -> bool:
        self.calls.append(("check", renew))
        if not self.checks:
            return True
        result = self.checks.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    async def started(self):
        self.calls.append("started")

    async def interrupted(self):
        self.calls.append("interrupted")

    async def failed(self, exc):
        self.calls.append(("failed", type(exc).__name__))
        if self.failed_exc is not None:
            raise self.failed_exc

    async def closed(self):
        self.calls.append("closed")

    def is_conflict(self, exc):
        return isinstance(exc, _Conflict)

    def hooks(self):
        return [c for c in self.calls if not (isinstance(c, tuple) and c[0] == "check")]


class SuperviseRunTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_runs_started_then_closed(self):
        lease = _Lease()
        await supervise_run(lease, lambda: asyncio.sleep(0))
        self.assertEqual(lease.hooks(), ["started", "closed"])

    async def test_error_finalizes_failed_then_closed(self):
        lease = _Lease()

        async def body():
            raise RuntimeError("model down")

        with self.assertLogs("app.agent_lease", level="ERROR"):
            await supervise_run(lease, body)
        self.assertEqual(lease.hooks(), ["started", ("failed", "RuntimeError"), "closed"])

    async def test_conflict_is_swallowed_without_failing_the_run(self):
        lease = _Lease()

        async def body():
            raise _Conflict()

        await supervise_run(lease, body)
        self.assertEqual(lease.hooks(), ["started", "closed"])

    async def test_conflict_while_finalizing_failure_is_ignored(self):
        lease = _Lease(failed_exc=_Conflict())

        async def body():
            raise RuntimeError("boom")

        with self.assertLogs("app.agent_lease", level="ERROR"):
            await supervise_run(lease, body)
        self.assertEqual(lease.hooks()[-1], "closed")

    async def test_lost_lease_cancels_body_and_interrupts(self):
        lease = _Lease([True, False])
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.create_task(supervise_run(lease, lambda: asyncio.sleep(5)))
        self.assertEqual(lease.hooks(), ["started", "interrupted", "closed"])

    async def test_external_cancel_interrupts_and_reraises(self):
        lease = _Lease()
        task = asyncio.create_task(supervise_run(lease, lambda: asyncio.sleep(5)))
        await asyncio.sleep(0.005)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(lease.hooks(), ["started", "interrupted", "closed"])


class HeartbeatLoopTests(unittest.IsolatedAsyncioTestCase):
    async def _parent(self):
        return asyncio.create_task(asyncio.sleep(5))

    async def test_lease_lost_exception_cancels_parent(self):
        parent = await self._parent()
        lease = _Lease([LeaseLost()])
        await heartbeat_loop(lease.check, parent, interval_sec=0.01, renew_every_sec=1, label="x")
        await asyncio.gather(parent, return_exceptions=True)
        self.assertTrue(parent.cancelled())

    async def test_transient_errors_do_not_reset_renew_cadence(self):
        parent = await self._parent()
        lease = _Lease([True, RuntimeError("db blip"), True, False])
        with self.assertLogs("app.agent_lease", level="WARNING"):
            await heartbeat_loop(lease.check, parent, interval_sec=0.01, renew_every_sec=0.02, label="x")
        await asyncio.gather(parent, return_exceptions=True)
        renews = [c[1] for c in lease.calls]
        self.assertEqual(renews, [False, True, True, False])
        self.assertTrue(parent.cancelled())


class ClaimShieldedTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_waiter_hands_back_the_acquired_lease(self):
        released = []
        gate = asyncio.Event()
        loop = asyncio.get_running_loop()

        def claim():
            asyncio.run_coroutine_threadsafe(gate.wait(), loop).result(2)
            return "lease-7"

        async def release(lease):
            released.append(lease)

        task = asyncio.create_task(claim_shielded(claim, on_cancelled_claim=release))
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.sleep(0.01)
        gate.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(released, ["lease-7"])


if __name__ == "__main__":
    unittest.main()
