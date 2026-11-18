import asyncio
import unittest

from app.llm import LLMError
from app.micro_research_recovery import (
    NoProgressGuard, ObligationLedger, acceptance_stall_key, await_active, bounded_failure_evidence,
    obligation_identity, product_failure_code, retryable_model_error,
)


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

    def test_repeated_failure_warns_then_stops_and_a_new_fingerprint_does_not_reset(self):
        guard = NoProgressGuard()
        for index in range(4):
            self.assertEqual(guard.observe(fingerprint="a" if index % 2 == 0 else "b", operation="test",
                                           failure=["missing"]),
                             None if index < 2 else "change_approach")
        self.assertIsNone(guard.observe(fingerprint="c", operation="test", failure=["other"]))
        for _ in range(3):
            guard.observe(fingerprint="d", operation="test", failure=["other"])
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            guard.observe(fingerprint="e", operation="test", failure=["other"])

    def _observe(self, guard, stall):
        return guard.observe(fingerprint=stall["identity"], operation="business_acceptance",
                             failure=stall["failure"], stop_at=stall["stop_at"])

    def test_concrete_error_identity_is_the_code_and_a_new_file_does_not_reset(self):
        first = obligation_identity(slot="policy", fingerprint="page-a", test_errors=["console_error"])
        edited = obligation_identity(slot="policy", fingerprint="page-b", visual_errors=["console_error"])
        self.assertEqual(first["failure"], edited["failure"])
        self.assertEqual(first["failure"], {"errors": ["console_error"]})
        self.assertNotEqual(first["report_fingerprint"], edited["report_fingerprint"])
        self.assertEqual(first["stop_at"], 5)
        guard = NoProgressGuard()
        self.assertIsNone(guard.observe(fingerprint=first["report_fingerprint"], operation="policy",
                                        failure=first["failure"], stop_at=first["stop_at"]))
        self.assertEqual(guard.observe(fingerprint=edited["report_fingerprint"], operation="policy",
                                       failure=edited["failure"], stop_at=edited["stop_at"]), None)
        other = obligation_identity(slot="policy", fingerprint="page-b", test_errors=["horizontal_overflow:360"])
        self.assertNotEqual(other["failure"], first["failure"])
        self.assertIsNone(guard.observe(fingerprint="page-b", operation="policy", failure=other["failure"], stop_at=5))

    def test_same_unverified_gap_set_ignores_fingerprint_and_stops_at_two(self):
        gaps = [
            {"id": "cn_slow_request", "reason": "slow_loading_assertion_required"},
            {"id": "hk_empty_source", "reason": "scenario_specific_postcondition_required"},
            {"reason": "slow_loading_assertion_required", "id": "hk_slow_source"},
        ]
        guard = NoProgressGuard()
        first = acceptance_stall_key(fingerprint="page-a", test_errors=[], visual_errors=None,
                                     business_errors=[], unverified=list(reversed(gaps)))
        self.assertEqual(first["identity"], "structural-acceptance")
        self.assertEqual(first["stop_at"], 2)
        self.assertEqual([row["id"] for row in first["failure"]["unverified"]],
                         ["cn_slow_request", "hk_empty_source", "hk_slow_source"])
        self.assertIsNone(self._observe(guard, first))
        again = acceptance_stall_key(fingerprint="page-b", test_errors=[], visual_errors=[],
                                     business_errors=None, unverified=gaps)
        self.assertEqual(again["failure"], first["failure"])
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            self._observe(guard, again)

    def test_changed_unverified_gap_set_starts_over(self):
        guard = NoProgressGuard()
        first = acceptance_stall_key(fingerprint="page-a", test_errors=[], visual_errors=[], business_errors=[],
                                     unverified=[{"id": "hk_empty_source", "reason": "scenario_specific_postcondition_required"}])
        self.assertIsNone(self._observe(guard, first))
        changed = acceptance_stall_key(
            fingerprint="page-b", test_errors=[], visual_errors=[], business_errors=[],
            unverified=[{"id": "hk_empty_source", "reason": "scenario_specific_postcondition_required"},
                        {"id": "cn_slow_request", "reason": "slow_loading_assertion_required"}])
        self.assertEqual(changed["identity"], "structural-acceptance")
        self.assertIsNone(self._observe(guard, changed))
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            self._observe(guard, acceptance_stall_key(
                fingerprint="page-c", test_errors=[], visual_errors=[], business_errors=[],
                unverified=list(reversed(changed["failure"]["unverified"]))))

    def test_no_gaps_and_no_errors_keeps_the_fingerprint_only_as_a_report_match(self):
        stall = acceptance_stall_key(fingerprint="page", test_errors=[], visual_errors=[],
                                     business_errors=[], unverified=[])
        self.assertEqual(stall["identity"], "acceptance")
        self.assertFalse(stall["present"])
        self.assertEqual(stall["report_fingerprint"], "page")
        self.assertEqual(stall["stop_at"], 5)

    def test_slots_round_trip_and_a_tool_failure_does_not_clear_acceptance(self):
        gaps = [{"id": "price_slow", "reason": "slow_loading_assertion_required"}]
        ledger = ObligationLedger()
        ledger.begin_turn()
        gap = obligation_identity(slot="acceptance", fingerprint="page-a", unverified=gaps)
        self.assertIsNone(ledger.observe(gap))
        ledger.note_seal_failure(["acceptance"])
        self.assertEqual(ledger.acceptance_repairs, 1)
        self.assertEqual(ledger.policy_repairs, 0)
        restored = ObligationLedger(ledger.export())
        restored.begin_turn()
        restored.observe(obligation_identity(slot="tool", fingerprint="page-b", tool="invstbot_edit_file", error="edit_failed"))
        restored.observe(obligation_identity(slot="policy", fingerprint="page-c", test_errors=["console_error"]))
        with self.assertRaisesRegex(RuntimeError, "generation_no_progress"):
            restored.observe(obligation_identity(slot="acceptance", fingerprint="page-d", unverified=list(reversed(gaps))))
        self.assertEqual(restored.acceptance_repairs, 2)
        self.assertEqual(restored.policy_repairs, 0)
        self.assertEqual(restored.export()["slots"]["tool"]["repeats"], 1)

    def test_coverage_extension_does_not_relax_requirement_gaps(self):
        from app.micro_research_requirements import extend_acceptance_cases, normalize_requirements, requirement_gaps
        from tests.micro_p1_fixtures import requirements_plan
        plan = requirements_plan()
        for case in plan["acceptance"]:
            if case["scenario"] == "slow":
                case["checks"] = [check for check in case["checks"] if check.get("phase") != "initial"]
        spec = normalize_requirements(plan, original_request="查看600570价格")
        suite = {"schema_version": 1, "cases": spec["acceptance"]}
        gaps = requirement_gaps(spec, suite)
        self.assertTrue(any(row["id"] == "price_slow" and row["reason"] == "slow_loading_assertion_required" for row in gaps))
        empty = next(row for row in spec["acceptance"] if row["scenario"] == "empty")
        rewritten = {**empty, "checks": [{"kind": "text", "selector": "#price", "text_contains": "别的提示"}]}
        with self.assertRaisesRegex(ValueError, "accepted_acceptance_case_cannot_be_replaced"):
            extend_acceptance_cases(suite, [rewritten])
        slow = next(row for row in spec["acceptance"] if row["id"] == "price_slow")
        filled = {**slow, "checks": [*slow["checks"], {"kind": "text", "selector": "#price", "text_contains": "加载中", "phase": "initial"}]}
        extended = extend_acceptance_cases(suite, [filled])
        remaining = requirement_gaps(spec, extended)
        self.assertFalse(any(row["id"] == "price_slow" for row in remaining))
        normal = next(row for row in spec["acceptance"] if row["id"] == "price_normal")
        worsened = []
        for row in spec["acceptance"]:
            if row["scenario"] in {"empty", "missing", "upstream_error"}:
                worsened.append({**row, "checks": list(normal["checks"])})
            elif row["id"] == "price_slow":
                worsened.append(slow)
            else:
                worsened.append(row)
        still_open = requirement_gaps(spec, {"schema_version": 1, "cases": worsened})
        for scenario in ("empty", "missing", "upstream_error"):
            self.assertTrue(any(row["reason"] == "scenario_specific_postcondition_required" and row["id"].endswith(scenario)
                                for row in still_open))
        self.assertTrue(any(row["id"] == "price_slow" and row["reason"] == "slow_loading_assertion_required" for row in still_open))

    def test_unsealed_engine_code_is_not_generation_interrupted(self):
        self.assertEqual(product_failure_code("MICRO_NATIVE_INCOMPLETE"), "generation_failed")
        self.assertEqual(product_failure_code("MICRO_NATIVE_INCOMPLETE", "generation_interrupted"), "generation_failed")
        self.assertEqual(product_failure_code("MICRO_REPAIR_LIMIT", "self_test_failed"), "self_test_failed")
        self.assertEqual(product_failure_code("MICRO_NO_PROGRESS", "generation_no_progress"), "generation_no_progress")
        self.assertEqual(product_failure_code("MICRO_CANDIDATE_INVALID"), "self_test_failed")
        self.assertEqual(product_failure_code("MICRO_DOMAIN_REVOKED", cancelled=True), "generation_stopped")
        self.assertNotEqual(product_failure_code("MICRO_ABSOLUTE_EXPIRY"), "generation_interrupted")


if __name__ == "__main__":
    unittest.main()
