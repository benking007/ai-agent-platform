"""工作流图结构层（Phase 1-C 第一刀）。

只回答「图长什么样」：信封解析、节点 / 连线形状校验、连线是否被契约允许、邻接、
可达、拓扑序。**产品规则**（需要几个提示词 / 输出、材料必须进提示词、通知是终端、
gate 需要上游脚本……）在 ``app.workflow.plan``，按 ``NodeHandler`` 分派到
``nodes/<type>.py``。

解析分两步，中间留给产品层做「只看节点」的校验，以保持既有报错先后次序
（``tests/test_workflow_parse_golden.py`` 逐字节钉死）：

    nodes = parse_graph_nodes(definition, validate_node=...)   # 信封 + 节点
    ... 角色数量 / 保存期路径形状等只看节点的规则 ...
    graph = link_graph_edges(nodes, edge_allowed=...)           # 连线 + 邻接 + 拓扑序

``topological_order`` 是全仓唯一的 Kahn 实现：``workflow_sentinels.ordered_nodes`` 与
spec 排序都经由它，避免两份排序算法在并列节点上给出不同顺序。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from . import contract as _contract
from .migrate import migrate_graph

# 文案里的类型顺序是历史对外文案，不跟契约键序（面板顺序）走；集合内容由测试与契约对齐。
UNSUPPORTED_NODES = "工作流包含不支持的节点类型；支持 prompt/output/data_factor/data_api/notify/data_script/gate/watch/branch/product/indicator/trigger"
EDGE_ERROR = "工作流连线无效：仅支持 数据接口/因子 → 提示词 → 输出 → 通知，以及 提示词 → 通知，不能有环或悬空引用"
GRAPH_MISSING = "工作流图缺失或版本无效"
GRAPH_MODE = "工作流 mode 必须为 workflow"
NODES_EDGES_INVALID = "工作流 nodes/edges 无效"
NODE_INVALID = "工作流节点无效"
NODE_ID_INVALID = "工作流节点 id 缺失或重复"
NODE_DATA_INVALID = "工作流节点 data 必须是对象"
EDGE_INVALID = "工作流连线无效"
EDGE_FIELDS_MISSING = "工作流连线 id/source/target 缺失"
EDGE_HANDLE_INVALID = "工作流连线端口无效"
EDGE_DUPLICATE = "工作流连线重复"
EDGE_FANOUT = "工作流同一节点到同类型节点只能有一条出边"
CYCLE = "工作流连线无效：不能有环"

NodeValidator = Callable[[dict], None]
EdgePolicy = Callable[[str, str], bool]


def topological_order(
    node_ids: Iterable[str],
    adjacency: Mapping[str, Iterable[str]],
    *,
    cycle_error: str = CYCLE,
) -> tuple[str, ...]:
    """Kahn 拓扑序：源点按输入顺序、后继按连线顺序，与历史实现逐位一致。"""
    ids = list(node_ids)
    incoming = dict.fromkeys(ids, 0)
    for source in ids:
        for dest in adjacency.get(source) or ():
            if dest in incoming:
                incoming[dest] += 1
    queue = deque(node_id for node_id in ids if not incoming[node_id])
    order: list[str] = []
    while queue:
        node_id = queue.popleft()
        order.append(node_id)
        for dest in adjacency.get(node_id) or ():
            if dest not in incoming:
                continue
            incoming[dest] -= 1
            if not incoming[dest]:
                queue.append(dest)
    if len(order) != len(ids):
        raise ValueError(cycle_error)
    return tuple(order)


def reaches(
    adjacency: Mapping[str, Iterable[str]], start: str, accept: set[str]
) -> bool:
    seen = {start}
    stack = [start]
    while stack:
        current = stack.pop()
        if current in accept:
            return True
        for nxt in adjacency.get(current) or ():
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return False


@dataclass(frozen=True)
class GraphNodes:
    """信封与节点已通过形状校验；连线尚未处理。"""

    raw: Mapping[str, Any]
    nodes: tuple[dict, ...]
    by_id: Mapping[str, dict]

    def of_type(self, node_type: str) -> list[dict]:
        return [node for node in self.nodes if node["type"] == node_type]

    def ids_of_type(self, *node_types: str) -> set[str]:
        wanted = set(node_types)
        return {node["id"] for node in self.nodes if node["type"] in wanted}


@dataclass(frozen=True)
class WorkflowGraph(GraphNodes):
    """节点 + 合法连线 + 邻接 + 拓扑序。"""

    edges: tuple[dict, ...]
    adjacency: Mapping[str, tuple[str, ...]]
    order: tuple[str, ...]

    def successors(self, node_id: str) -> tuple[str, ...]:
        return self.adjacency.get(node_id) or ()

    def reaches(self, start: str, accept: set[str]) -> bool:
        return reaches(self.adjacency, start, accept)

    def predecessor_types(self, node_id: str) -> set[str]:
        return {
            self.by_id[source]["type"]
            for source, dests in self.adjacency.items()
            if node_id in dests
        }

    def nodes_in_order(self) -> list[dict]:
        return [self.by_id[node_id] for node_id in self.order]

    def specs_in_order(
        self, node_type: str, spec_fn: Callable[[dict], dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return [
            spec_fn(self.by_id[node_id])
            for node_id in self.order
            if self.by_id[node_id]["type"] == node_type
        ]


def parse_graph_nodes(
    definition: Mapping[str, Any] | None,
    *,
    validate_node: NodeValidator,
    lower: bool = True,
) -> GraphNodes:
    """第一步：信封（version / mode / nodes / edges 形状）与每个节点的形状与类型。"""
    params = (definition or {}).get("params") or {}
    original = params.get("workflow") if isinstance(params, dict) else None
    if not isinstance(original, dict):
        raise ValueError(GRAPH_MISSING)  # noqa: TRY004 - preserve public parse error
    if lower:
        from .lowering import lower_graph

        original = lower_graph(original)
    graph = migrate_graph(original)
    if graph.get("version") != _contract.GRAPH_VERSION:
        raise ValueError(GRAPH_MISSING)
    if graph.get("mode") != _contract.GRAPH_MODE:
        raise ValueError(GRAPH_MODE)
    nodes, edges = graph.get("nodes"), graph.get("edges")
    if not isinstance(nodes, list) or not nodes or not isinstance(edges, list):
        raise ValueError(NODES_EDGES_INVALID)
    by_id: dict[str, dict] = {}
    for node in nodes:
        if not isinstance(node, dict):
            raise TypeError(NODE_INVALID)
        if node.get("type") not in _contract.ALLOWED_NODE_TYPES:
            raise ValueError(UNSUPPORTED_NODES)
        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id.strip() or node_id in by_id:
            raise ValueError(NODE_ID_INVALID)
        if not isinstance(node.get("data"), dict):
            raise TypeError(NODE_DATA_INVALID)
        validate_node(node)
        by_id[node_id] = node
    return GraphNodes(raw=graph, nodes=tuple(nodes), by_id=MappingProxyType(by_id))


def link_graph_edges(nodes: GraphNodes, *, edge_allowed: EdgePolicy) -> WorkflowGraph:
    """第二步：连线形状、去重、端点存在、契约允许、同类型出边唯一；随后邻接与拓扑序。"""
    edges = nodes.raw["edges"]
    outgoing_used: set[tuple[str, str]] = set()
    signatures: set[tuple[str, str | None, str, str | None]] = set()
    edge_ids: set[str] = set()
    adjacency: dict[str, list[str]] = {node_id: [] for node_id in nodes.by_id}
    for edge in edges:
        if not isinstance(edge, dict):
            raise TypeError(EDGE_INVALID)
        source, target, edge_id = edge.get("source"), edge.get("target"), edge.get("id")
        if not all(isinstance(v, str) and v for v in (source, target, edge_id)):
            raise ValueError(EDGE_FIELDS_MISSING)
        source_handle, target_handle = (
            edge.get("sourceHandle"),
            edge.get("targetHandle"),
        )
        if any(
            h is not None and not isinstance(h, str)
            for h in (source_handle, target_handle)
        ):
            raise ValueError(EDGE_HANDLE_INVALID)
        signature = (source, source_handle, target, target_handle)
        if edge_id in edge_ids or signature in signatures:
            raise ValueError(EDGE_DUPLICATE)
        if source not in nodes.by_id or target not in nodes.by_id:
            raise ValueError(EDGE_ERROR)
        dst_type = nodes.by_id[target]["type"]
        if not edge_allowed(nodes.by_id[source]["type"], dst_type):
            raise ValueError(EDGE_ERROR)
        # 同一节点到同一类型只能一条出边；提示词可同时分叉到输出与通知。
        outgoing_key = (source, dst_type)
        if outgoing_key in outgoing_used and nodes.by_id[source]["type"] != "branch":
            raise ValueError(EDGE_FANOUT)
        outgoing_used.add(outgoing_key)
        signatures.add(signature)
        edge_ids.add(edge_id)
        adjacency[source].append(target)
    frozen = MappingProxyType({key: tuple(value) for key, value in adjacency.items()})
    order = topological_order(nodes.by_id, frozen)
    return WorkflowGraph(
        raw=nodes.raw,
        nodes=nodes.nodes,
        by_id=nodes.by_id,
        edges=tuple(edges),
        adjacency=frozen,
        order=order,
    )
