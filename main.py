#!/usr/bin/env python3
"""
雪球市场情绪追踪报告 - 主程序入口

从雪球社区获取讨论数据，进行中文情感分析，生成 HTML 格式的情绪追踪报告。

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
        description="雪球市场情绪追踪报告生成工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python main.py                  # 默认参数运行
  python main.py --count 100      # 获取100条帖子进行分析
  python main.py --mock            # 使用模拟数据（无需网络）
  python main.py --output reports  # 指定输出目录
  python main.py -v                # 显示详细日志
        """,
    )

    parser.add_argument(
        "--count",
        type=int,
        default=config.DEFAULT_POST_COUNT,
        help=f"获取帖子数量 (默认: {config.DEFAULT_POST_COUNT})",
    )
    parser.add_argument(
        "--output",
        type=str,
        default=config.DEFAULT_OUTPUT_DIR,
        help=f"输出目录 (默认: {config.DEFAULT_OUTPUT_DIR})",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="强制使用模拟数据（无需网络连接）",
    )
    parser.add_argument(
        "--cookie",
        type=str,
        default=None,
        help="雪球 Cookie 字符串（从浏览器 F12 获取）",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="显示详细日志",
    )

    args = parser.parse_args()

    # 配置日志
    setup_logging(args.verbose)
    logger = logging.getLogger("main")

    print()
    print("=" * 60)
    print("  📊 雪球市场情绪追踪报告生成工具")
    print("=" * 60)
    print()

    # ========== 阶段1: 数据采集 ==========
    print("📡 阶段1: 数据采集")
    print("-" * 40)

    posts = []
    market_data = None
    is_mock = args.mock

    if args.mock:
        print("  ℹ️  使用模拟数据模式")
        posts = generate_mock_data()
    else:
        try:
            scraper = XueqiuScraper(cookie=args.cookie)
            result = scraper.fetch_all(count=args.count)

            posts = result["posts"]
            market_data = result.get("market_data")
            is_mock = result.get("is_mock", False)

            if is_mock:
                print("  ⚠️  无法获取雪球社区帖子（WAF 限制），已自动使用模拟数据")
            else:
                print(f"  ✅ 成功获取 {len(posts)} 条真实帖子")

            if market_data:
                print(f"  ✅ 成功获取 {len(market_data)} 个市场行情数据")

        except Exception as e:
            logger.error(f"数据采集出错: {e}")
            print(f"  ❌ 数据采集失败: {e}")
            print("  ℹ️  自动降级为模拟数据")
            posts = generate_mock_data()
            is_mock = True

    print(f"  📝 共获取 {len(posts)} 条帖子待分析")
    print()

    if not posts:
        print("  ❌ 无数据可供分析，程序退出")
        sys.exit(1)

    # ========== 阶段2: 情感分析 ==========
    print("🧠 阶段2: 情感分析")
    print("-" * 40)

    analyzer = SentimentAnalyzer()
    analysis = analyzer.run_full_analysis(posts)

    dist = analysis["distribution"]
    print(f"  📊 情感分布:")
    print(f"     🟢 正面: {dist['positive']}% ({dist['positive_count']} 条)")
    print(f"     🟡 中性: {dist['neutral']}% ({dist['neutral_count']} 条)")
    print(f"     🔴 负面: {dist['negative']}% ({dist['negative_count']} 条)")

    level = analysis["level"]
    print(f"  🎯 情绪等级: {level['name']} (综合得分: {level['score']})")

    print(f"  🏷️  TOP5关键词: {', '.join(kw['word'] for kw in analysis['keywords'][:5])}")
    print()

    # ========== 阶段3: 报告生成 ==========
    print("📝 阶段3: 报告生成")
    print("-" * 40)

    generator = ReportGenerator(output_dir=args.output)
    report_path = generator.generate(
        analysis_data=analysis,
        market_data=market_data,
        is_mock=is_mock,
    )

    print(f"  ✅ 报告已生成!")
    print(f"  📄 文件路径: {os.path.abspath(report_path)}")
    print()

    # ========== 完成 ==========
    print("=" * 60)
    print("  ✨ 报告生成完成!")
    print(f"  📄 {os.path.abspath(report_path)}")
    if is_mock:
        print("  ⚠️  注意: 当前使用的是模拟数据")
    print("=" * 60)
    print()

    return report_path


if __name__ == "__main__":
    main()
