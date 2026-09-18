"""分支节点（``branch``）：按触发源 / 默认规则选择下游 Harness。

默认从面板隐藏（与 ``gate`` 相同），由模板或创建器写入。一张图两种触发时，
两条路径各有独立提示词，prose 里不再写分派规则。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import NodeHandler

CASES_INVALID = "branch 节点 cases 必须是非空数组"
CASE_TARGET_INVALID = "branch 节点 case.target 必须是下游提示词节点"
DEFAULT_REQUIRED = "branch 节点必须有且仅有一个 default case"
MUST_HAVE_PROMPTS = "branch 节点必须连接到至少一个提示词节点"


def _cases(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = data.get("cases")
    if not isinstance(raw, list) or not raw:
        raise ValueError(CASES_INVALID)
    cases: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise TypeError(CASES_INVALID)
        target = item.get("target")
        if not isinstance(target, str) or not target.strip():
            raise ValueError(CASE_TARGET_INVALID)
        when = item.get("when") if isinstance(item.get("when"), dict) else {}
        cases.append({"when": dict(when), "target": target.strip()})
    defaults = [case for case in cases if case["when"].get("default") is True]
    if len(defaults) != 1:
        raise ValueError(DEFAULT_REQUIRED)
    return cases


class BranchHandler(NodeHandler):
    type = "branch"

    def validate_node(self, node: Mapping[str, Any]) -> None:
        data = node.get("data") or {}
        extra = set(data) - {"cases", "note"}
        if extra:
            raise ValueError("branch 节点配置含不支持字段")
        _cases(data)

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        prompt_ids = graph.ids_of_type("prompt")
        successors = set(graph.successors(node["id"]))
        if not successors.intersection(prompt_ids):
            raise ValueError(MUST_HAVE_PROMPTS)
        for case in _cases(node.get("data") or {}):
            if case["target"] not in prompt_ids or case["target"] not in successors:
                raise ValueError(CASE_TARGET_INVALID)

    def compile(self, node: Mapping[str, Any], graph: Any) -> dict[str, Any]:
        return {"id": str(node.get("id") or ""), "cases": _cases(node.get("data") or {})}


def select_prompt_id(spec: Mapping[str, Any] | None, *, trigger: str) -> str | None:
    cases = list((spec or {}).get("cases") or [])
    fallback = None
    for case in cases:
        when = case.get("when") or {}
        if when.get("default") is True:
            fallback = case.get("target")
        if when.get("trigger") == trigger:
            return case.get("target")
    return fallback


HANDLER = BranchHandler()
