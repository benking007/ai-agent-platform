"""提示词节点（``prompt``）：图内约束与目标文本装配。

多个提示词节点按**节点输入顺序**拼成一个目标（两段空行分隔）；成稿由
``app.workflow.harness`` 负责（Phase 3 的 HarnessBinding 落地前，提示词节点没有
自己的运行期钩子）。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import NodeHandler

MUST_REACH_OUTPUT = "所有提示词节点必须连接到输出节点"
TEXT_REQUIRED = "提示词节点正文不能为空"


def prompt_texts(graph: Any) -> list[Any]:
    return [node["data"].get("text") for node in graph.of_type("prompt")]


def compile_objective(graph: Any) -> str:
    """校验正文非空并拼接；报错文案与抽取前一致。"""
    texts = prompt_texts(graph)
    if any(not isinstance(text, str) or not text.strip() for text in texts):
        raise ValueError(TEXT_REQUIRED)
    return "\n\n".join(text.strip() for text in texts)


class PromptHandler(NodeHandler):
    type = "prompt"

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        output_ids = graph.ids_of_type("output")
        if not output_ids.intersection(graph.successors(node["id"])):
            raise ValueError(MUST_REACH_OUTPUT)

    def compile(self, node: Mapping[str, Any], graph: Any) -> dict[str, Any]:
        text = node["data"].get("text")
        return {
            "id": str(node.get("id") or ""),
            "text": text.strip() if isinstance(text, str) else "",
        }


HANDLER = PromptHandler()
