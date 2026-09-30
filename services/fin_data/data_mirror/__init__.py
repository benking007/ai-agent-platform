"""data_mirror — 日线级 Tushare 接口的本地永久镜像层。

设计目标：
  Tushare hk_daily 以 0.3s 间隔连续调用 6 次全部成功，旧“1 次/分钟～1 次/小时
  硬限频”假设不成立；港股日线按 trade_date 一次拉当天全市场，正常每日 cron
  无该限频瓶颈。（2026-09-30 实测更新）
  daily / daily_basic 虽然限频宽松，但反复打远程也是浪费。
  日线级数据"昨天的不会变"——值得本地永久落库 + 渐近式累积。

策略（"渐近式"）：
  1. 每个请求按 (ts_code, start_date, end_date, limit) 来：
     a. 先查 mirror 表
     b. 判断是否覆盖完整（cached_min/cached_max vs 请求范围 + 与 yesterday_weekday 对比）
     c. 如果不完整 → 调上游 Tushare 拉缺失部分 → upsert mirror 表 → 重查
     d. 完整 → 直接返回 mirror（0 远程调用）
  2. 不预先全量爬，按用户访问触发"调用即累积"
  3. 盘后日线同步按 trade_date 拉取已发布交易日的全市场：HK 每日 1 次请求；
     US 使用 per_trade_date_paged，每页 8,000 行并通过 offset 分页，非逐证券。
     US 实测 2026-09-28 数据共 3 页、17,913 只，约 4.5s。（2026-09-30 实测更新）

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
