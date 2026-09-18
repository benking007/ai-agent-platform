"""图结构层 ``app.workflow.graph``（Phase 1-C 第一刀）的单元测试。

产品规则的等价性由 ``tests/test_workflow_parse_golden.py`` 钉死；这里只测图层自身：
拓扑序与历史两份 Kahn 实现逐位一致、可达、两步解析的报错次序、邻接不可变。
"""

from __future__ import annotations

import json
import random
import unittest
from collections import deque
from pathlib import Path

from app.workflow import graph as graph_layer
from app.workflow.registry import edge_allowed
from app.workflow_sentinels import ordered_nodes, validate_node

GOLDEN_DIR = Path(__file__).resolve().parent / "fixtures" / "workflow" / "golden"


def _legacy_ordered_ids(node_ids: list[str], adj: dict[str, list[str]]) -> list[str]:
    """workflow_sentinels.ordered_nodes 抽取前的实现（deque 版 Kahn）。"""
    incoming = dict.fromkeys(node_ids, 0)
    for source in node_ids:
        for dest in adj[source]:
            incoming[dest] += 1
    queue = deque(key for key in node_ids if not incoming[key])
    out = []
    while queue:
        key = queue.popleft()
        out.append(key)
        for dest in adj[key]:
            incoming[dest] -= 1
            if not incoming[dest]:
                queue.append(dest)
    if len(out) != len(node_ids):
        raise ValueError("cycle")
    return out


def _legacy_runner_order(node_ids: list[str], adj: dict[str, list[str]]) -> list[str]:
    """workflow_runner._typed_specs_in_topo_order 抽取前的实现（list+cursor 版 Kahn）。"""
    indeg = dict.fromkeys(node_ids, 0)
    for dests in adj.values():
        for dest in dests:
            indeg[dest] += 1
    queue = [node_id for node_id in node_ids if indeg[node_id] == 0]
    order: list[str] = []
    cursor = 0
    while cursor < len(queue):
        node_id = queue[cursor]
        cursor += 1
        order.append(node_id)
        for dest in adj.get(node_id) or []:
            indeg[dest] -= 1
            if indeg[dest] == 0:
                queue.append(dest)
    if len(order) != len(node_ids):
        raise ValueError("cycle")
    return order


def _random_dag(
    rng: random.Random, size: int
) -> tuple[list[str], dict[str, list[str]]]:
    ids = [f"n{i}" for i in range(size)]
    rng.shuffle(ids)
    rank = {node_id: index for index, node_id in enumerate(ids)}
    adj: dict[str, list[str]] = {node_id: [] for node_id in ids}
    listing = list(ids)
    rng.shuffle(listing)  # 节点输入顺序与拓扑等级无关
    for source in listing:
        for target in listing:
            if rank[source] < rank[target] and rng.random() < 0.3:
                adj[source].append(target)
    return listing, adj


class TopologicalOrderTests(unittest.TestCase):
    def test_matches_both_legacy_kahn_implementations_on_random_dags(self):
        rng = random.Random(20260918)
        for _ in range(300):
            ids, adj = _random_dag(rng, rng.randint(1, 9))
            with self.subTest(ids=ids, adj=adj):
                got = list(graph_layer.topological_order(ids, adj))
                self.assertEqual(got, _legacy_ordered_ids(ids, adj))
                self.assertEqual(got, _legacy_runner_order(ids, adj))

    def test_cycle_raises_the_historical_message(self):
        with self.assertRaises(ValueError) as ctx:
            graph_layer.topological_order(["a", "b"], {"a": ["b"], "b": ["a"]})
        self.assertEqual(str(ctx.exception), "工作流连线无效：不能有环")
        with self.assertRaises(ValueError) as ctx:
            graph_layer.topological_order(["a"], {"a": ["a"]}, cycle_error="loop")
        self.assertEqual(str(ctx.exception), "loop")

    def test_unknown_successors_are_ignored(self):
        self.assertEqual(
            graph_layer.topological_order(["a", "b"], {"a": ["ghost", "b"]}), ("a", "b")
        )

    def test_ordered_nodes_delegates_to_the_graph_layer_on_golden_graphs(self):
        checked = 0
        for path in sorted(GOLDEN_DIR.glob("valid_*.json")):
            graph = json.loads(path.read_text(encoding="utf-8"))["definition"][
                "params"
            ]["workflow"]
            parsed = graph_layer.parse_graph_nodes(
                {"params": {"workflow": graph}}, validate_node=validate_node
            )
            linked = graph_layer.link_graph_edges(parsed, edge_allowed=edge_allowed)
            self.assertEqual(
                [node["id"] for node in ordered_nodes(graph)],
                list(linked.order),
                path.stem,
            )
            checked += 1
        self.assertGreater(checked, 5)


class ReachabilityTests(unittest.TestCase):
    def test_reaches_follows_edges_and_accepts_start(self):
        adj = {"a": ["b"], "b": ["c"], "c": [], "d": ["a"]}
        self.assertTrue(graph_layer.reaches(adj, "a", {"c"}))
        self.assertTrue(graph_layer.reaches(adj, "a", {"a"}))
        self.assertFalse(graph_layer.reaches(adj, "c", {"a"}))
        self.assertFalse(graph_layer.reaches(adj, "b", {"d"}))
        self.assertFalse(graph_layer.reaches({}, "x", {"y"}))


def _definition(nodes, edges):
    return {
        "params": {
            "workflow": {
                "version": 1,
                "mode": "workflow",
                "nodes": nodes,
                "edges": edges,
            }
        }
    }


def _node(node_id, kind, data):
    return {"id": node_id, "type": kind, "data": data}


