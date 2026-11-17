import asyncio
import os
import json
import unittest
from unittest import mock

from app import micro_research_golden as golden


class GoldenSetShapeTests(unittest.TestCase):
    def setUp(self):
        self.cases = golden.load_cases()

    def test_set_covers_both_directions_and_every_gate(self):
        ids = [case["id"] for case in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        positive = [case for case in self.cases if case["expect"]["outcome"] == "pass"]
        negative = [case for case in self.cases if case["expect"]["outcome"] == "fail"]
        self.assertGreaterEqual(len(positive), 4)
        self.assertEqual({case["expect"]["stage"] for case in negative}, set(golden.STAGES))
        permissions = {tuple(json.loads(case["files"]["manifest.json"])["permissions"]) for case in positive}
        self.assertIn((), permissions)
        self.assertIn(("quote",), permissions)
        self.assertIn(("basic_analysis",), permissions)

    def test_offline_gates_hold(self):
        report = asyncio.run(golden.run_all(self.cases, browser=False))
        self.assertTrue(report["ok"], report["regressions"])
        undecided = {case["id"] for case in self.cases
                     if case["expect"]["outcome"] == "fail" and case["expect"]["stage"] in golden.BROWSER_STAGES}
        self.assertEqual(set(report["undecided"]), undecided)
        for row in report["results"]:
            if row["expected"]["outcome"] == "pass":
                self.assertEqual([stage["stage"] for stage in row["stages"]], ["static", "requirements"])

    def test_a_validator_that_stops_rejecting_is_reported(self):
        case = next(case for case in self.cases if case["id"] == "neg_external_script")
        with mock.patch("app.micro_research_validation.validate_package",
                                 return_value={"manifest": {"permissions": []}, "html": "", "fingerprint": "x"}):
            result = asyncio.run(golden.run_case(case, browser=False))
        self.assertFalse(result["matched"])

    def test_a_good_app_rejected_at_the_wrong_stage_is_a_regression(self):
        case = dict(next(case for case in self.cases if case["id"] == "quote_card"))
        case["requirements"] = {**case["requirements"], "acceptance": case["requirements"]["acceptance"][:1]}
        result = asyncio.run(golden.run_case(case, browser=False))
        self.assertEqual(result["failed_stage"], "requirements")
        self.assertFalse(result["matched"])

    def test_cli_offline_exit_code(self):
        with mock.patch("sys.stdout"):
            self.assertEqual(golden.main(["--offline"]), 0)


@unittest.skipUnless(os.getenv("MICRO_BROWSER_INTEGRATION") == "1", "requires real sandboxed Chromium")
class GoldenBrowserRegressionTests(unittest.TestCase):
    def test_full_golden_set_in_real_browser(self):
        report = asyncio.run(golden.run_all())
        failures = {row["id"]: row["stages"] for row in report["results"] if not row["matched"]}
        self.assertTrue(report["ok"], failures)
        self.assertEqual(report["undecided"], [])


if __name__ == "__main__":
    unittest.main()
