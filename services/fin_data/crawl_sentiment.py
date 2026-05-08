#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
情绪分析定时爬虫

执行完整的五因子情绪分析流程，结果写入 SQLite sentiment_cache 表。
可通过 cron_store.py 的定时任务管理或手动运行。

用法:
    python3 crawl_sentiment.py                      # 默认运行
    python3 crawl_sentiment.py --cookie "xq_a_token=xxx"
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_sentiment")


def run_sentiment_crawl(cookie: str = None) -> dict:
    """
    执行完整的五因子分析并写入数据库

    Returns:
        分析结果 dict
    """
    start_time = time.time()
    logger.info("=" * 50)
    logger.info("开始执行情绪分析任务...")

    # 1. 社区帖子
    from sentiment.scraper import XueqiuScraper, generate_mock_data
    from sentiment.config import DEFAULT_POST_COUNT, get_xueqiu_cookie

    posts = []
    is_mock = False
    try:
        scraper = XueqiuScraper(cookie=cookie or get_xueqiu_cookie())
        result = scraper.fetch_all(count=DEFAULT_POST_COUNT)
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

    # 2. 东方财富股吧 + 基金吧采集
    guba_scores = None
    guba_post_count = 0
    guba_fund_count = 0
    try:
        from crawl_guba import run_guba_crawl, analyze_guba_sentiment
        guba_result = run_guba_crawl(
            stock_only=False,
            fund_only=False,
            custom_stocks=None,
            with_content=False,
        )
        if guba_result and guba_result["posts"]:
            # 区分股吧帖子和基金吧帖子
            stock_posts = [p for p in guba_result["posts"] if p.get("source") == "guba_stock"]
            fund_posts = [p for p in guba_result["posts"] if p.get("source") == "guba_fund"]
            guba_post_count = len(stock_posts)
            guba_fund_count = len(fund_posts)

            # 分别计算情感
            stock_sentiment = analyze_guba_sentiment(stock_posts) if stock_posts else None
            fund_sentiment = analyze_guba_sentiment(fund_posts) if fund_posts else None

            guba_scores = {
                "stock_score": stock_sentiment["avg_score"] if stock_sentiment else 0.5,
                "fund_score": fund_sentiment["avg_score"] if fund_sentiment else 0.5,
                "stock_count": guba_post_count,
                "fund_count": guba_fund_count,
            }
            logger.info(f"东方财富: 股吧{guba_post_count}条(avg={guba_scores['stock_score']:.2f})"
                        f" 基金{guba_fund_count}条(avg={guba_scores['fund_score']:.2f})")
    except Exception as e:
        logger.warning(f"东方财富采集失败: {e}")
        import traceback
        logger.debug(traceback.format_exc())

    # 3. 市场数据 — 直接调用 Python 模块（不走 HTTP）
    market_data = _collect_market_data()

    # 4. 文本情感分析（雪球）
    from sentiment.analyzer import SentimentAnalyzer
    analyzer = SentimentAnalyzer()
    analysis = analyzer.run_full_analysis(posts)

    # 5. 同花顺快讯情感
    flash_scores = []
    ths_flash = market_data.get("ths_flash", [])
    if ths_flash:
        for item in ths_flash:
            text = item.get("title", "")
            summary = item.get("summary", "")
            full = text + " " + summary if summary else text
            r = analyzer.analyze_text(full)
            flash_scores.append(r["adjusted_score"])
        logger.info(f"快讯情感: 分析 {len(flash_scores)} 条")

    # 6. 五因子分析
    from sentiment.multi_factor import MultiFactorModel
    model = MultiFactorModel()
    advice = model.run_analysis(
        text_avg_score=analysis["distribution"]["avg_score"],
        flash_scores=flash_scores if flash_scores else None,
        market_data=market_data,
        guba_scores=guba_scores,
    )

    # 7. 生成 HTML 报告
    report_filename = None
    try:
        from sentiment.report_generator import ReportGenerator
        market_data_display = market_data.get("realtime_quotes")
        generator = ReportGenerator()
        report_path = generator.generate(
            analysis_data=analysis,
            market_data=market_data_display,
            is_mock=is_mock,
            advice=advice,
        )
        report_filename = os.path.basename(report_path)
        logger.info(f"HTML 报告: {report_path}")
    except Exception as e:
        logger.warning(f"报告生成失败: {e}")

    elapsed = round(time.time() - start_time, 1)

    # 8. 构建缓存数据
    cache_data = {
        "composite_score": advice["composite_score"],
        "level": advice["level"],
        "advice": {
            "action": advice["action"],
            "direction": advice["direction"],
            "signal_icon": advice["signal_icon"],
            "risk": advice["risk"],
            "confidence": advice["confidence"],
            "reasoning": advice["reasoning"],
            "tips": advice["tips"],
        },
        "factors": {
            k: {
                "score": advice["factors"][k]["score"],
                "weight": advice["factors"][k].get("detail", {}).get("weight",
                    {"text_sentiment": 0.25, "fund_flow": 0.20, "market_breadth": 0.25,
                     "technical": 0.15, "emotion_strength": 0.15}.get(k, 0)),
                "detail": advice["factors"][k].get("detail", {}),
            }
            for k in advice["factors"]
        },
        "dynamic_tips": advice.get("dynamic_tips", []),
        "distribution": analysis["distribution"],
        "keywords": analysis["keywords"][:10],
        "market_summary": _build_market_summary(market_data),
        "report_filename": report_filename,
        "is_mock": is_mock,
        "post_count": len(posts),
        "flash_count": len(flash_scores),
        "guba_stock_count": guba_post_count,
        "guba_fund_count": guba_fund_count,
        "elapsed_seconds": elapsed,
    }

    # 9. 写入数据库
    from db import upsert_sentiment_cache
    upsert_sentiment_cache(cache_data)

    logger.info(
        f"完成 ({elapsed}s): {advice['composite_score']:.0%} → "
        f"{advice['level']} → {advice['action']}"
    )

    return cache_data


