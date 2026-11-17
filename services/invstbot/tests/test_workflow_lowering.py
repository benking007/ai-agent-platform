"""Presentation chains, runtime compilation and unchanged historical graphs."""

import copy
import json
import unittest
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

from app.workflow.lowering import indicator_fields, lower_graph
from app.workflow.migrate import persist_migrated_graph
from app.workflow.plan import compile_workflow
from app.workflow_sentinels import compare, signal_key, validate_node


def definition():
    nodes = [
        {"id": "product", "type": "product", "data": {"symbol": "600519.SH"}},
        {
            "id": "indicator",
            "type": "indicator",
            "data": {"field": "last", "op": "between", "value": 1200, "value2": 1400},
        },
        {
            "id": "trigger",
            "type": "trigger",
            "data": {
                "intervalSec": 60,
                "dailyLimit": 3,
                "offHours": True,
                "cooldownSec": 90,
            },
        },
        {"id": "prompt", "type": "prompt", "data": {"text": "根据行情解释提醒"}},
        {"id": "output", "type": "output", "data": {"format": "markdown"}},
    ]
    return {
        "params": {
            "workflow": {
                "version": 1,
                "mode": "workflow",
                "nodes": nodes,
                "edges": [
                    {"id": f"e{i}", "source": a["id"], "target": b["id"]}
                    for i, (a, b) in enumerate(pairwise(nodes))
                ],
            }
        }
    }


