# -*- coding: utf-8 -*-
"""tasksdk 统一数据错误。"""

from __future__ import annotations


class DataError(Exception):
    """数据面失败：超时 / 上游不可达 / HTTP 非 2xx / 载荷无法映射。

    ``source`` 标明失败来源（端点路径或服务名），供任务脚本日志使用。
    """

    def __init__(
        self,
        message: str,
        *,
        source: str | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.source = source
        self.status = status

    def __str__(self) -> str:
        base = super().__str__()
        if self.source:
            return f"{base} [source={self.source}]"
        return base
