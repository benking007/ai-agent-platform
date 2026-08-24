# -*- coding: utf-8 -*-
"""
投资决策模型 API 路由：/api/v1/decision/...
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from core._timeutil import BJ_TZ

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse  # noqa: F401

from core._error_utils import safe_error

logger = logging.getLogger("fin-data.decision")

router = APIRouter(prefix="/api/v1/decision", tags=["decision_model"])


@router.get("")
def api_decision_model_info():
    """模型信息与因子权重说明。"""
    from decision_model.scorer import FACTOR_WEIGHTS, RATING_MAP, ACTION_MAP

    return {
        "model": "multi_factor_investment_model",
        "version": "2.0",
        "name": "五维因子投资决策模型",
        "description": "基于fin-data全部11个数据源，对候选标的进行五维因子评分，输出综合评级与操作建议",
        "factors": [
            {
                "id": "institutional",
                "name": "机构资金面",
                "weight": FACTOR_WEIGHTS["institutional"],
                "description": "基于东财机构龙虎榜净买入排名、净买额、机构家数",
                "data_sources": ["eastmoney_org_trade"],
            },
            {
                "id": "theme",
                "name": "题材共振面",
                "weight": FACTOR_WEIGHTS["theme"],
                "description": "题材热度匹配、行业龙头身份、人气排名",
                "data_sources": ["yp_topic", "industry_leaders", "sentiment_popular"],
            },
            {
                "id": "technical",
                "name": "技术动量面",
                "weight": FACTOR_WEIGHTS["technical"],
                "description": "连红天数、30日红K天数、30日涨幅、条件选股信号",
                "data_sources": ["kline_stats", "realtime/conditions"],
            },
            {
                "id": "sentiment",
                "name": "情绪周期面",
                "weight": FACTOR_WEIGHTS["sentiment"],
                "description": "五因子市场情绪分析(逆向投资)、个股异动解读强度",
                "data_sources": ["sentiment_analysis", "emo_mover_interpret"],
            },
            {
                "id": "news",
                "name": "消息催化面",
                "weight": FACTOR_WEIGHTS["news"],
                "description": "同花快讯命中(关键词权重打分)",
                "data_sources": ["ths_flash"],
            },
        ],
        "rating_system": [
            {
                "rating": r,
                "label": l,
                "threshold": f"{t}+分",
                "action": ACTION_MAP.get(r, {}).get("action", ""),
                "position": ACTION_MAP.get(r, {}).get("position", ""),
                "risk": ACTION_MAP.get(r, {}).get("risk", ""),
            }
            for t, r, l, _ in RATING_MAP
        ],
        "_disclaimer": "以上为机器模型评分，不构成投资建议。投资有风险，决策需谨慎。",
    }


@router.get("/run", deprecated=True)
def api_run_decision_model(
    date: Optional[str] = Query(None, description="日期 YYYY-MM-DD，默认今天"),
    top_n: int = Query(30, ge=5, le=100, description="Top推荐数量"),
):
    """运行完整投资决策模型，输出综合评分报告。"""
    try:
        from decision_model.integrated_model import run_decision_model
        result = run_decision_model(date_str=date, top_n=top_n)
        return result
    except Exception as e:
        logger.exception("决策模型运行失败")
        return safe_error("decision_model_error", e)


@router.get("/score/{stock_code}", deprecated=True)
def api_score_stock(
    stock_code: str,
    date: Optional[str] = Query(None, description="日期 YYYY-MM-DD，默认今天"),
):
    """对单只股票进行五维评分。"""
    try:
        from decision_model.integrated_model import _fetch_data_for_date
        from decision_model.scorer import score_single_stock

        date_str = date or datetime.now(BJ_TZ).strftime("%Y-%m-%d")
        stock_name = stock_code  # 兜底

        sources = _fetch_data_for_date(date_str)

        # 尝试从各数据源获取股票名称
        for ds_key in ["org_data", "popular_data", "industry_leaders", "kline_data"]:
            for r in sources.get(ds_key, []):
                for name_field in ["security_name_abbr", "symbol_name", "stock_name", "name"]:
                    c = r.get("secucode") or r.get("symbol_code") or r.get("stock_code") or r.get("symbol") or r.get("code") or ""
                    if stock_code.upper() in c.upper() or c.upper() in stock_code.upper():
                        n = r.get(name_field, "")
                        if n:
                            stock_name = n
                            break
                if stock_name != stock_code:
                    break

        result = score_single_stock(stock_code, stock_name, date_str, sources)
        return result
    except Exception as e:
        logger.exception("单只股票评分失败")
        return safe_error("score_error", e)


@router.get("/strategies", deprecated=True)
def api_list_strategies():
    """列出模型内置的策略组合。"""
    return {
        "strategies": [
            {
                "id": "institutional_theme",
                "name": "机构+题材共振",
                "desc": "机构资金认可且处于热门题材的标的（机构面>60分 + 题材面>50分）",
                "suitable": "中线配置，跟随主力布局",
            },
            {
                "id": "leader_momentum",
                "name": "龙头强化",
                "desc": "行业龙头池中技术动量最强的标的（S/A评级 + 技术面>50分）",
                "suitable": "中线持有，强者恒强",
            },
            {
                "id": "sentiment_reversal",
                "name": "情绪反转(逆向)",
                "desc": "市场恐慌时寻找基本面扎实的超跌标的（情绪面>50分 + 总分<50分）",
                "suitable": "左侧交易，逆向布局",
            },
            {
                "id": "catalyst_breakout",
                "name": "短线催化",
                "desc": "有消息催化且技术面突破的标的（消息面>40分 + 技术面>40分）",
                "suitable": "短线交易，快进快出",
            },
            {
                "id": "balanced",
                "name": "稳健均衡",
                "desc": "各因子评分均衡的优质标的（全因子>30分 + 总分>60分）",
                "suitable": "底仓配置，长期持有",
            },
        ]
    }
