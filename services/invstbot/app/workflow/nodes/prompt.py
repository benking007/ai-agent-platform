"""提示词节点（``prompt``）：图内约束、目标文本与可选 HarnessBinding 模板。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .. import binding as _binding
from .base import NodeHandler

MUST_REACH_OUTPUT = "所有提示词节点必须连接到输出节点"
TEXT_REQUIRED = "提示词节点正文不能为空"
TEMPLATE_TYPE = "提示词模板必须是文本"


def prompt_source_text(node: Mapping[str, Any]) -> str:
    data = node.get("data") or {}
    template = data.get("template")
    if isinstance(template, str) and template.strip():
        return template.strip()
    text = data.get("text")
    return text.strip() if isinstance(text, str) else ""


def prompt_texts(graph: Any) -> list[Any]:
    return [prompt_source_text(node) or node["data"].get("text") for node in graph.of_type("prompt")]


def compile_objective(graph: Any) -> str:
    """校验正文或模板非空并拼接；无模板时文案与抽取前一致。"""
    bodies: list[str] = []
    for node in graph.of_type("prompt"):
        body = prompt_source_text(node)
        if not body:
            raise ValueError(TEXT_REQUIRED)
        bodies.append(body)
    return "\n\n".join(bodies)


class PromptHandler(NodeHandler):
    type = "prompt"

    def validate_node(self, node: Mapping[str, Any]) -> None:
        template = (node.get("data") or {}).get("template")
        if template is not None and not isinstance(template, str):
            raise TypeError(TEMPLATE_TYPE)

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        output_ids = graph.ids_of_type("output")
        if not output_ids.intersection(graph.successors(node["id"])):
            raise ValueError(MUST_REACH_OUTPUT)
        template = (node.get("data") or {}).get("template")
        if isinstance(template, str) and template.strip():
            _binding.validate_template(template, graph)

    def compile(self, node: Mapping[str, Any], graph: Any) -> dict[str, Any]:
        data = node.get("data") or {}
        text = data.get("text")
        spec: dict[str, Any] = {
            "id": str(node.get("id") or ""),
            "text": text.strip() if isinstance(text, str) else "",
        }
        template = data.get("template")
        if isinstance(template, str) and template.strip():
            spec["template"] = template.strip()
            policy = data.get("materials_policy")
            if isinstance(policy, dict):
                spec["materials_policy"] = dict(policy)
        return spec


HANDLER = PromptHandler()
