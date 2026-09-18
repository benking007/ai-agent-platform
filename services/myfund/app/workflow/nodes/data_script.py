"""脚本节点（``data_script``）：脚本库引用 + 参数，运行期由哨兵阶段执行。

字段校验与执行（``run_script``）都在 ``app.workflow_sentinels``；本模块只把它们
接到节点 SPI 上，并提供 spec 投影供 node_results / 未来的能力注册表引用。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import NodeHandler

MUST_HAVE_DOWNSTREAM = "工作流连线无效：哨兵节点必须连接下游"


def sentinel_spec(node: Mapping[str, Any]) -> dict[str, Any]:
    data = node.get("data") or {}
    spec: dict[str, Any] = {"id": str(node.get("id") or "")}
    for key in (
        "scriptKey",
        "params",
        "timeoutSec",
        "field",
        "op",
        "value",
        "value2",
        "dailyLimit",
        "offHours",
        "cooldownSec",
        "compareField",
        "intervalSec",
        "action",
        "sourceNodeId",
    ):
        if key in data:
            spec[key] = data[key]
    return spec


class SentinelHandler(NodeHandler):
    """三种哨兵节点共用：字段校验委托 ``workflow_sentinels.validate_node``。"""

    def validate_node(self, node: Mapping[str, Any]) -> None:
        from ...workflow_sentinels import validate_node

        validate_node(node)

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        if not graph.successors(node["id"]):
            raise ValueError(MUST_HAVE_DOWNSTREAM)

    def compile(self, node: Mapping[str, Any], graph: Any) -> dict[str, Any]:
        return sentinel_spec(node)


class DataScriptHandler(SentinelHandler):
    type = "data_script"


HANDLER = DataScriptHandler()
