#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
红 K 线统计 · 首次初始化脚本

历史初始化脚本：获取最近 35 个交易日的全市场日线数据，写入 daily_kline 表（约 15 万条）。
现行红K统计计算已改为读取 mirror_a_daily；如需初始化/修复现行数据，应优先跑 data_mirror
相关同步脚本，再用 crawl_kline_stats.py 从 mirror_a_daily 重算 kline_stats。

每次请求间隔 3 秒，避免 Tushare 频率限制。预计耗时 3-5 分钟。

用法:
    export TUSHARE_TOKEN="你的token"
    python3 scripts/init_kline_stats.py
    python3 scripts/init_kline_stats.py --days 45 --delay 5
"""

import argparse
import os
import sys
import time
import logging
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("init_kline")


def main():
    parser = argparse.ArgumentParser(description="红 K 线统计 · 首次初始化")
    parser.add_argument("--days", type=int, default=35, help="获取多少个交易日 (默认: 35)")
    parser.add_argument("--delay", type=float, default=3.0, help="请求间隔秒数 (默认: 3.0)")
    parser.add_argument("--lookback", type=int, default=30, help="统计周期 (默认: 30)")
    args = parser.parse_args()

    token = os.environ.get("TUSHARE_TOKEN", "")
    if not token:
        print("❌ 请先设置 TUSHARE_TOKEN 环境变量")
        sys.exit(1)

    print()
    print("=" * 55)
    print("  📊 红 K 线统计 · 首次初始化")
    print("=" * 55)
    print(f"  目标: {args.days} 个交易日 × ~5000 只 ≈ {args.days * 5000 // 10000} 万条日线")
    print(f"  间隔: {args.delay} 秒/次")
    print()

    import tushare as ts
    pro = ts.pro_api(token)

    # 1. 获取股票名称
    print("📋 步骤 1/3: 获取股票名称...")
    name_map = {}
    try:
        names = pro.stock_basic(exchange='', list_status='L', fields='ts_code,name')
        name_map = dict(zip(names['ts_code'], names['name']))
        print(f"   ✅ {len(name_map)} 只")
    except Exception as e:
        print(f"   ⚠️ {e}")
    time.sleep(args.delay)

    # 2. 逐天获取日线 → 写入 legacy daily_kline（现行统计真源为 mirror_a_daily）
    print(f"\n📈 步骤 2/3: 获取日线数据并写入数据库...")
    from core.db import init_db, upsert_daily_kline, count_daily_kline_by_date
    init_db()

    current = datetime.now() - timedelta(days=1)
    loaded_days = 0
    total_rows = 0

    for attempt in range(args.days + 20):
        date_str = current.strftime("%Y%m%d")

        # 跳过已入库的日期
        existing = count_daily_kline_by_date(date_str)
        if existing > 0:
            print(f"   [{loaded_days + 1}/{args.days}] {date_str}: 已有 {existing} 条，跳过")
            loaded_days += 1
            total_rows += existing
            if loaded_days >= args.days:
                break
            current -= timedelta(days=1)
            continue

        try:
            df = pro.daily(trade_date=date_str)
            if df is not None and len(df) > 0:
                items = df.to_dict("records")
                for item in items:
                    item["name"] = name_map.get(item.get("ts_code", ""), "")
                count = upsert_daily_kline(items, date_str)
                loaded_days += 1
                total_rows += count
                print(f"   [{loaded_days}/{args.days}] {date_str}: {count} 条 ✅")
                if loaded_days >= args.days:
                    break
            time.sleep(args.delay)
        except Exception as e:
            err = str(e)
            if "IP" in err:
                print(f"   {date_str}: IP限制，等待 {args.delay * 3:.0f}s...")
                time.sleep(args.delay * 3)
                try:
                    df = pro.daily(trade_date=date_str)
                    if df is not None and len(df) > 0:
                        items = df.to_dict("records")
                        for item in items:
                            item["name"] = name_map.get(item.get("ts_code", ""), "")
                        count = upsert_daily_kline(items, date_str)
                        loaded_days += 1
                        total_rows += count
                        print(f"   [{loaded_days}/{args.days}] {date_str}: {count} 条 ✅ (重试)")
                        if loaded_days >= args.days:
                            break
                except Exception:
                    pass
            elif "权限" in err:
                print(f"   ❌ 权限不足: {err}")
                sys.exit(1)
            else:
                print(f"   {date_str}: {err}")
            time.sleep(args.delay)

        current -= timedelta(days=1)

    print(f"\n   入库完成: {loaded_days} 个交易日, {total_rows} 条日线")

    # 3. 基于 mirror_a_daily 计算统计
    print(f"\n🧮 步骤 3/3: 计算红 K 线统计...")
    from crawl.crawl_kline_stats import calc_stats_from_db, save_stats_to_db, save_stats_to_json

    stats = calc_stats_from_db(lookback=args.lookback)
    if stats:
        date_str = stats[0]["latest_date"]
        if len(date_str) == 8 and date_str.isdigit():
            date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
        save_stats_to_db(stats, date_str)
        save_stats_to_json(stats, date_str)

    # 输出结果
    print()
    print("=" * 62)
    print(f"  {'股票名称':<10s} {'代码':<10s} {'连红天数':>6s}  {'红K天数':>6s}  {'30日涨幅':>8s}")
    print("-" * 62)
    for s in stats[:20]:
        name = s.get('name', '') or s['code']
        chg = s['period_change_pct']
        chg_str = f"+{chg:.2f}%" if chg >= 0 else f"{chg:.2f}%"
        fire = " 🔥" if s['consecutive_red_days'] >= 8 else ""
        rocket = " 🚀" if chg > 40 else ""
        print(f"  {name:<10s} {s['code']:<10s} {s['consecutive_red_days']:>2d} 天{fire:<4s} {s['red_days_in_period']:>2d} 天   {chg_str:>8s}{rocket}")
    print("=" * 62)

    if stats:
        max_s = stats[0]['consecutive_red_days']
        avg_r = sum(r['red_days_in_period'] for r in stats) / len(stats)
        avg_c = sum(r['period_change_pct'] for r in stats) / len(stats)
        up = sum(1 for r in stats if r['period_change_pct'] > 0)
        print(f"\n📊 市场摘要: 最长连红 {max_s}天 | 平均红K {avg_r:.1f}/{args.lookback} | 涨/跌 {up}/{len(stats)-up}")

    print(f"\n✅ 初始化完成！")
    print(f"   daily_kline: {total_rows} 条原始日线")
    print(f"   kline_stats: {len(stats)} 条统计结果")
    print()


if __name__ == "__main__":
    main()
