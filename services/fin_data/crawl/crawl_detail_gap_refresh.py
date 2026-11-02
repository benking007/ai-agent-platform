#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Instrument-detail gap datasets: daily refresh.

Registered in cron_store (APScheduler timezone Asia/Shanghai, 0=Monday):

  bank_indicator_daily    40 18 * * 0-4   工作日 18:40  东财 ZYZB → data/bank_indicator.sqlite
  feeder_holdings_daily   50 18 * * 0-4   工作日 18:50  联接/FOF → data/feeder_holdings.sqlite
  us_sparse_fina_daily    15 7 * * *      每天 07:15    yfinance/SEC → data/us_sparse_fina.sqlite

系统 crontab（vixie，1-5=周一至周五）见 cron/fin_data_crontab.txt。
东京主机若时区是 Asia/Tokyo，要么设 CRON_TZ=Asia/Shanghai，要么把钟点减 1。
进程内 APScheduler 已经固定 Asia/Shanghai，不必再改钟点。

不写 Tushare mirror，不推进财务水位。上游空则状态记 empty，不插入假行。
任一代码在重试后仍失败，或银行名单完全发现不到，进程退出 1，cron_logs 记 failed。

环境变量：
  BANK_INDICATOR_CODES / BANK_INDICATOR_DB / BANK_INDICATOR_INDUSTRY
  BANK_INDICATOR_SW=0 可关申万成分；BANK_INDICATOR_SW_CODE 默认 801780.SI
  BANK_INDICATOR_MAX_AGE_HOURS 默认 96
  US_SPARSE_FINA_CODES 默认 BRK.B；US_SPARSE_FINA_DB；US_SPARSE_FINA_MAX_AGE_HOURS
  SEC_USER_AGENT 需含联系邮箱（应用名 + 邮箱）。未设置时 SEC 路径直接失败并写明原因，
  不会用占位 User-Agent 发请求，也不会把失败记成空数据。yfinance 成功时不读该变量。
  FEEDER_HOLDINGS_CODES 默认 000216；FEEDER_HOLDINGS_DB；FEEDER_HOLDINGS_MAX_AGE_HOURS
  DETAIL_GAP_RETRIES 默认 2；DETAIL_GAP_PACE_S 默认 0.4

用法:
    python3 crawl/crawl_detail_gap_refresh.py --job bank
    python3 crawl/crawl_detail_gap_refresh.py --job us --codes BRK.B
    python3 crawl/crawl_detail_gap_refresh.py --job feeder --codes 000216
"""

from __future__ import annotations

import argparse
import json
import sys

import _repo_root  # noqa: F401

from clients.detail_gap_refresh import run_job, split_codes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", required=True, choices=("bank", "us", "feeder"))
    parser.add_argument("--codes", default=None, help="逗号分隔，覆盖默认名单；仍会并上已落库代码")
    args = parser.parse_args(argv)
    explicit = split_codes(args.codes) if args.codes is not None else None
    report = run_job(args.job, explicit)
    exit_code = int(report.pop("exit_code"))
    json.dump(report, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
