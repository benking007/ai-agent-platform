#!/usr/bin/env python3
"""
修复红K线数据：补全缺失的日线数据并重新生成红K线统计。

用法：
    python3 scripts/fix_kline_data.py
"""

import os
import sys
import time
import logging

# Tushare token 从环境变量或项目 .env 文件读取（不在代码中硬编码）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from clients.tushare_client_pool import _read_env_token as _read_token

_token = _read_token()
if not _token:
    print("错误: TUSHARE_TOKEN 未配置。请在环境变量或 .env 文件中设置。", file=sys.stderr)
    sys.exit(1)
os.environ['TUSHARE_TOKEN'] = _token

from crawl.crawl_kline_stats import (
    fetch_and_store_daily,
    calc_stats_from_db,
    save_stats_to_db,
    save_stats_to_json,
    _get_pro,
    logger,
)

# 缺失的交易日期（4月10日~4月21日，排除周末）
MISSING_DATES = [
    '20260410',  # 周五
    '20260413',  # 周一
    '20260414',  # 周二
    '20260415',  # 周三
    '20260416',  # 周四
    '20260417',  # 周五
    '20260420',  # 周一
    '20260421',  # 周二
]

def main():
    logger.info("=" * 60)
    logger.info("开始修复红K线数据：补全缺失日线")
    logger.info("=" * 60)

    pro = _get_pro()
    if pro is None:
        logger.error("无法初始化 Tushare Pro API")
        return False

    # 获取股票名称映射
    name_map = {}
    try:
        df_names = pro.stock_basic(exchange='', list_status='L', fields='ts_code,name')
        name_map = dict(zip(df_names['ts_code'], df_names['name']))
        logger.info(f"股票名称映射: {len(name_map)} 只")
    except Exception as e:
        logger.warning(f"名称获取失败: {e}")
    time.sleep(0.3)

    # 步骤1：逐个补齐缺失的日线数据
    success_count = 0
    for trade_date in MISSING_DATES:
        logger.info(f"--- 获取 {trade_date} 日线 ---")
        try:
            result = fetch_and_store_daily(pro, trade_date=trade_date, name_map=name_map)
            if result:
                success_count += 1
                logger.info(f"  ✅ {trade_date} 成功")
            else:
                logger.warning(f"  ⚠️ {trade_date} 无数据（可能非交易日）")
        except Exception as e:
            logger.error(f"  ❌ {trade_date} 失败: {e}")
        time.sleep(0.5)  # Tushare API 速率控制

    logger.info(f"\n补数据完成: 成功 {success_count}/{len(MISSING_DATES)}")

    # 步骤2：从DB重新计算红K统计
    logger.info("\n" + "=" * 60)
    logger.info("基于完整数据重新计算红K统计")
    logger.info("=" * 60)

    stats = calc_stats_from_db(lookback=30)
    if not stats:
        logger.error("计算失败，无结果")
        return False

    # 步骤3：保存结果
    from datetime import datetime
    date_str = datetime.now().strftime("%Y-%m-%d")

    save_stats_to_db(stats, date_str)
    save_stats_to_json(stats, date_str)

    # 验证元创股份的数据
    for s in stats:
        if s['code'] == '001325':
            logger.info(f"\n元创股份校验:")
            logger.info(f"  最新日期: {s['latest_date']}")
            logger.info(f"  最新收盘: {s['latest_close']}")
            logger.info(f"  涨跌幅: {s['latest_pct_chg']}%")
            logger.info(f"  连续红K: {s['consecutive_red_days']} 天")
            logger.info(f"  30日红K: {s['red_days_in_period']}/{s['period_days']}")
            logger.info(f"  30日涨幅: {s['period_change_pct']}%")
            break

    logger.info(f"\n✅ 修复完成！共处理 {len(stats)} 只股票")
    return True


if __name__ == '__main__':
    success = main()
    sys.exit(0 if success else 1)
