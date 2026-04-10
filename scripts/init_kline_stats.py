#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
红 K 线统计 · 首次初始化脚本

首次部署时运行此脚本，获取最近 35 个交易日的全市场日线数据，
计算连续红K线、30日红K天数、30日涨跌幅，写入数据库。

本脚本采用延迟调用策略（每次请求间隔 3 秒），避免触发 Tushare 频率限制。
预计耗时约 3-5 分钟。

用法:
    export TUSHARE_TOKEN="你的token"
    python3 scripts/init_kline_stats.py

    # 自定义参数
    python3 scripts/init_kline_stats.py --days 45 --delay 5
"""

import argparse
import os
import sys
import time
import logging
from datetime import datetime, timedelta

# 确保能找到项目根目录的模块
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pandas as pd

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("init_kline")


def main():
    parser = argparse.ArgumentParser(description="红 K 线统计 · 首次初始化")
    parser.add_argument("--days", type=int, default=35, help="获取多少个交易日的数据 (默认: 35)")
    parser.add_argument("--delay", type=float, default=3.0, help="每次请求间隔秒数 (默认: 3.0)")
    parser.add_argument("--lookback", type=int, default=30, help="统计回溯交易日数 (默认: 30)")
    args = parser.parse_args()

    token = os.environ.get("TUSHARE_TOKEN", "")
    if not token:
        print("❌ 请先设置 TUSHARE_TOKEN 环境变量")
        print("   export TUSHARE_TOKEN=\"你的token\"")
        sys.exit(1)

    print()
    print("=" * 55)
    print("  📊 红 K 线统计 · 首次初始化")
    print("=" * 55)
    print(f"  获取天数: {args.days} 个交易日")
    print(f"  请求间隔: {args.delay} 秒")
    print(f"  统计回溯: {args.lookback} 个交易日")
    print()

    try:
        import tushare as ts
        pro = ts.pro_api(token)
    except Exception as e:
        print(f"❌ Tushare 初始化失败: {e}")
        sys.exit(1)

    # ========== 1. 获取股票名称 ==========
    print("📋 步骤 1/3: 获取股票名称...")
    name_map = {}
    try:
        names = pro.stock_basic(exchange='', list_status='L', fields='ts_code,name')
        name_map = dict(zip(names['ts_code'], names['name']))
        print(f"   ✅ {len(name_map)} 只股票")
    except Exception as e:
        print(f"   ⚠️ 名称获取失败: {e}（将用代码替代）")
    time.sleep(args.delay)

    # ========== 2. 逐天获取日线数据 ==========
    print(f"\n📈 步骤 2/3: 获取日线数据（{args.days} 个交易日）...")
    all_dfs = []
    current = datetime.now() - timedelta(days=1)  # 从昨天开始（今天可能未收盘）
    max_attempts = args.days + 20  # 多尝试一些（跳过周末/节假日）
    fail_streak = 0

    for attempt in range(max_attempts):
        date_str = current.strftime("%Y%m%d")

        try:
            df = pro.daily(trade_date=date_str)
            if df is not None and len(df) > 0:
                all_dfs.append(df[['ts_code', 'trade_date', 'open', 'close', 'high', 'low', 'pct_chg']])
                print(f"   [{len(all_dfs):>2d}/{args.days}] {date_str}: {len(df)} 条 ✅")
                fail_streak = 0
                if len(all_dfs) >= args.days:
                    break
            else:
                # 非交易日，静默跳过
                fail_streak += 1
        except Exception as e:
            err = str(e)
            if "IP" in err:
                print(f"   {date_str}: IP 限制，等待 {args.delay * 3:.0f} 秒后重试...")
                time.sleep(args.delay * 3)
                # 重试
                try:
                    df = pro.daily(trade_date=date_str)
                    if df is not None and len(df) > 0:
                        all_dfs.append(df[['ts_code', 'trade_date', 'open', 'close', 'high', 'low', 'pct_chg']])
                        print(f"   [{len(all_dfs):>2d}/{args.days}] {date_str}: {len(df)} 条 ✅ (重试)")
                        fail_streak = 0
                        if len(all_dfs) >= args.days:
                            break
                except Exception:
                    fail_streak += 1
            elif "权限" in err:
                print(f"   ❌ 接口权限不足: {err}")
                print("      请确保 Tushare 积分 ≥ 120")
                sys.exit(1)
            else:
                print(f"   {date_str}: {err}")
                fail_streak += 1

        current -= timedelta(days=1)
        time.sleep(args.delay)

        if fail_streak > 15:
            print("   ⚠️ 连续多天无数据，停止")
            break

    if not all_dfs:
        print("\n❌ 未获取到任何日线数据，请检查 Token 和网络")
        sys.exit(1)

    print(f"\n   获取完成: {len(all_dfs)} 个交易日")

    # ========== 3. 计算统计 ==========
    print(f"\n🧮 步骤 3/3: 计算红 K 线统计...")

    daily = pd.concat(all_dfs, ignore_index=True)
    daily['open'] = pd.to_numeric(daily['open'], errors='coerce')
    daily['close'] = pd.to_numeric(daily['close'], errors='coerce')
    daily['pct_chg'] = pd.to_numeric(daily['pct_chg'], errors='coerce')
    daily = daily.dropna(subset=['open', 'close'])
    daily['is_red'] = (daily['close'] > daily['open']).astype(int)
    daily = daily.sort_values(['ts_code', 'trade_date'])

    results = []
    grouped = daily.groupby('ts_code')
    total = len(grouped)

    for i, (ts_code, group) in enumerate(grouped):
        group = group.sort_values('trade_date').reset_index(drop=True)
        if len(group) < 2:
            continue

        recent = group.tail(args.lookback)

        # 连续红K
        consecutive = 0
        for idx in range(len(group) - 1, -1, -1):
            if group.iloc[idx]['is_red'] == 1:
                consecutive += 1
            else:
                break

        # 红K天数
        red_days = int(recent['is_red'].sum())

        # 区间涨跌幅
        first_close = recent.iloc[0]['close']
        last_close = recent.iloc[-1]['close']
        chg = round((last_close / first_close - 1) * 100, 2) if first_close > 0 else 0

        latest = group.iloc[-1]
        code = ts_code.split('.')[0]

        results.append({
            'ts_code': ts_code,
            'code': code,
            'name': name_map.get(ts_code, ''),
            'latest_date': str(latest['trade_date']),
            'latest_close': float(latest['close']),
            'latest_pct_chg': round(float(latest.get('pct_chg', 0) or 0), 2),
            'consecutive_red_days': consecutive,
            'red_days_in_period': red_days,
            'period_days': len(recent),
            'period_change_pct': chg,
        })

    results.sort(key=lambda x: (-x['consecutive_red_days'], -x['period_change_pct']))
    print(f"   ✅ 统计完成: {len(results)} 只股票")

    # ========== 写入数据库 ==========
    date_str = datetime.now().strftime("%Y-%m-%d")
    try:
        from crawl_kline_stats import save_to_db, save_to_json
        save_to_db(results, date_str)
        save_to_json(results, date_str)
    except Exception as e:
        print(f"   ⚠️ 数据库写入失败: {e}，仅保存 JSON")
        from crawl_kline_stats import save_to_json
        save_to_json(results, date_str)

    # ========== 输出结果 ==========
    print()
    print("=" * 62)
    print(f"  {'股票名称':<10s} {'代码':<10s} {'连红天数':>6s}  {'红K天数':>6s}  {'30日涨幅':>8s}")
    print("-" * 62)
    for s in results[:20]:
        name = s.get('name', '') or s['code']
        chg = s['period_change_pct']
        chg_str = f"+{chg:.2f}%" if chg >= 0 else f"{chg:.2f}%"
        fire = " 🔥" if s['consecutive_red_days'] >= 8 else ""
        rocket = " 🚀" if chg > 40 else ""
        print(
            f"  {name:<10s} {s['code']:<10s} "
            f"{s['consecutive_red_days']:>2d} 天{fire:<4s} "
            f"{s['red_days_in_period']:>2d} 天   "
            f"{chg_str:>8s}{rocket}"
        )
    print("=" * 62)

    # 摘要
    if results:
        max_streak = results[0]['consecutive_red_days']
        avg_red = sum(r['red_days_in_period'] for r in results) / len(results)
        avg_chg = sum(r['period_change_pct'] for r in results) / len(results)
        up_count = sum(1 for r in results if r['period_change_pct'] > 0)
        print(f"\n📊 市场摘要:")
        print(f"   最长连红: {max_streak} 天")
        print(f"   平均红K: {avg_red:.1f} / {args.lookback} 天")
        print(f"   平均涨幅: {avg_chg:+.2f}%")
        print(f"   上涨/下跌: {up_count}/{len(results) - up_count}")

    print(f"\n✅ 初始化完成！数据已写入数据库。")
    print(f"   验证: curl http://localhost:8000/api/v1/sources/kline_stats/latest?limit=5")
    print()


if __name__ == "__main__":
    main()
