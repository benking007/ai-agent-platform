"""输出节点（``output``）：成稿契约装配（格式 + 补充要求）与位置约束。

``output`` 是契约里的 singleton；「恰好一个输出、至少一个提示词」属于图级基数规则，
由 ``app.workflow.plan`` 在连线前统一检查。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .. import binding as _binding
from .. import contract as _contract
from ..graph import EDGE_ERROR
from .base import NodeHandler

MUST_FOLLOW_PROMPT = "输出节点必须在提示词节点之后"
FORMAT_INVALID = "工作流输出 format 仅支持 markdown/html"
SUPPLEMENT_TYPE = "工作流输出补充要求必须是文本"


def compile_contract(
    node: Mapping[str, Any], definition: Mapping[str, Any] | None
) -> dict[str, Any]:
    """节点 data 优先，缺省回落到定义信封里的历史 ``output_contract``。"""
    output = node["data"]
    historical = (definition or {}).get("output_contract") or {}
    if not isinstance(historical, dict):
        historical = {}
    fmt = output.get("format", historical.get("format", "markdown"))
    if fmt not in _contract.OUTPUT_FORMATS:
        raise ValueError(FORMAT_INVALID)
    instructions = output.get("supplement", historical.get("instructions", ""))
    if not isinstance(instructions, str):
        raise TypeError(SUPPLEMENT_TYPE)
    contract = {"artifact_type": "report", "format": fmt, "instructions": instructions}
    schema = output.get("schema")
    if schema is not None:
        contract["schema"] = _binding.validate_output_schema_shape(schema)
    return contract


class OutputHandler(NodeHandler):
    type = "output"

    def validate_node(self, node: Mapping[str, Any]) -> None:
        schema = (node.get("data") or {}).get("schema")
        if schema is not None:
            _binding.validate_output_schema_shape(schema)

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        # 当前契约下 output 只被 notify 接受、notify 无出边，这两条在连线校验后
        # 不可能触发；保留是为了契约放宽 accepts_from 时产品规则仍成立。
        notify_ids = graph.ids_of_type("notify")
        successors = graph.successors(node["id"])
        if successors and set(successors) - notify_ids:
            raise ValueError(EDGE_ERROR)
        if graph.reaches(node["id"], graph.ids_of_type("prompt")):
            raise ValueError(MUST_FOLLOW_PROMPT)

    def compile(self, node: Mapping[str, Any], graph: Any) -> dict[str, Any]:
        data = node["data"]
        spec = {
            "id": str(node.get("id") or ""),
            "format": data.get("format"),
            "supplement": data.get("supplement"),
        }
        if data.get("schema") is not None:
            spec["schema"] = data.get("schema")
        return spec


HANDLER = OutputHandler()
