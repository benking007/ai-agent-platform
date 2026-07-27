"""
多因子情绪分析模型
五因子综合评分 + 逆向投资操作建议
"""

import logging
import math
from typing import Optional

from sentiment import config

logger = logging.getLogger(__name__)


class MultiFactorModel:
    """五因子情绪分析模型"""

    def __init__(self):
        self.weights = config.FACTOR_WEIGHTS
        self.advice_table = config.TRADING_ADVICE

    # ================================================================
    #  因子1: 社区情绪 (25%)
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
        flash_score = 0.5
        flash_count = len(flash_scores) if flash_scores else 0
        has_flash = flash_count > 0
        if has_flash:
            flash_score = sum(flash_scores) / flash_count
            flash_score = max(0.0, min(1.0, flash_score))

        guba_stock_score = 0.5
        guba_fund_score = 0.5
        guba_stock_cnt = 0
        guba_fund_cnt = 0
        if guba_scores:
            guba_stock_score = max(0.0, min(1.0, guba_scores.get("stock_score", 0.5)))
            guba_fund_score = max(0.0, min(1.0, guba_scores.get("fund_score", 0.5)))
            guba_stock_cnt = guba_scores.get("stock_count", 0)
            guba_fund_cnt = guba_scores.get("fund_count", 0)

        has_guba_stock = guba_stock_cnt > 0
        has_guba_fund = guba_fund_cnt > 0
        has_guba = has_guba_stock or has_guba_fund

        # 权重（无雪球后重算，按可用源归一化）:
        # 股吧 40% / 基金吧 25% / 快讯 35%
        weights = {}
        if has_guba_stock:
            weights["guba_stock"] = 0.40
        if has_guba_fund:
            weights["guba_fund"] = 0.25
        if has_flash:
            weights["flash"] = 0.35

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
    #  因子2: 资金面 (20%)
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
        if north_fund:
            north_inflow = north_fund.get("net_inflow_billion", 0)
            for threshold, score in config.NORTH_FUND_THRESHOLDS:
                if north_inflow >= threshold:
                    north_score = score
                    break

        # 机构共识评分
        org_score = 0.5
        org_net_buy = 0
        org_count = 0
        if org_consensus and org_consensus.get("items"):
            items = org_consensus["items"]
            org_count = len(items)
            total_net = sum(it.get("net_buy_amt", 0) for it in items)
            org_net_buy = total_net / 1e8  # 转亿
            buy_count = sum(1 for it in items if it.get("net_buy_amt", 0) > 0)
            sell_count = sum(1 for it in items if it.get("net_buy_amt", 0) < 0)
            if buy_count + sell_count > 0:
                org_score = buy_count / (buy_count + sell_count)
            org_score = max(0.0, min(1.0, org_score))

        if north_fund and org_consensus:
            final = north_score * 0.6 + org_score * 0.4
        elif north_fund:
            final = north_score
        elif org_consensus:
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
    #  因子3: 市场面 (25%)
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

        涨跌停比 + 涨跌家数比 + 成交额因子 + 指数涨幅因子
        """
        sub_scores = {}

        # 1. 涨跌停比
        limit_ratio = 0.5
        limit_up = 0
        limit_down = 0
        if limit_stats:
            limit_up = limit_stats.get("limit_up", 0)
            limit_down = limit_stats.get("limit_down", 0)
            limit_ratio = limit_up / (limit_up + limit_down + 1)
        sub_scores["limit_ratio"] = round(limit_ratio, 4)

        # 2. 涨跌家数比
        breadth_ratio = 0.5
        up_count = 0
        down_count = 0
        if north_fund:
            up_count = north_fund.get("up_count", 0)
            down_count = north_fund.get("down_count", 0)
            if up_count + down_count > 0:
                breadth_ratio = up_count / (up_count + down_count)
        sub_scores["breadth_ratio"] = round(breadth_ratio, 4)

        # 3. 指数涨跌幅 → 映射到 0~1
        index_score = 0.5
        avg_change = 0
        if realtime_quotes:
            changes = [q.get("change_percent", 0) for q in realtime_quotes if q.get("change_percent") is not None]
            if changes:
                avg_change = sum(changes) / len(changes)
                # 映射: -5% → 0, 0% → 0.5, +5% → 1.0
                index_score = max(0.0, min(1.0, 0.5 + avg_change / 10))
        sub_scores["index_change"] = round(index_score, 4)
        sub_scores["avg_change_pct"] = round(avg_change, 2)

        # 4. 成交额因子（与近期均值对比）
        volume_score = 0.5
        today_amount = 0
        avg_amount = 0
        if index_kline and len(index_kline) >= 5:
            recent = index_kline[-5:]
            amounts = [r.get("amount", 0) for r in recent if r.get("amount")]
            if amounts:
                avg_amount = sum(amounts[:-1]) / max(1, len(amounts) - 1)
                today_amount = amounts[-1] if amounts else 0
                if avg_amount > 0:
                    ratio = today_amount / avg_amount
                    # 放量(>1.2)且上涨 → 乐观, 缩量(<0.8) → 偏弱
                    volume_score = max(0.0, min(1.0, 0.3 + ratio * 0.35))
        sub_scores["volume_score"] = round(volume_score, 4)

        # 综合
        final = (
            sub_scores["limit_ratio"] * 0.25
            + sub_scores["breadth_ratio"] * 0.25
            + sub_scores["index_change"] * 0.25
            + sub_scores["volume_score"] * 0.25
        )

        return {
            "score": round(final, 4),
            "detail": {
                **sub_scores,
                "limit_up": limit_up,
                "limit_down": limit_down,
                "up_count": up_count,
                "down_count": down_count,
            },
        }

    # ================================================================
    #  因子4: 技术面 (15%)
    # ================================================================

    def calc_tech_score(self, index_kline: list = None) -> dict:
        """
        计算技术面因子

        均线偏离度 + 近5日动能 + 波动率
        """
        if not index_kline or len(index_kline) < 20:
            return {"score": 0.5, "detail": {"ma_deviation": 0, "momentum": 0, "volatility": 0, "available": False}}

        closes = [r["close"] for r in index_kline if "close" in r]
        if len(closes) < 20:
            return {"score": 0.5, "detail": {"available": False}}

        current = closes[-1]

        # 1. 均线偏离度 (vs 20日均线)
        ma20 = sum(closes[-20:]) / 20
        deviation = (current - ma20) / ma20 * 100  # 百分比
        # 映射: -10% → 0, 0% → 0.5, +10% → 1.0
        ma_score = max(0.0, min(1.0, 0.5 + deviation / 20))

        # 2. 近5日动能
        if len(closes) >= 6:
            momentum = (closes[-1] / closes[-6] - 1) * 100
        else:
            momentum = 0
        # 映射: -5% → 0, 0% → 0.5, +5% → 1.0
        momentum_score = max(0.0, min(1.0, 0.5 + momentum / 10))

        # 3. 波动率 (近10日收益率标准差)
        if len(closes) >= 11:
            returns = [(closes[i] / closes[i - 1] - 1) for i in range(-10, 0)]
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
    #  因子5: 情绪强度 (15%)
    # ================================================================

    def calc_emotion_strength_score(
        self,
        emo_strength: dict = None,
        limit_stats: dict = None,
    ) -> dict:
        """
        计算情绪强度因子

        涨停池规模 + 连板高度 + 题材集中度
        """
        # 涨停池规模
        limit_up = 0
        limit_score = 0.5
        if limit_stats:
            limit_up = limit_stats.get("limit_up", 0)
            for threshold, score in config.LIMIT_UP_THRESHOLDS:
                if limit_up >= threshold:
                    limit_score = score
                    break

        # 连板高度
        max_streak = 0
        streak_score = 0.5
        if limit_stats:
            max_streak = limit_stats.get("max_streak", 0)
            # 连板越高 → 投机情绪越强 → 分数越高
            streak_score = min(1.0, 0.3 + max_streak * 0.1)

        # 题材集中度（从情绪强度数据中提取）
        topic_score = 0.5
        top_tags = []
        if emo_strength and emo_strength.get("items"):
            # 统计题材标签频率
            tag_counts = {}
            for item in emo_strength["items"]:
                for tag in item.get("tags", []):
                    tag_counts[tag] = tag_counts.get(tag, 0) + 1

            if tag_counts:
                sorted_tags = sorted(tag_counts.items(), key=lambda x: -x[1])
                top_tags = sorted_tags[:5]
                # 头部题材占比越高 → 越集中
                total = sum(v for _, v in sorted_tags)
                top_share = sum(v for _, v in sorted_tags[:3]) / max(1, total)
                topic_score = min(1.0, 0.3 + top_share * 0.7)

        final = limit_score * 0.50 + streak_score * 0.25 + topic_score * 0.25

        return {
            "score": round(final, 4),
            "detail": {
                "limit_up": limit_up,
                "limit_score": round(limit_score, 4),
                "max_streak": max_streak,
                "streak_score": round(streak_score, 4),
                "topic_score": round(topic_score, 4),
                "top_tags": top_tags[:5],
            },
        }

    # ================================================================
    #  综合评分 + 操作建议
    # ================================================================

    def calc_composite(self, factors: dict) -> dict:
        """
        计算综合评分

        Args:
            factors: 五因子评分字典
                {"text_sentiment": {...}, "fund_flow": {...}, ...}

        Returns:
            综合结果字典
        """
        weighted_sum = 0
        total_weight = 0

        factor_scores = {}
        for key, weight in self.weights.items():
            factor = factors.get(key, {})
            score = factor.get("score", 0.5)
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
        score = composite_result["composite_score"]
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
        text_score = factors.get("text_sentiment", {}).get("score", 0.5)
        if text.get("available", True):
            if text_score > 0.75:
                tips.append(f"社区情绪偏乐观 (情感分: {text_score:.0%})，注意追高风险")
            elif text_score < 0.35:
                tips.append(f"社区情绪偏悲观 (情感分: {text_score:.0%})，关注逆向机会")
        else:
            tips.append("社区文本源暂不可用，社区情绪按中性处理")

        # 资金面
        fund = factors.get("fund_flow", {}).get("detail", {})
        north = fund.get("north_inflow_billion", 0)
        if north > 20:
            tips.append(f"北向资金今日净流入 {north:.1f} 亿，外资看多")
        elif north < -20:
            tips.append(f"北向资金今日净流出 {abs(north):.1f} 亿，外资离场信号")

        # 市场面
        market = factors.get("market_breadth", {}).get("detail", {})
        lu = market.get("limit_up", 0)
        ld = market.get("limit_down", 0)
        if lu > 0 or ld > 0:
            tips.append(f"涨停 {lu} 只 / 跌停 {ld} 只，{'赚钱效应强' if lu > ld * 3 else '市场分化'}")

        up = market.get("up_count", 0)
        down = market.get("down_count", 0)
        if up + down > 0:
            ratio = up / (up + down)
            tips.append(f"上涨 {up} 家 / 下跌 {down} 家 (涨跌比 {ratio:.0%})")

        avg_chg = market.get("avg_change_pct", 0)
        if abs(avg_chg) > 0.5:
            tips.append(f"主要指数平均{'上涨' if avg_chg > 0 else '下跌'} {abs(avg_chg):.2f}%")

        # 技术面
        tech = factors.get("technical", {}).get("detail", {})
        if tech.get("available"):
            dev = tech.get("ma_deviation_pct", 0)
            if abs(dev) > 3:
                tips.append(
                    f"沪深300{'高于' if dev > 0 else '低于'}20日均线 {abs(dev):.1f}%"
                    f"，{'注意超买风险' if dev > 5 else '存在超卖机会' if dev < -5 else ''}"
                )

        # 情绪强度
        emo = factors.get("emotion_strength", {}).get("detail", {})
        streak = emo.get("max_streak", 0)
        if streak >= 3:
            tips.append(f"最高连板 {streak} 板，投机情绪{'较强' if streak >= 5 else '活跃'}")

        tags = emo.get("top_tags", [])
        if tags:
            top3 = "、".join(t[0] for t in tags[:3])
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

        # 1. 社区情绪（东方财富股吧 + 基金吧 + 快讯）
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

        # 2. 资金面
        f2 = self.calc_fund_score(
            north_fund=market_data.get("north_fund"),
            org_consensus=market_data.get("org_consensus"),
        )
        logger.info(f"  资金面: {f2['score']:.2%}")

        # 3. 市场面
        f3 = self.calc_market_score(
            limit_stats=market_data.get("limit_stats"),
            north_fund=market_data.get("north_fund"),
            realtime_quotes=market_data.get("realtime_quotes"),
            index_kline=market_data.get("index_kline"),
        )
        logger.info(f"  市场面: {f3['score']:.2%}")

        # 4. 技术面
        f4 = self.calc_tech_score(market_data.get("index_kline"))
        logger.info(f"  技术面: {f4['score']:.2%}")

        # 5. 情绪强度
        f5 = self.calc_emotion_strength_score(
            emo_strength=market_data.get("emo_strength"),
            limit_stats=market_data.get("limit_stats"),
        )
        logger.info(f"  情绪强度: {f5['score']:.2%}")

        factors = {
            "text_sentiment": f1,
            "fund_flow": f2,
            "market_breadth": f3,
            "technical": f4,
            "emotion_strength": f5,
        }

        # 综合评分
        composite = self.calc_composite(factors)
        logger.info(f"  综合评分: {composite['composite_score']:.2%}")

        # 生成操作建议
        advice = self.generate_advice(composite, market_data)
        logger.info(f"  操作建议: {advice['action']} ({advice['direction']})")

        return advice
