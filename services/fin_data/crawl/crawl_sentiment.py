#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
情绪分析定时爬虫

执行完整的五因子情绪分析流程，结果写入 SQLite sentiment_cache 表。
可通过 cron_store.py 的定时任务管理或手动运行。

社区文本源：东方财富股吧 + 基金吧 + 同花顺快讯（已移除雪球与 mock 降级）。

用法:
    python3 crawl_sentiment.py                      # 默认运行
"""

import argparse
import logging
import os
import sys
import time
from datetime import datetime

import _repo_root  # noqa: F401
from sentiment import config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_sentiment")


def _guba_posts_to_analysis_posts(guba_posts: list) -> list[dict]:
    """将股吧/基金吧帖子转为 SentimentAnalyzer 所需的 {text, ...} 结构。"""
    posts = []
    for p in guba_posts or []:
        text = (p.get("content") or p.get("title") or "").strip()
        if len(text) < 5:
            continue
        posts.append({
            "text": text,
            "user": p.get("author") or p.get("user") or "",
            "created_at": p.get("pub_time") or p.get("update_time") or "",
            "source": p.get("source", "guba"),
            "title": p.get("title", ""),
        })
    return posts


def _empty_analysis() -> dict:
    """无社区帖子时的空分析结果（不注入 mock）。"""
    return {
        "distribution": {
            "avg_score": 0.5,
            "positive": 0,
            "neutral": 100,
            "negative": 0,
            "total": 0,
        },
        "keywords": [],
        "trend": [],
        "level": {"name": "中性", "score": 0.5},
        "typical_posts": {"positive": [], "negative": []},
        "key_events": [],
        "results": [],
    }


def run_sentiment_crawl() -> dict:
    """
    执行完整的五因子分析并写入数据库

    Returns:
        分析结果 dict
    """
    start_time = time.time()
    logger.info("=" * 50)
    logger.info("开始执行情绪分析任务...")

    # 1. 东方财富股吧 + 基金吧采集（唯一社区文本源）
    guba_scores = None
    guba_post_count = 0
    guba_fund_count = 0
    guba_all_posts = []
    try:
        from crawl.crawl_guba import run_guba_crawl
        guba_result = run_guba_crawl(
            stock_only=False,
            fund_only=False,
            custom_stocks=None,
            with_content=False,
        )
        if guba_result and guba_result.get("posts"):
            guba_all_posts = guba_result.get("posts") or []
            logger.info(f"东方财富采集: {len(guba_all_posts)} 条帖子")
    except Exception as e:
        logger.warning(f"东方财富采集失败: {e}")
        import traceback
        logger.debug(traceback.format_exc())

    # 1b. 对已采集帖子做情感打分（与采集解耦，避免分析依赖失败吞掉帖子）
    if guba_all_posts:
        try:
            from crawl.crawl_guba import analyze_guba_sentiment
            stock_posts = [p for p in guba_all_posts if p.get("source") == "guba_stock"]
            fund_posts = [p for p in guba_all_posts if p.get("source") == "guba_fund"]
            guba_post_count = len(stock_posts)
            guba_fund_count = len(fund_posts)

            stock_sentiment = analyze_guba_sentiment(stock_posts) if stock_posts else None
            fund_sentiment = analyze_guba_sentiment(fund_posts) if fund_posts else None

            guba_scores = {
                "stock_score": stock_sentiment["avg_score"] if stock_sentiment else 0.5,
                "fund_score": fund_sentiment["avg_score"] if fund_sentiment else 0.5,
                "stock_count": guba_post_count,
                "fund_count": guba_fund_count,
            }
            logger.info(
                f"东方财富: 股吧{guba_post_count}条(avg={guba_scores['stock_score']:.2f})"
                f" 基金{guba_fund_count}条(avg={guba_scores['fund_score']:.2f})"
            )
        except Exception as e:
            logger.warning(f"东方财富情感分析失败: {e}")
            guba_post_count = sum(1 for p in guba_all_posts if p.get("source") == "guba_stock")
            guba_fund_count = sum(1 for p in guba_all_posts if p.get("source") == "guba_fund")

    # 2. 市场数据 — 直接调用 Python 模块（不走 HTTP）
    market_data = _collect_market_data()

    # 3. 文本情感分析（基于股吧/基金吧真实帖子；无帖子则空结果，不用 mock）
    from sentiment.analyzer import SentimentAnalyzer
    analyzer = SentimentAnalyzer()
    analysis_posts = _guba_posts_to_analysis_posts(guba_all_posts)
    if analysis_posts:
        analysis = analyzer.run_full_analysis(analysis_posts)
        logger.info(f"社区帖子分析: {len(analysis_posts)} 条（东方财富）")
    else:
        analysis = _empty_analysis()
        logger.warning("无可用社区帖子，文本分布置空（不使用 mock）")

    # 4. 同花顺快讯情感
    flash_scores = []
    ths_flash = market_data.get("ths_flash", [])
    if ths_flash:
        for item in ths_flash:
            if not isinstance(item, dict):
                continue
            text = item.get("title", "")
            summary = item.get("summary", "")
            full = text + " " + summary if summary else text
            r = analyzer.analyze_text(full)
            flash_scores.append(r["adjusted_score"])
        logger.info(f"快讯情感: 分析 {len(flash_scores)} 条")

    # 5. 五因子分析（社区 = 股吧 + 基金吧 + 快讯）
    from sentiment.multi_factor import MultiFactorModel
    model = MultiFactorModel()
    advice = model.run_analysis(
        flash_scores=flash_scores if flash_scores else None,
        market_data=market_data,
        guba_scores=guba_scores,
    )

    # 6. 生成 HTML 报告
    report_filename = None
    try:
        from sentiment.report_generator import ReportGenerator
        market_data_display = market_data.get("realtime_quotes")
        generator = ReportGenerator()
        report_path = generator.generate(
            analysis_data=analysis,
            market_data=market_data_display,
            advice=advice,
        )
        report_filename = os.path.basename(report_path)
        logger.info(f"HTML 报告: {report_path}")
    except Exception as e:
        logger.warning(f"报告生成失败: {e}")

    elapsed = round(time.time() - start_time, 1)
    created_at = datetime.now().isoformat(timespec="seconds")

    # 7. 构建缓存数据
    cache_data = {
        "composite_score": advice["composite_score"],
        "level": advice["level"],
        "advice": {
            "action": advice["action"],
            "direction": advice["direction"],
            "signal_icon": advice["signal_icon"],
            "signal_color": advice.get("signal_color", ""),
            "risk": advice["risk"],
            "confidence": advice["confidence"],
            "reasoning": advice["reasoning"],
            "tips": advice["tips"],
        },
        "factors": {
            k: {
                "score": advice["factors"][k]["score"],
                "weight": advice["factors"][k].get(
                    "weight",
                    advice["factors"][k].get("detail", {}).get("weight", config.FACTOR_WEIGHTS.get(k, 0)),
                ),
                "detail": advice["factors"][k].get("detail", {}),
            }
            for k in advice["factors"]
        },
        "dynamic_tips": advice.get("dynamic_tips", []),
        "distribution": analysis["distribution"],
        "keywords": analysis["keywords"][:10],
        "market_summary": _build_market_summary(market_data),
        "report_filename": report_filename,
        "is_mock": False,
        "post_count": len(analysis_posts),
        "flash_count": len(flash_scores),
        "guba_stock_count": guba_post_count,
        "guba_fund_count": guba_fund_count,
        "elapsed_seconds": elapsed,
        "created_at": created_at,
    }

    # 8. 写入数据库
    from core.db import upsert_sentiment_cache
    upsert_sentiment_cache(cache_data)

    logger.info(
        f"完成 ({elapsed}s): {advice['composite_score']:.0%} → "
        f"{advice['level']} → {advice['action']}"
    )

    return cache_data


def _collect_market_data() -> dict:
    """收集市场数据 — 直接调用 Python 模块"""
    from sentiment.multi_factor import _to_float, _to_int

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
        from services.realtime_quotes import fetch_realtime_quotes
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
        from core.db import get_latest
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
            if "资金方向" not in hsgt.columns:
                raise KeyError("AKShare hsgt missing column: 资金方向")
            north = hsgt[hsgt["资金方向"] == "北向"]

            def _north_amount_billion(row) -> float:
                # AKShare 1.18.x 的“成交净买额”已是亿元口径；老字段兜底按原始元值处理。
                net_buy = _to_float(row.get("成交净买额"), None)
                if net_buy is not None:
                    return net_buy
                raw = _to_float(row.get("资金净流入"), 0.0)
                return raw / 1e8 if abs(raw) > 10000 else raw

            total_inflow = sum(_north_amount_billion(r) for _, r in north.iterrows())
            total_up = sum(max(0, _to_int(r.get("上涨数"), 0)) for _, r in north.iterrows())
            total_down = sum(max(0, _to_int(r.get("下跌数"), 0)) for _, r in north.iterrows())
            market_data["north_fund"] = {
                "net_inflow": total_inflow,
                "net_inflow_billion": round(total_inflow, 2),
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
            max_streak = max(0, _to_int(lu_df["连板数"].max(), 0)) if "连板数" in lu_df.columns and len(lu_df) > 0 else 0
            try:
                ld_df = ak.stock_zt_pool_dtgc_em(date=today_fmt)
                limit_down = len(ld_df)
            except Exception as e:
                logger.warning(f"跌停池: {e}")
                limit_down = 0
            high_board_count = int((lu_df["连板数"] >= 3).sum()) if "连板数" in lu_df.columns and len(lu_df) > 0 else 0
            market_data["limit_stats"] = {
                "limit_up": limit_up,
                "limit_down": limit_down,
                "max_streak": max_streak,
                "high_board_count": high_board_count,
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
    if market_data.get("sources_status"):
        summary["sources_status"] = market_data["sources_status"]
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="情绪分析定时爬虫")
    args = parser.parse_args()

    data = run_sentiment_crawl()
    print(f"✅ 完成: {data['level']} → {data['advice']['action']} (评分: {data['composite_score']:.0%})")
