"""节点模块自动发现 ``app.workflow.nodes``（Phase 1-C 第二刀）与 ``WorkflowPlan`` 编译。

守护「契约驱动的可插拔节点」这条主线：契约里每种类型都有 ``nodes/<type>.py`` 且模块
``HANDLER`` 与类型一致；缺模块 / 类型不匹配在导入期报错而不是运行期静默；材料类型的
顺序来自 ``material_order``；``compile_workflow`` 的 5 元组投影与 ``parse_workflow`` 逐字相同。
"""

from __future__ import annotations

import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from app.workflow import contract as contract_mod
from app.workflow import nodes as nodes_pkg
from app.workflow.nodes import (
    HANDLERS,
    MaterialOutcome,
    NodeHandler,
    handler,
    material_types,
)
from app.workflow.nodes.base import join_material_lines
from app.workflow.plan import WorkflowPlan, compile_workflow, parse_workflow
from app.workflow.registry import REGISTRY

GOLDEN_DIR = Path(__file__).resolve().parent / "fixtures" / "workflow" / "golden"
NODES_DIR = Path(nodes_pkg.__file__).resolve().parent


class DiscoveryTests(unittest.TestCase):
    def test_every_contract_type_has_a_module_and_matching_handler(self):
        self.assertEqual(tuple(HANDLERS), contract_mod.EXECUTABLE_NODE_TYPES)
        for name, instance in HANDLERS.items():
            with self.subTest(type=name):
                self.assertIsInstance(instance, NodeHandler)
                self.assertEqual(instance.type, name)
                self.assertTrue((NODES_DIR / f"{name}.py").is_file())
                self.assertIs(handler(name), instance)

    def test_display_nodes_have_no_engine_handlers(self):
        self.assertEqual(
            contract_mod.LOWERED_NODE_TYPES, {"product", "indicator", "trigger"}
        )
        self.assertEqual(
            set(HANDLERS) | contract_mod.LOWERED_NODE_TYPES,
            set(contract_mod.NODE_TYPES),
        )
        self.assertFalse(set(HANDLERS) & contract_mod.LOWERED_NODE_TYPES)

    def test_handlers_mapping_is_read_only(self):
        with self.assertRaises(TypeError):
            HANDLERS["prompt"] = NodeHandler()  # type: ignore[index]

    def test_unknown_type_is_a_key_error_with_message(self):
        with self.assertRaises(KeyError) as ctx:
            handler("data_news")
        self.assertIn("data_news", str(ctx.exception))

    def test_missing_module_fails_at_import_time(self):
        with (
            patch.object(
                nodes_pkg,
                "NODE_TYPES",
                (*contract_mod.EXECUTABLE_NODE_TYPES, "data_news"),
            ),
            self.assertRaises(RuntimeError) as ctx,
        ):
            nodes_pkg._discover()
        self.assertIn("app/workflow/nodes/data_news.py", str(ctx.exception))

    def test_handler_type_mismatch_fails_at_import_time(self):
        bogus = types.ModuleType("app.workflow.nodes.data_news")

        class WrongType(NodeHandler):
            type = "prompt"

        bogus.HANDLER = WrongType()
        with (
            patch.dict(sys.modules, {"app.workflow.nodes.data_news": bogus}),
            patch.object(
                nodes_pkg,
                "NODE_TYPES",
                (*contract_mod.EXECUTABLE_NODE_TYPES, "data_news"),
            ),
            self.assertRaises(RuntimeError) as ctx,
        ):
            nodes_pkg._discover()
        self.assertIn("type='data_news'", str(ctx.exception))
        bogus.HANDLER = object()
        with (
            patch.dict(sys.modules, {"app.workflow.nodes.data_news": bogus}),
            patch.object(
                nodes_pkg,
                "NODE_TYPES",
                (*contract_mod.EXECUTABLE_NODE_TYPES, "data_news"),
            ),
            self.assertRaises(RuntimeError),
        ):
            nodes_pkg._discover()

    def test_unrelated_import_errors_inside_a_node_module_propagate(self):
        broken = types.ModuleType("app.workflow.nodes.data_news")
        with (
            patch.dict(sys.modules, {"app.workflow.nodes.data_news": broken}),
            patch.object(
                nodes_pkg,
                "NODE_TYPES",
                (*contract_mod.EXECUTABLE_NODE_TYPES, "data_news"),
            ),
            patch(
                "app.workflow.nodes.import_module",
                side_effect=ModuleNotFoundError(
                    "No module named 'pandas'", name="pandas"
                ),
            ),
            self.assertRaises(ModuleNotFoundError) as ctx,
        ):
            nodes_pkg._discover()
        self.assertEqual(ctx.exception.name, "pandas")


