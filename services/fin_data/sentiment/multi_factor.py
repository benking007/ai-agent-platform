"""
多因子情绪分析模型
P0 五因子综合评分 + 社区文本参考分析 + 逆向投资操作建议
"""

import logging
import math
import re
from typing import Any, Optional

from sentiment import config

logger = logging.getLogger(__name__)

# Backward-compatible import path used by report-generation snippets.
FACTOR_WEIGHTS = config.FACTOR_WEIGHTS


def _to_float(value: Any, default: float | None = 0.0) -> float | None:
    """Coerce upstream numeric fields without trusting their exact type."""
    if value is None:
        return default
    if isinstance(value, bool):
        return float(value)
    try:
        if isinstance(value, (int, float)):
            number = float(value)
        else:
            text = str(value).strip()
            if not text or text.lower() in {"nan", "none", "null"} or text in {"-", "--"}:
                return default
            text = text.replace(",", "").replace("，", "")
            match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
            if not match:
                return default
            number = float(match.group(0))
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _to_int(value: Any, default: int = 0) -> int:
    number = _to_float(value, None)
    return int(number) if number is not None else default


def _clamp_score(value: Any, default: float = 0.5) -> float:
    number = _to_float(value, default)
    if number is None:
        number = default
    return max(0.0, min(1.0, number))


def _iter_dicts(value: Any) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _normalize_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        return [t.strip() for t in re.split(r"[,，;；|/]", value) if t.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(t).strip() for t in value if str(t).strip()]
    return []


