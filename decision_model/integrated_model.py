# -*- coding: utf-8 -*-
"""
集成决策模型 — 数据采集编排 + 多因子评分 + 多策略Top推荐 + 每日精选报告
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Optional

from decision_model.scorer import (
    score_batch,
    score_single_stock,
    FACTOR_WEIGHTS,
)

logger = logging.getLogger("fin-data.decision_model")


# ── 数据采集层 ──

def _fetch_data_for_date(date_str: str, db_path: Optional[str] = None) -> dict:
    """从 fin-data 各数据源采集指定日期的全部数据。"""
    from db import (
        list_eastmoney_org_trade_by_date,
        list_yp_topic_by_date,
        list_sentiment_popular_by_date,
        list_kline_stats_by_date,
        list_emo_mover_by_date,
        list_by_date,
        list_xuangubao_pool_by_date,
        get_sentiment_cache_latest,
    )
    from industry_leaders import store as il_store

    sources = {}

    # 1. 机构买卖
    try:
        sources["org_data"] = list_eastmoney_org_trade_by_date(date_str, db_path=db_path) or []
    except Exception as e:
        logger.warning("机构买卖获取失败: %s", e)
        sources["org_data"] = []

    # 2. 优品题材
    try:
        sources["yp_topics"] = list_yp_topic_by_date(date_str, max_stocks_per_topic=10, db_path=db_path) or []
    except Exception as e:
        logger.warning("优品题材获取失败: %s", e)
        sources["yp_topics"] = []

    # 3. 人气股
    try:
        sources["popular_data"] = list_sentiment_popular_by_date(date_str, db_path=db_path) or []
    except Exception as e:
        logger.warning("人气股获取失败: %s", e)
        sources["popular_data"] = []

    # 4. 红K线
    try:
        sources["kline_data"] = list_kline_stats_by_date(date_str, order_by="red_days_in_period", limit=300, db_path=db_path) or []
    except Exception as e:
        logger.warning("红K线获取失败: %s", e)
        sources["kline_data"] = []

    # 5. 情绪分析缓存
    try:
        cache = get_sentiment_cache_latest(limit=1, db_path=db_path)
        sources["sentiment_cache"] = cache[0] if cache else None
    except Exception as e:
        logger.warning("情绪分析获取失败: %s", e)
        sources["sentiment_cache"] = None

    # 6. 异动解读
    try:
        sources["emo_mover_data"] = list_emo_mover_by_date(date_str, db_path=db_path) or []
    except Exception as e:
        logger.warning("异动解读获取失败: %s", e)
        sources["emo_mover_data"] = []

    # 7. 同花快讯
    try:
        sources["flash_data"] = list_by_date(date_str, db_path=db_path) or []
    except Exception as e:
        logger.warning("同花快讯获取失败: %s", e)
        sources["flash_data"] = []

    # 8. 行业龙头池（在池活跃）
    try:
        sources["industry_leaders"] = il_store.list_leaders(
            active=True, limit=3000, db_path=db_path,
        ) or []
    except Exception as e:
        logger.warning("行业龙头池获取失败: %s", e)
        sources["industry_leaders"] = []

    # 9. 涨停池（用于候选生成）
    try:
        pool_data = list_xuangubao_pool_by_date(date_str, db_path=db_path)
        pools = (pool_data.get("pools") or {}) if isinstance(pool_data, dict) else {}
        sources["xuangubao_pools"] = pools
    except Exception as e:
        logger.warning("涨停池获取失败: %s", e)
        sources["xuangubao_pools"] = {}

    return sources


def _norm_code(s: str) -> str:
    """统一为6位数字代码，用于去重。"""
    if not s or not isinstance(s, str):
        return ""
    digits = "".join(c for c in s.strip().upper() if c.isdigit())
    return digits[:6] if len(digits) >= 6 else s.strip().upper()


def _generate_candidates(sources: dict) -> list[dict]:
    """
    从多数据源生成候选标的池（去重，按6位代码归一）。

    候选来源：
    - 机构净买入 Top100
    - 人气股 Top50
    - 行业龙头池（在池）
    - 涨停池标的
    - 红K线 Top100
    """
    seen: set[str] = set()
    candidates: list[dict] = []

    def _add(code: str, name: str, source: str):
        key = _norm_code(code)
        if not key or key in seen:
            return
        seen.add(key)
        candidates.append({"code": key, "name": name or "", "_source": source})

    # 机构净买
    for r in sources.get("org_data", []):
        _add(
            r.get("secucode") or r.get("symbol") or "",
            r.get("security_name_abbr") or "",
            "org_trade",
        )

    # 人气股
    for r in sources.get("popular_data", []):
        _add(
            r.get("symbol_code") or "",
            r.get("symbol_name") or "",
            "popular",
        )

    # 行业龙头
    for r in sources.get("industry_leaders", []):
        _add(
            r.get("stock_code") or "",
            r.get("stock_name") or "",
            "industry_leader",
        )

    # 涨停池
    for pool_name, pool_items in sources.get("xuangubao_pools", {}).items():
        if "limit" not in pool_name:
            continue
        for r in pool_items:
            _add(
                r.get("symbol") or "",
                r.get("stock_chi_name") or "",
                f"limit_up_pool",
            )

    # 红K线
    for r in sources.get("kline_data", [])[:100]:
        _add(
            r.get("stock_code") or r.get("symbol") or r.get("code") or "",
            r.get("stock_name") or r.get("name") or "",
            "kline_stats",
        )

    return candidates


# ── 市场环境评分 ──

def _assess_market_environment(sources: dict) -> dict:
    """评估当前市场整体环境。"""
    sentiment = sources.get("sentiment_cache")
    org_data = sources.get("org_data", [])
    pools = sources.get("xuangubao_pools", {})

    market = {"environment": "中性", "score": 50, "signals": []}

    # 情绪周期
    if sentiment:
        comp = float(sentiment.get("composite_score", 0.5))
        level = sentiment.get("level", "中性")
        market["sentiment_score"] = round(comp, 3)
        market["sentiment_level"] = level
        if comp < 0.3:
            market["environment"] = "恐慌(逆向机会)"
            market["signals"].append("市场恐慌，逆向布局窗口")
        elif comp > 0.7:
            market["environment"] = "过热(注意风险)"
            market["signals"].append("市场过热，注意控制仓位")
        else:
            market["environment"] = f"{level}(正常波动)"

    # 涨停家数
    limit_up = pools.get("limit_up", [])
    limit_down = pools.get("limit_down", [])
    market["limit_up_count"] = len(limit_up)
    market["limit_down_count"] = len(limit_down)

    if len(limit_up) > 80:
        market["signals"].append(f"涨停{len(limit_up)}家，赚钱效应强")
    elif len(limit_up) < 20:
        market["signals"].append(f"涨停仅{len(limit_up)}家，赚钱效应弱")

    if len(limit_down) > 20:
        market["signals"].append(f"跌停{len(limit_down)}家，注意风险释放")

    # 机构活跃度
    if org_data:
        total_net = sum(abs(float(r.get("net_buy_amt", 0))) for r in org_data[:20])
        market["top20_net_buy_total"] = round(total_net / 1e8, 2)
        if total_net > 10e8:
            market["signals"].append(f"机构Top20净买{total_net/1e8:.0f}亿，资金活跃")
        elif total_net < 1e8:
            market["signals"].append("机构净买额偏低，资金参与度不足")

    return market


# ── 策略组合推荐 ──

def _generate_strategy_blend(
    scored_results: list[dict],
    sources: dict,
    top_n: int = 15,
) -> dict:
    """从评分结果中提取不同策略维度的推荐。"""
    results = [r for r in scored_results if r.get("total_score", 0) > 0]
    result_map = {_norm_code(r["stock_code"]): r for r in results}

    strategies = {}

    # 策略A: 机构+题材共振（机构面+题材面双高）
    strategies["institutional_theme"] = {
        "name": "机构+题材共振",
        "desc": "机构资金认可且处于热门题材的标的",
        "stocks": [],
    }

    # 策略B: 龙头强化（行业龙头+技术强势）
    strategies["leader_momentum"] = {
        "name": "龙头强化",
        "desc": "行业龙头池中技术动量最强的标的",
        "stocks": [],
    }

    # 策略C: 情绪反转（市场恐慌时寻找错杀）
    strategies["sentiment_reversal"] = {
        "name": "情绪反转(逆向)",
        "desc": "市场恐慌时寻找基本面扎实的超跌标的",
        "stocks": [],
    }

    # 策略D: 短线催化（消息催化+技术突破）
    strategies["catalyst_breakout"] = {
        "name": "短线催化",
        "desc": "有消息催化且技术面突破的标的",
        "stocks": [],
    }

    # 策略E: 稳健配置（全因子均衡高分）
    strategies["balanced"] = {
        "name": "稳健均衡",
        "desc": "各因子评分均衡的优质标的",
        "stocks": [],
    }

    for r in results:
        fs = r.get("factor_scores", {})
        code = r["stock_code"]

        # A: 机构>60 且 题材>50
        if fs.get("institutional", 0) > 60 and fs.get("theme", 0) > 50:
            strategies["institutional_theme"]["stocks"].append(code)

        # B: 龙头身份且技术>50
        if r.get("rating", {}).get("rating") in ("S", "A") and fs.get("technical", 0) > 50:
            strategies["leader_momentum"]["stocks"].append(code)

        # C: 情绪面>50 但总分偏低（市场恐慌时的错杀机会）
        if fs.get("sentiment", 0) > 50 and r.get("total_score", 0) < 50:
            strategies["sentiment_reversal"]["stocks"].append(code)

        # D: 消息>40 且 技术>40
        if fs.get("news", 0) > 40 and fs.get("technical", 0) > 40:
            strategies["catalyst_breakout"]["stocks"].append(code)

        # E: 全因子均衡（最低分>30）
        min_factor = min(fs.values())
        if min_factor > 30 and r.get("total_score", 0) > 60:
            strategies["balanced"]["stocks"].append(code)

    # 裁剪并填充详情
    for key, val in strategies.items():
        codes = val["stocks"][:top_n]
        val["count"] = len(codes)
        val["stocks"] = [
            {
                "code": c,
                "name": result_map[c]["stock_name"] if c in result_map else "",
                "score": result_map[c]["total_score"] if c in result_map else 0,
                "rating": result_map[c].get("rating", {}).get("rating", "") if c in result_map else "",
            }
            for c in codes
        ]

    return strategies


# ── 主入口 ──

def run_decision_model(
    date_str: Optional[str] = None,
    top_n: int = 30,
    db_path: Optional[str] = None,
) -> dict:
    """
    运行完整投资决策模型。

    流程：
    1. 采集全部数据源
    2. 生成候选池
    3. 五维因子评分
    4. 市场环境评估
    5. 策略组合推荐
    6. 输出最终报告
    """
    date_str = date_str or datetime.now().strftime("%Y-%m-%d")

    # Step 1: 数据采集
    sources = _fetch_data_for_date(date_str, db_path=db_path)

    # Step 2: 生成候选
    candidates = _generate_candidates(sources)
    logger.info("生成候选 %d 只", len(candidates))

    # Step 3: 批量评分
    scored = score_batch(candidates, date_str, sources, top_n=top_n)

    # Step 4: 市场环境
    market = _assess_market_environment(sources)

    # Step 5: 策略组合
    strategies = _generate_strategy_blend(
        scored.get("all_results", []),
        sources,
        top_n=10,
    )

    return {
        "model": "multi_factor_investment_model",
        "version": "2.0",
        "date": date_str,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "market_environment": market,
        "data_coverage": {
            "org_trade": len(sources.get("org_data", [])),
            "yp_topics": len(sources.get("yp_topics", [])),
            "popular": len(sources.get("popular_data", [])),
            "kline": len(sources.get("kline_data", [])),
            "sentiment": "available" if sources.get("sentiment_cache") else "unavailable",
            "emo_mover": len(sources.get("emo_mover_data", [])),
            "flash": len(sources.get("flash_data", [])),
            "industry_leaders": len(sources.get("industry_leaders", [])),
            "limit_up_pool": len(sources.get("xuangubao_pools", {}).get("limit_up", [])),
        },
        "scoring_weights": FACTOR_WEIGHTS,
        "candidate_count": len(candidates),
        "scored_count": len(scored.get("all_results", [])),
        "rating_distribution": scored.get("rating_distribution", {}),
        "top_picks": scored.get("top_picks", [])[:top_n],
        "strategy_blend": strategies,
        "_disclaimer": "以上为机器模型评分，不构成投资建议。投资有风险，决策需谨慎。",
    }