class MaterialTypeTests(unittest.TestCase):
    def test_material_types_follow_contract_category_and_material_order(self):
        expected = {
            spec.type
            for spec in REGISTRY.values()
            if spec.category == "material"
            and spec.type not in contract_mod.LOWERED_NODE_TYPES
        }
        self.assertEqual(set(material_types()), expected)
        self.assertEqual(material_types(), ("data_factor", "data_api"))
        orders = [HANDLERS[name].material_order for name in material_types()]
        self.assertEqual(orders, sorted(orders))
        self.assertLess(
            HANDLERS["data_factor"].material_order, HANDLERS["data_api"].material_order
        )

    def test_material_handlers_declare_prefix_and_system_extra(self):
        for name in material_types():
            with self.subTest(type=name):
                self.assertTrue(HANDLERS[name].material_prefix)
                self.assertTrue(HANDLERS[name].material_system_extra)
        for name in set(HANDLERS) - set(material_types()):
            with self.subTest(type=name):
                self.assertEqual(HANDLERS[name].material_prefix, "")
                with self.assertRaises(NotImplementedError):
                    HANDLERS[name].collect(
                        [], "", cancel_event=None, deadline=0, tool_timeout_sec=0
                    )
                with self.assertRaises(NotImplementedError):
                    HANDLERS[name].join([])

    def test_default_hooks_are_noops(self):
        base = NodeHandler()
        node = {"id": "x", "type": "prompt", "data": {}}
        self.assertIsNone(base.validate_node(node))
        self.assertIsNone(base.validate_linked(node, None))
        self.assertEqual(base.compile(node, None), {"id": "x"})
        self.assertEqual(base.material_order, 100)

    def test_join_material_lines_projection(self):
        ok = MaterialOutcome(spec={}, line="A：1", ok=True)
        bad = MaterialOutcome(spec={}, line="B 取数失败：超时", ok=False, reason="超时")
        merged = MaterialOutcome(spec={}, line=None, ok=True, merged_into=0)
        self.assertIsNone(join_material_lines([], "全失败"))
        self.assertIsNone(join_material_lines([merged], "全失败"))
        self.assertEqual(
            join_material_lines([ok, bad, merged], "全失败"), "A：1\nB 取数失败：超时"
        )
        self.assertEqual(
            join_material_lines([bad], "全失败"), "全失败\nB 取数失败：超时"
        )
        self.assertEqual(
            join_material_lines([bad, merged], "全失败"), "全失败\nB 取数失败：超时"
        )


class CompileWorkflowTests(unittest.TestCase):
    def load_valid_goldens(self):
        for path in sorted(GOLDEN_DIR.glob("*.json")):
            sample = json.loads(path.read_text(encoding="utf-8"))
            if not sample["expected"].get("ok"):
                continue
            yield path.stem, sample["definition"]

    def test_plan_projection_matches_parse_workflow_on_every_valid_golden(self):
        count = 0
        for name, definition in self.load_valid_goldens():
            with self.subTest(sample=name):
                plan = compile_workflow(definition)
                self.assertIsInstance(plan, WorkflowPlan)
                self.assertEqual(plan.as_legacy_tuple(), parse_workflow(definition))
                count += 1
        self.assertGreater(count, 10)

    def test_plan_nodes_are_topologically_ordered_with_contract_categories(self):
        for name, definition in self.load_valid_goldens():
            with self.subTest(sample=name):
                plan = compile_workflow(definition)
                self.assertEqual(
                    tuple(node.node_id for node in plan.nodes), plan.graph.order
                )
                for node in plan.nodes:
                    self.assertEqual(node.category, REGISTRY[node.type].category)
                    self.assertIsInstance(node.spec, dict)
                self.assertEqual(len(plan.of_type("output")), 1)
                self.assertEqual(plan.output_id, plan.of_type("output")[0].node_id)
                self.assertGreaterEqual(len(plan.of_type("prompt")), 1)
                materials = plan.of_category("material")
                self.assertEqual(
                    {node.type for node in materials} - set(material_types()), set()
                )

    def test_sentinel_specs_keep_script_fields_for_node_results(self):
        definition = {
            "params": {
                "workflow": {
                    "version": 1,
                    "mode": "workflow",
                    "nodes": [
                        {
                            "id": "s",
                            "type": "data_script",
                            "data": {
                                "scriptKey": "market_quote",
                                "params": {"x": 1},
                                "timeoutSec": 20,
                            },
                        },
                        {
                            "id": "g",
                            "type": "gate",
                            "data": {
                                "field": "count",
                                "op": "gt",
                                "value": 0,
                                "onMiss": "silent",
                            },
                        },
                        {"id": "p", "type": "prompt", "data": {"text": "写报告"}},
                        {
                            "id": "o",
                            "type": "output",
                            "data": {"format": "html", "supplement": "x"},
                        },
                    ],
                    "edges": [
                        {"id": "e1", "source": "s", "target": "g"},
                        {"id": "e2", "source": "g", "target": "p"},
                        {"id": "e3", "source": "p", "target": "o"},
                    ],
                }
            }
        }
        plan = compile_workflow(definition)
        specs = {node.node_id: node.spec for node in plan.nodes}
        self.assertEqual(
            specs["s"],
            {
                "id": "s",
                "scriptKey": "market_quote",
                "params": {"x": 1},
                "timeoutSec": 20,
            },
        )
        self.assertEqual(
            specs["g"], {"id": "g", "field": "count", "op": "gt", "value": 0}
        )
        self.assertEqual(specs["p"], {"id": "p", "text": "写报告"})
        self.assertEqual(specs["o"], {"id": "o", "format": "html", "supplement": "x"})
        self.assertEqual(
            plan.contract,
            {"artifact_type": "report", "format": "html", "instructions": "x"},
        )
        self.assertEqual(plan.objective, "写报告")


if __name__ == "__main__":
    unittest.main()
