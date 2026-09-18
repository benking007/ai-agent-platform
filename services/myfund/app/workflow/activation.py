"""激活集合：一张图两种触发（定时/手动 vs watch）时，决定哪些节点参与本次 run。

- watch 触发：只执行被命中的那个 watch 节点，材料节点全部跳过。
- 定时 / 手动：有「数据分支」（材料节点，或不经 watch 即可从源点到达提示词/输出）时，
  执行除 watch 外的全部哨兵；否则不限制（``eligible is None``）。
"""

from __future__ import annotations

from typing import Any

from . import contract as _contract

MATERIAL_TYPES = frozenset({"data_api", "data_factor"})
DATA_BRANCH_TYPES = frozenset({"data_script", "data_api", "data_factor"})
WATCH_NODE_REQUIRED = "watch 触发必须指定有效的 watch_node_id"


def has_data_branch(graph: dict) -> bool:
    """有材料节点，或存在一条不经 watch 的源点 → 提示词/输出 路径。"""
    nodes = {node["id"]: node for node in graph["nodes"]}
    if any(node["type"] in DATA_BRANCH_TYPES for node in nodes.values()):
        return True
    children = {key: [] for key in nodes}
    targets = set()
    for edge in graph["edges"]:
        children[edge["source"]].append(edge["target"])
        targets.add(edge["target"])
    pending = list(nodes.keys() - targets)
    seen = set()
    while pending:
        key = pending.pop()
        if key in seen or nodes[key]["type"] == "watch":
            continue
        seen.add(key)
        if nodes[key]["type"] in {"prompt", "output"}:
            return True
        pending.extend(children[key])
    return False


def workflow_activation(
    definition: dict, trigger: str, watch_node_id: str | None = None
) -> tuple[set[str] | None, dict[str, Any]]:
    from ..workflow_sentinels import workflow_graph

    graph = workflow_graph(definition)
    sentinels = [n for n in graph["nodes"] if n["type"] in _contract.SENTINEL_TYPES]
    materials = [n["id"] for n in graph["nodes"] if n["type"] in MATERIAL_TYPES]
    eligible = None
    if trigger == "watch":
        if not any(
            n["id"] == watch_node_id and n["type"] == "watch" for n in sentinels
        ):
            raise ValueError(WATCH_NODE_REQUIRED)
        eligible = {watch_node_id}
    elif trigger in {"schedule", "manual"} and has_data_branch(graph):
        eligible = {n["id"] for n in sentinels if n["type"] != "watch"}
    return eligible, {
        "trigger": trigger,
        "watchNodeId": watch_node_id,
        "eligible": [
            n["id"] for n in sentinels if eligible is None or n["id"] in eligible
        ],
        "materialEligible": [] if trigger == "watch" else materials,
        "skipped": [
            n["id"]
            for n in sentinels
            if eligible is not None and n["id"] not in eligible
        ]
        + (materials if trigger == "watch" else []),
    }
