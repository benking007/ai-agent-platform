"""节点注册表（Phase 1-A）：契约驱动的连线规则必须与被替换的内联矩阵逐对等价。

同时把「前端端口兼容但契约拒绝」的 9 组配对钉住——它们是前端 canConnect 必须额外
拦下的组合，任何增减都应是有意的契约变更（先写 ADR）。
"""

from __future__ import annotations

import copy
import itertools
import json
import unittest

from app.workflow import contract as contract_module
from app.workflow.contract import (
    CONTRACT_PATH,
    ContractError,
    load_contract,
    validate_contract,
)
from app.workflow.registry import (
    ALLOWED_EDGES,
    REGISTRY,
    edge_allowed,
    node_spec,
    palette_types,
    port_compatible,
    singleton_types,
)
from app.workflow_runner import (
    _ALLOWED_WORKFLOW_TYPES,
    _WORKFLOW_EDGE_ERROR,
    parse_workflow,
)

# workflow_runner.parse_workflow 在 Phase 1-A 之前内联的矩阵（bc134b5:740-765），原样保留为基准。
LEGACY_INLINE_MATRIX = frozenset(
    {
        ("prompt", "output"),
        ("data_factor", "prompt"),
        ("data_api", "prompt"),
        ("output", "notify"),
        ("prompt", "notify"),
        ("data_script", "prompt"),
        ("data_script", "gate"),
        ("data_script", "data_script"),
        ("watch", "data_script"),
        ("gate", "prompt"),
        ("gate", "notify"),
        ("gate", "gate"),
        ("gate", "data_script"),
        ("watch", "prompt"),
        ("watch", "notify"),
        # Phase 3：gate 可读材料；branch 选择下游 Harness。
        ("data_api", "gate"),
        ("data_factor", "gate"),
        ("data_script", "branch"),
        ("gate", "branch"),
        ("watch", "branch"),
        ("data_api", "branch"),
        ("data_factor", "branch"),
        ("branch", "prompt"),
    }
)
SIMPLE_PAIRS = frozenset(
    {("product", "indicator"), ("indicator", "trigger"), ("trigger", "prompt")}
)
PORT_ONLY_PAIRS = frozenset(
    {
        ("data_api", "watch"),
        ("data_api", "data_script"),
        ("data_script", "watch"),
        ("gate", "output"),
        ("gate", "watch"),
        ("watch", "output"),
        ("watch", "gate"),
        ("watch", "watch"),
        ("branch", "output"),
        ("branch", "notify"),
        ("branch", "data_script"),
        ("branch", "gate"),
        ("branch", "watch"),
        ("branch", "branch"),
    }
)


def _graph(nodes: list[tuple[str, str, dict]], edges: list[tuple[str, str]]) -> dict:
    return {
        "params": {
            "workflow": {
                "version": 1,
                "mode": "workflow",
                "nodes": [
                    {
                        "id": nid,
                        "type": kind,
                        "position": {"x": 0, "y": 0},
                        "data": data,
                    }
                    for nid, kind, data in nodes
                ],
                "edges": [
                    {"id": f"{src}-{dst}", "source": src, "target": dst}
                    for src, dst in edges
                ],
            }
        }
    }


