#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
全 A 股红 K 线 / 涨跌幅统计爬虫

统计全 A 股市场每只股票的：
  1. 连续红 K 线天数（截至最新交易日，连续 close > open 的天数）
  2. 最近 30 个交易日内的红 K 线天数
  3. 最近 30 个交易日的区间涨跌幅

数据源优先级：Tushare daily（全市场按日获取） > AKShare（逐只获取，备用）

用法:
    python3 crawl_kline_stats.py                          # 使用 Tushare
    python3 crawl_kline_stats.py --source akshare         # 使用 AKShare（慢）
    python3 crawl_kline_stats.py --days 60                # 自定义回溯天数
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
#  数据获取层
# ================================================================

def fetch_stock_names(token: str) -> dict[str, str]:
    """获取全 A 股代码→名称映射"""
    try:
        import tushare as ts
        pro = ts.pro_api(token)
        df = pro.stock_basic(exchange='', list_status='L', fields='ts_code,name')
        name_map = dict(zip(df['ts_code'], df['name']))
        logger.info(f"获取股票名称: {len(name_map)} 只")
        return name_map
    except Exception as e:
        logger.warning(f"获取股票名称失败: {e}")
        return {}


def fetch_daily_tushare(days: int = 60) -> Optional[pd.DataFrame]:
    """
    通过 Tushare 获取全市场日线数据

    Args:
        days: 回溯的自然日天数（交易日约为 days*0.7）

    Returns:
        DataFrame with columns: ts_code, trade_date, open, close, high, low, pct_chg
    """
    token = os.environ.get("TUSHARE_TOKEN", "")
    if not token:
        logger.warning("未设置 TUSHARE_TOKEN 环境变量")
        return None

    try:
        import tushare as ts
        pro = ts.pro_api(token)
    except Exception as e:
        logger.error(f"Tushare 初始化失败: {e}")
        return None

    # 不依赖 trade_cal 接口，直接按自然日逐天尝试获取
    end_date = datetime.now()
    all_dfs = []
    empty_streak = 0  # 连续空天计数

    current = end_date
    max_attempts = days + 30  # 多尝试一些天（含周末/节假日）
    target_days = days  # 目标获取的交易日数

    for attempt in range(max_attempts):
        date_str = current.strftime("%Y%m%d")
        try:
            df = pro.daily(trade_date=date_str)
            if df is not None and len(df) > 0:
                all_dfs.append(df[["ts_code", "trade_date", "open", "close", "high", "low", "pct_chg"]])
                logger.info(f"  [{len(all_dfs)}/{target_days}] {date_str}: {len(df)} 条")
                empty_streak = 0
                if len(all_dfs) >= target_days:
                    break
            else:
                empty_streak += 1
            time.sleep(0.2)  # Tushare 频率限制
        except Exception as e:
            logger.warning(f"  获取 {date_str} 失败: {e}")
            empty_streak += 1
            time.sleep(1)

        current -= timedelta(days=1)

        # 连续 10 天无数据则停止（不太可能）
        if empty_streak > 10:
            logger.warning("连续多天无数据，停止获取")
            break

    if not all_dfs:
        logger.error("未获取到任何日线数据")
        return None

    result = pd.concat(all_dfs, ignore_index=True)
    logger.info(f"Tushare 总计获取 {len(result)} 条日线 ({len(result['ts_code'].unique())} 只股票, {len(all_dfs)} 个交易日)")
    return result


def fetch_daily_akshare(days: int = 60, max_stocks: int = 0) -> Optional[pd.DataFrame]:
    """
    通过 AKShare 逐只获取日线数据（备用方案，较慢）

    Args:
        days: 回溯天数
        max_stocks: 最多获取多少只（0=不限）
    """
    try:
        import akshare as ak
    except ImportError:
        logger.error("AKShare 未安装")
        return None

    # 获取股票代码列表
    try:
        codes_df = ak.stock_info_a_code_name()
        codes = codes_df["code"].tolist()
        logger.info(f"获取股票代码列表: {len(codes)} 只")
    except Exception as e:
        logger.error(f"获取代码列表失败: {e}")
        return None

    if max_stocks > 0:
        codes = codes[:max_stocks]

    end_date = datetime.now().strftime("%Y%m%d")
    start_date = (datetime.now() - timedelta(days=days + 15)).strftime("%Y%m%d")

    all_dfs = []
    failed = 0
    for i, code in enumerate(codes):
        try:
            df = ak.stock_zh_a_hist(
                symbol=code, period="daily",
                start_date=start_date, end_date=end_date, adjust="",
            )
            if df is not None and len(df) > 0:
                df = df.rename(columns={
                    "日期": "trade_date", "股票代码": "ts_code",
                    "开盘": "open", "收盘": "close",
                    "最高": "high", "最低": "low",
                    "涨跌幅": "pct_chg",
                })
                df["ts_code"] = code
                df["trade_date"] = df["trade_date"].astype(str).str.replace("-", "")
                all_dfs.append(df[["ts_code", "trade_date", "open", "close", "high", "low", "pct_chg"]])

            if (i + 1) % 100 == 0:
                logger.info(f"  进度: {i + 1}/{len(codes)} ({len(all_dfs)} 成功, {failed} 失败)")
            time.sleep(0.5)
        except Exception as e:
            failed += 1
            if failed <= 5:
                logger.warning(f"  {code} 失败: {e}")
            time.sleep(1)

    if not all_dfs:
        logger.error("AKShare 未获取到数据")
        return None

    result = pd.concat(all_dfs, ignore_index=True)
    logger.info(f"AKShare 总计获取 {len(result)} 条日线 ({len(result['ts_code'].unique())} 只股票)")
    return result


