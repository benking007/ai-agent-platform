#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全 A 股红 K 线 / 涨跌幅统计爬虫

日常增量模式（默认）：只获取今日 1 天日线 + 读取 DB 昨日统计，增量计算。
全量初始化模式：获取 N 天日线从头计算（首次部署用 scripts/init_kline_stats.py）。

用法:
    python3 crawl_kline_stats.py                     # 增量模式（日常，1次API调用）
    python3 crawl_kline_stats.py --full --days 45     # 全量模式（重算）
"""

import argparse
import json
import logging
import os
import time
from datetime import datetime, timedelta
from typing import Optional

import pandas as pd

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_kline_stats")


# ================================================================
#  数据获取
# ================================================================

def _get_pro():
    """获取 tushare pro 实例"""
    token = os.environ.get("TUSHARE_TOKEN", "")
    if not token:
        return None
    import tushare as ts
    return ts.pro_api(token)


def fetch_stock_names(pro) -> dict[str, str]:
    """获取全 A 股代码→名称映射"""
    try:
        df = pro.stock_basic(exchange='', list_status='L', fields='ts_code,name')
        return dict(zip(df['ts_code'], df['name']))
    except Exception as e:
        logger.warning(f"获取股票名称失败: {e}")
        return {}


def fetch_today_daily(pro, trade_date: str = None) -> Optional[pd.DataFrame]:
    """
    获取单日全市场日线（1 次 API 调用）

    Args:
        trade_date: 日期 YYYYMMDD，默认最近交易日
    """
    if trade_date is None:
        # 从今天往回找最近的有数据的交易日
        current = datetime.now()
        for i in range(5):
            d = (current - timedelta(days=i)).strftime("%Y%m%d")
            try:
                df = pro.daily(trade_date=d)
                if df is not None and len(df) > 0:
                    logger.info(f"获取日线 {d}: {len(df)} 条")
                    return df[["ts_code", "trade_date", "open", "close", "high", "low", "pct_chg"]]
                time.sleep(0.3)
            except Exception as e:
                logger.warning(f"获取 {d} 失败: {e}")
                time.sleep(1)
        return None

    try:
        df = pro.daily(trade_date=trade_date)
        if df is not None and len(df) > 0:
            logger.info(f"获取日线 {trade_date}: {len(df)} 条")
            return df[["ts_code", "trade_date", "open", "close", "high", "low", "pct_chg"]]
    except Exception as e:
        logger.error(f"获取 {trade_date} 失败: {e}")
    return None


# ================================================================
#  增量计算
# ================================================================

def calc_incremental(today_df: pd.DataFrame, name_map: dict) -> list[dict]:
    """
    增量计算：今日日线 + DB 昨日统计 → 今日统计

    逻辑:
    - 今日 close > open → 红K，连红 = 昨日连红 + 1；否则连红 = 0
    - 红K天数 = 昨日红K天数 + (今日红K ? 1 : 0)，超过30则保持30（近似）
    - 涨跌幅：使用昨日记录反推30天前价格，加入今日数据重算
    """
    logger.info("增量计算模式...")

    # 读取 DB 中最新一天的统计
    prev_map = {}
    try:
        from db import get_kline_stats_latest
        prev_rows = get_kline_stats_latest(limit=10000)
        prev_map = {r["ts_code"]: r for r in prev_rows}
        logger.info(f"读取昨日统计: {len(prev_map)} 条")
    except Exception as e:
        logger.warning(f"读取昨日统计失败: {e}，将按首次处理")

    today_df = today_df.copy()
    today_df["open"] = pd.to_numeric(today_df["open"], errors="coerce")
    today_df["close"] = pd.to_numeric(today_df["close"], errors="coerce")
    today_df["pct_chg"] = pd.to_numeric(today_df["pct_chg"], errors="coerce")
    today_df = today_df.dropna(subset=["open", "close"])

    results = []
    for _, row in today_df.iterrows():
        ts_code = row["ts_code"]
        today_open = float(row["open"])
        today_close = float(row["close"])
        today_pct = float(row.get("pct_chg", 0) or 0)
        today_red = 1 if today_close > today_open else 0
        trade_date = str(row["trade_date"])

        prev = prev_map.get(ts_code, {})
        prev_consecutive = prev.get("consecutive_red_days", 0)
        prev_red_days = prev.get("red_days_in_period", 0)
        prev_period = prev.get("period_days", 0)
        prev_change = prev.get("period_change_pct", 0)
        prev_close = prev.get("latest_close", today_close)

        # 1. 连续红K
        if today_red:
            consecutive = prev_consecutive + 1
        else:
            consecutive = 0

        # 2. 红K天数（近似：加上今天，封顶30）
        red_days = min(prev_red_days + today_red, 30)
        period_days = min(prev_period + 1, 30)

        # 3. 区间涨跌幅（近似重算）
        # 用昨天的 period_change_pct 和 close 反推30天前价格
        if prev_close > 0 and prev_change != 0 and prev_period > 0:
            base_close = prev_close / (1 + prev_change / 100)
            change_pct = round((today_close / base_close - 1) * 100, 2) if base_close > 0 else 0
        elif prev_close > 0:
            change_pct = round((today_close / prev_close - 1) * 100, 2)
        else:
            change_pct = 0

        code = ts_code.split(".")[0] if "." in ts_code else ts_code
        name = name_map.get(ts_code, prev.get("name", ""))

        results.append({
            "ts_code": ts_code,
            "code": code,
            "name": name,
            "latest_date": trade_date,
            "latest_close": today_close,
            "latest_pct_chg": round(today_pct, 2),
            "consecutive_red_days": consecutive,
            "red_days_in_period": red_days,
            "period_days": period_days,
            "period_change_pct": change_pct,
        })

    results.sort(key=lambda x: x["consecutive_red_days"], reverse=True)
    logger.info(f"增量统计完成: {len(results)} 只")
    return results


# ================================================================
#  全量计算（init 和 --full 模式用）
# ================================================================

def fetch_daily_tushare_full(pro, days: int = 60) -> Optional[pd.DataFrame]:
    """获取多天全市场日线（全量模式）"""
    all_dfs = []
    current = datetime.now()

    for attempt in range(days + 20):
        date_str = current.strftime("%Y%m%d")
        try:
            df = pro.daily(trade_date=date_str)
            if df is not None and len(df) > 0:
                all_dfs.append(df[["ts_code", "trade_date", "open", "close", "high", "low", "pct_chg"]])
                logger.info(f"  [{len(all_dfs)}/{days}] {date_str}: {len(df)} 条")
                if len(all_dfs) >= days:
                    break
            time.sleep(0.3)
        except Exception as e:
            logger.warning(f"  {date_str}: {e}")
            time.sleep(3)
        current -= timedelta(days=1)

    if not all_dfs:
        return None
    return pd.concat(all_dfs, ignore_index=True)


def calc_full(daily_df: pd.DataFrame, lookback: int, name_map: dict) -> list[dict]:
    """全量计算（同 init 脚本逻辑）"""
    logger.info(f"全量计算模式 (lookback={lookback})...")
    daily_df = daily_df.copy()
    daily_df["open"] = pd.to_numeric(daily_df["open"], errors="coerce")
    daily_df["close"] = pd.to_numeric(daily_df["close"], errors="coerce")
    daily_df["pct_chg"] = pd.to_numeric(daily_df["pct_chg"], errors="coerce")
    daily_df = daily_df.dropna(subset=["open", "close"])
    daily_df["is_red"] = (daily_df["close"] > daily_df["open"]).astype(int)
    daily_df = daily_df.sort_values(["ts_code", "trade_date"])

    results = []
    for ts_code, group in daily_df.groupby("ts_code"):
        group = group.sort_values("trade_date").reset_index(drop=True)
        if len(group) < 2:
            continue
        recent = group.tail(lookback)

        consecutive = 0
        for idx in range(len(group) - 1, -1, -1):
            if group.iloc[idx]["is_red"] == 1:
                consecutive += 1
            else:
                break

        red_days = int(recent["is_red"].sum())
        first_close = recent.iloc[0]["close"]
        last_close = recent.iloc[-1]["close"]
        chg = round((last_close / first_close - 1) * 100, 2) if first_close > 0 else 0

        latest = group.iloc[-1]
        code = ts_code.split(".")[0] if "." in ts_code else ts_code

        results.append({
            "ts_code": ts_code, "code": code,
            "name": name_map.get(ts_code, ""),
            "latest_date": str(latest["trade_date"]),
            "latest_close": float(latest["close"]),
            "latest_pct_chg": round(float(latest.get("pct_chg", 0) or 0), 2),
            "consecutive_red_days": consecutive,
            "red_days_in_period": red_days,
            "period_days": len(recent),
            "period_change_pct": chg,
        })

    results.sort(key=lambda x: x["consecutive_red_days"], reverse=True)
    logger.info(f"全量统计完成: {len(results)} 只")
    return results


# ================================================================
#  存储
# ================================================================

def save_to_db(stats: list[dict], date_str: str = None):
    """保存统计结果到 SQLite"""
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")
    try:
        from db import init_db, get_connection
        init_db()
        conn = get_connection()
        conn.execute("DELETE FROM kline_stats WHERE date = ?", (date_str,))
        created_at = datetime.now().strftime("%Y-%m-%dT%H:%M:%S+08:00")
        for item in stats:
            conn.execute(
                """INSERT INTO kline_stats (
                    date, ts_code, code, name, latest_close, latest_pct_chg,
                    consecutive_red_days, red_days_in_period, period_days,
                    period_change_pct, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (date_str, item["ts_code"], item["code"], item.get("name", ""),
                 item["latest_close"], item["latest_pct_chg"],
                 item["consecutive_red_days"], item["red_days_in_period"],
                 item["period_days"], item["period_change_pct"], created_at),
            )
        conn.commit()
        conn.close()
        logger.info(f"写入 {len(stats)} 条到 kline_stats (date={date_str})")
    except Exception as e:
        logger.error(f"写入数据库失败: {e}")
        raise