def _collect_market_data() -> dict:
    """收集市场数据 — 直接调用 Python 模块"""
    market_data = {
        "realtime_quotes": None,
        "ths_flash": [],
        "emo_strength": None,
        "org_consensus": None,
        "north_fund": None,
        "limit_stats": None,
        "index_kline": None,
        "sources_status": {},
    }

    # 实时行情（直接调用 realtime_quotes 模块）
    try:
        from realtime_quotes import fetch_realtime_quotes
        if fetch_realtime_quotes:
            result = fetch_realtime_quotes()
            if result and "items" in result:
                market_data["realtime_quotes"] = result["items"]
                market_data["sources_status"]["realtime_quotes"] = True
                logger.info(f"实时行情: {len(result['items'])} 个指数")
    except Exception as e:
        logger.warning(f"实时行情获取失败: {e}")
        market_data["sources_status"]["realtime_quotes"] = False

    # 同花顺快讯（直接查 DB）
    try:
        from db import get_latest
        items = get_latest(limit=30)
        if items:
            market_data["ths_flash"] = items
            market_data["sources_status"]["ths_flash"] = True
            logger.info(f"同花顺快讯: {len(items)} 条")
    except Exception as e:
        logger.warning(f"同花顺快讯获取失败: {e}")
        market_data["sources_status"]["ths_flash"] = False

    # 情绪强度（直接调用策略）
    try:
        from strategies import run_emo_strength
        today = datetime.now().strftime("%Y-%m-%d")
        result = run_emo_strength(today)
        if result and result.get("items"):
            market_data["emo_strength"] = result
            market_data["sources_status"]["emo_strength"] = True
            logger.info(f"情绪强度: {result.get('count', 0)} 条异动")
    except Exception as e:
        logger.warning(f"情绪强度获取失败: {e}")
        market_data["sources_status"]["emo_strength"] = False

    # 机构共识（直接调用策略）
    try:
        from strategies import run_org_consensus
        today = datetime.now().strftime("%Y-%m-%d")
        result = run_org_consensus(today)
        if result and result.get("items"):
            market_data["org_consensus"] = result
            market_data["sources_status"]["org_consensus"] = True
            logger.info(f"机构共识: {result.get('count', 0)} 条")
    except Exception as e:
        logger.warning(f"机构共识获取失败: {e}")
        market_data["sources_status"]["org_consensus"] = False

    # 北向资金 + 涨跌停 + K线（AKShare）
    try:
        import akshare as ak

        # 北向资金
        try:
            hsgt = ak.stock_hsgt_fund_flow_summary_em()
            north = hsgt[hsgt["资金方向"] == "北向"]
            total_inflow = sum(float(r.get("资金净流入", 0) or 0) for _, r in north.iterrows())
            total_up = sum(int(r.get("上涨数", 0) or 0) for _, r in north.iterrows())
            total_down = sum(int(r.get("下跌数", 0) or 0) for _, r in north.iterrows())
            market_data["north_fund"] = {
                "net_inflow": total_inflow,
                "net_inflow_billion": round(total_inflow / 1e8, 2),
                "up_count": total_up,
                "down_count": total_down,
            }
            market_data["sources_status"]["north_fund"] = True
            logger.info(f"北向资金: {market_data['north_fund']['net_inflow_billion']}亿")
        except Exception as e:
            logger.warning(f"北向资金: {e}")
            market_data["sources_status"]["north_fund"] = False

        # 涨跌停
        try:
            today_fmt = datetime.now().strftime("%Y%m%d")
            lu_df = ak.stock_zt_pool_em(date=today_fmt)
            limit_up = len(lu_df)
            max_streak = int(lu_df["连板数"].max()) if "连板数" in lu_df.columns and len(lu_df) > 0 else 0
            try:
                ld_df = ak.stock_zt_pool_dtgc_em(date=today_fmt)
                limit_down = len(ld_df)
            except Exception:
                limit_down = 0
            market_data["limit_stats"] = {
                "limit_up": limit_up,
                "limit_down": limit_down,
                "max_streak": max_streak,
            }
            market_data["sources_status"]["limit_stats"] = True
            logger.info(f"涨跌停: 涨{limit_up} 跌{limit_down}")
        except Exception as e:
            logger.warning(f"涨跌停: {e}")
            market_data["sources_status"]["limit_stats"] = False

        # 指数K线
        try:
            from datetime import timedelta
            end = datetime.now().strftime("%Y%m%d")
            start = (datetime.now() - timedelta(days=45)).strftime("%Y%m%d")
            kline = ak.stock_zh_index_daily_em(symbol="sh000300", start_date=start, end_date=end)
            market_data["index_kline"] = kline.to_dict("records")
            market_data["sources_status"]["index_kline"] = True
            logger.info(f"指数K线: {len(market_data['index_kline'])} 条")
        except Exception as e:
            logger.warning(f"指数K线: {e}")
            market_data["sources_status"]["index_kline"] = False

    except ImportError:
        logger.warning("AKShare 未安装，跳过北向资金/涨跌停/K线")

    return market_data


def _build_market_summary(market_data: dict) -> dict:
    """构建市场数据摘要（存入 DB 的精简版）"""
    summary = {}
    if market_data.get("realtime_quotes"):
        summary["index_quotes"] = [
            {"name": q.get("name"), "symbol": q.get("symbol"),
             "last": q.get("last"), "change_percent": q.get("change_percent")}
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
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="情绪分析定时爬虫")
    parser.add_argument("--cookie", type=str, default=None, help="社区 Cookie")
    args = parser.parse_args()

    data = run_sentiment_crawl(cookie=args.cookie)
    print(f"✅ 完成: {data['level']} → {data['advice']['action']} (评分: {data['composite_score']:.0%})")