# ================================================================
#  统计计算层
# ================================================================

def calc_kline_stats(daily_df: pd.DataFrame, lookback_days: int = 30, name_map: dict = None) -> list[dict]:
    """
    计算全 A 股红 K 线统计

    Args:
        daily_df: 全市场日线 DataFrame（ts_code, trade_date, open, close, pct_chg）
        lookback_days: 回溯的交易日数
        name_map: ts_code → 股票名称映射

    Returns:
        每只股票的统计结果列表
    """
    if name_map is None:
        name_map = {}
    logger.info(f"开始计算红 K 线统计 (回溯 {lookback_days} 个交易日)...")

    # 确保数据类型正确
    daily_df = daily_df.copy()
    daily_df["open"] = pd.to_numeric(daily_df["open"], errors="coerce")
    daily_df["close"] = pd.to_numeric(daily_df["close"], errors="coerce")
    daily_df["pct_chg"] = pd.to_numeric(daily_df["pct_chg"], errors="coerce")
    daily_df = daily_df.dropna(subset=["open", "close"])

    # 标记红 K 线（收盘 > 开盘）
    daily_df["is_red"] = (daily_df["close"] > daily_df["open"]).astype(int)

    # 按股票分组，按日期排序
    daily_df = daily_df.sort_values(["ts_code", "trade_date"])

    results = []
    grouped = daily_df.groupby("ts_code")
    total = len(grouped)

    for i, (ts_code, group) in enumerate(grouped):
        if len(group) < 2:
            continue

        group = group.sort_values("trade_date").reset_index(drop=True)

        # 最近 N 个交易日
        recent = group.tail(lookback_days)

        # 1. 连续红 K 线天数（从最新一天往回数）
        consecutive_red = 0
        for idx in range(len(group) - 1, -1, -1):
            if group.iloc[idx]["is_red"] == 1:
                consecutive_red += 1
            else:
                break

        # 2. 最近 N 天内的红 K 线天数
        red_days = int(recent["is_red"].sum())

        # 3. 最近 N 天的涨跌幅
        if len(recent) >= 2:
            first_close = recent.iloc[0]["close"]
            last_close = recent.iloc[-1]["close"]
            if first_close > 0:
                change_pct = round((last_close / first_close - 1) * 100, 2)
            else:
                change_pct = 0.0
        else:
            change_pct = 0.0

        # 最新价和涨跌幅
        latest = group.iloc[-1]
        latest_date = str(latest["trade_date"])
        latest_close = float(latest["close"])
        latest_pct = float(latest.get("pct_chg", 0) or 0)

        # 股票代码和名称
        code = ts_code.split(".")[0] if "." in ts_code else ts_code
        name = name_map.get(ts_code, "")

        results.append({
            "ts_code": ts_code,
            "code": code,
            "name": name,
            "latest_date": latest_date,
            "latest_close": latest_close,
            "latest_pct_chg": round(latest_pct, 2),
            "consecutive_red_days": consecutive_red,
            "red_days_in_period": red_days,
            "period_days": len(recent),
            "period_change_pct": change_pct,
        })

        if (i + 1) % 1000 == 0:
            logger.debug(f"  统计进度: {i + 1}/{total}")

    # 按连续红 K 线天数降序排序
    results.sort(key=lambda x: x["consecutive_red_days"], reverse=True)

    logger.info(f"统计完成: {len(results)} 只股票")

    # 打印摘要
    if results:
        max_streak = results[0]["consecutive_red_days"]
        avg_red = sum(r["red_days_in_period"] for r in results) / len(results)
        avg_chg = sum(r["period_change_pct"] for r in results) / len(results)
        up_count = sum(1 for r in results if r["period_change_pct"] > 0)
        logger.info(f"  最长连续红K: {max_streak} 天")
        logger.info(f"  平均红K天数: {avg_red:.1f} / {lookback_days}")
        logger.info(f"  平均区间涨幅: {avg_chg:.2f}%")
        logger.info(f"  区间上涨/下跌: {up_count}/{len(results) - up_count}")

    return results


# ================================================================
#  存储层
# ================================================================

