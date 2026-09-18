"""Phase 2 能力注册表 + Phase 3 图 v2 / branch / 绑定 / 拓扑波次。"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from app.screen_spec import PREDICATE_FIELD_REGISTRY
from app.workflow.binding import (
    apply_material_budget,
    render_template,
    validate_against_schema,
    validate_template,
)
from app.workflow.capabilities import get_capability, list_capabilities
from app.workflow.capabilities.factor_provider import load_screenable_catalog
from app.workflow.graph import EDGE_FANOUT
from app.workflow.migrate import GRAPH_SCHEMA_V2, migrate_graph, persist_migrated_graph
from app.workflow.plan import compile_workflow, parse_workflow
from app.workflow.schedule import (
    classic_stage_names,
    is_classic_v1_pipeline,
    schedule_waves,
)
from app.workflow_sentinels import evaluate_sentinels, nearest_material_ancestor

SERVICE = Path(__file__).resolve().parents[1]


def _graph(nodes, edges, **extra):
    workflow = {
        "version": 1,
        "mode": "workflow",
        "nodes": [
            {"id": nid, "type": kind, "data": data} for nid, kind, data in nodes
        ],
        "edges": [
            {"id": f"e{i}", "source": src, "target": dst}
            for i, (src, dst) in enumerate(edges)
        ],
        **extra,
    }
    return {"params": {"workflow": workflow}}


class CapabilityRegistryTests(unittest.TestCase):
    def test_script_factor_and_data_api_kinds_are_registered(self):
        scripts = list_capabilities("script")
        factors = list_capabilities("factor")
        apis = list_capabilities("data_api")
        self.assertGreaterEqual(len(scripts), 20)
        self.assertTrue(any(item.extra.get("scriptKey") == "tech_snapshot" for item in scripts))
        snapshot = get_capability("script:tech_snapshot")
        self.assertIsNotNone(snapshot)
        self.assertTrue(snapshot.stamp.startswith("script:tech_snapshot@"))
        self.assertIn("sha256:", snapshot.content_hash)
        self.assertTrue(snapshot.exposure["watch"])
        self.assertGreaterEqual(len(factors), len(PREDICATE_FIELD_REGISTRY))
        rsi = get_capability("factor:rsi")
        self.assertIsNotNone(rsi)
        self.assertTrue(rsi.extra.get("screenable"))
        self.assertTrue(any(item.side_effect in {"read", "write"} for item in apis))
        hidden = [
            item
            for item in apis
            if item.extra.get("path") in {"/flash/latest", "/onepage"}
        ]
        self.assertTrue(all(not item.exposure.get("canvas") for item in hidden))

    def test_predicate_registry_is_derived_from_screenable_catalog(self):
        catalog = load_screenable_catalog()
        self.assertEqual(set(catalog), set(PREDICATE_FIELD_REGISTRY))
        for key, item in catalog.items():
            reg = PREDICATE_FIELD_REGISTRY[key]
            self.assertEqual(reg.source, item["source"])
            self.assertEqual(set(reg.ops), set(item["ops"]))
            self.assertEqual(set(reg.windows), set(item["windows"]))
            self.assertEqual(set(reg.units), set(item["units"]))

    def test_unknown_kind_is_rejected(self):
        with self.assertRaises(ValueError):
            list_capabilities("tool")


class GraphMigrateTests(unittest.TestCase):
    def test_v1_graphs_gain_schema_version_without_mutating_input(self):
        original = {
            "version": 1,
            "mode": "workflow",
            "nodes": [{"id": "p", "type": "prompt", "data": {"text": "x"}}],
            "edges": [],
        }
        migrated = migrate_graph(original)
        self.assertEqual(original.get("graph_schema_version"), None)
        self.assertEqual(migrated["graph_schema_version"], GRAPH_SCHEMA_V2)
        self.assertEqual(migrated["version"], 1)
        self.assertEqual(migrated["inputs"], {})
        self.assertEqual(migrated["nodes"][0]["spec_version"], 1)
        self.assertEqual(migrate_graph(migrated)["graph_schema_version"], GRAPH_SCHEMA_V2)

    def test_parse_workflow_goldens_still_accept_v1_envelopes(self):
        definition = _graph(
            [
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("p", "o")],
        )
        snapshot = json.loads(json.dumps(definition))
        objective, contract, *_ = parse_workflow(definition)
        self.assertEqual(objective, "写一段")
        self.assertEqual(contract["format"], "markdown")
        self.assertEqual(definition, snapshot)

    def test_save_path_writes_v2_back(self):
        definition = _graph(
            [
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("p", "o")],
        )
        persist_migrated_graph(definition)
        self.assertEqual(
            definition["params"]["workflow"]["graph_schema_version"], GRAPH_SCHEMA_V2
        )


class HarnessBindingTests(unittest.TestCase):
    def test_template_unknown_node_fails_at_compile(self):
        definition = _graph(
            [
                ("a", "data_api", {"endpoint": "/api/v1/quote", "params": {}}),
                (
                    "p",
                    "prompt",
                    {"template": "请基于 {{materials.missing.rendered}} 分析"},
                ),
                ("o", "output", {"format": "markdown"}),
            ],
            [("a", "p"), ("p", "o")],
        )
        with self.assertRaisesRegex(ValueError, "不存在的材料节点"):
            compile_workflow(definition)

    def test_undeclared_var_fails_at_compile(self):
        definition = _graph(
            [
                ("p", "prompt", {"template": "分析 {{vars.symbol}}"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("p", "o")],
        )
        with self.assertRaisesRegex(ValueError, "未声明的图变量"):
            compile_workflow(definition)

    def test_declared_vars_and_materials_render(self):
        definition = _graph(
            [
                ("a", "data_api", {"endpoint": "/api/v1/quote", "params": {}}),
                (
                    "p",
                    "prompt",
                    {
                        "template": "标的 {{vars.symbol}} 材料 {{materials.a.rendered}} 字段 {{materials.a.payload.last}}"
                    },
                ),
                ("o", "output", {"format": "markdown"}),
            ],
            [("a", "p"), ("p", "o")],
            inputs={"symbol": {"required": True, "value": "600519.SH"}},
        )
        plan = compile_workflow(definition)
        validate_template(plan.of_type("prompt")[0].spec["template"], plan.graph)
        text = render_template(
            plan.of_type("prompt")[0].spec["template"],
            materials={"a": {"rendered": "行情OK", "payload": {"last": 100}}},
            vars={"symbol": "600519.SH"},
        )
        self.assertIn("600519.SH", text)
        self.assertIn("行情OK", text)
        self.assertIn("100", text)

    def test_material_budget_truncates_tail_and_reports(self):
        clipped, meta = apply_material_budget("abcdef", max_chars=3, truncate="tail")
        self.assertEqual(clipped, "abc")
        self.assertEqual(meta["original_chars"], 6)

    def test_output_schema_validates_object(self):
        schema = {
            "type": "object",
            "required": ["title"],
            "properties": {"title": {"type": "string"}},
        }
        validate_against_schema({"title": "ok"}, schema)
        with self.assertRaises(ValueError):
            validate_against_schema({}, schema)


class BranchAndScheduleTests(unittest.TestCase):
    def branch_definition(self):
        return _graph(
            [
                (
                    "w",
                    "watch",
                    {
                        "scriptKey": "market_quote",
                        "params": {},
                        "intervalSec": 60,
                        "field": "last",
                        "op": "gt",
                        "value": 0,
                        "action": "trigger_run",
                    },
                ),
                (
                    "s",
                    "data_script",
                    {"scriptKey": "market_quote", "params": {}},
                ),
                (
                    "b",
                    "branch",
                    {
                        "cases": [
                            {"when": {"trigger": "watch"}, "target": "pw"},
                            {"when": {"default": True}, "target": "ps"},
                        ]
                    },
                ),
                ("pw", "prompt", {"text": "监听路径成稿"}),
                ("ps", "prompt", {"text": "定时路径成稿"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("w", "b"), ("s", "b"), ("b", "pw"), ("b", "ps"), ("pw", "o"), ("ps", "o")],
        )

    def test_branch_fanout_to_two_prompts_compiles(self):
        plan = compile_workflow(self.branch_definition())
        self.assertEqual(len(plan.of_type("prompt")), 2)
        self.assertEqual(len(plan.of_type("branch")), 1)
        self.assertEqual(plan.of_type("branch")[0].category, "harness")
        from app.workflow.nodes.branch import select_prompt_id

        spec = plan.of_type("branch")[0].spec
        self.assertEqual(select_prompt_id(spec, trigger="watch"), "pw")
        self.assertEqual(select_prompt_id(spec, trigger="schedule"), "ps")

    def test_branch_collapses_into_the_harness_wave(self):
        plan = compile_workflow(self.branch_definition())
        self.assertTrue(is_classic_v1_pipeline(plan))
        self.assertEqual(
            tuple(wave.category for wave in schedule_waves(plan)),
            ("sentinel", "harness", "sink"),
        )
        self.assertEqual(classic_stage_names(plan), ("sentinel", "render"))
        harness = next(wave for wave in schedule_waves(plan) if wave.category == "harness")
        self.assertEqual(set(harness.types), {"branch", "prompt"})

    def test_material_into_branch_does_not_split_sentinel_waves(self):
        definition = _graph(
            [
                ("a", "data_api", {"endpoint": "/api/v1/quote", "params": {}}),
                (
                    "b",
                    "branch",
                    {"cases": [{"when": {"default": True}, "target": "p"}]},
                ),
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("a", "b"), ("b", "p"), ("p", "o")],
        )
        plan = compile_workflow(definition)
        self.assertTrue(is_classic_v1_pipeline(plan))
        self.assertEqual(
            tuple(wave.category for wave in schedule_waves(plan)),
            ("material", "harness", "sink"),
        )
        self.assertEqual(classic_stage_names(plan), ("data_api", "render"))

    def test_branch_fanout_is_allowed_where_other_types_are_not(self):
        with self.assertRaisesRegex(ValueError, EDGE_FANOUT):
            compile_workflow(
                _graph(
                    [
                        ("a", "data_api", {"endpoint": "/api/v1/quote", "params": {}}),
                        ("p1", "prompt", {"text": "A"}),
                        ("p2", "prompt", {"text": "B"}),
                        ("o", "output", {"format": "markdown"}),
                    ],
                    [("a", "p1"), ("a", "p2"), ("p1", "o"), ("p2", "o")],
                )
            )

    def test_v1_pipeline_waves_match_four_stages(self):
        definition = _graph(
            [
                ("f", "data_factor", {"factorKey": "rsi"}),
                ("a", "data_api", {"endpoint": "/api/v1/quote", "params": {}}),
                ("s", "data_script", {"scriptKey": "market_quote", "params": {}}),
                (
                    "g",
                    "gate",
                    {"field": "last", "op": "gt", "value": 0, "onMiss": "silent"},
                ),
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
                ("n", "notify", {"channel": "feishu"}),
            ],
            [("f", "p"), ("a", "p"), ("s", "g"), ("g", "p"), ("p", "o"), ("o", "n")],
        )
        plan = compile_workflow(definition)
        self.assertTrue(is_classic_v1_pipeline(plan))
        self.assertEqual(
            classic_stage_names(plan),
            ("sentinel", "factor", "data_api", "render", "notify"),
        )
        categories = tuple(wave.category for wave in schedule_waves(plan))
        self.assertEqual(categories, ("sentinel", "material", "harness", "sink"))

    def test_material_into_gate_inserts_material_wave_first(self):
        definition = _graph(
            [
                ("f", "data_factor", {"factorKey": "rsi"}),
                (
                    "g",
                    "gate",
                    {"field": "last", "op": "gt", "value": 0, "onMiss": "silent"},
                ),
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("f", "g"), ("g", "p"), ("p", "o")],
        )
        plan = compile_workflow(definition)
        self.assertFalse(is_classic_v1_pipeline(plan))
        self.assertEqual(
            tuple(wave.category for wave in schedule_waves(plan)),
            ("material", "sentinel", "harness", "sink"),
        )

    def test_split_sentinel_waves_collapse_to_one_runner_stage(self):
        definition = _graph(
            [
                ("f", "data_factor", {"factorKey": "rsi"}),
                (
                    "g",
                    "gate",
                    {"field": "last", "op": "gt", "value": 0, "onMiss": "silent"},
                ),
                ("s", "data_script", {"scriptKey": "market_quote", "params": {}}),
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("f", "g"), ("g", "p"), ("s", "p"), ("p", "o")],
        )
        plan = compile_workflow(definition)
        categories = tuple(wave.category for wave in schedule_waves(plan))
        self.assertGreaterEqual(categories.count("sentinel"), 2)
        names = classic_stage_names(plan)
        self.assertEqual(names.count("sentinel"), 1)
        self.assertEqual(names[names.index("factor") + 1], "sentinel")


class GateUpstreamTests(unittest.TestCase):
    def test_gate_can_read_factor_ancestor(self):
        definition = _graph(
            [
                ("f", "data_factor", {"factorKey": "rsi"}),
                (
                    "g",
                    "gate",
                    {"field": "last", "op": "gt", "value": 0, "onMiss": "silent"},
                ),
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("f", "g"), ("g", "p"), ("p", "o")],
        )
        compile_workflow(definition)
        graph = definition["params"]["workflow"]
        self.assertEqual(nearest_material_ancestor(graph, "g"), "f")

    def test_gate_still_requires_some_upstream(self):
        definition = _graph(
            [
                (
                    "g",
                    "gate",
                    {"field": "last", "op": "gt", "value": 0, "onMiss": "silent"},
                ),
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("g", "p"), ("p", "o")],
        )
        with self.assertRaisesRegex(ValueError, "gate 需要上游 data_script"):
            compile_workflow(definition)

    def test_evaluate_sentinels_uses_material_payload(self):
        definition = _graph(
            [
                ("f", "data_factor", {"factorKey": "rsi"}),
                (
                    "g",
                    "gate",
                    {"field": "last", "op": "gt", "value": 1, "onMiss": "silent"},
                ),
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("f", "g"), ("g", "p"), ("p", "o")],
        )
        compile_workflow(definition)
        result = evaluate_sentinels(
            definition, task_id=1, user_id=1, material_payloads={"f": {"last": 9}}
        )
        self.assertTrue(result["hit"])
        gate = next(item for item in result["results"] if item["nodeId"] == "g")
        self.assertTrue(gate["hit"])

    def test_evaluate_sentinels_unwraps_nested_data_payload(self):
        definition = _graph(
            [
                ("f", "data_factor", {"factorKey": "rsi"}),
                (
                    "g",
                    "gate",
                    {"field": "last", "op": "gt", "value": 1, "onMiss": "silent"},
                ),
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("f", "g"), ("g", "p"), ("p", "o")],
        )
        compile_workflow(definition)
        result = evaluate_sentinels(
            definition,
            task_id=1,
            user_id=1,
            material_payloads={"f": {"data": {"last": 9}, "ok": True}},
        )
        self.assertTrue(result["hit"])


class WatchExposureTests(unittest.TestCase):
    def test_watch_rejects_non_watch_visible_script(self):
        definition = _graph(
            [
                (
                    "w",
                    "watch",
                    {
                        "scriptKey": "fetch_kline",
                        "params": {},
                        "intervalSec": 60,
                        "field": "last",
                        "op": "gt",
                        "value": 0,
                        "action": "trigger_run",
                    },
                ),
                ("p", "prompt", {"text": "写一段"}),
                ("o", "output", {"format": "markdown"}),
            ],
            [("w", "p"), ("p", "o")],
        )
        with self.assertRaisesRegex(ValueError, "exposure.watch"):
            compile_workflow(definition)


if __name__ == "__main__":
    unittest.main()
