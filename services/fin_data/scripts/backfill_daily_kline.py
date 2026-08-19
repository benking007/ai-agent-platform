#!/usr/bin/env python3
"""历史修复脚本：一次性回填 legacy daily_kline 5/1-6/4 缺洞 + 清掉 kline_stats 脏数据 + 重算。

现行红K统计真源是 mirror_a_daily。新数据缺失应优先修复 data_mirror / backfill_mirror，
本脚本仅保留给 daily_kline 历史缺洞排查。

策略：
  1. 从 tushare_trade_cal 拿 5/1-6/4 所有 is_open=1 交易日
  2. 逐日 pro.daily(trade_date=...) → upsert_daily_kline（已修复 chunked）
  3. DELETE kline_stats WHERE date BETWEEN '2026-05-01' AND '2026-06-05'
  4. 跑 calc_stats_from_db + save_stats_to_db 重算红 K（calc_stats_from_db 读取 mirror_a_daily）

预计 23 个交易日 × 10 秒 + 重算 ~30 秒 ≈ 4-5 分钟。
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# 加 fin_data 到 sys.path
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))


def main():
    # 加载 .env（同 backfill_mirror.py）
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip("'").strip('"')
            if k and k not in os.environ:
                os.environ[k] = v

    from crawl.crawl_kline_stats import _get_pro, calc_stats_from_db, save_stats_to_db, save_stats_to_json
    from core.db import upsert_daily_kline, count_daily_kline_by_date
    from core.db_connection import get_connection

    pro = _get_pro()
    if pro is None:
        print("[fatal] TUSHARE_TOKEN 未配置", file=sys.stderr)
        return 1

    # 1) 取 5/1-6/4 交易日列表
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT cal_date FROM tushare_trade_cal
            WHERE is_open=1 AND cal_date >= '2026-05-01' AND cal_date <= '2026-06-04'
            ORDER BY cal_date ASC
        """)
        dates = [str(r["cal_date"]).replace("-", "") for r in cur.fetchall()]
    finally:
        conn.close()
    print(f"[backfill] 需要回填 {len(dates)} 个交易日: {dates[0]} → {dates[-1]}", file=sys.stderr)

    # 2) 名称映射（一次拿）
    name_map = {}
    try:
        df_names = pro.stock_basic(exchange='', list_status='L', fields='ts_code,name')
        name_map = dict(zip(df_names['ts_code'], df_names['name']))
        print(f"[backfill] stock names: {len(name_map)}", file=sys.stderr)
    except Exception as e:
        print(f"[backfill] warn: stock_basic 失败: {e}", file=sys.stderr)
    time.sleep(0.3)

    # 3) 逐日拉 + upsert
    t0 = time.time()
    ok = fail = 0
    for i, td in enumerate(dates, 1):
        if count_daily_kline_by_date(td) > 0:
            print(f"  [{i}/{len(dates)}] {td} 已在 DB，跳过", file=sys.stderr)
            continue
        try:
            df = pro.daily(trade_date=td)
            if df is None or len(df) == 0:
                print(f"  [{i}/{len(dates)}] {td} Tushare 返回空，跳过", file=sys.stderr)
                fail += 1
                continue
            items = df.to_dict("records")
            for item in items:
                item["name"] = name_map.get(item.get("ts_code", ""), "")
            count = upsert_daily_kline(items, td)
            print(f"  [{i}/{len(dates)}] {td} → {count} 条 ({time.time()-t0:.0f}s elapsed)", file=sys.stderr)
            ok += 1
            time.sleep(0.3)
        except Exception as e:
            print(f"  [{i}/{len(dates)}] {td} 失败: {e}", file=sys.stderr)
            fail += 1

    print(f"[backfill] daily_kline 完成 ok={ok} fail={fail} ({time.time()-t0:.0f}s)", file=sys.stderr)

    # 4) 清掉 kline_stats 5/1-6/5 脏数据
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM kline_stats WHERE date BETWEEN '2026-05-01' AND '2026-06-05'")
        deleted = cur.rowcount
        conn.commit()
        print(f"[backfill] 清掉 kline_stats 脏数据 {deleted} 行", file=sys.stderr)
    finally:
        conn.close()

    # 5) 重算红 K（现行计算读取 mirror_a_daily）
    print(f"[backfill] 开始重算红 K 统计...", file=sys.stderr)
    stats = calc_stats_from_db(lookback=30)
    if stats:
        date_str = stats[0]["latest_date"]
        if len(date_str) == 8 and date_str.isdigit():
            date_str = f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}"
        save_stats_to_db(stats, date_str)
        save_stats_to_json(stats, date_str)
        print(f"[backfill] kline_stats {date_str} 重算完成 {len(stats)} 条", file=sys.stderr)
    else:
        print(f"[backfill] 重算返回空 stats", file=sys.stderr)

    print(f"[backfill] DONE total {time.time()-t0:.0f}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
