from __future__ import annotations

import unittest
from unittest.mock import patch

from tests.report_regression.run_matrix import (
    CASE_IDS,
    GOLDENS_ROOT,
    REQUIRED_FIXTURE_FILES,
    load_case,
    run_case,
    run_matrix,
    verify_negatives,
)


class ReportRegressionMatrixTests(unittest.TestCase):
    def test_inventory_has_all_eight_fixture_and_golden_sets(self):
        self.assertEqual(len(CASE_IDS), 8)
        for case_id in CASE_IDS:
            case = load_case(case_id)
            root = GOLDENS_ROOT.parent / "fixtures" / case_id
            self.assertTrue(
                all((root / name).is_file() for name in REQUIRED_FIXTURE_FILES)
            )
            self.assertTrue((GOLDENS_ROOT / f"{case_id}.md").is_file())
            source = case.task.get("source") or {}
            self.assertTrue(source.get("runs"), case_id)
            self.assertIn("synthetic", source, case_id)

    def test_offline_matrix_replays_existing_force_finalize(self):
        results = run_matrix()
        self.assertEqual([item.case_id for item in results], list(CASE_IDS))
        self.assertTrue(all(item.report for item in results))
        self.assertEqual(results[-1].method, "emergency")
        self.assertTrue(all(item.method == "harness_llm" for item in results[:-1]))

    def test_prompt_and_readonly_writer_surface_are_frozen(self):
        for case_id in CASE_IDS[:-1]:
            result = run_case(case_id)
            self.assertIn('"mode": "report_harness"', result.prompt)
            self.assertIn("read_child_result", result.tools_allowlist)
            self.assertIn("fin_data_query", result.tools_allowlist)
            self.assertNotIn("ask_user", result.tools_allowlist)
            self.assertNotIn("propose_task", result.tools_allowlist)

    def test_golden_is_semantic_not_exact_text_matching(self):
        distinct = 0
        for case_id in CASE_IDS:
            case = load_case(case_id)
            if case.writer_output != case.golden:
                distinct += 1
            self.assertTrue(case.expected.get("dimension_contracts"))
        self.assertGreaterEqual(distinct, 4)

    def test_negative_seeds_fail_the_declared_contract(self):
        rejected = verify_negatives()
        self.assertGreaterEqual(len(rejected), 5)

    def test_timeout_case_keeps_real_hard_timeout_and_synthetic_sibling_disclosure(
        self,
    ):
        case = load_case("mixed_timeout")
        children = case.synthesis_input["children"]
        self.assertEqual(
            [item["result"]["status"] for item in children], ["partial", "timeout"]
        )
        self.assertEqual(children[1]["result"]["runtime"]["duration_ms"], 90001.2)
        self.assertTrue(case.task["source"]["synthetic"])
        self.assertIn("usable sibling", case.task["source"]["notes"])

    def test_quality_scorer_is_not_a_gate(self):
        with patch(
            "app.automation_orchestrator.evaluate_report_quality_safely",
            side_effect=AssertionError("advisory scorer must not be called"),
        ):
            result = run_case("lightweight_signal")
        self.assertEqual(result.method, "harness_llm")


if __name__ == "__main__":
    unittest.main()
