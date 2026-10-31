"""Independent arithmetic fixtures and hostile/missing-input tests, no I/O."""

from __future__ import annotations

import copy
import json
import unittest
from decimal import ROUND_DOWN, localcontext
from unittest.mock import patch

from app.research_model import (
    RESEARCH_MODEL_PARAMETERS,
    RESEARCH_MODEL_USAGE,
    evaluate_research_model,
)


def fact(value):
    return {"value": value, "kind": "fact", "source_ids": ["annual-2025"]}


def assumption(value):
    return {"value": value, "kind": "assumption", "source_ids": [], "rationale": "纯合成测试假设；不是实际投资预测"}


def fixture():
    """Amounts in millions; shares/quantity in absolute units.

    Hand fixture for 2026, not evaluated using the implementation:
    A:60*1.1=66, profit13.2; B:2.5m*22=55m, profit5.5;
    adjustments -1.7 =>121 revenue/17 ordinary earnings;
    10m weighted shares =>1.7 EPS; PE15 =>25.5.
    2027:A72.6/profit14.52; B3m*22=66m/profit6.6;
    adjustment -1.12 =>20 earnings =>2 EPS =>30 at PE15.
    """
    return {
        "schema_version": 1,
        "model_id": "synthetic-company",
        "version": 1,
        "as_of": "2026-10-31",
        "currency": "CNY",
        "amount_unit": "million",
        "period_basis": "annual",
        "earnings_basis": "attributable_to_ordinary",
        "baseline_period": 2025,
        "periods": [2026, 2027],
        "sources": [{"id": "annual-2025", "title": "合成公司2025年报", "locator": "library:item:42", "as_of": "2026-03-31"}],
        "baseline_revenue": fact(100),
        "segments": [
            {"id": "a", "name": "订阅业务", "driver": "revenue_growth", "baseline_revenue": fact(60)},
            {"id": "b", "name": "产品业务", "driver": "quantity_price", "baseline_revenue": fact(40), "baseline_quantity": fact(2_000_000), "baseline_price": fact(20)},
        ],
        "scenarios": [{
            "name": "base",
            "segments": [
                {"id": "a", "revenue_growth": [assumption(0.1), assumption(0.1)], "net_margin": [assumption(0.2), assumption(0.2)]},
                {"id": "b", "quantity_growth": [assumption(0.25), assumption(0.2)], "price_growth": [assumption(0.1), assumption(0)], "net_margin": [assumption(0.1), assumption(0.1)]},
            ],
            "net_profit_adjustments": [assumption(-1.7), assumption(-1.12)],
            "valuation": {"method": "pe", "earnings_period": 2026, "multiple": assumption(15), "weighted_average_shares": assumption(10_000_000), "share_basis": "weighted_average_ordinary"},
            "sensitivity": {"multiples": [assumption(10), assumption(20)], "net_margin_shifts": [assumption(-0.02), assumption(0), assumption(0.02)]},
        }],
    }