def save_to_json(stats: list[dict], date_str: str = None):
    """保存到 JSON 文件"""
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")
    out_dir = os.path.join(os.path.dirname(__file__), "data", "kline_stats")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{date_str}.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"date": date_str, "count": len(stats), "items": stats},
                  f, ensure_ascii=False, indent=2)
    logger.info(f"JSON: {out_path}")


# ================================================================
#  主流程
# ================================================================

def run_kline_crawl(full: bool = False, days: int = 45, lookback: int = 30) -> list[dict]:
    """
    执行红 K 线统计

    Args:
        full: True=全量模式（获取N天数据从头算），False=增量模式（只获取今天1天）
        days: 全量模式的回溯天数
        lookback: 统计回溯交易日数
    """
    start_time = time.time()
    logger.info("=" * 50)

    pro = _get_pro()
    if pro is None:
        logger.error("未设置 TUSHARE_TOKEN")
        return []

    # 获取名称（尝试，失败也继续）
    name_map = fetch_stock_names(pro)
    time.sleep(0.3)

    if full:
        # 全量模式
        logger.info(f"全量模式: 获取 {days} 天日线...")
        daily_df = fetch_daily_tushare_full(pro, days=days)
        if daily_df is None:
            logger.error("无法获取日线数据")
            return []
        stats = calc_full(daily_df, lookback, name_map)
    else:
        # 增量模式：只获取今天 1 天
        logger.info("增量模式: 获取今日日线...")
        today_df = fetch_today_daily(pro)
        if today_df is None:
            logger.error("无法获取今日日线（可能未收盘）")
            return []
        stats = calc_incremental(today_df, name_map)

    if not stats:
        return []

    # 存储
    date_str = datetime.now().strftime("%Y-%m-%d")
    try:
        save_to_db(stats, date_str)
    except Exception:
        pass
    save_to_json(stats, date_str)

    elapsed = round(time.time() - start_time, 1)
    logger.info(f"完成 ({elapsed}s): {len(stats)} 只")
    return stats


