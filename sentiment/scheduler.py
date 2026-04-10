#!/usr/bin/env python3
"""
定时任务调度器
在 A 股交易时段内每 15 分钟执行一次完整分析，将结果缓存为 JSON 文件。
API 服务直接读取缓存，不再实时分析，避免数据源被反爬。

启动方式:
    python scheduler.py                     # 前台运行
    python scheduler.py --once              # 立即执行一次后退出
    python scheduler.py --daemon            # 后台守护进程模式
    nohup python scheduler.py &             # 配合宝塔使用
"""

import argparse
import json
import logging
import os
import threading
import time
from datetime import datetime

from xueqiu_scraper import XueqiuScraper, generate_mock_data
from sentiment_analyzer import SentimentAnalyzer
from market_data import MarketDataCollector
from multi_factor import MultiFactorModel
from report_generator import ReportGenerator
import config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("scheduler")


def is_trading_time() -> bool:
    """判断当前是否在 A 股交易时段内"""
    now = datetime.now()

    # 周末不交易
    if now.weekday() >= 5:  # 5=周六, 6=周日
        return False

    current_time = now.strftime("%H:%M")

    for start, end in config.TRADING_HOURS:
        if start <= current_time <= end:
            return True

    return False


def run_analysis(cookie: str = None) -> dict:
    """
    执行完整的五因子分析流程，返回可 JSON 序列化的结果

    Returns:
        完整分析结果字典
    """
    logger.info("=" * 50)
    logger.info("开始执行定时分析任务...")
    start_time = time.time()

    # 1. 社区帖子
    posts = []
    is_mock = False
    try:
        scraper = XueqiuScraper(cookie=cookie or config.XUEQIU_COOKIE)
        result = scraper.fetch_all(count=config.DEFAULT_POST_COUNT)
        posts = result["posts"]
        is_mock = result.get("is_mock", False)
    except Exception as e:
        logger.warning(f"社区数据采集失败: {e}，使用模拟数据")
        posts = generate_mock_data()
        is_mock = True

    if not posts:
        posts = generate_mock_data()
        is_mock = True

    logger.info(f"社区帖子: {len(posts)} 条 {'(模拟)' if is_mock else '(真实)'}")

    # 2. 市场数据
    market_collector = MarketDataCollector()
    market_data = {}
    try:
        market_data = market_collector.collect_all()
    except Exception as e:
        logger.warning(f"市场数据采集部分失败: {e}")

    # 3. 文本情感分析
    analyzer = SentimentAnalyzer()
    analysis = analyzer.run_full_analysis(posts)

    # 4. 同花顺快讯情感
    flash_scores = []
    ths_flash = market_data.get("ths_flash", [])
    if ths_flash:
        for item in ths_flash:
            text = item.get("title", "")
            summary = item.get("summary", "")
            full = text + " " + summary if summary else text
            r = analyzer.analyze_text(full)
            flash_scores.append(r["adjusted_score"])

    # 5. 五因子分析
    model = MultiFactorModel()
    advice = model.run_analysis(
        text_avg_score=analysis["distribution"]["avg_score"],
        flash_scores=flash_scores if flash_scores else None,
        market_data=market_data,
    )

    # 6. 生成 HTML 报告
    report_path = None
    try:
        market_data_display = market_data.get("realtime_quotes")
        generator = ReportGenerator()
        report_path = generator.generate(
            analysis_data=analysis,
            market_data=market_data_display,
            is_mock=is_mock,
            advice=advice,
        )
        logger.info(f"HTML 报告已生成: {report_path}")
    except Exception as e:
        logger.warning(f"报告生成失败: {e}")

    elapsed = round(time.time() - start_time, 1)

    # 构建缓存数据
    cache_data = {
        "generated_at": datetime.now().isoformat(),
        "elapsed_seconds": elapsed,
        "is_mock": is_mock,
        "post_count": len(posts),
        "flash_count": len(flash_scores),
        "report_path": os.path.abspath(report_path) if report_path else None,
        "report_filename": os.path.basename(report_path) if report_path else None,
        # 综合结论
        "composite_score": advice["composite_score"],
        "level": advice["level"],
        # 操作建议
        "advice": {
            "action": advice["action"],
            "direction": advice["direction"],
            "signal_icon": advice["signal_icon"],
            "risk": advice["risk"],
            "confidence": advice["confidence"],
            "reasoning": advice["reasoning"],
            "tips": advice["tips"],
        },
        # 五因子评分
        "factors": {
            k: {
                "score": advice["factors"][k]["score"],
                "weight": config.FACTOR_WEIGHTS.get(k, 0),
                "detail": advice["factors"][k].get("detail", {}),
            }
            for k in advice["factors"]
        },
        "factor_scores": advice["factor_scores"],
        # 动态要点
        "dynamic_tips": advice.get("dynamic_tips", []),
        # 情感分布
        "distribution": analysis["distribution"],
        # 关键词
        "keywords": analysis["keywords"][:10],
        # 市场数据摘要
        "market_summary": _build_market_summary(market_data),
        # 数据源状态
        "data_sources": market_data.get("sources_status", {}),
    }

    logger.info(
        f"分析完成 ({elapsed}s): "
        f"综合 {advice['composite_score']:.0%} → {advice['level']} → {advice['action']}"
    )

    return cache_data


