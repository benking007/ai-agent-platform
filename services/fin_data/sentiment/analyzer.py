"""
情感分析模块
使用 SnowNLP 和 jieba 对中文金融文本进行情感分析和关键词提取
"""

import logging
import re
from collections import Counter
from datetime import datetime
from typing import Optional

import jieba
import jieba.analyse
from snownlp import SnowNLP

from sentiment import config

logger = logging.getLogger(__name__)

# 抑制 jieba 的调试输出
jieba.setLogLevel(logging.WARNING)


class SentimentAnalyzer:
    """情感分析器"""

    def __init__(self):
        self.positive_threshold = config.POSITIVE_THRESHOLD
        self.negative_threshold = config.NEGATIVE_THRESHOLD
        self.stop_words = config.STOP_WORDS
        self.sentiment_levels = config.SENTIMENT_LEVELS

        # 金融领域增强词典
        self._finance_positive = {
            "涨停", "暴涨", "大涨", "上涨", "上攻", "突破", "新高",
            "利好", "牛市", "看多", "做多", "加仓", "抄底", "回升",
            "反弹", "复苏", "盈利", "赚钱", "收益", "丰收", "红包",
            "强势", "爆发", "飙升", "拉升", "领涨", "涨幅", "翻倍",
            "放量", "资金流入", "净流入", "看好", "乐观", "信心",
            "崛起", "机遇", "布局", "增长", "创新", "突破", "爆发",
        }
        self._finance_negative = {
            "跌停", "暴跌", "大跌", "下跌", "下挫", "崩盘", "新低",
            "利空", "熊市", "看空", "做空", "割肉", "清仓", "套牢",
            "亏损", "亏了", "血亏", "赔钱", "套住", "被套", "踩雷",
            "弱势", "跳水", "闪崩", "砸盘", "领跌", "跌幅", "腰斩",
            "缩量", "资金流出", "净流出", "担忧", "悲观", "恐慌",
            "韭菜", "崩溃", "绝望", "堪忧", "不及预期", "风险",
        }

    def analyze_text(self, text: str) -> dict:
        """
        分析单条文本的情感

        Args:
            text: 输入文本

        Returns:
            {"score": float, "label": str, "adjusted_score": float}
        """
        if not text or len(text.strip()) < 2:
            return {"score": 0.5, "label": "中性", "adjusted_score": 0.5}

        # 清理文本
        clean_text = self._preprocess(text)

        # SnowNLP 基础情感得分
        try:
            s = SnowNLP(clean_text)
            base_score = s.sentiments
        except Exception:
            base_score = 0.5

        # 金融领域关键词调整
        adjusted_score = self._adjust_score_with_finance_dict(
            clean_text, base_score
        )

        # 判定标签
        if adjusted_score > self.positive_threshold:
            label = "正面"
        elif adjusted_score < self.negative_threshold:
            label = "负面"
        else:
            label = "中性"

        return {
            "score": round(base_score, 4),
            "adjusted_score": round(adjusted_score, 4),
            "label": label,
        }

    def _preprocess(self, text: str) -> str:
        """文本预处理"""
        # 移除URL
        text = re.sub(r"https?://\S+", "", text)
        # 移除特殊字符，保留中文和基本标点
        text = re.sub(r"[^\u4e00-\u9fa5a-zA-Z0-9，。！？、；：""''（）%+\u002D]", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text

    def _adjust_score_with_finance_dict(
        self, text: str, base_score: float
    ) -> float:
        """使用金融词典调整情感分数"""
        words = set(jieba.cut(text))

        pos_count = len(words & self._finance_positive)
        neg_count = len(words & self._finance_negative)

        # 基于金融关键词的调整量
        if pos_count + neg_count == 0:
            return base_score

        # 调整强度
        adjustment = (pos_count - neg_count) * 0.08
        adjusted = base_score + adjustment

        # 限制在 [0, 1] 范围内
        return max(0.0, min(1.0, adjusted))

    def analyze_batch(self, posts: list[dict]) -> list[dict]:
        """
        批量分析帖子情感

        Args:
            posts: 帖子列表，每条包含 "text" 字段

        Returns:
            情感分析结果列表（与 posts 一一对应）
        """
        results = []
        for post in posts:
            text = post.get("text", "")
            result = self.analyze_text(text)
            result["post"] = post
            results.append(result)

        logger.info(f"完成 {len(results)} 条文本的情感分析")
        return results

    def get_sentiment_distribution(self, results: list[dict]) -> dict:
        """
        计算情感分布

        Args:
            results: analyze_batch 的返回结果

        Returns:
            {"positive": float, "neutral": float, "negative": float,
             "positive_count": int, "neutral_count": int, "negative_count": int,
             "total": int, "avg_score": float}
        """
        if not results:
            return {
                "positive": 0,
                "neutral": 100,
                "negative": 0,
                "positive_count": 0,
                "neutral_count": 0,
                "negative_count": 0,
                "total": 0,
                "avg_score": 0.5,
            }

        total = len(results)
        labels = [r["label"] for r in results]
        scores = [r["adjusted_score"] for r in results]

        pos_count = labels.count("正面")
        neu_count = labels.count("中性")
        neg_count = labels.count("负面")

        return {
            "positive": round(pos_count / total * 100, 1),
            "neutral": round(neu_count / total * 100, 1),
            "negative": round(neg_count / total * 100, 1),
            "positive_count": pos_count,
            "neutral_count": neu_count,
            "negative_count": neg_count,
            "total": total,
            "avg_score": round(sum(scores) / total, 4),
        }

    def extract_keywords(
        self, texts: list[str], top_n: int = None
    ) -> list[dict]:
        """
        提取关键词和词频

        Args:
            texts: 文本列表
            top_n: 返回前 N 个关键词

        Returns:
            [{"rank": int, "word": str, "count": int, "tfidf": float}, ...]
        """
        if top_n is None:
            top_n = config.TOP_KEYWORDS_COUNT

        # 合并所有文本进行分词
        all_words = []
        for text in texts:
            clean = self._preprocess(text)
            words = jieba.cut(clean)
            for w in words:
                w = w.strip()
                if (
                    len(w) >= 2
                    and w not in self.stop_words
                    and not w.isdigit()
                    and not re.match(r"^[a-zA-Z]{1,2}$", w)
                ):
                    all_words.append(w)

        # 词频统计
        word_counts = Counter(all_words)

        # TF-IDF 提取（用于排序参考）
        combined_text = " ".join(texts)
        tfidf_words = jieba.analyse.extract_tags(
            combined_text, topK=top_n * 2, withWeight=True
        )
        tfidf_dict = {w: s for w, s in tfidf_words}

        # 合并词频和 TF-IDF
        keywords = []
        for word, count in word_counts.most_common(top_n * 2):
            if len(keywords) >= top_n:
                break
            tfidf_score = tfidf_dict.get(word, 0)
            keywords.append(
                {
                    "rank": len(keywords) + 1,
                    "word": word,
                    "count": count,
                    "tfidf": round(tfidf_score, 4),
                }
            )

        return keywords

    def get_sentiment_trend(self, results: list[dict]) -> list[dict]:
        """
        按时间段聚合情感趋势

        Args:
            results: analyze_batch 返回的结果（含 post.created_at）

        Returns:
            按时间段排序的趋势数据列表
        """
        # 按日期分组
        date_groups = {}

        for r in results:
            post = r.get("post", {})
            created_at = post.get("created_at", "")

            if not created_at:
                continue

            # 提取日期部分
            try:
                date_key = created_at[:10]  # YYYY-MM-DD
                datetime.strptime(date_key, "%Y-%m-%d")  # 验证格式
            except (ValueError, IndexError):
                continue

            if date_key not in date_groups:
                date_groups[date_key] = []
            date_groups[date_key].append(r)

        # 按日期排序并计算各天的情感分布
        trend = []
        for date_key in sorted(date_groups.keys()):
            group = date_groups[date_key]
            labels = [r["label"] for r in group]
            scores = [r["adjusted_score"] for r in group]
            total = len(group)

            pos = labels.count("正面")
            neu = labels.count("中性")
            neg = labels.count("负面")

            trend.append(
                {
                    "date": date_key,
                    "total": total,
                    "positive": pos,
                    "neutral": neu,
                    "negative": neg,
                    "positive_pct": round(pos / total * 100) if total else 0,
                    "neutral_pct": round(neu / total * 100) if total else 0,
                    "negative_pct": round(neg / total * 100) if total else 0,
                    "avg_score": round(sum(scores) / total, 2) if total else 0.5,
                }
            )

        return trend

    def get_sentiment_level(self, avg_score: float) -> dict:
        """
        根据平均情感分数判定情绪等级

        Args:
            avg_score: 平均情感分数 (0-1)

        Returns:
            {"name": str, "color": str, "position": float}
        """
        for level in self.sentiment_levels:
            if level["min"] <= avg_score < level["max"]:
                # 计算在等级条中的位置百分比
                position = avg_score * 100
                return {
                    "name": level["name"],
                    "color": level["color"],
                    "position": round(position, 1),
                    "score": round(avg_score, 4),
                }

        # 默认返回最后一个等级
        return {
            "name": self.sentiment_levels[-1]["name"],
            "color": self.sentiment_levels[-1]["color"],
            "position": round(avg_score * 100, 1),
            "score": round(avg_score, 4),
        }

    def find_typical_posts(
        self, results: list[dict], count: int = None
    ) -> dict:
        """
        找出典型的正面和负面帖子

        Args:
            results: analyze_batch 的结果
            count: 每类返回数量

        Returns:
            {"positive": [...], "negative": [...]}
        """
        if count is None:
            count = config.TYPICAL_CASES_COUNT

        # 按情感分数排序
        sorted_results = sorted(
            results, key=lambda x: x["adjusted_score"], reverse=True
        )

        # 取最正面的
        positive_posts = []
        for r in sorted_results:
            if len(positive_posts) >= count:
                break
            if r["label"] == "正面":
                positive_posts.append(
                    {
                        "text": r["post"]["text"],
                        "user": r["post"].get("user", "匿名"),
                        "score": r["adjusted_score"],
                        "created_at": r["post"].get("created_at", ""),
                        "like_count": r["post"].get("like_count", 0),
                    }
                )

        # 取最负面的
        negative_posts = []
        for r in reversed(sorted_results):
            if len(negative_posts) >= count:
                break
            if r["label"] == "负面":
                negative_posts.append(
                    {
                        "text": r["post"]["text"],
                        "user": r["post"].get("user", "匿名"),
                        "score": r["adjusted_score"],
                        "created_at": r["post"].get("created_at", ""),
                        "like_count": r["post"].get("like_count", 0),
                    }
                )

        return {
            "positive": positive_posts,
            "negative": negative_posts,
        }

    def find_key_events(self, results: list[dict], count: int = 5) -> list[dict]:
        """
        找出关键情绪事件（互动量高或情绪极端的帖子）

        Args:
            results: analyze_batch 的结果
            count: 返回数量

        Returns:
            关键事件列表
        """
        # 综合评分：情绪极端程度 + 互动热度
        scored = []
        for r in results:
            post = r["post"]
            # 情绪极端程度（距离0.5越远越极端）
            extremity = abs(r["adjusted_score"] - 0.5) * 2
            # 互动热度
            engagement = (
                post.get("like_count", 0)
                + post.get("reply_count", 0) * 2
                + post.get("retweet_count", 0) * 1.5
            )
            # 归一化互动热度
            combined_score = extremity * 0.6 + min(engagement / 500, 1) * 0.4

            scored.append(
                {
                    "text": post["text"][:100],
                    "user": post.get("user", "匿名"),
                    "score": r["adjusted_score"],
                    "label": r["label"],
                    "created_at": post.get("created_at", ""),
                    "engagement": int(engagement),
                    "combined_score": round(combined_score, 4),
                }
            )

        # 按综合分数排序
        scored.sort(key=lambda x: x["combined_score"], reverse=True)
        return scored[:count]

    def run_full_analysis(self, posts: list[dict]) -> dict:
        """
        执行完整的情感分析流程

        Args:
            posts: 帖子列表

        Returns:
            完整分析结果字典
        """
        logger.info(f"开始分析 {len(posts)} 条帖子...")

        # 1. 批量情感分析
        results = self.analyze_batch(posts)

        # 2. 情感分布
        distribution = self.get_sentiment_distribution(results)
        logger.info(
            f"情感分布 - 正面: {distribution['positive']}%, "
            f"中性: {distribution['neutral']}%, "
            f"负面: {distribution['negative']}%"
        )

        # 3. 关键词提取
        texts = [p["text"] for p in posts]
        keywords = self.extract_keywords(texts)
        logger.info(f"提取了 {len(keywords)} 个关键词")

        # 4. 情绪趋势
        trend = self.get_sentiment_trend(results)
        logger.info(f"生成了 {len(trend)} 个时间段的趋势数据")

        # 5. 情绪等级
        level = self.get_sentiment_level(distribution["avg_score"])
        logger.info(f"当前情绪等级: {level['name']} (分数: {level['score']})")

        # 6. 典型案例
        typical = self.find_typical_posts(results)
        logger.info(
            f"找到 {len(typical['positive'])} 条正面典型和 "
            f"{len(typical['negative'])} 条负面典型"
        )

        # 7. 关键事件
        key_events = self.find_key_events(results)

        return {
            "distribution": distribution,
            "keywords": keywords,
            "trend": trend,
            "level": level,
            "typical_posts": typical,
            "key_events": key_events,
            "results": results,
        }
