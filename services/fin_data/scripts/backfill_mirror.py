#!/usr/bin/env python3
"""手动回填 data_mirror 镜像表。

用法：
    # 从指定日期回溯到 today，按 source 分别拉
    python3 backfill_mirror.py --source a_daily --start 20240101
    python3 backfill_mirror.py --source a_daily --start 20240101 --end 20250101

    # 多个 source
    python3 backfill_mirror.py --source a_daily,a_daily_basic,adj_factor --start 20240101

    # 全部默认 source（cron 用的同一组）
    python3 backfill_mirror.py --start 20240101

策略：
- 用 Tushare 接口的 trade_date= 参数逐个交易日拉全市场数据（一次调用 = 一天）
- 跳过周末
- 每日成功后立刻 commit，中断可断点续跑
- 失败的日期记到 stderr，可单独重跑

注意：
- 必须在 fin-data 服务环境跑（fin-data .venv + WorkingDirectory）
- Tushare token 通过 .env 自动加载
- fund_nav 时间维度是 nav_date 而非 trade_date，单 trade_date 拉全市场语义不一致，
  本工具不支持 fund_nav backfill；它的历史靠用户访问触发 read-through 累积。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime, timedelta

# 让脚本能直接 import fin_data 内的模块
_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)


def _load_env_file():
    """从 fin_data/.env 加载环境变量（systemd EnvironmentFile= 同样的源文件）。

    脚本独立 CLI 跑时无 systemd 注入，必须手动加载 TUSHARE_TOKEN / DB_PASSWORD 等。
    格式：KEY=VALUE，跳过 # 注释与空行。已经在 env 里的变量不覆盖。
    """
    env_path = os.path.join(_FINDATA_ROOT, ".env")
    if not os.path.exists(env_path):
        return 0
    n = 0
    try:
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'").strip('"')
                if k and k not in os.environ:
                    os.environ[k] = v
                    n += 1
    except Exception as e:  # noqa: BLE001
        print(f"[backfill] warn: load .env failed: {e!r}", file=sys.stderr)
    return n


_load_env_file()


def _iter_trading_days(start: str, end: str):
    """按 YYYYMMDD 字符串 yield 每个工作日（不区分节假日，让上游过滤）。"""
    s = datetime.strptime(start, "%Y%m%d")
    e = datetime.strptime(end, "%Y%m%d")
    d = s
    while d <= e:
        if d.weekday() < 5:
            yield d.strftime("%Y%m%d")
        d += timedelta(days=1)


def _count_trading_days(start: str, end: str) -> int:
    return sum(1 for _ in _iter_trading_days(start, end))


def main():
    parser = argparse.ArgumentParser(description="data_mirror 历史回填")
    parser.add_argument("--source", default="",
                        help="逗号分隔 source；空 = 默认全部 5 个")
    parser.add_argument("--start", required=True,
                        help="起始日期 YYYYMMDD")
    parser.add_argument("--end", default="",
                        help="结束日期 YYYYMMDD，默认今天")
    parser.add_argument("--sleep", type=float, default=0.0,
                        help="每次 Tushare 调用后 sleep N 秒（防限频），默认 0")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印日期清单，不调上游")
    args = parser.parse_args()

    # 默认 sources
    if args.source:
        sources = [s.strip() for s in args.source.split(",") if s.strip()]
    else:
        from data_mirror._cron import _DEFAULT_SOURCES
        sources = list(_DEFAULT_SOURCES)

    end = args.end or datetime.now().strftime("%Y%m%d")
    total_days = _count_trading_days(args.start, end)
    print(f"[backfill] sources={sources}", file=sys.stderr)
    print(f"[backfill] window={args.start} → {end}, {total_days} trading days",
          file=sys.stderr)

    if args.dry_run:
        for d in _iter_trading_days(args.start, end):
            print(d)
        return

    from data_mirror._cron import _pull_one_day
    from data_mirror import ensure_mirror_tables
    ensure_mirror_tables()

    stats = {s: {"ok": 0, "fail": 0, "rows": 0} for s in sources}
    t0 = time.time()
    n = 0
    for d in _iter_trading_days(args.start, end):
        n += 1
        for s in sources:
            wrote, status = _pull_one_day(s, d)
            if status == "ok":
                stats[s]["ok"] += 1
                stats[s]["rows"] += wrote
            else:
                stats[s]["fail"] += 1
            print(f"  {d} {s:18s} rows={wrote:>5} status={status}",
                  file=sys.stderr)
            if args.sleep > 0:
                time.sleep(args.sleep)
        if n % 10 == 0:
            elapsed = time.time() - t0
            print(f"[backfill] progress {n}/{total_days} days, "
                  f"elapsed {elapsed:.0f}s", file=sys.stderr)

    elapsed = time.time() - t0
    print(f"[backfill] DONE in {elapsed:.0f}s", file=sys.stderr)
    print("=" * 60, file=sys.stderr)
    for s, st in stats.items():
        print(f"  {s:18s}  ok={st['ok']:>4}  fail={st['fail']:>4}  "
              f"rows={st['rows']:>8}", file=sys.stderr)


if __name__ == "__main__":
    main()
