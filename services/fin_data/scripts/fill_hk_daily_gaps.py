#!/usr/bin/env python3
"""对指定交易日补抓上市但缺 bar 的港股日线。不部署、不改覆盖率阈值。

这条命令是独立进程，不占 20:20 hk_daily 的 sync_definition 锁。
默认预算 2400 秒 / 800 只。夜间任务自己的上限是 720 秒 / 240 只，互不影响。
默认跳过最近一根已入库 bar 成交量≤0 的代码；要连这些也问，加 --include-inactive。

先干跑 2026-10-06，确认缺 bar 数量和跳过数量后再实跑：

  python3 scripts/fill_hk_daily_gaps.py --trade-date 2026-10-06 --dry-run
  python3 scripts/fill_hk_daily_gaps.py --trade-date 2026-10-06 --max-codes 20 --budget-seconds 180
  python3 scripts/fill_hk_daily_gaps.py --trade-date 2026-10-06

干跑只读本地库，不调 Tushare、不调备用源、不写库。已写入的代码再跑会跳过。
Tushare 单只为空时再问东财（不复权，有成交额），失败再问腾讯（成交额 NULL）。
只有成交量>0 才补缺失的 (ts_code, trade_date)，不覆盖已有 Tushare 行。
成交量≤0 的占位或备用源也无行记 no_trade，不写入。

主机上先加载环境再跑（不要把这些命令写进生产 cron 以外的手工窗口里同时打）::

    cd /root/workspace/ai-agent-platform/services/fin_data
    set -a; . ./.env; . /etc/fin-data-prod.env; set +a
    python3 scripts/fill_hk_daily_gaps.py --trade-date 2026-10-06 --dry-run
    python3 scripts/fill_hk_daily_gaps.py --trade-date 2026-10-06
"""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)


def _load_env_file() -> None:
    env_path = os.path.join(_FINDATA_ROOT, ".env")
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip("'").strip('"')
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError as exc:
        print(f"[fill_hk_daily_gaps] warn: load .env failed: {exc!r}", file=sys.stderr)


_load_env_file()

from jobs.hk_daily_gap_fill import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