def _build_market_summary(market_data: dict) -> dict:
    """构建市场数据摘要"""
    summary = {}

    if market_data.get("realtime_quotes"):
        summary["index_quotes"] = [
            {
                "name": q.get("name"),
                "symbol": q.get("symbol"),
                "last": q.get("last"),
                "change_percent": q.get("change_percent"),
                "change": q.get("change"),
            }
            for q in market_data["realtime_quotes"]
        ]

    if market_data.get("limit_stats"):
        summary["limit_stats"] = market_data["limit_stats"]

    if market_data.get("north_fund"):
        summary["north_fund"] = {
            "net_inflow_billion": market_data["north_fund"].get("net_inflow_billion"),
            "up_count": market_data["north_fund"].get("up_count"),
            "down_count": market_data["north_fund"].get("down_count"),
        }

    if market_data.get("emo_strength"):
        summary["emo_strength_count"] = market_data["emo_strength"].get("count", 0)

    if market_data.get("org_consensus"):
        items = market_data["org_consensus"].get("items", [])
        net_buy = sum(it.get("net_buy_amt", 0) for it in items)
        summary["org_consensus"] = {
            "count": len(items),
            "total_net_buy_billion": round(net_buy / 1e8, 2),
        }

    return summary


def save_cache(data: dict):
    """保存分析结果到缓存文件"""
    os.makedirs(config.CACHE_DIR, exist_ok=True)
    cache_path = os.path.join(config.CACHE_DIR, config.CACHE_FILENAME)

    with open(cache_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    logger.info(f"缓存已保存: {cache_path}")


def load_cache() -> dict | None:
    """加载缓存文件"""
    cache_path = os.path.join(config.CACHE_DIR, config.CACHE_FILENAME)
    if not os.path.exists(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def run_once(cookie: str = None):
    """立即执行一次分析并保存缓存"""
    data = run_analysis(cookie=cookie)
    save_cache(data)
    return data


def run_scheduler(cookie: str = None):
    """
    启动定时调度器

    在 A 股交易时段内每 SCHEDULE_INTERVAL_MINUTES 分钟执行一次分析。
    非交易时段跳过，每分钟检查一次是否到了执行时间。
    """
    interval = config.SCHEDULE_INTERVAL_MINUTES
    logger.info(f"定时调度器已启动，间隔 {interval} 分钟")
    logger.info(f"交易时段: {config.TRADING_HOURS}")

    # 启动时立即执行一次
    logger.info("启动时执行首次分析...")
    try:
        run_once(cookie=cookie)
    except Exception as e:
        logger.error(f"首次分析失败: {e}")

    last_run_minute = -1

    while True:
        try:
            now = datetime.now()
            current_minute = now.hour * 60 + now.minute

            # 检查是否在交易时段
            if is_trading_time():
                # 每 interval 分钟执行一次（对齐到整数倍分钟）
                if current_minute % interval == 0 and current_minute != last_run_minute:
                    last_run_minute = current_minute
                    logger.info(f"定时触发 [{now.strftime('%H:%M')}]")
                    try:
                        run_once(cookie=cookie)
                    except Exception as e:
                        logger.error(f"定时分析失败: {e}")
            else:
                # 非交易时段，每10分钟打一次日志
                if current_minute % 10 == 0 and current_minute != last_run_minute:
                    last_run_minute = current_minute
                    logger.debug(f"非交易时段，跳过 [{now.strftime('%H:%M')}]")

        except Exception as e:
            logger.error(f"调度器异常: {e}")

        # 每 30 秒检查一次
        time.sleep(30)


def start_scheduler_thread(cookie: str = None) -> threading.Thread:
    """以后台线程方式启动调度器（供 API 服务内嵌使用）"""
    t = threading.Thread(target=run_scheduler, args=(cookie,), daemon=True)
    t.start()
    logger.info("调度器线程已启动")
    return t


# ================================================================
#  CLI 入口
# ================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="市场情绪分析定时调度器")
    parser.add_argument(
        "--once", action="store_true",
        help="立即执行一次分析后退出",
    )
    parser.add_argument(
        "--cookie", type=str, default=None,
        help="社区 Cookie 字符串",
    )

    args = parser.parse_args()

    print()
    print("=" * 50)
    print("  ⏰ 市场情绪分析 - 定时调度器")
    print("=" * 50)
    print()

    if args.once:
        print("  模式: 单次执行")
        data = run_once(cookie=args.cookie)
        print(f"  ✅ 完成: {data['level']} → {data['advice']['action']}")
        print(f"  📄 缓存: {os.path.join(config.CACHE_DIR, config.CACHE_FILENAME)}")
    else:
        print(f"  模式: 定时调度 (每 {config.SCHEDULE_INTERVAL_MINUTES} 分钟)")
        print(f"  交易时段: {config.TRADING_HOURS}")
        print()
        run_scheduler(cookie=args.cookie)
