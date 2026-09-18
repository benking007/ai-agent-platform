"""盯盘节点（``watch``）：脚本 + 条件 + 冷却/日限；保存期强制 exposure.watch。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .data_script import SentinelHandler

WATCH_EXPOSURE = "watch 节点只能引用暴露给监听源的脚本（exposure.watch=true）"


class WatchHandler(SentinelHandler):
    type = "watch"

    def validate_node(self, node: Mapping[str, Any]) -> None:
        super().validate_node(node)
        key = (node.get("data") or {}).get("scriptKey")
        if not isinstance(key, str) or not key:
            return
        from ..capabilities.script_provider import script_capability

        capability = script_capability(key)
        if capability is not None and not capability.exposure.get("watch"):
            raise ValueError(WATCH_EXPOSURE)


HANDLER = WatchHandler()