# ================================================================
#  CLI
# ================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="全 A 股红 K 线统计")
    parser.add_argument("--full", action="store_true", help="全量模式（获取N天数据重算，慢）")
    parser.add_argument("--days", type=int, default=45, help="全量模式回溯天数 (默认: 45)")
    parser.add_argument("--lookback", type=int, default=30, help="统计周期 (默认: 30)")
    args = parser.parse_args()

    stats = run_kline_crawl(full=args.full, days=args.days, lookback=args.lookback)

    if stats:
        print(f"\n✅ 统计完成: {len(stats)} 只股票")
        print(f"\n{'股票名称':<10s} {'代码':<10s} {'连红天数':>6s}  {'红K天数':>6s}  {'30日涨幅':>8s}")
        print("-" * 58)
        for s in stats[:20]:
            name = s.get('name', '') or s['code']
            chg = s['period_change_pct']
            chg_str = f"+{chg:.2f}%" if chg >= 0 else f"{chg:.2f}%"
            fire = " 🔥" if s['consecutive_red_days'] >= 8 else ""
            rocket = " 🚀" if chg > 40 else ""
            print(f"  {name:<10s} {s['code']:<10s} {s['consecutive_red_days']:>2d} 天{fire:<4s} {s['red_days_in_period']:>2d} 天   {chg_str:>8s}{rocket}")