class LoweringTests(unittest.TestCase):
    def test_chain_compiles_with_stable_ids_complete_watch_config_and_no_mutation(self):
        draft = definition()
        before = copy.deepcopy(draft)
        plan = compile_workflow(draft)
        self.assertEqual(draft, before)
        self.assertEqual(
            [n.type for n in plan.nodes], ["data_script", "watch", "prompt", "output"]
        )
        script = plan.graph.by_id["product"]["data"]
        self.assertEqual(
            script, {"scriptKey": "tech_snapshot", "params": {"symbol": "600519.SH"}}
        )
        watch = plan.graph.by_id["trigger"]["data"]
        self.assertEqual(
            watch,
            {
                **script,
                **before["params"]["workflow"]["nodes"][1]["data"],
                **before["params"]["workflow"]["nodes"][2]["data"],
                "action": "trigger_run",
            },
        )
        self.assertEqual(plan.specs("watch")[0], {"id": "trigger", **watch})
        self.assertEqual(plan.graph.successors("product"), ("prompt",))
        self.assertEqual(plan.graph.successors("trigger"), ("prompt",))
        saved = persist_migrated_graph(draft)
        self.assertEqual(
            [n["type"] for n in saved["params"]["workflow"]["nodes"]],
            ["product", "indicator", "trigger", "prompt", "output"],
        )

    def test_lowering_is_idempotent_and_independent_of_input_order(self):
        raw = definition()["params"]["workflow"]
        raw["nodes"].reverse()
        lowered = lower_graph(raw)
        self.assertIs(lower_graph(lowered), lowered)
        self.assertEqual(
            compile_workflow({"params": {"workflow": lowered}}).specs("watch")[0][
                "value2"
            ],
            1400,
        )

    def test_missing_or_invalid_fields_fail_before_execution(self):
        for index, key in [
            (0, "symbol"),
            (1, "field"),
            (1, "op"),
            (1, "value"),
            (1, "value2"),
            (2, "intervalSec"),
            (2, "dailyLimit"),
            (2, "offHours"),
        ]:
            draft = definition()
            del draft["params"]["workflow"]["nodes"][index]["data"][key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                compile_workflow(draft)
        for index, key, value in [
            (0, "symbol", ""),
            (0, "scriptKey", "injected"),
            (1, "field", "arbitrary.path"),
            (1, "op", "truthy"),
            (1, "value", True),
            (1, "value2", "1400"),
            (1, "value2", 1000),
            (1, "value", float("nan")),
            (2, "intervalSec", 59),
            (2, "intervalSec", 60.5),
            (2, "dailyLimit", 101),
            (2, "offHours", 1),
            (2, "cooldownSec", -1),
        ]:
            draft = definition()
            draft["params"]["workflow"]["nodes"][index]["data"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                compile_workflow(draft)

    def test_field_family_rejects_metal_on_security_and_stock_on_metal(self):
        raw = definition()["params"]["workflow"]
        raw["nodes"][0]["data"]["symbol"] = "518880"
        raw["nodes"][1]["data"] = {"field": "gsr", "op": "gte", "value": 40}
        with self.assertRaises(ValueError):
            lower_graph(raw)
        metal = definition()["params"]["workflow"]
        metal["nodes"][0]["data"]["symbol"] = "XAUUSD"
        metal["nodes"][1]["data"] = {"field": "last", "op": "gte", "value": 1}
        with self.assertRaises(ValueError):
            lower_graph(metal)
        metal["nodes"][1]["data"] = {"field": "symbol", "op": "eq", "value": "XAUUSD"}
        with self.assertRaises(ValueError):
            lower_graph(metal)
        gold = definition()["params"]["workflow"]
        gold["nodes"][0]["data"]["symbol"] = "XAUUSD"
        gold["nodes"][1]["data"] = {"field": "gsr", "op": "gte", "value": 40}
        lowered = lower_graph(gold)
        self.assertEqual(lowered["nodes"][0]["data"]["scriptKey"], "metals_snapshot")
        self.assertEqual(lowered["nodes"][0]["data"]["params"]["symbol"], "XAUUSD")

    def test_all_39_outputs_and_state_enums(self):
        self.assertEqual(len(indicator_fields()), 39)
        for field in indicator_fields().values():
            draft = definition()
            draft["params"]["workflow"]["nodes"][1]["data"] = {
                "field": field["path"],
                "op": "eq",
                "value": field["example"],
            }
            with self.subTest(field=field["path"]):
                compile_workflow(draft)
        for value, op in [("invalid", "eq"), ("golden", "gte")]:
            draft["params"]["workflow"]["nodes"][1]["data"] = {
                "field": "macd_cross",
                "op": op,
                "value": value,
            }
            with self.assertRaises(ValueError):
                compile_workflow(draft)

    def test_incomplete_chains_merges_invalid_edges_and_duplicate_ids_are_rejected(
        self,
    ):
        for index in range(3):
            draft = definition()
            del draft["params"]["workflow"]["edges"][index]
            with self.subTest(edge=index), self.assertRaises(ValueError):
                compile_workflow(draft)
        draft = definition()
        raw = draft["params"]["workflow"]
        raw["nodes"].append(
            {"id": "other", "type": "product", "data": {"symbol": "00700.HK"}}
        )
        raw["edges"].append({"id": "other", "source": "other", "target": "indicator"})
        with self.assertRaises(ValueError):
            compile_workflow(draft)
        raw["edges"][-1]["target"] = "prompt"
        with self.assertRaises(ValueError):
            compile_workflow(draft)
        raw["nodes"][-1]["id"] = "product"
        with self.assertRaises(ValueError):
            compile_workflow(draft)

    def test_two_chains_can_feed_one_prompt_without_colliding(self):
        draft = definition()
        raw = draft["params"]["workflow"]
        extra = copy.deepcopy(raw["nodes"][:3])
        for node in extra:
            node["id"] += "2"
        raw["nodes"].extend(extra)
        raw["edges"].extend(
            [
                {"id": "x1", "source": "product2", "target": "indicator2"},
                {"id": "x2", "source": "indicator2", "target": "trigger2"},
                {"id": "x3", "source": "trigger2", "target": "prompt"},
            ]
        )
        plan = compile_workflow(draft)
        self.assertEqual(len(plan.specs("watch")), 2)
        self.assertEqual(
            len({e["id"] for e in plan.graph.edges}), len(plan.graph.edges)
        )

    def test_legacy_goldens_are_identity_lowered(self):
        for path in (Path(__file__).parent / "fixtures/workflow/golden").glob("*.json"):
            sample = json.loads(path.read_text())
            params = sample["definition"].get("params", {})
            raw = params.get("workflow") if isinstance(params, dict) else None
            if isinstance(raw, dict):
                with self.subTest(fixture=path.name):
                    self.assertIs(lower_graph(raw), raw)


class RangeTests(unittest.TestCase):
    def test_inclusive_ranges_and_complements(self):
        for op in ("between", "not_between"):
            spec = {"field": "last", "op": op, "value": 10, "value2": 20}
            for current in (9, 10, 15, 20, 21):
                ok, hit, _ = compare({"last": current}, spec)
                self.assertTrue(ok)
                self.assertEqual(hit, (10 <= current <= 20) == (op == "between"))
            for current in (None, True, "bad", float("nan"), float("inf")):
                self.assertEqual(compare({"last": current}, spec)[:2], (False, False))

    def test_lowered_watch_evaluates_ranges_and_renders_both_bounds(self):
        from app.workflow_sentinels import evaluate_sentinels

        draft = definition()
        draft["params"]["workflow"] = lower_graph(draft["params"]["workflow"])
        for op in ("between", "not_between"):
            draft["params"]["workflow"]["nodes"][1]["data"]["op"] = op
            with (
                patch(
                    "app.workflow_sentinels.execute_script",
                    return_value={"ok": True, "data": {"last": 1300}},
                ),
                patch("app.workflow_sentinels.cache_fields"),
            ):
                result = evaluate_sentinels(draft, 1, eligible={"trigger"}, user_id=1)
            watch = next(
                item for item in result["results"] if item["nodeId"] == "trigger"
            )
            self.assertTrue(watch["ok"])
            self.assertEqual(watch["hit"], op == "between")
            self.assertIn("1200 ~ 1400", watch["notificationText"])
            self.assertEqual(watch["detail"]["value2"], 1400)

    def test_watch_validation_and_signal_identity_include_upper_bound(self):
        watch = lower_graph(definition()["params"]["workflow"])["nodes"][1]
        validate_node(watch)
        changed = copy.deepcopy(watch)
        changed["data"]["value2"] += 1
        self.assertNotEqual(signal_key(watch), signal_key(changed))
        for update in (
            {"value2": "20"},
            {"value2": True},
            {"value2": 1},
            {"compareField": "ma20"},
        ):
            changed = copy.deepcopy(watch)
            changed["data"].update(update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                validate_node(changed)


if __name__ == "__main__":
    unittest.main()
