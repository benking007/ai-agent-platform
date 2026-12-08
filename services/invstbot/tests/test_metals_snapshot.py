"""Precious-metal snapshot reads the open finance datasets."""

import copy
import importlib.util
import json
import sys
import unittest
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


class Page:
    def __init__(self, rows):
        self.rows = rows


class FakeClient:
    def __init__(self, rows, realtime=None, errors=None):
        self.rows = rows
        self.realtime = realtime if realtime is not None else {}
        self.errors = errors or {}
        self.calls = []

    def get_rows(self, dataset_id, **kwargs):
        self.calls.append(("rows", dataset_id, kwargs))
        if dataset_id in self.errors:
            raise self.errors[dataset_id]
        bucket = self.rows.get(dataset_id, [])
        if isinstance(bucket, dict):
            bucket = bucket.get(kwargs.get("code"), [])
        data = list(bucket)
        limit = kwargs.get("limit")
        if isinstance(limit, int):
            data = data[:limit]
        return Page(data)

    def get_realtime(self, dataset_id, codes):
        self.calls.append(("realtime", dataset_id, list(codes)))
        if dataset_id in self.errors:
            raise self.errors[dataset_id]
        if dataset_id not in self.realtime:
            raise metals.OpenFinanceDbError(
                "no snapshot", status=503, error_code="realtime_unavailable"
            )
        return self.realtime[dataset_id]


def store():
    return {
        "metal_indicator_daily": [
            {
                "trade_date": "2026-09-18",
                "gsr": "79.00",
                "xau_percentile_250d": "40.40",
                "gsr_percentile_250d": "54.00",
            }
        ],
        "gold_factor_daily": {
            key: [
                {
                    "date": "2026-09-18",
                    "factor_key": key,
                    "value": None
                    if key == "gold_smart_money"
                    else ("79.00" if key == "gold_gsr" else "1.00"),
                    "state": "正常" if key != "gold_smart_money" else "静默",
                }
            ]
            for key in metals.FACTOR_KEYS
        },
        "issuer_bullion_holding": {
            "GLD": [{"as_of": "2026-09-18", "tons": "1000.5"}],
            "SLV": [],
        },
        "bullion_holding_change": {
            "GLD": [{"as_of": "2026-09-18", "change_tons": "0"}],
            "SLV": [],
        },
    }


def quotes(xau="4000.00", xag="50.00", xau_change="-1.00", xag_change="0.00"):
    return {
        "rt_precious": {
            "dataset_id": "rt_precious",
            "status": "complete",
            "missing_codes": [],
            "rows": [
                {
                    "ts_code": "XAUUSD",
                    "current_price": xau,
                    "change_percent": xau_change,
                    "date": "2026-09-21",
                    "update_time": "08:40:00",
                    "source_time": "2026-09-21T00:40:00Z",
                },
                {
                    "ts_code": "XAGUSD",
                    "current_price": xag,
                    "change_percent": xag_change,
                    "date": "2026-09-21",
                    "update_time": "08:40:00",
                },
            ],
        },
        "gold_cross_spread": {
            "dataset_id": "gold_cross_spread",
            "status": "complete",
            "missing_codes": [],
            "rows": [
                {
                    "ts_code": "AU9999-XAU",
                    "available": True,
                    "fut_available": True,
                    "spread_pct": "0.20",
                    "fut_spread_usd_per_oz": "21.00",
                    "as_of": "2026-09-21T08:40:00+08:00",
                }
            ],
        },
    }


