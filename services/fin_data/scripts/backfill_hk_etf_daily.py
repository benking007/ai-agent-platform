#!/usr/bin/env python3
"""按日期区间补港股 ETF 日线。写入路径与股票 hk_daily 相同。

整批 ``hk_daily(trade_date=)`` 按文档是当日股票，单次最多 5000 行。
这批 ETF 不在该返回里时，按 ts_code 拉 ``start_date`` / ``end_date``，
写入 ``mirror_hk_daily``，再经 hk_daily canonical sink 进 ``market_daily_kline``。
不修改 ``instrument_type``，行仍挂在 etf 主档上。

``--dry-run`` 只读主表 ETF 名单并打印调用量，不打 Tushare、不打备用源、不写日线。
Tushare 整段为空时写东财不复权日线（成交额为港元）；东财失败再写腾讯
不复权 ``day``（成交额 NULL）。``vol<=0`` 不写。``source`` 标在行上，
``instrument_type`` 保持 ``etf``。

主机::

    cd /root/workspace/ai-agent-platform/services/fin_data
    set -a; . ./.env; . /etc/fin-data-prod.env; set +a
    python3 scripts/backfill_hk_etf_daily.py --start 20200101 --end $(date +%Y%m%d) --dry-run
    python3 scripts/backfill_hk_etf_daily.py --start 20200101 --end $(date +%Y%m%d) --apply

用法（在 services/fin_data 下）::

    python3 scripts/backfill_hk_etf_daily.py --start 20200101 --end 20261006 --dry-run
    python3 scripts/backfill_hk_etf_daily.py --start 20200101 --end 20261006 --apply

调用量：一只代码一个不超过 5000 个日历日的窗口是 1 次。约 452 只、窗口不超过
5000 天时是 452 次。默认间隔 3 秒（20 次/分钟，与上市股票逐只补抓相同），约
22.6 分钟。主机全局限流器默认 100 次/分钟，在这个间隔下不是更慢的那个。
``jobs.rate_limit`` 的 hk_daily 3600 秒闸门不用于本脚本。
当日日更是 cron_store 的 ``hk_etf_daily``（``20 21 * * 0-4``，预算 1500 秒），
不要用本脚本代替那条任务，也不要在 20:20–21:05 或 22:40 同时打逐只 ``hk_daily``。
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
from sync.hk_etf_daily import (  # noqa: E402
    DEFAULT_SLEEP_S,
    MIN_SLEEP_S,
    backfill_hk_etf_daily,
    load_listed_hk_etf_symbols,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按区间补港股 ETF 日线（与 hk_daily 同一写入路径）")
    parser.add_argument("--start", required=True, help="YYYYMMDD 或 YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYYMMDD 或 YYYY-MM-DD")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="只估算调用量，不打上游、不写库")
    mode.add_argument("--apply", action="store_true", help="逐只拉取并写入 mirror_hk_daily / market_daily_kline")
    parser.add_argument(
        "--sleep",
        type=float,
        default=DEFAULT_SLEEP_S,
        help=f"逐只间隔秒，默认 {DEFAULT_SLEEP_S}，最小 {MIN_SLEEP_S}",
    )
    args = parser.parse_args(argv)
    if args.sleep < MIN_SLEEP_S:
        print(
            f"[backfill_hk_etf_daily] sleep {args.sleep} < {MIN_SLEEP_S}，抬到 {MIN_SLEEP_S}",
            file=sys.stderr,
        )

    conn = get_connection()
    try:
        symbols = load_listed_hk_etf_symbols(conn)
    finally:
        conn.close()
    report = backfill_hk_etf_daily(
        symbols,
        args.start,
        args.end,
        dry_run=bool(args.dry_run),
        sleep_s=args.sleep,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("status") != "partial" else 1


if __name__ == "__main__":
    raise SystemExit(main())
