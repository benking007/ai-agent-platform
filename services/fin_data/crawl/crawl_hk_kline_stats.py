#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
港股红 K 线统计爬虫（精简版 — 基于 mirror_hk_daily，不调 Tushare）。

与 A 股版 crawl_kline_stats.py 的区别：
  - 不调 Tushare API（mirror_hk_daily 已由 data_mirror cron 每日同步）
  - 股票名从 hk_basic 缓存拿（首次拉取后 24h TTL）
  - 统计逻辑复用 calc_stats_from_db（适配 mirror_hk_daily 列名）

用法:
    python3 crawl_hk_kline_stats.py                # 日常增量
    python3 crawl_hk_kline_stats.py --lookback 30  # 自定义回看天数
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime

import _repo_root  # noqa: F401
import pandas as pd

from core._timeutil import BJ_TZ

from core.db_config import FIN_DATA_LEGACY_WRITE

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_hk_kline_stats")

# ─── 股票名称缓存 ──────────────────────────────────────────────────────────

def _get_hk_name_map() -> dict[str, str]:
    """从 tushare hk_basic 缓存拿港股名称（24h TTL，失败回退到 mirror 表拉 distinct）。"""
    try:
        from clients.tushare_client_pool import call as tscall
        df = tscall('hk_basic', list_status='L', fields='ts_code,name', ttl=86400)
        return dict(zip(df['ts_code'], df['name']))
    except Exception:
        pass

    # 兜底：从 mirror 表直接拿
    try:
        from core.db import get_connection
        conn = get_connection()
        rows = conn.execute(
            "SELECT DISTINCT ts_code FROM mirror_hk_daily"
        ).fetchall()
        conn.close()
        return {r['ts_code']: r['ts_code'] for r in rows}
    except Exception:
        return {}


# ─── 基于 mirror_hk_daily 本地计算 ─────────────────────────────────────────

def calc_stats_from_mirror(lookback: int = 30) -> list[dict]:
    """从 mirror_hk_daily 读取最近 N 个交易日，计算红K统计。"""
    from core.db import init_db, get_connection

    init_db()
    conn = get_connection()

    try:
        # 最近 lookback 个交易日（mysql）
        dates_rows = conn.execute(
            "SELECT DISTINCT trade_date FROM mirror_hk_daily "
            "ORDER BY trade_date DESC LIMIT %s",
            (lookback + 10,)
        ).fetchall()

        if not dates_rows:
            logger.error("mirror_hk_daily 表无数据")
            return []

        trade_dates = [str(r['trade_date']) for r in dates_rows]
        logger.info(
            "mirror_hk_daily 中有 %d 个交易日 (%s ~ %s)",
            len(trade_dates), trade_dates[-1], trade_dates[0],
        )

        # 批量读取
        placeholders = ",".join(["%s"] * len(trade_dates))
        rows = conn.execute(
            f"SELECT ts_code, trade_date, open, close, pct_chg "
            f"FROM mirror_hk_daily "
            f"WHERE trade_date IN ({placeholders}) "
            f"ORDER BY ts_code, trade_date ASC",
            trade_dates,
        ).fetchall()

        logger.info("读取 %d 条 HK 日线记录", len(rows))

    finally:
        conn.close()

    if not rows:
        return []

    # DataFrame 计算
    df = pd.DataFrame([dict(r) for r in rows])
    df["open"] = pd.to_numeric(df["open"], errors="coerce")
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["pct_chg"] = pd.to_numeric(df["pct_chg"], errors="coerce")
    df = df.dropna(subset=["open", "close"])
    df["is_red"] = (df["close"] > df["open"]).astype(int)

    recent_dates = sorted(trade_dates)[-lookback:]

    results = []
    for ts_code, group in df.groupby("ts_code"):
        group = group.sort_values("trade_date").reset_index(drop=True)
        if len(group) < 2:
            continue

        # 连续红K
        consecutive = 0
        for idx in range(len(group) - 1, -1, -1):
            if group.iloc[idx]["is_red"] == 1:
                consecutive += 1
            else:
                break

        # 红K天数 + 区间涨跌幅
        recent = group[group["trade_date"].isin(recent_dates)]
        red_days = int(recent["is_red"].sum()) if len(recent) > 0 else 0

        if len(recent) >= 2:
            first_close = recent.iloc[0]["close"]
            last_close = recent.iloc[-1]["close"]
            chg = round((last_close / first_close - 1) * 100, 2) if first_close > 0 else 0
        else:
            chg = 0

        latest = group.iloc[-1]
        results.append({
            "ts_code": ts_code,
            "code": ts_code.replace(".HK", ""),
            "latest_date": str(latest["trade_date"]),
            "latest_close": float(latest["close"]),
            "latest_pct_chg": round(float(latest.get("pct_chg", 0) or 0), 2),
            "consecutive_red_days": consecutive,
            "red_days_in_period": red_days,
            "period_days": len(recent),
            "period_change_pct": chg,
        })

    results.sort(key=lambda x: x["consecutive_red_days"], reverse=True)
    logger.info("HK 统计完成: %d 只股票", len(results))

    if results:
        max_s = results[0]["consecutive_red_days"]
        avg_r = sum(r["red_days_in_period"] for r in results) / len(results)
        avg_c = sum(r["period_change_pct"] for r in results) / len(results)
        up = sum(1 for r in results if r["period_change_pct"] > 0)
        logger.info(
            "  最长连红: %d天 | 平均红K: %.1f | 平均涨幅: %.2f%% | 涨/跌: %d/%d",
            max_s, avg_r, avg_c, up, len(results) - up,
        )

    return results


