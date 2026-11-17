import asyncio
import unittest

from app.llm import LLMError
from app.micro_research_recovery import NoProgressGuard, await_active, bounded_failure_evidence, retryable_model_error


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_persisted_stop_interrupts_pending_operation_and_closes_it(self):
        active = True
        started, closed = asyncio.Event(), asyncio.Event()

        async def operation():
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                closed.set()

        async def check():
            return active

        task = asyncio.create_task(await_active(operation(), check, poll_seconds=0.001))
        await started.wait()
        active = False
        with self.assertRaisesRegex(RuntimeError, "generation_stopped"):
            await task
        self.assertTrue(closed.is_set())

    async def test_stopped_before_start_retrieves_operation_without_detaching(self):
        started = False

        async def operation():
            nonlocal started
            started = True

        async def check():
            # The real check yields to a DB worker; an operation must not get
            # scheduled during that first check after the stop already won.
            await asyncio.sleep(0)
            return False

        with self.assertRaisesRegex(RuntimeError, "generation_stopped"):
            await await_active(operation(), check, poll_seconds=0.001)
        self.assertFalse(started)

    async def test_result_is_rechecked_after_operation_finishes(self):
        active = True

        async def operation():
            nonlocal active
            active = False
            return "must not be used"

        async def check():
            return active

        with self.assertRaisesRegex(RuntimeError, "generation_stopped"):
            await await_active(operation(), check)

    async def test_success_and_provider_failure_are_preserved(self):
        async def check():
            return True

        self.assertEqual(await await_active(asyncio.sleep(0, result=42), check), 42)

        async def failure():
            raise LLMError("private", status_code=502)

        with self.assertRaises(LLMError):
            await await_active(failure(), check)

    def test_retry_only_transient_provider_failures(self):
        for status in (408, 429, 500, 502, 503, 504):
            self.assertTrue(retryable_model_error(LLMError("private", status_code=status)))
        for error in (LLMError("private", status_code=401), LLMError("private", status_code=400),
                      LLMError("private"), ValueError("private"), TimeoutError()):
            self.assertFalse(retryable_model_error(error))

    def test_oversized_failed_evidence_is_bounded_but_never_marked_green(self):
        import json
        report = {"status": "failed", "requirements": {"original_request": "大" * 100_000},
                  "business_acceptance": {"status": "unverified", "unverified": [{"id": "fund", "reason": "unsupported"}],
                                          "errors": []}}
        result = bounded_failure_evidence(report)
        self.assertLess(len(json.dumps(result).encode()), 128 * 1024)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["business_acceptance"]["ok"])
        self.assertEqual(result["business_acceptance"]["unverified"][0]["id"], "fund")
        small = {"status": "failed"}
        self.assertIs(bounded_failure_evidence(small), small)

    def test_repeated_failure_warns_then_stops_but_a_changed_artifact_resets(self):
        guard = NoProgressGuard()
        for index in range(4):
            self.assertEqual(guard.observe(fingerprint="a", operation="test", failure=["missing"]),
                             None if index < 2 else "change_approach")
        self.assertIsNone(guard.observe(fingerprint="b", operation="test", failure=["missing"]))
        for _ in range(3):
            guard.observe(fingerprint="b", operation="test", failure=["missing"])
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            guard.observe(fingerprint="b", operation="test", failure=["missing"])


if __name__ == "__main__":
    unittest.main()
