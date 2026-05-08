# -*- coding: utf-8 -*-
"""
多因子评分引擎 — 对单只/多只标的执行五维评分并综合排序。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Optional


# ── 工具函数 ──

def _norm_code(s: str) -> str:
    """统一为 6 位数字代码。"""
    if not s or not isinstance(s, str):
        return ""
    digits = "".join(c for c in s.strip().upper() if c.isdigit())
    return digits[:6] if len(digits) >= 6 else s.strip().upper()


def _today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _prev_trade_day(dt_str: str) -> str:
    """简易前一日（忽略节假日）。"""
    dt = datetime.strptime(dt_str, "%Y-%m-%d")
    for _ in range(7):
        dt -= timedelta(days=1)
        if dt.weekday() < 5:
            return dt.strftime("%Y-%m-%d")
    return dt_str


def _get_trade_dates() -> list[str]:
    """获取最近的交易日列表（近10天）。"""
    today = datetime.now()
    dates = []
    for i in range(10):
        d = today - timedelta(days=i)
        if d.weekday() < 5:
            dates.append(d.strftime("%Y-%m-%d"))
    return dates


# ── 因子权重配置 ──

FACTOR_WEIGHTS = {
    "institutional": 0.30,  # 机构资金面
    "theme": 0.25,          # 题材共振面
    "technical": 0.20,      # 技术动量面
    "sentiment": 0.15,      # 情绪周期面
    "news": 0.10,           # 消息催化面
}

TIER_SCORE_MAP = {1: 30.0, 2: 20.0, 3: 10.0}

RATING_MAP = [
    (85, "S", "🔥 强烈推荐", "多因子共振强势，基本面+资金面+技术面三优"),
    (70, "A", "✅ 推荐", "多数因子向好，具备较高配置价值"),
    (55, "B", "⚖️ 关注", "部分因子偏多，等待进一步确认信号"),
    (40, "C", "⚠️ 观望", "多数因子中性偏弱，不建议主动介入"),
    (0,  "D", "❌ 规避", "多因子共振走弱，注意风险"),
]

ACTION_MAP = {
    "S": {"action": "积极建仓", "position": "3~5成", "risk": "低", "icon": "🔥"},
    "A": {"action": "逢低布局", "position": "2~3成", "risk": "中低", "icon": "✅"},
    "B": {"action": "持续跟踪", "position": "0~1成", "risk": "中", "icon": "⚖️"},
    "C": {"action": "暂不介入", "position": "0成", "risk": "中高", "icon": "⚠️"},
    "D": {"action": "回避/减仓", "position": "0成/减仓", "risk": "高", "icon": "❌"},
}


# ── 因子评分函数 ──

def score_institutional(
    stock_code: str,
    date_str: str,
    org_data: list[dict],
) -> tuple[float, dict]:
    """
    因子1: 机构资金面评分 (0~100)
    基于东财机构净买入排名、净买额绝对量、机构家数
    """
    code = _norm_code(stock_code)
    matched = None
    for r in org_data:
        secu = _norm_code(r.get("secucode") or r.get("symbol") or "")
        if secu == code:
            matched = r
            break

    if not matched:
        return 0.0, {"reason": "无机构交易数据", "score": 0}

    rank = int(matched.get("rank") or 99)
    net_buy = abs(float(matched.get("net_buy_amt") or 0))
    buy_count = int(matched.get("buy_count") or 0)

    # 排名分: rank 0=100分, rank 49=50分
    rank_score = max(0, 100 - rank * 2)

    # 净买额分: 1亿=60分, 5亿=100分
    amount_score = min(100, net_buy / 1e8 * 60)

    # 机构家数加分
    count_bonus = min(20, buy_count * 4)

    score = rank_score * 0.5 + amount_score * 0.3 + count_bonus

    return min(100, score), {
        "reason": f"净买{net_buy/1e8:.2f}亿, 排名#{rank}, 机构{buy_count}家",
        "rank": rank,
        "net_buy_amt": net_buy,
        "buy_count": buy_count,
        "score": round(score, 1),
    }


def score_theme(
    stock_code: str,
    date_str: str,
    yp_topics: list[dict],
    industry_leaders: list[dict],
    popular_data: list[dict],
) -> tuple[float, dict]:
    """
    因子2: 题材共振面评分 (0~100)
    综合: 题材热度、行业龙头身份、人气排名
    """
    code = _norm_code(stock_code)
    score = 0.0
    details = []

    # 2a. 题材匹配
    matched_topics = []
    for t in yp_topics:
        for s in (t.get("stocks") or []):
            if _norm_code(s.get("code") or "") == code:
                matched_topics.append(t)
                break

    topic_score = 0
    if matched_topics:
        for t in matched_topics:
            cons = int(t.get("cons_total") or 0)
            heat = min(30, cons)  # 成分股越多热度越高
            topic_score += heat
        topic_score = min(60, topic_score)
        details.append(f"命中{len(matched_topics)}个题材({', '.join(t.get('plate_name','')[:8] for t in matched_topics[:3])})")

    # 2b. 行业龙头身份
    leader_score = 0
    leader_tier = None
    for r in industry_leaders:
        if _norm_code(r.get("stock_code") or "") == code:
            leader_tier = int(r.get("tier") or 3)
            break
    if leader_tier:
        leader_score = {1: 30, 2: 20, 3: 10}[leader_tier]
        tier_name = {1: "绝对龙头", 2: "次龙头", 3: "候选"}[leader_tier]
        details.append(f"行业{tier_name}(T{leader_tier})")

    # 2c. 人气排名
    popular_score = 0
    for p in popular_data:
        if _norm_code(p.get("symbol_code") or "") == code:
            rank = int(p.get("rank") or 99)
            popular_score = max(0, 30 - rank * 0.3)
            details.append(f"人气Top{rank}")
            break

    score = topic_score + leader_score + popular_score
    return min(100, score), {
        "reason": "; ".join(details) if details else "无题材/龙头/人气信号",
        "topic_score": topic_score,
        "leader_score": leader_score,
        "popular_score": popular_score,
        "score": round(score, 1),
    }


def score_technical(
    stock_code: str,
    date_str: str,
    kline_data: list[dict],
    conditions_data: Optional[list[dict]] = None,
) -> tuple[float, dict]:
    """
    因子3: 技术动量面评分 (0~100)
    基于红K线统计 + 条件选股信号
    """
    code = _norm_code(stock_code)
    details = []
    score = 0.0

    # 3a. 红K线分析
    kline_match = None
    for r in kline_data:
        if _norm_code(r.get("stock_code") or r.get("symbol") or r.get("code") or "") == code:
            kline_match = r
            break

    if kline_match:
        con_red = int(kline_match.get("consecutive_red_days") or 0)
        red30 = int(kline_match.get("red_days_in_period") or 0)
        pct30 = float(kline_match.get("period_change_pct") or 0)

        # 连红: 每连红1天+5分, 上限30
        con_score = min(30, con_red * 5)
        if con_red >= 5:
            details.append(f"连红{con_red}天🔥")
        elif con_red >= 3:
            details.append(f"连红{con_red}天")

        # 30日红K: 15天以上偏强
        red30_score = min(30, red30 * 2)
        if red30 >= 18:
            details.append(f"30日红K{red30}天✅")

        # 30日涨幅: 正涨幅加分
        pct_score = 0
        if pct30 > 0:
            pct_score = min(30, pct30 * 2)
        if pct30 > 20:
            details.append(f"30日涨幅{pct30:.1f}%📈")

        score = con_score + red30_score + pct_score

    # 3b. 条件选股信号加分（若有）
    if conditions_data:
        for c in conditions_data:
            if _norm_code(c.get("code") or c.get("symbol") or "") == code:
                strategy_id = c.get("strategy", "")
                score += 10
                details.append(f"触发{strategy_id}信号")
                break

    return min(100, score), {
        "reason": "; ".join(details) if details else "技术信号不足",
        "score": round(score, 1),
    }


def score_sentiment(
    stock_code: str,
    date_str: str,
    sentiment_cache: Optional[dict],
    emo_mover_data: list[dict],
) -> tuple[float, dict]:
    """
    因子4: 情绪周期面评分 (0~100)
    基于五因子情绪分析 + 个股异动强度
    """
    details = []
    score = 0.0

    # 4a. 市场整体情绪周期
    if sentiment_cache:
        composite = float(sentiment_cache.get("composite_score") or 0.5)
        level = sentiment_cache.get("level", "中性")
        advice = sentiment_cache.get("advice", {})
        action = ""
        if isinstance(advice, dict):
            action = advice.get("action", "")

        # 逆向投资: 恐慌(0~0.3)→加分(别人恐惧时贪婪)
        # 乐观(0.7~1)→减分(别人贪婪时恐惧)
        if composite < 0.3:
            # 市场恐慌 → 偏多信号
            sent_score = 60 + (0.3 - composite) * 100
            details.append(f"市场{level}(逆向买入机会)")
        elif composite > 0.7:
            # 市场乐观 → 偏空信号
            sent_score = 40 - (composite - 0.7) * 100
            details.append(f"市场{level}(注意过热风险)")
        else:
            # 中性 → 中性评分
            sent_score = 50
            details.append(f"市场{level}")

        score += max(0, min(80, sent_score))

        # 操作建议匹配
        if "买入" in action or "加仓" in action:
            score += 10
        elif "减仓" in action or "止盈" in action:
            score -= 10

    # 4b. 个股异动信号
    code = _norm_code(stock_code)
    mover_hits = [m for m in emo_mover_data if _norm_code(m.get("symbol") or "") == code]
    if mover_hits:
        hit_count = len(mover_hits)
        mover_score = min(20, hit_count * 10)
        score += mover_score
        details.append(f"异动解读{hit_count}条")

    return min(100, max(0, score)), {
        "reason": "; ".join(details) if details else "情绪信号不明显",
        "score": round(score, 1),
    }


def score_news(
    stock_code: str,
    date_str: str,
    flash_data: list[dict],
) -> tuple[float, dict]:
    """
    因子5: 消息催化面评分 (0~100)
    基于同花快讯命中 + 关键词强度
    """
    code = _norm_code(stock_code)
    details = []
    score = 0.0

    # 关键词权重
    KEYWORD_WEIGHTS = {
        "利好": 20, "涨停": 15, "龙头": 15, "突破": 12,
        "签约": 10, "获批": 10, "中标": 15, "大增": 12,
        "创新": 8,  "复苏": 10, "增长": 8,  "政策": 10,
        "重组": 20, "收购": 15, "合作": 10, "订单": 12,
        "预增": 15, "分红": 8,
    }

    # 检查快讯中是否提及该股票
    for f in flash_data:
        stocks_json = f.get("stocks_json")
        title = f.get("title", "")
        summary = f.get("summary", "")

        # 检查相关股票
        mentioned = False
        if stocks_json:
            try:
                import json
                related = json.loads(stocks_json) if isinstance(stocks_json, str) else stocks_json
                for rs in (related or []):
                    if isinstance(rs, dict) and _norm_code(rs.get("code", "")) == code:
                        mentioned = True
                        break
                    elif isinstance(rs, str) and code in rs:
                        mentioned = True
                        break
            except (json.JSONDecodeError, TypeError):
                pass

        if not mentioned and code not in title and code not in summary:
            continue

        # 计算关键词权重
        text = (title + " " + summary).lower()
        for kw, w in KEYWORD_WEIGHTS.items():
            if kw in text:
                score += w
                if kw not in details:
                    details.append(kw)

    score = min(100, score)
    return score, {
        "reason": "; ".join(details) if details else "无相关快讯",
        "score": round(score, 1),
    }


# ── 综合评分 ──

def compute_overall_score(factor_scores: dict[str, float]) -> float:
    """加权综合评分 (0~100)。"""
    total = 0.0
    for factor, weight in FACTOR_WEIGHTS.items():
        s = factor_scores.get(factor, 0)
        total += s * weight
    return round(total, 1)


def get_rating(total_score: float) -> dict:
    """根据总分获取评级。"""
    for threshold, rating, label, desc in RATING_MAP:
        if total_score >= threshold:
            action_info = ACTION_MAP[rating]
            return {
                "rating": rating,
                "label": label,
                "description": desc,
                "action": action_info["action"],
                "position": action_info["position"],
                "risk": action_info["risk"],
                "icon": action_info["icon"],
            }
    return {
        "rating": "D",
        "label": "❌ 规避",
        "description": "多因子共振走弱，注意风险",
        "action": "回避/减仓",
        "position": "0成/减仓",
        "risk": "高",
        "icon": "❌",
    }


def get_risk_warnings(factor_scores: dict, details: dict) -> list[str]:
    """根据因子评分生成风险预警。"""
    warnings = []

    # 机构面风险
    inst_detail = details.get("institutional", {})
    if inst_detail.get("score", 50) < 20:
        warnings.append("机构资金面偏弱，缺乏主力认可")

    # 情绪过热风险
    sent_detail = details.get("sentiment", {})
    sent_reason = sent_detail.get("reason", "")
    if "过热" in sent_reason or "乐观" in sent_reason:
        warnings.append("市场情绪偏热，注意回调风险")

    # 技术面风险
    tech_detail = details.get("technical", {})
    if tech_detail.get("score", 50) < 15:
        warnings.append("技术形态偏弱，趋势尚未扭转")

    # 无消息催化
    news_detail = details.get("news", {})
    if news_detail.get("score", 0) < 5:
        warnings.append("近期无明显消息催化")

    return warnings


# ── 主入口：单只股票评分 ──

def score_single_stock(
    stock_code: str,
    stock_name: str,
    date_str: str,
    data_sources: dict,
) -> dict:
    """
    对单只股票执行五维评分。

    data_sources 需包含:
      - org_data: list[dict] 机构买卖数据
      - yp_topics: list[dict] 优品题材数据
      - industry_leaders: list[dict] 行业龙头池数据
      - popular_data: list[dict] 人气股数据
      - kline_data: list[dict] 红K线数据
      - sentiment_cache: dict|None 情绪分析缓存
      - emo_mover_data: list[dict] 异动解读数据
      - flash_data: list[dict] 同花快讯数据
      - conditions_data: list[dict]|None 条件选股数据
    """
    # 计算各因子分
    inst_score, inst_detail = score_institutional(
        stock_code, date_str, data_sources.get("org_data", [])
    )
    theme_score, theme_detail = score_theme(
        stock_code, date_str,
        data_sources.get("yp_topics", []),
        data_sources.get("industry_leaders", []),
        data_sources.get("popular_data", []),
    )
    tech_score, tech_detail = score_technical(
        stock_code, date_str,
        data_sources.get("kline_data", []),
        data_sources.get("conditions_data"),
    )
    sent_score, sent_detail = score_sentiment(
        stock_code, date_str,
        data_sources.get("sentiment_cache"),
        data_sources.get("emo_mover_data", []),
    )
    news_score, news_detail = score_news(
        stock_code, date_str,
        data_sources.get("flash_data", []),
    )

    factor_scores = {
        "institutional": inst_score,
        "theme": theme_score,
        "technical": tech_score,
        "sentiment": sent_score,
        "news": news_score,
    }
    details_map = {
        "institutional": inst_detail,
        "theme": theme_detail,
        "technical": tech_detail,
        "sentiment": sent_detail,
        "news": news_detail,
    }

    total = compute_overall_score(factor_scores)
    rating = get_rating(total)
    warnings = get_risk_warnings(factor_scores, details_map)

    return {
        "stock_code": stock_code,
        "stock_name": stock_name,
        "date": date_str,
        "total_score": total,
        "rating": rating,
        "factor_scores": factor_scores,
        "factor_details": details_map,
        "risk_warnings": warnings,
    }


# ── 批量评分与排序 ──

def score_batch(
    candidates: list[dict],
    date_str: str,
    data_sources: dict,
    top_n: int = 30,
) -> dict:
    """
    对候选池批量评分，输出排序后的 Top 推荐 + 完整评分明细。

    candidates: [{"code": "600519", "name": "贵州茅台"}, ...]
    """
    results = []
    for c in candidates:
        try:
            result = score_single_stock(
                c.get("code", ""),
                c.get("name", ""),
                date_str,
                data_sources,
            )
            results.append(result)
        except Exception as e:
            results.append({
                "stock_code": c.get("code", ""),
                "stock_name": c.get("name", ""),
                "error": str(e),
                "total_score": 0,
                "rating": {"rating": "ERR", "label": "评分异常"},
            })

    # 按总分降序排序
    results.sort(key=lambda x: -x.get("total_score", 0))

    top = [r for r in results if r.get("total_score", 0) >= 55][:top_n]

    # 汇总统计
    rating_counts = {"S": 0, "A": 0, "B": 0, "C": 0, "D": 0, "ERR": 0}
    for r in results:
        rat = r.get("rating", {}).get("rating", "ERR")
        rating_counts[rat] = rating_counts.get(rat, 0) + 1

    return {
        "strategy": "multi_factor_investment_model",
        "name": "五维因子投资决策模型",
        "date": date_str,
        "total_candidates": len(results),
        "top_count": len(top),
        "rating_distribution": rating_counts,
        "top_picks": top,
        "all_results": results,
        "_disclaimer": "以上为机器模型评分，不构成投资建议。投资有风险，决策需谨慎。",
    }