class ResearchModelCalculationTests(unittest.TestCase):
    def test_independent_driver_profit_eps_and_price_fixture(self):
        result = evaluate_research_model(fixture())
        self.assertTrue(result["ok"], result)
        scenario = result["results"][0]
        first, second = scenario["forecast"]
        self.assertEqual(first["revenue"], 121)
        self.assertEqual(first["segment_profit_total"], 18.7)
        self.assertEqual(first["ordinary_earnings"], 17)
        self.assertEqual(first["segments"][1]["quantity"], 2_500_000)
        self.assertEqual(first["segments"][1]["unit_price"], 22)
        self.assertEqual(second["revenue"], 138.6)
        self.assertEqual(second["ordinary_earnings"], 20)
        self.assertEqual(scenario["valuation"]["projected_eps"], 1.7)
        self.assertEqual(scenario["valuation"]["implied_price"], 25.5)

    def test_later_annual_period_changes_valuation_not_forecast(self):
        spec = fixture()
        spec["scenarios"][0]["valuation"]["earnings_period"] = 2027
        result = evaluate_research_model(spec)
        self.assertEqual(result["results"][0]["valuation"]["implied_price"], 30)

    def test_sensitivity_independent_manual_grid(self):
        result = evaluate_research_model(fixture())
        grid = result["results"][0]["sensitivity"]
        self.assertEqual(len(grid), 6)
        # 121m revenue * -2pp => -2.42m profit; 14.58m /10m *10=14.58.
        self.assertEqual([row["ordinary_earnings"] for row in grid], [14.58, 17, 19.42, 14.58, 17, 19.42])
        self.assertEqual([row["implied_price"] for row in grid], [14.58, 17, 19.42, 29.16, 34, 38.84])

    def test_explicit_bull_base_bear_are_independent(self):
        spec = fixture()
        bull = copy.deepcopy(spec["scenarios"][0])
        bull["name"] = "bull"
        bull["segments"][0]["revenue_growth"][0] = assumption(0.2)
        bull["segments"][0]["net_margin"][0] = assumption(0.25)
        bull["segments"][1]["net_margin"][0] = assumption(0.15)
        bull["net_profit_adjustments"][0] = assumption(-1.25)
        bull["valuation"]["multiple"] = assumption(20)
        bear = copy.deepcopy(spec["scenarios"][0])
        bear["name"] = "bear"
        bear["segments"][0]["revenue_growth"][0] = assumption(-0.1)
        bear["segments"][0]["net_margin"][0] = assumption(0.1)
        bear["segments"][1]["quantity_growth"][0] = assumption(-0.1)
        bear["segments"][1]["price_growth"][0] = assumption(-0.05)
        bear["segments"][1]["net_margin"][0] = assumption(0.05)
        bear["net_profit_adjustments"][0] = assumption(-2.11)
        bear["valuation"]["multiple"] = assumption(10)
        spec["scenarios"].extend([bull, bear])
        result = evaluate_research_model(spec)
        self.assertEqual(result["scenario_coverage"], ["base", "bull", "bear"])
        self.assertEqual([row["valuation"]["implied_price"] for row in result["results"]], [25.5, 50, 5])

    def test_amount_scaling_does_not_scale_absolute_shares_or_prices(self):
        spec = fixture()
        spec["amount_unit"] = "thousand"
        spec["baseline_revenue"] = fact(100_000)
        for segment in spec["segments"]:
            segment["baseline_revenue"]["value"] *= 1000
        for scenario in spec["scenarios"]:
            for value in scenario["net_profit_adjustments"]:
                value["value"] *= 1000
        result = evaluate_research_model(spec)
        self.assertEqual(result["results"][0]["forecast"][0]["ordinary_earnings"], 17_000)
        self.assertEqual(result["results"][0]["valuation"]["implied_price"], 25.5)

    def test_no_mutation_and_stable_json_round_trip_recompute(self):
        spec = fixture()
        original = copy.deepcopy(spec)
        first = evaluate_research_model(spec)
        self.assertEqual(spec, original)
        persisted = json.loads(json.dumps(first["state_snapshot"], ensure_ascii=False, allow_nan=False))
        second = evaluate_research_model(persisted["spec"])
        self.assertEqual(first, second)
        first["state_snapshot"]["spec"]["model_id"] = "changed-snapshot"
        self.assertEqual(spec, original)

    def test_changed_assumption_changes_hash_and_result(self):
        spec = fixture()
        first = evaluate_research_model(spec)
        spec["version"] = 2
        spec["scenarios"][0]["valuation"]["multiple"] = assumption(20)
        second = evaluate_research_model(spec)
        self.assertNotEqual(first["inputs_hash"], second["inputs_hash"])
        self.assertEqual(second["results"][0]["valuation"]["implied_price"], 34)

    def test_decimal_rounding_is_not_inherited_from_caller(self):
        spec = fixture()
        spec["scenarios"][0]["segments"][0]["revenue_growth"][0] = assumption(0.1234567890123456)
        expected = evaluate_research_model(spec)
        with localcontext() as context:
            context.prec = 4
            context.rounding = ROUND_DOWN
            self.assertEqual(evaluate_research_model(spec), expected)

    def test_loss_has_no_positive_or_negative_pe_target(self):
        spec = fixture()
        spec["scenarios"][0]["net_profit_adjustments"][0] = assumption(-100)
        result = evaluate_research_model(spec)
        valuation = result["results"][0]["valuation"]
        self.assertEqual(valuation["status"], "not_applicable")
        self.assertIsNone(valuation["implied_price"])
        self.assertLess(valuation["projected_eps"], 0)
        self.assertTrue(all(item["implied_price"] is None for item in result["results"][0]["sensitivity"]))

    def test_zero_sales_allowed_without_inventing_recovery(self):
        spec = fixture()
        spec["scenarios"][0]["segments"][0]["revenue_growth"][0] = assumption(-1)
        result = evaluate_research_model(spec)
        self.assertTrue(result["ok"])
        self.assertEqual(result["results"][0]["forecast"][1]["segments"][0]["revenue"], 0)

    def test_no_network_file_process_or_database_calls(self):
        with patch("socket.socket.connect", side_effect=AssertionError("network forbidden")), patch("builtins.open", side_effect=AssertionError("filesystem forbidden")), patch("subprocess.Popen", side_effect=AssertionError("process forbidden")):
            self.assertTrue(evaluate_research_model(fixture())["ok"])