class RegistryEquivalenceTests(unittest.TestCase):
    def test_every_type_pair_matches_the_legacy_inline_matrix(self):
        for src, dst in itertools.product(_ALLOWED_WORKFLOW_TYPES, repeat=2):
            with self.subTest(edge=f"{src}->{dst}"):
                self.assertIs(
                    edge_allowed(src, dst),
                    (src, dst) in LEGACY_INLINE_MATRIX | SIMPLE_PAIRS,
                )
        self.assertEqual(ALLOWED_EDGES, LEGACY_INLINE_MATRIX | SIMPLE_PAIRS)

    def test_unknown_types_are_never_connectable(self):
        self.assertFalse(edge_allowed("prompt", "unknown"))
        self.assertFalse(edge_allowed("unknown", "prompt"))
        self.assertIsNone(node_spec("unknown"))

    def test_port_compatible_pairs_the_contract_rejects_are_pinned(self):
        compatible = {
            (src, dst)
            for src, dst in itertools.product(_ALLOWED_WORKFLOW_TYPES, repeat=2)
            if port_compatible(src, dst)
        }
        self.assertEqual(
            {
                pair
                for pair in compatible - ALLOWED_EDGES
                if not set(pair) & contract_module.LOWERED_NODE_TYPES
            },
            PORT_ONLY_PAIRS,
        )
        # 反向不成立的组合必须为空：契约允许的边一定端口兼容，否则前端画不出来。
        self.assertEqual(ALLOWED_EDGES - compatible, set())

    def test_registry_shape_matches_product_rules(self):
        self.assertEqual(set(REGISTRY), _ALLOWED_WORKFLOW_TYPES)
        self.assertEqual(singleton_types(), {"prompt", "output"})
        self.assertEqual(
            palette_types(),
            (
                "prompt",
                "data_api",
                "data_factor",
                "data_script",
                "watch",
                "output",
                "notify",
                "product",
                "indicator",
                "trigger",
            ),
        )
        self.assertFalse(REGISTRY["gate"].palette)
        self.assertFalse(REGISTRY["branch"].palette)
        self.assertEqual(REGISTRY["branch"].category, "harness")
        self.assertEqual(REGISTRY["prompt"].category, "harness")
        for name in ("data_script", "gate", "watch"):
            self.assertEqual(REGISTRY[name].category, "sentinel")
        for name in ("data_api", "data_factor"):
            self.assertEqual(REGISTRY[name].category, "material")
            self.assertEqual(REGISTRY[name].accepts_from, frozenset())
        self.assertEqual(
            REGISTRY["watch"].accepts_from, frozenset(), "监听源不接受上游"
        )

    def test_parse_workflow_rejects_port_only_pairs_with_the_edge_error(self):
        base_nodes = [
            ("p", "prompt", {"text": "写一段"}),
            ("o", "output", {"format": "markdown"}),
        ]
        for src, dst in sorted(PORT_ONLY_PAIRS):
            nodes = list(base_nodes)
            extra = []
            for nid, kind in (("a", src), ("b", dst)):
                if kind in {"prompt", "output"}:
                    continue
                extra.append(nid)
                nodes.append((nid, kind, _minimal_data(kind)))
            a = (
                "a"
                if src not in {"prompt", "output"}
                else {"prompt": "p", "output": "o"}[src]
            )
            b = (
                "b"
                if dst not in {"prompt", "output"}
                else {"prompt": "p", "output": "o"}[dst]
            )
            with self.subTest(edge=f"{src}->{dst}"):
                with self.assertRaises(ValueError) as ctx:
                    parse_workflow(_graph(nodes, [("p", "o"), (a, b)]))
                self.assertEqual(str(ctx.exception), _WORKFLOW_EDGE_ERROR)

    def test_parse_workflow_accepts_a_graph_using_every_allowed_pair(self):
        nodes = [
            ("api", "data_api", {"endpoint": "/api/v1/realtime/quotes", "params": {}}),
            ("fac", "data_factor", {"factorKey": "pe_ttm"}),
            ("w", "watch", _minimal_data("watch")),
            ("s1", "data_script", _minimal_data("data_script")),
            ("s2", "data_script", _minimal_data("data_script")),
            ("g1", "gate", _minimal_data("gate")),
            ("g2", "gate", _minimal_data("gate")),
            ("br", "branch", _minimal_data("branch")),
            ("p", "prompt", {"text": "写一段"}),
            ("o", "output", {"format": "markdown"}),
            ("n", "notify", {"channel": "email"}),
        ]
        edges = [
            ("api", "p"),
            ("fac", "p"),
            ("w", "s1"),
            ("w", "p"),
            ("w", "n"),
            ("s1", "s2"),
            ("s1", "g1"),
            ("s1", "p"),
            ("g1", "g2"),
            ("g1", "p"),
            ("g1", "n"),
            ("g2", "s2"),
            ("s2", "p"),
            ("api", "g1"),
            ("fac", "g1"),
            ("s1", "br"),
            ("g1", "br"),
            ("w", "br"),
            ("api", "br"),
            ("fac", "br"),
            ("br", "p"),
            ("p", "o"),
            ("p", "n"),
            ("o", "n"),
        ]
        kinds = {nid: kind for nid, kind, _ in nodes}
        used_pairs = {(kinds[a], kinds[b]) for a, b in edges}
        self.assertEqual(used_pairs, LEGACY_INLINE_MATRIX, "样例图应覆盖全部合法配对")
        objective, contract, factors, apis, notifies = parse_workflow(
            _graph(nodes, edges)
        )
        self.assertEqual(objective, "写一段")
        self.assertEqual(contract["format"], "markdown")
        self.assertEqual(len(factors), 1)
        self.assertEqual(len(apis), 1)
        self.assertEqual(len(notifies), 1)


