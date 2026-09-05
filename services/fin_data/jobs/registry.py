#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务类型注册表：(type, scope) 或命名 handler → 执行体。"""

from __future__ import annotations

from typing import Callable, Optional

from jobs.handlers import (
    backfill_daily_kline,
    full_build_daily_kline,
    incremental_daily,
    quality_placeholder,
    refresh_snapshot,
    tushare_adj_factor_backfill,
    tushare_daily_kline_backfill,
    tushare_financial_backfill,
)
from jobs.job_manager import JobContext
from jobs.sync_runtime import versioned_sync

Handler = Callable[[JobContext], str]

# 命名任务（文档 / 注册表）
NAMED_HANDLERS: dict[str, Handler] = {
    "backfill_daily_kline": backfill_daily_kline,
    "incremental_daily": incremental_daily,
    "refresh_snapshot": refresh_snapshot,
    "quality_weekly": quality_placeholder,
    "quality_placeholder": quality_placeholder,
    "tushare_adj_factor_backfill": tushare_adj_factor_backfill,
    "tushare_daily_kline_backfill": tushare_daily_kline_backfill,
    "tushare_financial_backfill": tushare_financial_backfill,
    "versioned_sync": versioned_sync,
}

# (type, scope)
TYPED_HANDLERS: dict[tuple[str, str], Handler] = {
    ("backfill", "daily_kline"): backfill_daily_kline,
    ("incremental", "daily_kline"): incremental_daily,
    ("full_build", "daily_kline"): full_build_daily_kline,
    ("refresh", "snapshot"): refresh_snapshot,
    ("refresh", "quote_snapshot"): refresh_snapshot,
    ("refresh", "quality"): quality_placeholder,
    ("backfill", "tushare_adj_factor"): tushare_adj_factor_backfill,
    ("backfill", "tushare_daily_kline"): tushare_daily_kline_backfill,
    ("backfill", "tushare_financial"): tushare_financial_backfill,
    ("refresh", "sync_definition"): versioned_sync,
}


def resolve_handler(job: dict) -> Optional[Handler]:
    params = job.get("params") or {}
    named = params.get("handler") if isinstance(params, dict) else None
    if named and named in NAMED_HANDLERS:
        return NAMED_HANDLERS[named]
    job_type = job.get("type") or ""
    if job_type in NAMED_HANDLERS:
        return NAMED_HANDLERS[job_type]
    scope = job.get("scope") or ""
    return TYPED_HANDLERS.get((job_type, scope))


def list_registered() -> dict:
    return {
        "named": sorted(NAMED_HANDLERS),
        "typed": [f"{t}/{s}" for t, s in sorted(TYPED_HANDLERS)],
    }
