#!/usr/bin/env python3
"""
雪球市场情绪追踪报告 - 主程序入口

从雪球社区获取讨论数据，结合 AKShare 和私有 API 的市场数据，
进行五因子情绪分析，生成 HTML 格式的情绪追踪报告。

使用方法:
    python main.py                    # 默认参数运行
    python main.py --count 100        # 获取100条帖子
    python main.py --output ./reports # 指定输出目录
    python main.py --mock             # 强制使用模拟数据
    python main.py --cookie "xq_a_token=xxx;..."  # 使用指定Cookie
"""

import argparse
import logging
import os
import sys
from datetime import datetime

from xueqiu_scraper import XueqiuScraper, generate_mock_data
from sentiment_analyzer import SentimentAnalyzer
from market_data import MarketDataCollector
from multi_factor import MultiFactorModel
from report_generator import ReportGenerator
import config


def setup_logging(verbose: bool = False):
    """配置日志"""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def main():
    """主程序入口"""
    parser = argparse.ArgumentParser(
        description="雪球市场情绪追踪报告生成工具（五因子模型）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python main.py                  # 默认参数运行
  python main.py --count 100      # 获取100条帖子进行分析
  python main.py --mock            # 使用模拟数据（无需网络）
  python main.py --output reports  # 指定输出目录
  python main.py --cookie "xq_a_token=xxx;..."  # 使用雪球Cookie
  python main.py -v                # 显示详细日志
        """,
    )

    parser.add_argument(
        "--count", type=int, default=config.DEFAULT_POST_COUNT,
        help=f"获取帖子数量 (默认: {config.DEFAULT_POST_COUNT})",
    )
    parser.add_argument(
        "--output", type=str, default=config.DEFAULT_OUTPUT_DIR,
        help=f"输出目录 (默认: {config.DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--mock", action="store_true",
        help="强制使用模拟数据（无需网络连接）",
    )
    parser.add_argument(
        "--cookie", type=str, default=None,
        help="雪球 Cookie 字符串（从浏览器 F12 获取）",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true",
        help="显示详细日志",
    )

    args = parser.parse_args()

    # 配置日志
    setup_logging(args.verbose)
    logger = logging.getLogger("main")

    print()
    print("=" * 60)
    print("  📊 雪球市场情绪追踪报告（五因子模型）")
    print("=" * 60)
    print()

    # ========== 阶段1: 数据采集 ==========
    print("📡 阶段1: 数据采集")
    print("-" * 40)

    # 1a. 雪球社区帖子
    posts = []
    xueqiu_market_data = None
    is_mock = args.mock

    if args.mock:
        print("  ℹ️  使用模拟数据模式")
        posts = generate_mock_data()
    else:
        try:
            scraper = XueqiuScraper(cookie=args.cookie)
            result = scraper.fetch_all(count=args.count)
            posts = result["posts"]
            xueqiu_market_data = result.get("market_data")
            is_mock = result.get("is_mock", False)

            if is_mock:
                print("  ⚠️  无法获取雪球社区帖子（WAF 限制），已自动使用模拟数据")
            else:
                print(f"  ✅ 雪球帖子: {len(posts)} 条")
        except Exception as e:
            logger.error(f"雪球数据采集出错: {e}")
            print(f"  ❌ 雪球采集失败: {e}，使用模拟数据")
            posts = generate_mock_data()
            is_mock = True

    if not posts:
        print("  ❌ 无数据可供分析，程序退出")
        sys.exit(1)

    # 1b. 市场数据（AKShare + 私有API）
    market_collector = MarketDataCollector()
    market_data_full = {}
    if not args.mock:
        try:
            market_data_full = market_collector.collect_all()
            status = market_data_full.get("sources_status", {})
            available = sum(1 for v in status.values() if v)
            print(f"  ✅ 市场数据: {available}/{len(status)} 个数据源可用")
        except Exception as e:
            logger.error(f"市场数据采集出错: {e}")
            print(f"  ⚠️  市场数据采集部分失败: {e}")

    print(f"  📝 共 {len(posts)} 条帖子 + 多维市场数据")
    print()

    # ========== 阶段2: 情感分析 ==========
    print("🧠 阶段2: 文本情感分析")
    print("-" * 40)

    analyzer = SentimentAnalyzer()
    analysis = analyzer.run_full_analysis(posts)

    dist = analysis["distribution"]
    print(f"  📊 情感分布:")
    print(f"     🟢 正面: {dist['positive']}% ({dist['positive_count']} 条)")
    print(f"     🟡 中性: {dist['neutral']}% ({dist['neutral_count']} 条)")
    print(f"     🔴 负面: {dist['negative']}% ({dist['negative_count']} 条)")
    print(f"  🏷️  TOP5关键词: {', '.join(kw['word'] for kw in analysis['keywords'][:5])}")
    print()

    # ========== 阶段3: 同花顺快讯情感分析 ==========
    flash_scores = []
    ths_flash = market_data_full.get("ths_flash", [])
    if ths_flash:
        print("🗞️  阶段3: 同花顺快讯分析")
        print("-" * 40)
        flash_texts = []
        for item in ths_flash:
            text = item.get("title", "")
            summary = item.get("summary", "")
            flash_texts.append(text + " " + summary if summary else text)

        for text in flash_texts:
            result = analyzer.analyze_text(text)
            flash_scores.append(result["adjusted_score"])

        avg_flash = sum(flash_scores) / len(flash_scores) if flash_scores else 0.5
        print(f"  ✅ 分析了 {len(flash_scores)} 条快讯，平均情感: {avg_flash:.2%}")
        print()

    # ========== 阶段4: 五因子综合分析 ==========
    print("🔬 阶段4: 五因子综合分析")
    print("-" * 40)

    model = MultiFactorModel()
    advice = model.run_analysis(
        text_avg_score=dist["avg_score"],
        flash_scores=flash_scores if flash_scores else None,
        market_data=market_data_full,
    )

    print(f"  📊 综合评分: {advice['composite_score']:.2%}")
    print(f"  🎯 情绪等级: {advice['level']}")
    print(f"  {advice['signal_icon']} 操作建议: {advice['action']} ({advice['direction']})")
    print()

    factor_names = {
        "text_sentiment": "文本情绪",
        "fund_flow": "资金面",
        "market_breadth": "市场面",
        "technical": "技术面",
        "emotion_strength": "情绪强度",
    }
    for key, name in factor_names.items():
        score = advice["factor_scores"].get(key, 0.5)
        bar = "█" * int(score * 20) + "░" * (20 - int(score * 20))
        print(f"  {name:6s} {bar} {score:.0%}")
    print()

    # ========== 阶段5: 报告生成 ==========
    print("📝 阶段5: 报告生成")
    print("-" * 40)

    # 用于报告底部的行情数据
    report_market_data = xueqiu_market_data
    if not report_market_data and market_data_full.get("realtime_quotes"):
        report_market_data = market_data_full["realtime_quotes"]

    generator = ReportGenerator(output_dir=args.output)
    report_path = generator.generate(
        analysis_data=analysis,
        market_data=report_market_data,
        is_mock=is_mock,
        advice=advice,
    )

    print(f"  ✅ 报告已生成!")
    print(f"  📄 文件路径: {os.path.abspath(report_path)}")
    print()

    # ========== 完成 ==========
    print("=" * 60)
    print("  ✨ 报告生成完成!")
    print(f"  📄 {os.path.abspath(report_path)}")
    print(f"  {advice['signal_icon']} 今日建议: {advice['action']} ({advice['direction']})")
    if is_mock:
        print("  ⚠️  注意: 雪球帖子使用的是模拟数据")
    print("=" * 60)
    print()

    return report_path


if __name__ == "__main__":
    main()
