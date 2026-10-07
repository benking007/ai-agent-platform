#!/usr/bin/env python3
"""港股 ETF 当日日线。给 cron_store 用，不走 versioned sync。

``cron_tasks.hk_etf_daily`` 的表达式是 ``20 21 * * 0-4``（APScheduler 里
0=周一，周一至周五 21:20）。晚于 20:20–21:05 的批量同步，早于 22:40 港股红K。
非港股交易日按 ``core_trade_calendar`` / ``tushare_trade_cal`` 跳过，不调 Tushare。
Tushare 当天为空时再问东财，失败再问腾讯。``vol<=0`` 不写，类型保持 ``etf``。

预算默认 1500 秒，环境变量 ``FIN_DATA_HK_ETF_DAILY_BUDGET_SECONDS`` 只能再缩短。
cron_store 子进程超时是 1800 秒。约 452 只、20 次/分钟大约 1356 秒。超预算就停，
JSON 里写 ``still_missing`` 和 ``not_attempted``。不占 ``sync_definition`` 锁。

用法（在 services/fin_data 下）::

    python3 scripts/run_hk_etf_daily.py
    python3 scripts/run_hk_etf_daily.py --trade-date 20261006
"""

from __future__ import annotations

import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_connection import get_connection  # noqa: E402
from crawl.crawl_hk_kline_stats import _beijing_today  # noqa: E402
from sync.hk_etf_daily import run_scheduled_hk_etf_daily  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="补当天上市港股 ETF 日线（cron_store）")
    parser.add_argument(
        "--trade-date",
        default=None,
        help="指定港股交易日 YYYYMMDD；缺省则要求北京今天本身是开市日",
    )
    parser.add_argument(
        "--budget-seconds",
        type=float,
        default=None,
        help="时间预算，默认 1500，大于 1500 会压回 1500",
    )
    args = parser.parse_args(argv)
    report = run_scheduled_hk_etf_daily(
        today=_beijing_today(),
        explicit=args.trade_date,
        connection_factory=get_connection,
        budget_seconds=args.budget_seconds,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