class ResearchModelValidationTests(unittest.TestCase):
    def assert_invalid(self, spec, code):
        result = evaluate_research_model(spec)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["status"], "invalid", result)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["issues"][0]["code"], code, result)

    def test_required_inputs_never_get_defaults(self):
        for key in ["as_of", "currency", "amount_unit", "period_basis", "earnings_basis", "baseline_period", "periods", "baseline_revenue", "sources", "segments", "scenarios"]:
            with self.subTest(key=key):
                spec = fixture()
                del spec[key]
                result = evaluate_research_model(spec)
                self.assertFalse(result["ok"])
                self.assertEqual(result["results"], [])

    def test_missing_forecast_margin_and_adjustment_are_not_filled(self):
        for key in ["net_margin", "revenue_growth"]:
            with self.subTest(key=key):
                spec = fixture()
                del spec["scenarios"][0]["segments"][0][key]
                self.assert_invalid(spec, "list_size")
        spec = fixture()
        del spec["scenarios"][0]["net_profit_adjustments"]
        self.assert_invalid(spec, "list_size")

    def test_missing_pe_or_share_count_does_not_create_target(self):
        for key in ["multiple", "weighted_average_shares"]:
            with self.subTest(key=key):
                spec = fixture()
                del spec["scenarios"][0]["valuation"][key]
                self.assert_invalid(spec, "object_required")

    def test_fact_requires_registered_source(self):
        spec = fixture()
        spec["baseline_revenue"]["source_ids"] = []
        self.assert_invalid(spec, "fact_source_required")
        spec = fixture()
        spec["segments"][0]["baseline_revenue"]["source_ids"] = ["invented"]
        self.assert_invalid(spec, "unknown_source")

    def test_assumption_requires_explanation_not_just_value(self):
        spec = fixture()
        del spec["scenarios"][0]["valuation"]["multiple"]["rationale"]
        self.assert_invalid(spec, "text_required")

    def test_optional_fact_rationale_still_obeys_numeric_record_schema(self):
        spec = fixture()
        spec["baseline_revenue"]["rationale"] = {"not": "text"}
        self.assert_invalid(spec, "text_required")

    def test_numeric_strings_percentages_boolean_nan_inf_are_rejected(self):
        for value in ["10%", "0.1", True, float("nan"), float("inf"), -float("inf")]:
            with self.subTest(value=value):
                spec = fixture()
                spec["scenarios"][0]["segments"][0]["revenue_growth"][0]["value"] = value
                self.assert_invalid(spec, "invalid_json_or_calculation" if isinstance(value, float) and not value == value or value in [float("inf"), -float("inf")] else "number_required")

    def test_future_evidence_and_baseline_rejected(self):
        spec = fixture()
        spec["sources"][0]["as_of"] = "2026-11-01"
        self.assert_invalid(spec, "future_evidence")
        spec = fixture()
        spec["as_of"] = "2024-10-31"
        self.assert_invalid(spec, "future_baseline")

    def test_invalid_dates_and_quarterly_earnings_rejected(self):
        for value in ["2026-2-1", "2026-02-30", "now"]:
            spec = fixture()
            spec["as_of"] = value
            self.assert_invalid(spec, "date_required")
        spec = fixture()
        spec["period_basis"] = "quarterly"
        self.assert_invalid(spec, "annual_required")

    def test_periods_must_be_consecutive_annual_and_valuation_must_match(self):
        for value in [[2026, 2026], [2027, 2028], [2026, 2028], [2026, True]]:
            spec = fixture()
            spec["periods"] = value
            self.assert_invalid(spec, "integer_required")
        spec = fixture()
        spec["scenarios"][0]["valuation"]["earnings_period"] = 2028
        self.assert_invalid(spec, "period_mismatch")

    def test_basis_cannot_silently_use_total_profit_or_current_shares(self):
        spec = fixture()
        spec["earnings_basis"] = "consolidated_total_profit"
        self.assert_invalid(spec, "earnings_basis_required")
        spec = fixture()
        spec["scenarios"][0]["valuation"]["share_basis"] = "current_total"
        self.assert_invalid(spec, "share_basis_required")

    def test_baseline_sum_and_quantity_price_have_independent_reconciliation(self):
        spec = fixture()
        spec["baseline_revenue"]["value"] = 101
        self.assert_invalid(spec, "reconciliation_failed")
        spec = fixture()
        spec["segments"][1]["baseline_price"]["value"] = 21
        self.assert_invalid(spec, "reconciliation_failed")

    def test_currency_unit_and_share_scaling_require_explicit_valid_values(self):
        for key, value, code in [("currency", "人民币", "currency_required"), ("amount_unit", "万", "unit_required")]:
            spec = fixture()
            spec[key] = value
            self.assert_invalid(spec, code)
        for key in ["multiple", "weighted_average_shares"]:
            spec = fixture()
            spec["scenarios"][0]["valuation"][key] = assumption(0)
            self.assert_invalid(spec, "positive_required")

    def test_segment_coverage_and_duplicates_rejected(self):
        spec = fixture()
        spec["scenarios"][0]["segments"].pop()
        self.assert_invalid(spec, "segment_mismatch")
        spec = fixture()
        spec["segments"][1]["id"] = "a"
        self.assert_invalid(spec, "duplicate_segment")
        spec = fixture()
        spec["scenarios"][0]["segments"].append(copy.deepcopy(spec["scenarios"][0]["segments"][0]))
        self.assert_invalid(spec, "segment_mismatch")

    def test_array_length_is_exact_not_extended(self):
        spec = fixture()
        spec["scenarios"][0]["segments"][0]["revenue_growth"].pop()
        self.assert_invalid(spec, "list_size")

    def test_unsupported_dcf_and_extra_executable_fields_are_not_ignored(self):
        spec = fixture()
        spec["scenarios"][0]["valuation"]["method"] = "dcf"
        self.assert_invalid(spec, "unsupported_valuation")
        spec = fixture()
        spec["script"] = "__import__('os').system('false')"
        self.assert_invalid(spec, "unsupported_field")
        spec = fixture()
        spec["scenarios"][0]["segments"][0]["price_growth"] = [assumption(0), assumption(0)]
        self.assert_invalid(spec, "driver_mismatch")

    def test_duplicate_scenarios_and_sources_rejected(self):
        spec = fixture()
        spec["scenarios"].append(copy.deepcopy(spec["scenarios"][0]))
        self.assert_invalid(spec, "duplicate_scenario")
        spec = fixture()
        spec["sources"].append(copy.deepcopy(spec["sources"][0]))
        self.assert_invalid(spec, "duplicate_source")

    def test_invalid_scenario_does_not_discard_valid_one_or_invent_price(self):
        spec = fixture()
        bad = copy.deepcopy(spec["scenarios"][0])
        bad["name"] = "bull"
        del bad["valuation"]["multiple"]
        spec["scenarios"].append(bad)
        result = evaluate_research_model(spec)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["scenario_coverage"], ["base"])
        self.assertEqual(len(result["results"]), 1)
        self.assertEqual(result["results"][0]["valuation"]["implied_price"], 25.5)
        self.assertEqual(result["state_snapshot"]["status"], "partial")

    def test_out_of_range_and_oversized_models_fail_closed(self):
        spec = fixture()
        spec["baseline_revenue"]["value"] = 1e25
        self.assert_invalid(spec, "number_out_of_range")
        spec = fixture()
        spec["scenarios"][0]["segments"][0]["revenue_growth"][0] = assumption(-1.01)
        self.assert_invalid(spec, "number_out_of_range")
        spec = fixture()
        spec["sources"][0]["locator"] = "x" * 210000
        self.assert_invalid(spec, "model_too_large")

    def test_non_objects_recursive_data_and_wrong_version_fail_closed(self):
        self.assert_invalid([], "object_required")
        spec = fixture()
        spec["schema_version"] = True
        self.assert_invalid(spec, "unsupported_version")
        recursive = fixture()
        recursive["sources"].append(recursive)
        self.assert_invalid(recursive, "invalid_json_or_calculation")


class ResearchModelSchemaTests(unittest.TestCase):
    def test_schema_references_are_local_and_resolvable(self):
        root = RESEARCH_MODEL_PARAMETERS

        def visit(node):
            if isinstance(node, dict):
                if "$ref" in node:
                    self.assertTrue(node["$ref"].startswith("#/$defs/"))
                    self.assertIn(node["$ref"].split("/")[-1], root["$defs"])
                for value in node.values():
                    visit(value)
            elif isinstance(node, list):
                for value in node:
                    visit(value)

        visit(root)
        self.assertEqual(root["required"], ["spec"])
        self.assertIn("scenarios", root["properties"]["spec"]["required"])
        self.assertLess(len(json.dumps(root)), 9000)

    def test_on_demand_usage_explicitly_discloses_boundaries(self):
        for required in ["不是三表", "DCF", "weighted_average_shares", "source_ids", "假设", "不补猜", "net_profit_adjustments"]:
            self.assertIn(required, RESEARCH_MODEL_USAGE)


if __name__ == "__main__":
    unittest.main()
