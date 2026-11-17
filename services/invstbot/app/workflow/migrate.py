"""GraphSchema v2 迁移器（Phase 3）：v1 读取处即升级，幂等，不改调用方的 definition。

信封 ``version`` 仍为契约 ``graph.version``（当前 1），新增实例字段
``graph_schema_version``（2）与图级 ``inputs``、节点 ``spec_version``。
保存路径在校验通过后把迁移结果写回 definition。
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

GRAPH_SCHEMA_V2 = 2
NODE_SPEC_VERSION = 1


def migrate_graph(graph: Mapping[str, Any] | None) -> dict[str, Any]:
    """v1 → v2，已是 v2 则只补缺省字段。返回深拷贝，不改入参。"""
    if not isinstance(graph, Mapping):
        raise TypeError("workflow graph 必须是对象")
    raw = copy.deepcopy(dict(graph))
    raw["graph_schema_version"] = GRAPH_SCHEMA_V2
    if not isinstance(raw.get("inputs"), dict):
        raw["inputs"] = {}
    nodes = raw.get("nodes")
    if isinstance(nodes, list):
        for node in nodes:
            if isinstance(node, dict) and not isinstance(node.get("spec_version"), int):
                node["spec_version"] = NODE_SPEC_VERSION
    return raw


def persist_migrated_graph(definition: dict[str, Any] | None) -> dict[str, Any] | None:
    """保存期写回：把 ``params.workflow`` 换成迁移后的 v2 图。"""
    if not isinstance(definition, dict):
        return definition
    params = definition.get("params")
    if not isinstance(params, dict):
        return definition
    graph = params.get("workflow")
    if not isinstance(graph, dict):
        return definition
    params["workflow"] = migrate_graph(graph)
    return definition