def save_to_db(stats: list[dict], date_str: str = None):
    """保存统计结果到 SQLite"""
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")

    try:
        from db import init_db, get_connection
        init_db()
        conn = get_connection()

        # 清除当日旧数据
        conn.execute("DELETE FROM kline_stats WHERE date = ?", (date_str,))

        created_at = datetime.now().strftime("%Y-%m-%dT%H:%M:%S+08:00")
        for item in stats:
            conn.execute(
                """INSERT INTO kline_stats (
                    date, ts_code, code, name, latest_close, latest_pct_chg,
                    consecutive_red_days, red_days_in_period, period_days,
                    period_change_pct, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    date_str,
                    item["ts_code"],
                    item["code"],
                    item.get("name", ""),
                    item["latest_close"],
                    item["latest_pct_chg"],
                    item["consecutive_red_days"],
                    item["red_days_in_period"],
                    item["period_days"],
                    item["period_change_pct"],
                    created_at,
                ),
            )

        conn.commit()
        conn.close()
        logger.info(f"已写入 {len(stats)} 条记录到 kline_stats 表 (date={date_str})")
    except Exception as e:
        logger.error(f"写入数据库失败: {e}")
        raise


def save_to_json(stats: list[dict], date_str: str = None):
    """保存统计结果到 JSON 文件（备用）"""
    if date_str is None:
        date_str = datetime.now().strftime("%Y-%m-%d")

    out_dir = os.path.join(os.path.dirname(__file__), "data", "kline_stats")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{date_str}.json")

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({
            "date": date_str,
            "count": len(stats),
            "generated_at": datetime.now().isoformat(),
            "items": stats,
        }, f, ensure_ascii=False, indent=2)

    logger.info(f"JSON 已保存: {out_path}")


# ================================================================
#  主流程
# ================================================================

def run_kline_crawl(
    source: str = "tushare",
    days: int = 60,
    lookback: int = 30,
) -> list[dict]:
    """
    执行完整的红 K 线统计流程

    Args:
        source: 数据源 ("tushare" 或 "akshare")
        days: 获取多少天的日线数据
        lookback: 统计回溯多少个交易日

    Returns:
        统计结果列表
    """
    logger.info("=" * 50)
    logger.info(f"开始全 A 股红 K 线统计 (source={source}, days={days}, lookback={lookback})")
    start_time = time.time()

    # 1. 获取数据
    daily_df = None
    name_map = {}
    token = os.environ.get("TUSHARE_TOKEN", "")

    if source == "tushare":
        daily_df = fetch_daily_tushare(days=days)
        if daily_df is not None and token:
            name_map = fetch_stock_names(token)
        if daily_df is None:
            logger.warning("Tushare 获取失败，尝试 AKShare...")
            daily_df = fetch_daily_akshare(days=days)
    elif source == "akshare":
        daily_df = fetch_daily_akshare(days=days)
        if token:
            name_map = fetch_stock_names(token)
    else:
        logger.error(f"不支持的数据源: {source}")
        return []

    if daily_df is None or len(daily_df) == 0:
        logger.error("无法获取日线数据")
        return []

    # 2. 计算统计
    stats = calc_kline_stats(daily_df, lookback_days=lookback, name_map=name_map)

    # 3. 存储
    date_str = datetime.now().strftime("%Y-%m-%d")
    try:
        save_to_db(stats, date_str)
    except Exception as e:
        logger.warning(f"数据库存储失败: {e}")

    save_to_json(stats, date_str)

    elapsed = round(time.time() - start_time, 1)
    logger.info(f"全流程完成 ({elapsed}s): {len(stats)} 只股票")

    return stats


# ================================================================
#  CLI
# ================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="全 A 股红 K 线 / 涨跌幅统计")
    parser.add_argument(
        "--source", type=str, default="tushare",
        choices=["tushare", "akshare"],
        help="数据源 (默认: tushare)",
    )
    parser.add_argument(
        "--days", type=int, default=60,
        help="获取多少天的日线数据 (默认: 60)",
    )
    parser.add_argument(
        "--lookback", type=int, default=30,
        help="统计回溯多少个交易日 (默认: 30)",
    )

    args = parser.parse_args()
    stats = run_kline_crawl(source=args.source, days=args.days, lookback=args.lookback)

    if stats:
        print(f"\n✅ 统计完成: {len(stats)} 只股票")
        print(f"\n{'股票名称':　<8s} {'代码':　<8s} {'连红天数':>6s}  {'红K天数':>6s}  {'30日涨幅':>8s}")
        print("-" * 56)
        for s in stats[:20]:
            name = s.get('name', '') or s['code']
            chg = s['period_change_pct']
            chg_str = f"+{chg:.2f}%" if chg >= 0 else f"{chg:.2f}%"
            red_icon = " 🔥" if s['consecutive_red_days'] >= 8 else ""
            rocket = " 🚀" if chg > 40 else ""
            print(
                f"  {name:　<8s} {s['code']:　<8s} "
                f"{s['consecutive_red_days']:>2d} 天{red_icon:　<4s} "
                f"{s['red_days_in_period']:>2d} 天   "
                f"{chg_str:>8s}{rocket}"
            )