def _edge(source, target, edge_id=None, **handles):
    return {
        "id": edge_id or f"{source}-{target}",
        "source": source,
        "target": target,
        **handles,
    }


BASE_NODES = [
    _node("a", "data_api", {"endpoint": "/api/v1/x", "params": {}}),
    _node("p", "prompt", {"text": "报告"}),
    _node("o", "output", {"format": "markdown"}),
]


class TwoStepParseTests(unittest.TestCase):
    def test_parse_graph_nodes_exposes_typed_views(self):
        parsed = graph_layer.parse_graph_nodes(
            _definition(BASE_NODES, []), validate_node=validate_node
        )
        self.assertEqual([n["id"] for n in parsed.of_type("prompt")], ["p"])
        self.assertEqual(parsed.ids_of_type("data_api", "output"), {"a", "o"})
        self.assertEqual(set(parsed.by_id), {"a", "p", "o"})
        with self.assertRaises(TypeError):
            parsed.by_id["ghost"] = {}  # type: ignore[index]

    def test_node_errors_precede_edge_errors(self):
        # 节点缺 data 与连线引用未知节点同时存在：节点错误先报（两步解析的语义）。
        bad = _definition(
            [_node("a", "data_api", []), *BASE_NODES[1:]], [_edge("ghost", "p")]
        )
        with self.assertRaises(TypeError) as ctx:
            graph_layer.parse_graph_nodes(bad, validate_node=validate_node)
        self.assertEqual(str(ctx.exception), graph_layer.NODE_DATA_INVALID)

    def test_link_graph_edges_builds_immutable_adjacency_and_order(self):
        parsed = graph_layer.parse_graph_nodes(
            _definition(BASE_NODES, [_edge("p", "o"), _edge("a", "p")]),
            validate_node=validate_node,
        )
        graph = graph_layer.link_graph_edges(parsed, edge_allowed=edge_allowed)
        self.assertEqual(graph.successors("a"), ("p",))
        self.assertEqual(graph.successors("o"), ())
        self.assertEqual(graph.order, ("a", "p", "o"))
        self.assertEqual(graph.predecessor_types("p"), {"data_api"})
        self.assertEqual(graph.predecessor_types("a"), set())
        self.assertEqual(
            graph.specs_in_order("data_api", lambda node: node["id"]), ["a"]
        )
        self.assertEqual([n["id"] for n in graph.nodes_in_order()], ["a", "p", "o"])
        with self.assertRaises(TypeError):
            graph.adjacency["a"] = ("o",)  # type: ignore[index]

    def test_edge_rules_raise_the_historical_messages(self):
        cases = {
            graph_layer.EDGE_INVALID: (TypeError, ["a-p", _edge("p", "o")]),
            graph_layer.EDGE_FIELDS_MISSING: (
                ValueError,
                [{"id": "e", "source": "a", "target": ""}, _edge("p", "o")],
            ),
            graph_layer.EDGE_HANDLE_INVALID: (
                ValueError,
                [_edge("a", "p", targetHandle=3), _edge("p", "o")],
            ),
            graph_layer.EDGE_DUPLICATE: (
                ValueError,
                [_edge("a", "p", "e1"), _edge("a", "p", "e2"), _edge("p", "o")],
            ),
            graph_layer.EDGE_ERROR: (ValueError, [_edge("a", "o"), _edge("p", "o")]),
            graph_layer.CYCLE: (ValueError, [_edge("a", "p"), _edge("p", "o")]),
        }
        for message, (error_type, edges) in cases.items():
            if message == graph_layer.CYCLE:
                nodes = [
                    _node(
                        "s1", "data_script", {"scriptKey": "market_quote", "params": {}}
                    ),
                    _node(
                        "s2", "data_script", {"scriptKey": "market_quote", "params": {}}
                    ),
                    *BASE_NODES,
                ]
                edges = [_edge("s1", "s2"), _edge("s2", "s1"), *edges]
            else:
                nodes = BASE_NODES
            parsed = graph_layer.parse_graph_nodes(
                _definition(nodes, edges), validate_node=validate_node
            )
            with self.subTest(message=message), self.assertRaises(error_type) as ctx:
                graph_layer.link_graph_edges(parsed, edge_allowed=edge_allowed)
            self.assertEqual(str(ctx.exception), message)

    def test_fanout_to_same_type_is_rejected_but_prompt_may_branch(self):
        nodes = [
            *BASE_NODES,
            _node("n1", "notify", {"channel": "email"}),
            _node("n2", "notify", {"channel": "feishu"}),
        ]
        ok = graph_layer.link_graph_edges(
            graph_layer.parse_graph_nodes(
                _definition(
                    nodes,
                    [
                        _edge("a", "p"),
                        _edge("p", "o"),
                        _edge("p", "n1"),
                        _edge("o", "n2"),
                    ],
                ),
                validate_node=validate_node,
            ),
            edge_allowed=edge_allowed,
        )
        self.assertEqual(ok.successors("p"), ("o", "n1"))
        with self.assertRaises(ValueError) as ctx:
            graph_layer.link_graph_edges(
                graph_layer.parse_graph_nodes(
                    _definition(
                        nodes,
                        [
                            _edge("a", "p"),
                            _edge("p", "o"),
                            _edge("p", "n1"),
                            _edge("p", "n2"),
                        ],
                    ),
                    validate_node=validate_node,
                ),
                edge_allowed=edge_allowed,
            )
        self.assertEqual(str(ctx.exception), graph_layer.EDGE_FANOUT)


if __name__ == "__main__":
    unittest.main()