def _minimal_data(kind: str) -> dict:
    if kind == "data_script":
        return {"scriptKey": "market_quote", "params": {}}
    if kind == "gate":
        return {"field": "last", "op": "gt", "value": 1, "onMiss": "silent"}
    if kind == "watch":
        return {
            "scriptKey": "market_quote",
            "params": {},
            "intervalSec": 60,
            "field": "last",
            "op": "gt",
            "value": 1,
            "action": "trigger_run",
        }
    if kind == "data_api":
        return {"endpoint": "/api/v1/realtime/quotes", "params": {}}
    if kind == "data_factor":
        return {"factorKey": "pe_ttm"}
    if kind == "notify":
        return {"channel": "email"}
    if kind == "branch":
        return {
            "cases": [
                {"when": {"trigger": "watch"}, "target": "p"},
                {"when": {"default": True}, "target": "p"},
            ]
        }
    raise AssertionError(kind)


class ContractValidationTests(unittest.TestCase):
    def setUp(self):
        self.raw = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))

    def test_shipped_contract_loads_and_module_constants_mirror_it(self):
        loaded = load_contract()
        self.assertEqual(loaded, self.raw)
        self.assertEqual(contract_module.NODE_TYPES, tuple(self.raw["node_types"]))
        self.assertEqual(
            contract_module.SENTINEL_TYPES, set(self.raw["sentinel"]["types"])
        )
        self.assertEqual(contract_module.OPS, set(self.raw["sentinel"]["ops"]))
        self.assertEqual(
            contract_module.NOTIFY_CHANNELS, set(self.raw["notify_channels"])
        )

    def _mutated(self, mutate) -> dict:
        raw = copy.deepcopy(self.raw)
        mutate(raw)
        return raw

    def test_structural_defects_are_rejected(self):
        cases = {
            "unknown lowering": lambda r: r["node_types"]["product"].update(
                {"lowering": "unknown"}
            ),
            "missing display schema": lambda r: r["node_types"]["product"].pop(
                "data_schema"
            ),
            "invalid display required": lambda r: r["node_types"]["product"][
                "data_schema"
            ]["required"].append("missing"),
            "unknown upstream": lambda r: r["node_types"]["prompt"][
                "accepts_from"
            ].append("ghost"),
            "unknown port type": lambda r: r["node_types"]["prompt"]["ports"][
                "inputs"
            ].append("blob"),
            "accepts without input port": lambda r: r["node_types"]["data_api"][
                "accepts_from"
            ].append("prompt"),
            "sentinel type not sentinel category": lambda r: r["sentinel"][
                "types"
            ].append("prompt"),
            "orphan sentinel category": lambda r: r["node_types"]["output"].update(
                {"category": "sentinel"}
            ),
            "compare ops outside ops": lambda r: r["sentinel"][
                "compare_field_ops"
            ].append("regex"),
            "default interval below minimum": lambda r: r["sentinel"]["watch"].update(
                {"default_interval_sec": 1}
            ),
            "default action not an action": lambda r: r["sentinel"]["watch"].update(
                {"default_action": "email"}
            ),
            "unsupported schema version": lambda r: r.update({"schema_version": 99}),
            "duplicate op": lambda r: r["sentinel"]["ops"].append("eq"),
            # data_api 策略节（ADR-0002）
            "data_api prefix without trailing slash": lambda r: r["data_api"].update(
                {"path_prefix": "/api/v1"}
            ),
            "post allowlist outside prefix": lambda r: r["data_api"][
                "post_allow_exact"
            ].append("/flash/latest"),
            "post allowlist with template": lambda r: r["data_api"][
                "post_allow_exact"
            ].append("/api/v1/x/{id}"),
            "post prefix without trailing slash": lambda r: r["data_api"][
                "post_allow_prefixes"
            ].append("/api/v1/tools"),
            "deny segment not a segment": lambda r: r["data_api"][
                "deny_segments"
            ].append("a/b"),
            "invalid segment regex": lambda r: r["data_api"].update(
                {"path_segment_pattern": "["}
            ),
            "param regex without capture group": lambda r: r["data_api"].update(
                {"path_param_pattern": "^\\{[a-z]+\\}$"}
            ),
            "unknown inference category": lambda r: r["data_api"][
                "path_param_inference"
            ].update({"sector": ["sector_id"]}),
            "inference name in two categories": lambda r: r["data_api"][
                "path_param_inference"
            ]["date"].append("code"),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name), self.assertRaises(ContractError):
                validate_contract(self._mutated(mutate))

    def test_missing_file_is_a_contract_error(self):
        with self.assertRaises(ContractError):
            load_contract(CONTRACT_PATH.with_name("does-not-exist.json"))


if __name__ == "__main__":
    unittest.main()
