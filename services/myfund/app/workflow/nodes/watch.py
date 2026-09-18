"""盯盘节点（``watch``）：脚本 + 条件 + 冷却/日限，由 ``workflow_signals`` 轮询触发。"""

from __future__ import annotations

from .data_script import SentinelHandler


class WatchHandler(SentinelHandler):
    type = "watch"


HANDLER = WatchHandler()
