"""工作流编译：定义 → ``WorkflowPlan``（图 + 目标 + 成稿契约 + 按拓扑序的节点计划）。

分层：``graph.py`` 回答「图长什么样」；本模块把**产品规则**按 ``NodeHandler`` 钩子
分派到 ``nodes/<type>.py``，自己只保留两条图级规则（基数、报错优先级）。执行期
（``kernel.py``）只消费 ``WorkflowPlan``，不再回头读原始节点。

报错优先级（保存期 422 只返回第一条）与抽取前的 ``parse_workflow`` 保持一致，
由 ``tests/test_workflow_parse_golden.py`` 逐字节钉住：

1. 信封 / 节点形状 / 节点自身字段（``validate_node``，按节点输入顺序）
2. 基数：至少一个提示词、恰好一个输出
3. 连线形状与契约允许（``graph.link_graph_edges``）
4. 图内位置约束（``validate_linked``），按 ``LINKED_RULE_PRECEDENCE`` 分组、组内按节点输入顺序
5. 提示词正文、输出契约（``compile_objective`` / ``compile_contract``）
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import graph as _graph
from .nodes import HANDLERS, handler
from .nodes import output as _output_node
from .nodes import prompt as _prompt_node
from .registry import REGISTRY, edge_allowed

HARNESS_CARDINALITY = "工作流需要提示词节点和且仅有一个输出节点"

# 历史报错优先级：哨兵（gate 上游脚本 / 必须有下游）→ 提示词 → 因子 → 数据接口 → 输出 → 通知。
# 同组内按节点在定义里的输入顺序。改动这里会改变多缺陷图的首条报错，需先更新黄金样本。
LINKED_RULE_PRECEDENCE: tuple[tuple[str, ...], ...] = (
    ("data_script", "gate", "watch", "branch"),
    ("prompt",),
    ("data_factor",),
    ("data_api",),
    ("output",),
    ("notify",),
)


@dataclass(frozen=True)
class NodePlan:
    node_id: str
    type: str
    category: str
    spec: dict[str, Any]


@dataclass(frozen=True)
class WorkflowPlan:
    graph: _graph.WorkflowGraph
    objective: str
    contract: dict[str, Any]
    nodes: tuple[NodePlan, ...]

    def of_type(self, *node_types: str) -> list[NodePlan]:
        wanted = set(node_types)
        return [plan for plan in self.nodes if plan.type in wanted]

    def of_category(self, category: str) -> list[NodePlan]:
        return [plan for plan in self.nodes if plan.category == category]

    def specs(self, node_type: str) -> list[dict[str, Any]]:
        return [plan.spec for plan in self.nodes if plan.type == node_type]

    @property
    def output_id(self) -> str:
        return self.of_type("output")[0].node_id

    def as_legacy_tuple(self) -> tuple[str, dict, list[dict], list[dict], list[dict]]:
        """``parse_workflow`` 的 5 元组投影（黄金样本钉死的对外形状）。"""
        return (
            self.objective,
            self.contract,
            self.specs("data_factor"),
            self.specs("data_api"),
            self.specs("notify"),
        )


def _validate_node(node: dict) -> None:
    handler(node["type"]).validate_node(node)


def compile_workflow(definition: Mapping[str, Any] | None) -> WorkflowPlan:
    parsed = _graph.parse_graph_nodes(definition, validate_node=_validate_node)
    prompts = parsed.of_type("prompt")
    outputs = parsed.of_type("output")
    if not prompts or len(outputs) != 1:
        raise ValueError(HARNESS_CARDINALITY)
    graph = _graph.link_graph_edges(parsed, edge_allowed=edge_allowed)
    for group in LINKED_RULE_PRECEDENCE:
        for node in graph.nodes:
            if node["type"] in group:
                HANDLERS[node["type"]].validate_linked(node, graph)
    objective = _prompt_node.compile_objective(graph)
    contract = _output_node.compile_contract(outputs[0], definition)
    nodes = tuple(
        NodePlan(
            node_id=node_id,
            type=node["type"],
            category=REGISTRY[node["type"]].category,
            spec=HANDLERS[node["type"]].compile(node, graph),
        )
        for node_id in graph.order
        for node in (graph.by_id[node_id],)
    )
    return WorkflowPlan(
        graph=graph, objective=objective, contract=contract, nodes=nodes
    )


def parse_workflow(
    definition: dict,
) -> tuple[str, dict, list[dict], list[dict], list[dict]]:
    """校验 v1 图并返回 (目标, 成稿契约, 因子 spec, 数据接口 spec, 通知 spec)。

    图语义：
    - data_api / data_factor 是材料源，必须进入 prompt，执行阶段先行取数后注入 writer。
    - notify 是终端节点：允许 output / prompt → notify，成稿后统一发送。
    """
    return compile_workflow(definition).as_legacy_tuple()
