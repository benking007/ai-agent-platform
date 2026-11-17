"""Metal data semantics, degradation and real script protocol."""

import copy
import importlib.util
import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from app.workflow.lowering import lower_graph
from app.workflow_sentinels import compare, script_library
from tests.test_workflow_lowering import definition

SCRIPT = (
    Path(__file__).resolve().parents[1] / "templates/task_scripts/metals_snapshot.py"
)
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    spec = importlib.util.spec_from_file_location("metals_snapshot", SCRIPT)
    metals = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(metals)


def fixtures():
    return {
        "quotes": {
            "success": True,
            "timestamp": "2026-09-21",
            "items": [
                {"product_key": "hf_XAU", "current_price": 4000, "change_percent": -1},
                {"product_key": "hf_XAG", "current_price": 50, "change_percent": 0},
            ],
        },
        "factors": {
            "success": True,
            "as_of": "2026-09-18",
            "items": [
                {"key": "gold_gsr", "value": 79, "percentile": 54, "state": "正常"},
                {"key": "gold_smart_money", "value": None, "state": "当前无活跃下跌段"},
            ],
        },
        "spread": {
            "success": True,
            "spread": {"available": True, "spread_pct": 0.2},
            "fut_spread_ref": {"available": True, "fut_spread_usd_per_oz": 21},
        },
        "extra": {
            "success": True,
            "etf": {"gld": {"available": True, "tons": 1000, "change_tons": 0}},
        },
        "history": {
            "success": True,
            "items": [
                {
                    "trade_date": (date(2026, 1, 1) - timedelta(days=i)).isoformat(),
                    "xau_usd": 3900 + i,
                }
                for i in range(250)
            ],
        },
    }