class MetalsSnapshotTests(unittest.TestCase):
    def snapshot(self, rows=None, realtime=None, errors=None, symbol="XAUUSD"):
        client = FakeClient(store() if rows is None else rows, realtime, errors)
        with patch.object(metals, "OpenFinanceDbClient", return_value=client):
            return metals.snapshot(symbol), client

    def test_live_ratio_factors_and_passthrough_percentiles(self):
        data, client = self.snapshot(realtime=quotes())
        self.assertEqual(data["gsr"], "80")
        self.assertIs(type(data["gsr"]), str)
        self.assertEqual(data["xau_usd"], "4000.00")
        self.assertEqual(data["xau_change_percent"], "-1.00")
        self.assertIs(type(data["xau_percentile_250d"]), str)
        self.assertEqual(data["xau_percentile_250d"], "40.40")
        self.assertEqual(data["gsr_percentile_250d"], "54.00")
        self.assertEqual(data["gold_gsr_value"], "79.00")
        self.assertEqual(data["gold_gsr_state"], "正常")
        self.assertEqual(data["gold_smart_money_state"], "静默")
        self.assertEqual(data["sge_premium_pct"], "0.20")
        self.assertEqual(data["au_comex_spread"], "21.00")
        self.assertEqual(data["gld_tons"], "1000.5")
        self.assertEqual(data["gld_change_tons"], "0")
        self.assertNotIn("slv_tons", data)
        self.assertNotIn("slv_change_tons", data)
        self.assertIn("尚无发行商持仓", data["note"])
        self.assertIn("第二个发行商日期", data["note"])
        self.assertEqual(data["factors_as_of"], "2026-09-18")
        factor_calls = [
            call for call in client.calls if call[1] == "gold_factor_daily"
        ]
        self.assertEqual(
            [call[2]["code"] for call in factor_calls], list(metals.FACTOR_KEYS)
        )
        self.assertNotIn("gold_smart_money_value", data)

    def test_available_false_drops_spreads_and_incomplete_pair_uses_daily_gsr(self):
        live = quotes(xag=None)
        live["rt_precious"]["rows"][1]["current_price"] = None
        live["gold_cross_spread"]["rows"][0]["available"] = False
        live["gold_cross_spread"]["rows"][0]["spread_pct"] = "9.99"
        live["gold_cross_spread"]["rows"][0]["fut_spread_usd_per_oz"] = "8.88"
        data, _ = self.snapshot(realtime=live)
        self.assertEqual(data["gsr"], "79.00")
        self.assertNotIn("sge_premium_pct", data)
        self.assertNotIn("au_comex_spread", data)
        self.assertIn("未用旧值", data["note"])
        self.assertEqual(
            compare(data, {"field": "sge_premium_pct", "op": "gte", "value": 40})[:2],
            (False, False),
        )
        self.assertEqual(data["xau_percentile_250d"], "40.40")

    def test_missing_spot_fails_closed_without_fin_data(self):
        with self.assertRaises(ValueError):
            self.snapshot(realtime={})
        denied = metals.OpenFinanceDbError(
            "no fixture-open-key", status=403, error_code="dataset_forbidden"
        )
        with self.assertRaises(ValueError) as raised:
            self.snapshot(realtime=quotes(), errors={"rt_precious": denied})
        self.assertIn("rt_precious", str(raised.exception))
        self.assertNotIn("fixture-open-key", str(raised.exception))

    def test_string_readings_match_the_watch(self):
        data, _ = self.snapshot(realtime=quotes())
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
        self.assertEqual(
            compare({"last": "15.50"}, {"field": "last", "op": "between", "value": 10, "value2": 20})[:2],
            (True, True),
        )
        self.assertEqual(
            compare(
                {"price_vs_ma20": "above"},
                {"field": "price_vs_ma20", "op": "eq", "value": "above"},
            )[:2],
            (True, True),
        )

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

    def test_watch_on_missing_holding_emits_failure(self):
        data, _ = self.snapshot(realtime=quotes())
        self.assertNotIn("slv_tons", data)
        watch = metals.condition(data, {"field": "gld_tons", "op": "gt", "value": 0})
        self.assertTrue(watch["hit"])
        captured = {}

        def fake_emit(ok, data=None, error=None):
            captured["ok"] = ok
            captured["error"] = error

        empty = data.copy()
        empty.pop("gld_tons", None)
        with (
            patch.object(
                metals,
                "add_common_args",
                return_value=type(
                    "P",
                    (),
                    {"parse_args": staticmethod(lambda: type("A", (), {"param": "x"})())},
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
            patch.object(metals, "snapshot", return_value=empty),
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
