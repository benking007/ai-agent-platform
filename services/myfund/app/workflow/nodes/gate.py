"""判定节点（``gate``）：读最近上游脚本，否则回退到任意上游材料。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .data_script import SentinelHandler

NEEDS_UPSTREAM_SCRIPT = "工作流连线无效：gate 需要上游 data_script"


class GateHandler(SentinelHandler):
    type = "gate"

    def validate_linked(self, node: Mapping[str, Any], graph: Any) -> None:
        from ...workflow_sentinels import nearest_material_ancestor, nearest_script

        # 与抽取前一致：先判最近脚本（其“不唯一”报错也来自 nearest_script），再判下游。
        # Phase 3：没有脚本时允许任意上游材料（data_api / data_factor / data_script）。
        if nearest_script(graph.raw, node["id"]) is None and nearest_material_ancestor(
            graph.raw, node["id"]
        ) is None:
            raise ValueError(NEEDS_UPSTREAM_SCRIPT)
        super().validate_linked(node, graph)


HANDLER = GateHandler()
