"""Compile presentation chains on a copy; persisted graphs keep their user nodes."""

from __future__ import annotations

import copy
import json
import math
from functools import lru_cache

from .contract import CONTRACT, CONTRACT_PATH, LOWERED_NODE_TYPES


@lru_cache(maxsize=2)
def indicator_fields(kind="stock") -> dict:
    script = "metals_snapshot" if kind == "metal" else "tech_snapshot"
    path = CONTRACT_PATH.parent.parent / f"templates/task_scripts/{script}.json"
    return {item["path"]: item for item in json.loads(path.read_text())["outputs"]}


def _number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _indicator_family(field_name: str) -> str:
    """Route by output family: metal fields → metals_snapshot, stock fields → tech_snapshot."""
    metal_item = indicator_fields("metal").get(field_name)
    if metal_item and metal_item.get("role") != "meta":
        return "metal"
    if field_name in indicator_fields():
        return "stock"
    raise ValueError("indicator.field 与产品类型不匹配")


def validate_display_node(node: dict) -> None:
    kind, data = node["type"], node["data"]
    if kind not in LOWERED_NODE_TYPES:
        return
    schema = CONTRACT["node_types"][kind]["data_schema"]
    if set(data) - set(schema["properties"]) or set(schema["required"]) - set(data):
        raise ValueError(f"{kind} 配置缺少必填项或含未知项")
    for key, spec in schema["properties"].items():
        if key not in data:
            continue
        value = data[key]
        if spec.get("type") == "string" and (
            not isinstance(value, str) or not value.strip()
        ):
            raise ValueError(f"{kind}.{key} 必须是非空文本")
        if spec.get("type") == "integer" and (
            type(value) is not int
            or value < spec.get("minimum", 0)
            or value > spec.get("maximum", math.inf)
        ):
            raise ValueError(f"{kind}.{key} 整数超出范围")
        if spec.get("type") == "boolean" and type(value) is not bool:
            raise ValueError(f"{kind}.{key} 必须是布尔值")
        if "enum" in spec and value not in spec["enum"]:
            raise ValueError(f"{kind}.{key} 无效")
    if kind == "product":
        from templates.task_scripts._common import normalize_security

        normalize_security(data["symbol"])
    if kind == "indicator":
        field = {**indicator_fields(), **indicator_fields("metal")}.get(data["field"])
        if field is None:
            raise ValueError("indicator.field 不在产品指标列表中")
        op, value = data["op"], data["value"]
        if field["type"] == "number":
            if not _number(value):
                raise ValueError("indicator.value 必须是有限数值")
            if op in {"between", "not_between"} and (
                not _number(data.get("value2")) or value > data["value2"]
            ):
                raise ValueError("indicator.value/value2 必须是数值且下界 ≤ 上界")
        elif op not in {"eq", "ne"} or not isinstance(value, str) or not value.strip():
            raise ValueError("indicator 状态条件必须选择等于或不等于及有效内容")
        elif field.get("options") and value not in {
            item["value"] for item in field["options"]
        }:
            raise ValueError("indicator.value 不在可选状态中")


def lower_graph(original: dict) -> dict:
    """product → indicator → trigger → prompt becomes two independent sources.

    Product keeps its ID as data_script; trigger keeps its ID as watch (stable
    signal history/quota). Both feed the original prompt. Indicator is absorbed.
    Ordinary graphs are returned untouched, making lowering strictly idempotent.
    """
    nodes = original.get("nodes")
    if not isinstance(nodes, list) or not any(
        isinstance(n, dict) and n.get("type") in LOWERED_NODE_TYPES for n in nodes
    ):
        return original
    from .graph import link_graph_edges, parse_graph_nodes
    from .registry import edge_allowed

    parsed = parse_graph_nodes(
        {"params": {"workflow": original}},
        validate_node=validate_display_node,
        lower=False,
    )
    graph = link_graph_edges(parsed, edge_allowed=edge_allowed)
    parents = {key: [] for key in graph.by_id}
    for edge in graph.edges:
        parents[edge["target"]].append(edge["source"])
    for node in graph.nodes:
        kind, key = node["type"], node["id"]
        if kind in LOWERED_NODE_TYPES and (
            len(parents[key]) != (0 if kind == "product" else 1)
            or len(graph.successors(key)) != 1
        ):
            raise ValueError(
                f"{kind} 必须组成完整且唯一的 产品 → 指标 → 触发 → 提示词 链"
            )
    result = copy.deepcopy(original)
    replacements, removed, new_edges = {}, set(), []
    for product in graph.of_type("product"):
        indicator = graph.by_id[graph.successors(product["id"])[0]]
        trigger = graph.by_id[graph.successors(indicator["id"])[0]]
        prompt_id = graph.successors(trigger["id"])[0]
        params = {"symbol": product["data"]["symbol"].strip()}
        metal = params["symbol"].upper() in {"XAUUSD", "XAGUSD"}
        family = _indicator_family(indicator["data"]["field"])
        if family == "stock" and metal:
            raise ValueError("indicator.field 与产品类型不匹配")
        if family == "metal" and not metal:
            raise ValueError("indicator.field 与产品类型不匹配")
        script_key = "metals_snapshot" if family == "metal" else "tech_snapshot"
        if family == "metal":
            params["symbol"] = params["symbol"].upper()
            params.update(indicator["data"])
        replacements[product["id"]] = {
            **product,
            "type": "data_script",
            "data": {"scriptKey": script_key, "params": params},
        }
        action = trigger["data"].get("action") or "trigger_run"
        if action not in {"trigger_run", "notify_only"}:
            raise ValueError("trigger.action 无效")
        replacements[trigger["id"]] = {
            **trigger,
            "type": "watch",
            "data": {
                "scriptKey": script_key,
                "params": dict(params),
                **indicator["data"],
                **trigger["data"],
                "action": action,
            },
        }
        removed.add(indicator["id"])
        # Reuse the removed product edge ID, so no generated IDs can collide.
        edge = next(e for e in graph.edges if e["source"] == product["id"])
        new_edges.append(
            {"id": edge["id"], "source": product["id"], "target": prompt_id}
        )
    result["nodes"] = [
        replacements.get(n["id"], n) for n in result["nodes"] if n["id"] not in removed
    ]
    result["edges"] = [
        e
        for e in result["edges"]
        if e["source"] not in removed and e["target"] not in removed
    ] + new_edges
    return result
