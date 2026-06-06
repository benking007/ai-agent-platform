"""data_mirror — 公共 API。

提供给 routes 调用的两个函数：
  - ensure_mirror_tables(): 服务启动时建表（幂等）
  - get_or_fetch(): read-through 主入口

适配层：route 侧不感知"先查 mirror 再补"细节，只需要传 (source, ts_code,
start_date, end_date, limit) 拿回 list[dict]。

适用条件（由 caller 判断后再调用本函数）：
  - source 在 {a_daily, a_daily_basic, hk_daily}
  - ts_code 单只（无逗号）
  - 没有 trade_date 单日查询模式（trade_date 会让 caller 退回 passthrough）

caller 不满足上述条件时跳过本层，直接走原有 tushare 调用。
"""

from __future__ import annotations

import os
from typing import Literal

from ._cache import ensure_mirror_tables_inner, get_or_fetch_daily

SourceKey = Literal["a_daily", "a_daily_basic", "hk_daily"]

# 默认启用；置为 "0" 完全旁路（直透上游）— 用于回归/debug
MIRROR_ENABLED = os.environ.get("FIN_DATA_MIRROR_ENABLED", "1") == "1"


def ensure_mirror_tables() -> None:
    """供服务 startup hook 调用。失败不抛（mirror 本就是优化层，不该阻塞启动）。"""
    if not MIRROR_ENABLED:
        return
    try:
        ensure_mirror_tables_inner()
    except Exception as ex:  # noqa: BLE001
        import sys
        print(f"[data_mirror] ensure_tables WARN: {ex!r}", file=sys.stderr)


def get_or_fetch(source: SourceKey, ts_code: str,
                 start_date: str | None = None,
                 end_date: str | None = None,
                 limit: int | None = None) -> list[dict]:
    """read-through 主入口。详见 _cache.get_or_fetch_daily。"""
    return get_or_fetch_daily(source, ts_code, start_date, end_date, limit)
