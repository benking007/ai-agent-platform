"""data_mirror — 日线级 Tushare 接口的本地永久镜像层。

设计目标：
  Tushare hk_daily 接口在我方 token 等级有 1 次/分钟 硬限频。
  daily / daily_basic 虽然限频宽松，但反复打远程也是浪费。
  日线级数据"昨天的不会变"——值得本地永久落库 + 渐近式累积。

策略（"渐近式"）：
  1. 每个请求按 (ts_code, start_date, end_date, limit) 来：
     a. 先查 mirror 表
     b. 判断是否覆盖完整（cached_min/cached_max vs 请求范围 + 与 yesterday_weekday 对比）
     c. 如果不完整 → 调上游 Tushare 拉缺失部分 → upsert mirror 表 → 重查
     d. 完整 → 直接返回 mirror（0 远程调用）
  2. 不预先全量爬，按用户访问触发"调用即累积"
  3. 每日盘后 cron（后续 Phase B 加）拉昨日全市场补齐

支持的镜像源：
  - A 股 daily (tushare daily)  → table mirror_a_daily
  - A 股 daily_basic            → table mirror_a_daily_basic
  - 港股 daily (tushare hk_daily) → table mirror_hk_daily

环境变量开关：
  FIN_DATA_MIRROR_ENABLED=1（默认）启用 mirror；=0 完全旁路（直透上游）。
  FIN_DATA_MIRROR_DEBUG=1 打印命中/穿透/upsert 日志。
"""

from __future__ import annotations

from ._cron import register_cron, run_daily_refresh
from ._read_source import get_read_source, read_local_rows, source_relation
from .api import (
    MIRROR_ENABLED,
    SourceKey,
    ensure_mirror_tables,
    get_or_fetch,
    router as mirror_router,
)

__all__ = [
    "MIRROR_ENABLED",
    "SourceKey",
    "ensure_mirror_tables",
    "get_or_fetch",
    "get_read_source",
    "mirror_router",
    "read_local_rows",
    "register_cron",
    "run_daily_refresh",
    "source_relation",
]