# ─── 存储 ──────────────────────────────────────────────────────────────────

def save_stats_to_db(stats: list[dict], date_str: str = None):
    """写入 hk_kline_stats 表。"""
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")
    if not stats:
        return
    if FIN_DATA_LEGACY_WRITE:
        from core.db import get_connection, init_db

        init_db()
        conn = get_connection()
        try:
            conn.execute("DELETE FROM hk_kline_stats WHERE date = %s", (date_str,))
            conn.commit()
            created_at = datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00")
            rows = [
                (date_str, item["ts_code"], item["code"],
                 item["latest_close"], item["latest_pct_chg"],
                 item["consecutive_red_days"], item["red_days_in_period"],
                 item["period_days"], item["period_change_pct"], created_at)
                for item in stats
            ]
            sql = (
                "INSERT INTO hk_kline_stats ("
                "date, ts_code, code, latest_close, latest_pct_chg, "
                "consecutive_red_days, red_days_in_period, period_days, "
                "period_change_pct, created_at"
                ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            )
            chunk = 500
            for i in range(0, len(rows), chunk):
                conn.executemany(sql, rows[i:i + chunk])
                conn.commit()
            logger.info("hk_kline_stats 写入 %d 条 (date=%s)", len(rows), date_str)
        finally:
            conn.close()
    from core.db import _dual
    _dual("hk_kline_stats", "write_hk_kline_stats", stats, date_str)


def save_stats_to_json(stats: list[dict], date_str: str = None):
    """JSON 归档。"""
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")
    out_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "hk_kline_stats")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{date_str}.json")
    # 补充股票名
    name_map = _get_hk_name_map()
    for s in stats:
        s["name"] = name_map.get(s["ts_code"], "")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(
            {"date": date_str, "count": len(stats), "items": stats},
            f, ensure_ascii=False, indent=2,
        )
    logger.info("JSON: %s", out_path)


# ─── 主入口 ────────────────────────────────────────────────────────────────

def run_hk_kline_crawl(lookback: int = 30) -> list[dict]:
    start_time = time.time()
    logger.info("=" * 50)
    logger.info("开始港股红 K 线统计（基于 mirror_hk_daily）...")

    stats = calc_stats_from_mirror(lookback=lookback)
    if not stats:
        logger.warning("无统计结果")
        return []

    date_str = datetime.now().strftime("%Y-%m-%d")
    save_stats_to_db(stats, date_str)
    save_stats_to_json(stats, date_str)

    elapsed = round(time.time() - start_time, 1)
    logger.info("港股红K全流程完成 (%.1fs)", elapsed)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="港股红 K 线统计（基于 mirror_hk_daily）")
    parser.add_argument("--lookback", type=int, default=30, help="统计周期 (默认: 30)")
    args = parser.parse_args()

    stats = run_hk_kline_crawl(lookback=args.lookback)

    if stats:
        name_map = _get_hk_name_map()
        print(f"\n✅ HK 统计完成: {len(stats)} 只")
        print(f"\n{'股票名称':<16s} {'代码':<8s} {'连红天数':>6s}  {'红K天数':>6s}  {'30日涨幅':>8s}")
        print("-" * 64)
        for s in stats[:20]:
            name = name_map.get(s['ts_code'], s['code'])
            chg = s['period_change_pct']
            chg_str = f"+{chg:.2f}%" if chg >= 0 else f"{chg:.2f}%"
            fire = " 🔥" if s['consecutive_red_days'] >= 8 else ""
            rocket = " 🚀" if chg > 40 else ""
            print(
                f"  {name:<16s} {s['code']:<8s} "
                f"{s['consecutive_red_days']:>2d} 天{fire:<4s} "
                f"{s['red_days_in_period']:>2d} 天   {chg_str:>8s}{rocket}"
            )
