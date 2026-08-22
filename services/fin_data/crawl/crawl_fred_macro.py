#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中美宏观月度采集：FRED（美国）+ bond_macro_daily/tushare（中国）→ 落库。

调度：APScheduler cron_tasks Asia/Shanghai 每日 08:45
  cron_expr = 45 8 * * *

用法:
    python3 crawl/crawl_fred_macro.py
"""

from __future__ import annotations

import json
import logging
import sys

import _repo_root  # noqa: F401

import core.db_config  # noqa: F401 — 加载 .env（含 FRED_API_KEY）
from core.macro_store import count_indicators, ingest_cn_all, ingest_us_all

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_fred_macro")


def main() -> int:
    logger.info("start crawl_fred_macro")
    us = ingest_us_all()
    cn = ingest_cn_all()
    us_ind, us_rows = count_indicators("us_macro_monthly")
    cn_ind, cn_rows = count_indicators("cn_macro_monthly")
    summary = {
        "us_ok": us.get("ok_count"),
        "us_fail": us.get("fail_count"),
        "us_indicators": us_ind,
        "us_rows": us_rows,
        "cn_notes": cn.get("notes"),
        "cn_indicators": cn_ind,
        "cn_rows": cn_rows,
        "us_results": us.get("results"),
    }
    print(json.dumps(summary, ensure_ascii=False, default=str))
    logger.info(
        "done us_ind=%s us_rows=%s cn_ind=%s cn_rows=%s",
        us_ind, us_rows, cn_ind, cn_rows,
    )
    # 采集部分失败不阻断：只要写进了成功值就 0
    if us_ind <= 0 and cn_ind <= 0:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