class MultiFactorModel:
    """五因子情绪分析模型"""

    def __init__(self):
        self.weights = dict(config.FACTOR_WEIGHTS)
        self.advice_table = config.TRADING_ADVICE

    # ================================================================
    #  参考因子: 社区情绪（不参与 P0 composite）
    # ================================================================

    def calc_text_score(
        self,
        flash_scores: list[float] = None,
        guba_scores: dict = None,
    ) -> dict:
        """
        计算社区情绪因子（股吧 + 基金吧 + 快讯）

        已移除雪球数据源与 mock 降级。无真实源时返回中性 0.5，并标记 available=False。

        Args:
            flash_scores: 同花顺快讯情感分数列表
            guba_scores: 东方财富社区情感
                {"stock_score": float, "fund_score": float,
                 "stock_count": int, "fund_count": int}

        Returns:
            {"score": float, "detail": {...}}
        """
        flash_values = [_clamp_score(v) for v in (flash_scores or []) if _to_float(v, None) is not None]
        flash_score = 0.5
        flash_count = len(flash_values)
        has_flash = flash_count > 0
        if has_flash:
            flash_score = sum(flash_values) / flash_count

        guba_stock_score = 0.5
        guba_fund_score = 0.5
        guba_stock_cnt = 0
        guba_fund_cnt = 0
        if isinstance(guba_scores, dict):
            guba_stock_score = _clamp_score(guba_scores.get("stock_score"), 0.5)
            guba_fund_score = _clamp_score(guba_scores.get("fund_score"), 0.5)
            guba_stock_cnt = max(0, _to_int(guba_scores.get("stock_count"), 0))
            guba_fund_cnt = max(0, _to_int(guba_scores.get("fund_count"), 0))

        has_guba_stock = guba_stock_cnt > 0
        has_guba_fund = guba_fund_cnt > 0
        has_guba = has_guba_stock or has_guba_fund

        weights = {}
        if has_guba_stock:
            weights["guba_stock"] = _to_float(config.TEXT_SOURCE_WEIGHTS.get("guba_stock"), 0.40)
        if has_guba_fund:
            weights["guba_fund"] = _to_float(config.TEXT_SOURCE_WEIGHTS.get("guba_fund"), 0.25)
        if has_flash:
            weights["flash"] = _to_float(config.TEXT_SOURCE_WEIGHTS.get("flash"), 0.35)
        weights = {k: v for k, v in weights.items() if v and v > 0}

        if not weights:
            return {
                "score": 0.5,
                "detail": {
                    "available": False,
                    "flash_score": 0.5,
                    "flash_count": 0,
                    "guba_stock_score": 0.5,
                    "guba_stock_count": 0,
                    "guba_fund_score": 0.5,
                    "guba_fund_count": 0,
                    "weights_used": {},
                },
            }

        total_w = sum(weights.values())
        scores = {
            "guba_stock": guba_stock_score,
            "guba_fund": guba_fund_score,
            "flash": flash_score,
        }
        final = sum(scores[k] * (w / total_w) for k, w in weights.items())

        return {
            "score": round(final, 4),
            "detail": {
                "available": True,
                "flash_score": round(flash_score, 4),
                "flash_count": flash_count,
                "guba_stock_score": round(guba_stock_score, 4),
                "guba_stock_count": guba_stock_cnt,
                "guba_fund_score": round(guba_fund_score, 4),
                "guba_fund_count": guba_fund_cnt,
                "weights_used": {k: round(v / total_w, 4) for k, v in weights.items()},
            },
        }

    # ================================================================
    #  因子: 资金面 (25%)
    # ================================================================

    def calc_fund_score(
        self,
        north_fund: dict = None,
        org_consensus: dict = None,
    ) -> dict:
        """
        计算资金面因子

        Args:
            north_fund: 北向资金数据 {"net_inflow_billion": float, ...}
            org_consensus: 机构共识数据
        """
        # 北向资金评分
        north_score = 0.5
        north_inflow = 0
        has_north = isinstance(north_fund, dict) and bool(north_fund)
        if has_north:
            north_inflow = _to_float(north_fund.get("net_inflow_billion"), 0.0)
            for threshold, score in config.NORTH_FUND_THRESHOLDS:
                if north_inflow >= threshold:
                    north_score = score
                    break

        # 机构共识评分
        org_score = 0.5
        org_net_buy = 0
        org_count = 0
        items = _iter_dicts(org_consensus.get("items")) if isinstance(org_consensus, dict) else []
        has_org = bool(items)
        if has_org:
            org_count = len(items)
            total_net = sum(_to_float(it.get("net_buy_amt"), 0.0) for it in items)
            org_net_buy = total_net / 1e8  # 转亿
            buy_count = sum(1 for it in items if _to_float(it.get("net_buy_amt"), 0.0) > 0)
            sell_count = sum(1 for it in items if _to_float(it.get("net_buy_amt"), 0.0) < 0)
            if buy_count + sell_count > 0:
                org_score = buy_count / (buy_count + sell_count)
            org_score = max(0.0, min(1.0, org_score))

        if has_north and has_org:
            final = north_score * 0.6 + org_score * 0.4
        elif has_north:
            final = north_score
        elif has_org:
            final = org_score
        else:
            final = 0.5

        return {
            "score": round(final, 4),
            "detail": {
                "north_score": round(north_score, 4),
                "north_inflow_billion": round(north_inflow, 2),
                "org_score": round(org_score, 4),
                "org_net_buy_billion": round(org_net_buy, 2),
                "org_count": org_count,
            },
        }

    # ================================================================
    #  因子: 市场面 (40%)  【P0: 权重从 25% → 40%，指数跌幅映射斜率翻倍】
    # ================================================================

    def calc_market_score(
        self,
        limit_stats: dict = None,
        north_fund: dict = None,
        realtime_quotes: list = None,
        index_kline: list = None,
    ) -> dict:
        """
        计算市场面因子

        涨跌家数比 + 成交额因子 + 指数涨幅因子

        涨跌停族已在 P0 中拆为独立 limit_stocks 因子，不再并入市场面。

        【P0】指数跌幅映射斜率翻倍: -2.5% → 0 (原 -5% → 0)
        """
        sub_scores = {}

        # 1. 涨跌家数比
        breadth_ratio = 0.5
        up_count = 0
        down_count = 0
        if isinstance(north_fund, dict):
            up_count = max(0, _to_int(north_fund.get("up_count"), 0))
            down_count = max(0, _to_int(north_fund.get("down_count"), 0))
            if up_count + down_count > 0:
                breadth_ratio = up_count / (up_count + down_count)
        sub_scores["breadth_ratio"] = round(breadth_ratio, 4)

        # 2. 指数涨跌幅 → 映射到 0~1  【P0: 斜率翻倍 -2.5% → 0】
        index_score = 0.5
        avg_change = 0
        if isinstance(realtime_quotes, list):
            changes = [
                _to_float(q.get("change_percent"), None)
                for q in realtime_quotes
                if isinstance(q, dict) and _to_float(q.get("change_percent"), None) is not None
            ]
            if changes:
                avg_change = sum(changes) / len(changes)
                # P0 映射: -2.5% → 0, 0% → 0.5, +2.5% → 1.0
                index_score = max(0.0, min(1.0, 0.5 + avg_change / 5))
        sub_scores["index_change"] = round(index_score, 4)
        sub_scores["avg_change_pct"] = round(avg_change, 2)

        # 3. 成交额因子（与近期均值对比）
        volume_score = 0.5
        today_amount = 0
        avg_amount = 0
        if isinstance(index_kline, list) and len(index_kline) >= 5:
            recent = _iter_dicts(index_kline[-5:])
            amounts = [
                _to_float(r.get("amount"), None)
                for r in recent
                if _to_float(r.get("amount"), None) is not None and _to_float(r.get("amount"), 0) > 0
            ]
            if len(amounts) >= 2:
                avg_amount = sum(amounts[:-1]) / (len(amounts) - 1)
                today_amount = amounts[-1]
                if avg_amount > 0:
                    ratio = today_amount / avg_amount
                    # 放量(>1.2)且上涨 → 乐观, 缩量(<0.8) → 偏弱
                    volume_score = max(0.0, min(1.0, 0.3 + ratio * 0.35))
        sub_scores["volume_score"] = round(volume_score, 4)

        # P0: 独立拆出涨跌停族后，市场面聚焦涨跌家数、指数涨跌和成交额。
        final = (
            sub_scores["breadth_ratio"] * 0.30
            + sub_scores["index_change"] * 0.50
            + sub_scores["volume_score"] * 0.20
        )

        return {
            "score": round(final, 4),
            "detail": {
                **sub_scores,
                "up_count": up_count,
                "down_count": down_count,
            },
        }

    # ================================================================
    #  因子: 涨跌停族 (15%)
    # ================================================================

    def calc_limit_stocks_score(self, limit_stats: dict = None) -> dict:
        """
        计算涨跌停族因子

        使用涨停/跌停数量结构衡量赚钱效应。社区文本不参与该因子。
        """
        limit_up = 0
        limit_down = 0
        max_streak = 0
        available = isinstance(limit_stats, dict) and bool(limit_stats)
        if available:
            limit_up = max(0, _to_int(limit_stats.get("limit_up"), 0))
            limit_down = max(0, _to_int(limit_stats.get("limit_down"), 0))
            max_streak = max(0, _to_int(limit_stats.get("max_streak"), 0))

        total_limits = limit_up + limit_down
        limit_ratio = limit_up / total_limits if total_limits > 0 else 0.5

        return {
            "score": round(limit_ratio, 4),
            "detail": {
                "available": available,
                "limit_up": limit_up,
                "limit_down": limit_down,
                "max_streak": max_streak,
                "limit_ratio": round(limit_ratio, 4),
            },
        }

    # ================================================================
    #  因子: 技术面 (10%)  【P0: 权重从 15% → 10%，缺失时不再静默 0.5】
    # ================================================================

    def calc_tech_score(self, index_kline: list = None, realtime_pct: float = 0.0) -> dict:
        """
        计算技术面因子

        均线偏离度 + 近5日动能 + 波动率

        【P0】数据不可用时使用指数实时涨跌幅简易替代，不再静默返回 0.5
        """
        # P0 降级：数据不足时使用实时涨跌幅替代
        fallback = max(0.2, min(0.8, 0.5 + realtime_pct / 5))

        if not isinstance(index_kline, list) or len(index_kline) < 20:
            return {
                "score": round(fallback, 4),
                "detail": {
                    "ma_deviation": 0, "momentum": 0, "volatility": 0,
                    "available": False,
                    "fallback_realtime_pct": round(realtime_pct, 2),
                },
            }

        closes = [
            _to_float(r.get("close"), None)
            for r in _iter_dicts(index_kline)
            if _to_float(r.get("close"), None) is not None and _to_float(r.get("close"), 0) > 0
        ]
        if len(closes) < 20:
            return {
                "score": round(fallback, 4),
                "detail": {
                    "ma_deviation": 0, "momentum": 0, "volatility": 0,
                    "available": False,
                    "fallback_realtime_pct": round(realtime_pct, 2),
                },
            }

        current = closes[-1]

        # 1. 均线偏离度 (vs 20日均线)
        ma20 = sum(closes[-20:]) / 20
        if ma20 <= 0:
            return {
                "score": round(fallback, 4),
                "detail": {
                    "ma_deviation": 0, "momentum": 0, "volatility": 0,
                    "available": False,
                    "fallback_realtime_pct": round(realtime_pct, 2),
                },
            }
        deviation = (current - ma20) / ma20 * 100  # 百分比
        # 映射: -10% → 0, 0% → 0.5, +10% → 1.0
        ma_score = max(0.0, min(1.0, 0.5 + deviation / 20))

        # 2. 近5日动能
        if len(closes) >= 6 and closes[-6] > 0:
            momentum = (closes[-1] / closes[-6] - 1) * 100
        else:
            momentum = 0
        # 映射: -5% → 0, 0% → 0.5, +5% → 1.0
        momentum_score = max(0.0, min(1.0, 0.5 + momentum / 10))

        # 3. 波动率 (近10日收益率标准差)
        if len(closes) >= 11:
            returns = [
                (closes[i] / closes[i - 1] - 1)
                for i in range(-10, 0)
                if closes[i - 1] > 0
            ]
            if not returns:
                returns = [0.0]
            avg_ret = sum(returns) / len(returns)
            variance = sum((r - avg_ret) ** 2 for r in returns) / len(returns)
            volatility = math.sqrt(variance) * 100
        else:
            volatility = 1.0
        # 高波动 → 不确定性大 → 偏中性(0.5)，低波动 → 趋势稳定
        # 映射: vol<0.5% → 保持原分数, vol>3% → 向0.5收敛
        vol_factor = max(0.0, min(1.0, 1.0 - volatility / 5))
        vol_score = 0.5 + (ma_score - 0.5) * vol_factor  # 波动大时拉向中性

        final = ma_score * 0.4 + momentum_score * 0.3 + vol_score * 0.3

        return {
            "score": round(final, 4),
            "detail": {
                "available": True,
                "current_price": round(current, 2),
                "ma20": round(ma20, 2),
                "ma_deviation_pct": round(deviation, 2),
                "ma_score": round(ma_score, 4),
                "momentum_5d_pct": round(momentum, 2),
                "momentum_score": round(momentum_score, 4),
                "volatility_pct": round(volatility, 2),
                "vol_score": round(vol_score, 4),
            },
        }

    # ================================================================
    #  因子: 情绪强度 (10%)  【P0: 权重从 15% → 10%，大涨大跌时方向压缩】
    # ================================================================

    def calc_emotion_strength_score(
        self,
        emo_strength: dict = None,
        limit_stats: dict = None,
        market_pct: float = 0.0,
    ) -> dict:
        """
        计算情绪强度因子

        涨停池规模 + 连板高度 + 题材集中度

        【P0】全市场跌幅 > 1% 时向 0.3 方向压缩；涨幅 > 1% 时向 0.7 方向拉伸
        """
        # 涨停池规模
        limit_up = 0
        limit_score = 0.5
        if isinstance(limit_stats, dict):
            limit_up = max(0, _to_int(limit_stats.get("limit_up"), 0))
            for threshold, score in config.LIMIT_UP_THRESHOLDS:
                if limit_up >= threshold:
                    limit_score = score
                    break

        # 连板高度
        max_streak = 0
        streak_score = 0.5
        if isinstance(limit_stats, dict):
            max_streak = max(0, _to_int(limit_stats.get("max_streak"), 0))
            # 连板越高 → 投机情绪越强 → 分数越高
            streak_score = min(1.0, 0.3 + max_streak * 0.1)

        # 题材集中度（从情绪强度数据中提取）
        topic_score = 0.5
        top_tags = []
        emo_items = _iter_dicts(emo_strength.get("items")) if isinstance(emo_strength, dict) else []
        if emo_items:
            # 统计题材标签频率
            tag_counts = {}
            for item in emo_items:
                for tag in _normalize_tags(item.get("tags", [])):
                    tag_counts[tag] = tag_counts.get(tag, 0) + 1

            if tag_counts:
                sorted_tags = sorted(tag_counts.items(), key=lambda x: -x[1])
                top_tags = sorted_tags[:5]
                # 头部题材占比越高 → 越集中
                total = sum(v for _, v in sorted_tags)
                top_share = sum(v for _, v in sorted_tags[:3]) / max(1, total)
                topic_score = min(1.0, 0.3 + top_share * 0.7)

        final = limit_score * 0.50 + streak_score * 0.25 + topic_score * 0.25

        # P0: 市场大跌时情绪强度向 0.3 方向压缩；大涨时向 0.7 方向拉伸
        compression_applied = False
        if market_pct < -0.01:   # 全市场跌幅 > 1%
            final = 0.3 + 0.4 * final
            compression_applied = True
        elif market_pct > 0.01:   # 全市场涨幅 > 1%
            # 向 0.7 方向拉伸
            final = final + (0.7 - final) * 0.3
            compression_applied = True

        return {
            "score": round(final, 4),
            "detail": {
                "limit_up": limit_up,
                "limit_score": round(limit_score, 4),
                "max_streak": max_streak,
                "streak_score": round(streak_score, 4),
                "high_board_count": _to_int(limit_stats.get("high_board_count"), 0) if isinstance(limit_stats, dict) else 0,
                "topic_score": round(topic_score, 4),
                "top_tags": top_tags[:5],
                "compression_applied": compression_applied,
                "market_pct": round(market_pct, 4),
            },
        }

    # ================================================================
    #  综合评分 + 操作建议
    # ================================================================

    def calc_composite(self, factors: dict) -> dict:
        """
        计算综合评分

        Args:
            factors: 因子评分字典，composite 只读取 config.FACTOR_WEIGHTS 中的键。

        Returns:
            综合结果字典
        """
        weighted_sum = 0
        total_weight = 0

        factor_scores = {}
        if not isinstance(factors, dict):
            factors = {}

        for key, weight in self.weights.items():
            weight = _to_float(weight, 0.0)
            if weight <= 0:
                continue
            factor = factors.get(key, {})
            score = _clamp_score(factor.get("score") if isinstance(factor, dict) else None, 0.5)
            factor_scores[key] = score
            weighted_sum += score * weight
            total_weight += weight

        composite = weighted_sum / total_weight if total_weight > 0 else 0.5

        return {
            "composite_score": round(composite, 4),
            "factor_scores": factor_scores,
            "factors": factors,
        }

    def generate_advice(self, composite_result: dict, market_data: dict = None) -> dict:
        """
        根据综合评分生成操作建议

        Args:
            composite_result: calc_composite 的返回
            market_data: 原始市场数据（用于生成具体操作要点）

        Returns:
            完整的操作建议字典
        """
        score = _clamp_score(composite_result.get("composite_score"), 0.5)
        factors = composite_result.get("factors", {})

        # 查找匹配的建议
        advice = self.advice_table[-1]  # 默认用最后一个
        for adv in self.advice_table:
            if adv["min"] <= score < adv["max"]:
                advice = adv
                break

        # 生成动态操作要点
        dynamic_tips = self._generate_dynamic_tips(factors, market_data)

        return {
            "composite_score": score,
            "level": advice["level"],
            "action": advice["action"],
            "direction": advice["direction"],
            "signal_icon": advice["signal_icon"],
            "signal_color": advice["signal_color"],
            "risk": advice["risk"],
            "confidence": advice["confidence"],
            "reasoning": advice["reasoning"],
            "tips": advice["tips"],
            "dynamic_tips": dynamic_tips,
            "factor_scores": composite_result["factor_scores"],
            "factors": factors,
        }

    def _generate_dynamic_tips(self, factors: dict, market_data: dict = None) -> list[str]:
        """根据实际数据生成动态操作要点"""
        tips = []

        # 社区情绪（股吧/基金吧/快讯融合分）
        text = factors.get("text_sentiment", {}).get("detail", {})
        text_score = _clamp_score(factors.get("text_sentiment", {}).get("score", 0.5))
        if text.get("available", True):
            if text_score > 0.75:
                tips.append(f"社区情绪偏乐观 (情感分: {text_score:.0%})，注意追高风险")
            elif text_score < 0.35:
                tips.append(f"社区情绪偏悲观 (情感分: {text_score:.0%})，关注逆向机会")
        else:
            tips.append("社区文本源暂不可用，社区情绪按中性处理")

        # 资金面
        fund = factors.get("fund_flow", {}).get("detail", {})
        north = _to_float(fund.get("north_inflow_billion"), 0.0)
        if north > 20:
            tips.append(f"北向资金今日净流入 {north:.1f} 亿，外资看多")
        elif north < -20:
            tips.append(f"北向资金今日净流出 {abs(north):.1f} 亿，外资离场信号")

        # 市场面
        market = factors.get("market_breadth", {}).get("detail", {})
        up = _to_int(market.get("up_count"), 0)
        down = _to_int(market.get("down_count"), 0)
        if up + down > 0:
            ratio = up / (up + down)
            tips.append(f"上涨 {up} 家 / 下跌 {down} 家 (涨跌比 {ratio:.0%})")

        avg_chg = _to_float(market.get("avg_change_pct"), 0.0)
        if abs(avg_chg) > 0.5:
            tips.append(f"主要指数平均{'上涨' if avg_chg > 0 else '下跌'} {abs(avg_chg):.2f}%")

        # 涨跌停族
        limit = factors.get("limit_stocks", {}).get("detail", {})
        lu = _to_int(limit.get("limit_up"), 0)
        ld = _to_int(limit.get("limit_down"), 0)
        if lu > 0 or ld > 0:
            # 涨跌停对比需结合市场宽度 (涨跌家数比) 综合判断
            up_ratio = up / (up + down) if (up + down) > 0 else 0.5
            ratio = lu / max(ld, 1)
            if ratio >= 3 and up_ratio >= 0.55:
                verdict = '赚钱效应强'
            elif ratio >= 2:
                verdict = '局部活跃'
            elif ratio >= 1 and up_ratio >= 0.4:
                verdict = '市场分化'
            elif up_ratio <= 0.25:
                verdict = '普遍弱势'
            else:
                verdict = '涨跌停比中性'
            tips.append(f"涨停 {lu} 只 / 跌停 {ld} 只（比 {ratio:.1f}:1），{verdict}；上涨 {up}/{down}（{up_ratio:.0%}）")

        # 技术面
        tech = factors.get("technical", {}).get("detail", {})
        if tech.get("available"):
            dev = _to_float(tech.get("ma_deviation_pct"), 0.0)
            if abs(dev) > 3:
                tips.append(
                    f"沪深300{'高于' if dev > 0 else '低于'}20日均线 {abs(dev):.1f}%"
                    f"，{'注意超买风险' if dev > 5 else '存在超卖机会' if dev < -5 else ''}"
                )

        # 情绪强度
        emo = factors.get("emotion_strength", {}).get("detail", {})
        streak = _to_int(emo.get("max_streak"), 0)
        if streak >= 3:
            # 投机情绪需综合评估：连板高度 + 涨停池规模 + 高位板数量
            high_board_count = _to_int(emo.get("high_board_count"), 0)  # ≥3板 股票数
            if streak >= 7 and lu >= 80:
                mood = '亢奋（警惕高位崩塌）'
            elif streak >= 5 and (lu >= 50 or high_board_count >= 3):
                mood = '较强'
            elif streak >= 5:
                mood = '个股行情，整体投机一般'
            elif streak >= 3 and high_board_count >= 2:
                mood = '活跃'
            else:
                mood = '散点活跃，未形成板块效应'
            tips.append(f"最高连板 {streak} 板（≥3板 {high_board_count} 只），涨停池 {lu} 只，投机情绪：{mood}")

        tags = emo.get("top_tags", [])
        if tags:
            top3 = "、".join(str(t[0]) if isinstance(t, (list, tuple)) and t else str(t) for t in tags[:3])
            tips.append(f"热门题材: {top3}")

        return tips

    # ================================================================
    #  完整分析流程
    # ================================================================

    def run_analysis(
        self,
        flash_scores: list[float] = None,
        market_data: dict = None,
        guba_scores: dict = None,
    ) -> dict:
        """
        执行完整的五因子分析

        Args:
            flash_scores: 同花顺快讯情感分数列表
            market_data: MarketDataCollector.collect_all() 的返回
            guba_scores: 东方财富社区情感分数

        Returns:
            包含综合评分和操作建议的完整结果
        """
        if market_data is None:
            market_data = {}

        logger.info("开始五因子分析...")

        # P0: 提前计算全市场指数平均涨跌幅，供技术面降级和情绪强度压缩使用
        realtime_quotes = market_data.get("realtime_quotes", [])
        market_pct = 0.0
        if isinstance(realtime_quotes, list):
            changes = [
                _to_float(q.get("change_percent"), None)
                for q in realtime_quotes
                if isinstance(q, dict) and _to_float(q.get("change_percent"), None) is not None
            ]
            if changes:
                market_pct = sum(changes) / len(changes)
        logger.info(f"  全市场指数平均涨跌幅: {market_pct:.2f}%")

        # 参考: 社区情绪（东方财富股吧 + 基金吧 + 快讯，不参与 P0 composite）
        f1 = self.calc_text_score(flash_scores=flash_scores, guba_scores=guba_scores)
        avail = "可用" if f1["detail"].get("available", True) else "不可用→中性"
        logger.info(
            f"  社区情绪: {f1['score']:.2%} ({avail})"
            f" 股吧={f1['detail'].get('guba_stock_score',0):.2f}"
            f"({f1['detail'].get('guba_stock_count',0)})"
            f" 基金={f1['detail'].get('guba_fund_score',0):.2f}"
            f"({f1['detail'].get('guba_fund_count',0)})"
            f" 快讯={f1['detail'].get('flash_score',0):.2f}"
            f"({f1['detail'].get('flash_count',0)})"
        )

        # 1. 资金面
        f2 = self.calc_fund_score(
            north_fund=market_data.get("north_fund"),
            org_consensus=market_data.get("org_consensus"),
        )
        logger.info(f"  资金面: {f2['score']:.2%}")

        # 2. 市场面
        f3 = self.calc_market_score(
            limit_stats=market_data.get("limit_stats"),
            north_fund=market_data.get("north_fund"),
            realtime_quotes=realtime_quotes,
            index_kline=market_data.get("index_kline"),
        )
        logger.info(f"  市场面: {f3['score']:.2%}")

        # 3. 涨跌停族
        f_limit = self.calc_limit_stocks_score(market_data.get("limit_stats"))
        logger.info(f"  涨跌停族: {f_limit['score']:.2%}")

        # 4. 技术面 (P0: 传入 market_pct 用于降级)
        f4 = self.calc_tech_score(market_data.get("index_kline"), realtime_pct=market_pct)
        logger.info(f"  技术面: {f4['score']:.2%}")

        # 5. 情绪强度 (P0: 传入 market_pct 用于方向压缩)
        f5 = self.calc_emotion_strength_score(
            emo_strength=market_data.get("emo_strength"),
            limit_stats=market_data.get("limit_stats"),
            market_pct=market_pct,
        )
        logger.info(f"  情绪强度: {f5['score']:.2%}")

        factors = {
            "market_breadth": f3,
            "fund_flow": f2,
            "limit_stocks": f_limit,
            "technical": f4,
            "emotion_strength": f5,
            "text_sentiment": f1,
        }
        for key, factor in factors.items():
            if isinstance(factor, dict):
                weight = _to_float(self.weights.get(key), 0.0) or 0.0
                factor["weight"] = round(weight, 4)
                factor["is_composite"] = weight > 0

        # 综合评分
        composite = self.calc_composite(factors)
        logger.info(f"  综合评分: {composite['composite_score']:.2%}")

        # 生成操作建议
        advice = self.generate_advice(composite, market_data)
        logger.info(f"  操作建议: {advice['action']} ({advice['direction']})")

        return advice