class MetalsSnapshotTests(unittest.TestCase):
    def snapshot(self, data):
        by_path = {path: data[key] for key, path in metals.ENDPOINTS.items()}
        with patch.object(metals, "fetch_json", side_effect=lambda path: by_path[path]):
            return metals.snapshot("XAUUSD")

    def test_units_dates_live_ratio_daily_factor_and_zero_change(self):
        data = self.snapshot(fixtures())
        self.assertEqual(data["gsr"], 80)
        self.assertEqual(data["gold_gsr_value"], 79)
        self.assertEqual(data["gsr_percentile_250d"], 54)
        self.assertEqual(data["sge_premium_pct"], 0.2)
        self.assertEqual(data["au_comex_spread"], 21)
        self.assertEqual(data["gld_change_tons"], 0)
        self.assertEqual(data["xau_percentile_250d"], 40.4)
        self.assertEqual(data["factors_as_of"], "2026-09-18")
        self.assertNotIn("gold_smart_money_value", data)
        self.assertIn(
            "静默", data["gold_smart_money_state"].replace("当前无活跃下跌段", "静默")
        )

    def test_degraded_missing_untrusted_and_short_history_never_hit(self):
        payloads = fixtures()
        payloads["quotes"]["items"][1]["field_flags"] = {
            "current_price": {"trusted": False}
        }
        payloads["spread"]["spread"]["degraded"] = True
        payloads["history"]["items"] = payloads["history"]["items"][:249]
        data = self.snapshot(payloads)
        for key in ("gsr", "sge_premium_pct", "xau_percentile_250d"):
            self.assertNotIn(key, data)
            for op in ("gte", "ne"):
                params = {"field": key, "op": op, "value": 40}
                self.assertEqual(compare(data, params)[:2], (False, False))
                self.assertEqual(metals.condition(data, params)["hit"], False)
        self.assertIn("已省略", data["note"])

    def test_missing_spot_quote_fails_closed(self):
        payloads = fixtures()
        payloads["quotes"]["items"] = []
        with self.assertRaises(ValueError):
            self.snapshot(payloads)

    def test_condition_matches_watch_numeric_range_state_and_bad_input(self):
        data = self.snapshot(fixtures())
        for field, op, value, value2 in [
            ("gsr", "gte", 200, None),
            ("gsr", "gte", 40, None),
            ("gsr", "between", 70, 90),
            ("gsr", "not_between", 70, 90),
            ("gold_gsr_state", "eq", "正常", None),
        ]:
            params = {"field": field, "op": op, "value": value}
            if value2 is not None:
                params["value2"] = value2
            self.assertEqual(
                metals.condition(data, params)["hit"], compare(data, params)[1]
            )
        for params in [
            {"field": "gsr", "op": "gte", "value": float("nan")},
            {"field": "gsr", "op": "gte", "value": True},
            {"field": "unknown", "op": "eq", "value": 1},
        ]:
            with self.assertRaises(ValueError):
                metals.condition(data, params)

    def test_lowering_both_symbols_preserves_ids_is_idempotent_and_rejects_cross_family(
        self,
    ):
        for symbol in ("XAUUSD", "XAGUSD"):
            graph = definition()["params"]["workflow"]
            graph["nodes"][0]["data"]["symbol"] = symbol
            graph["nodes"][1]["data"] = {"field": "gsr", "op": "gte", "value": 40}
            before = copy.deepcopy(graph)
            result = lower_graph(graph)
            self.assertEqual(graph, before)
            self.assertIs(lower_graph(result), result)
            self.assertEqual(
                [n["id"] for n in result["nodes"]],
                ["product", "trigger", "prompt", "output"],
            )
            self.assertEqual(
                result["nodes"][0]["data"],
                {
                    "scriptKey": "metals_snapshot",
                    "params": {
                        "symbol": symbol,
                        "field": "gsr",
                        "op": "gte",
                        "value": 40,
                    },
                },
            )
            graph["nodes"][1]["data"]["field"] = "last"
            with self.assertRaises(ValueError):
                lower_graph(graph)
        graph = definition()["params"]["workflow"]
        graph["nodes"][0]["data"]["symbol"] = "518880"
        graph["nodes"][1]["data"] = {"field": "gsr", "op": "gte", "value": 40}
        with self.assertRaises(ValueError):
            lower_graph(graph)
        stock = definition()["params"]["workflow"]
        stock_result = lower_graph(stock)
        self.assertEqual(stock_result["nodes"][0]["data"]["scriptKey"], "tech_snapshot")
        self.assertEqual(
            stock_result["nodes"][0]["data"]["params"],
            {"symbol": "600519.SH"},
        )

    def test_watch_on_missing_extra_emits_failure(self):
        payloads = fixtures()
        payloads["extra"]["etf"] = {}
        data = self.snapshot(payloads)
        self.assertNotIn("gld_tons", data)
        watch = metals.condition(data, {"field": "gld_tons", "op": "gt", "value": 0})
        self.assertFalse(watch["valid"])
        captured = {}

        def fake_emit(ok, data=None, error=None):
            captured["ok"] = ok
            captured["error"] = error

        with (
            patch.object(
                metals,
                "add_common_args",
                return_value=type(
                    "P", (), {"parse_args": staticmethod(lambda: type("A", (), {"param": "x"})())}
                )(),
            ),
            patch.object(
                metals,
                "load_params",
                return_value={
                    "symbol": "XAUUSD",
                    "field": "gld_tons",
                    "op": "gt",
                    "value": 0,
                },
            ),
            patch.object(metals, "snapshot", return_value=data),
            patch.object(metals, "emit", fake_emit),
        ):
            self.assertEqual(metals.main(), 1)
        self.assertFalse(captured["ok"])
        self.assertIn("gld_tons", captured["error"])

    def test_visible_library_and_bilingual_metadata(self):
        item = next(
            item for item in script_library() if item["scriptKey"] == "metals_snapshot"
        )
        self.assertFalse(item["internal"])
        self.assertTrue(item["watchVisible"])
        self.assertTrue(item["descriptionEn"])
        metadata = json.loads(SCRIPT.with_suffix(".json").read_text())
        for field in metadata["outputs"]:
            self.assertTrue(field["labelEn"])
            self.assertIn(field["role"], {"threshold", "state", "meta"})
