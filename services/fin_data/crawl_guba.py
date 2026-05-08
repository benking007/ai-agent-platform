#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
东方财富股吧 & 基金吧 采集器

数据源：
  1. 东方财富股吧（个股讨论）https://guba.eastmoney.com/
  2. 东方财富基金吧（基金讨论）https://guba.eastmoney.com/jj.html

用法:
    python3 crawl_guba.py                          # 默认运行（采集热门股票+基金）
    python3 crawl_guba.py --stocks SH600519,SZ300750  # 指定股票
    python3 crawl_guba.py --fund-only               # 只采基金吧
    python3 crawl_guba.py --stock-only              # 只采股吧

采集策略：
  - 股吧：用AKShare获取雪球热门股票排行，抓取前N只股票的股吧最新帖子
  - 基金吧：直接从jj.html获取全市场基金最新讨论
"""

import argparse
import json
import logging
import os
import re
import sys
import time
from datetime import datetime
from typing import Optional

import requests

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("crawl_guba")

# ========== 配置 ==========

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://guba.eastmoney.com/",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

GUBA_BASE = "https://guba.eastmoney.com"

# 默认采集的指数吧（大盘指数讨论，反映整体市场情绪）
DEFAULT_HOT_STOCKS = [
    "zssh000001",  # 上证指数吧
    "zssz399001",  # 深圳指数吧
    "zssz399006",  # 创业板指数吧
    "zsgjhsi",     # 恒生指数吧
]

MAX_STOCKS = 10         # 采集的热门股票数
POSTS_PER_STOCK = 30    # 每只股票取的帖子数
REQUEST_DELAY = 0.5     # 请求间隔
REQUEST_TIMEOUT = 15


# ========== 股吧采集 ==========

class GubaScraper:
    """东方财富股吧采集器"""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    def _get(self, url: str, params: dict = None) -> Optional[str]:
        """带重试的GET请求"""
        for attempt in range(3):
            try:
                r = self.session.get(url, params=params, timeout=REQUEST_TIMEOUT)
                if r.status_code == 200:
                    # 检查是否被重定向到错误页
                    if "error" in r.url:
                        logger.warning(f"请求被重定向到错误页: {url}")
                        return None
                    return r.text
                else:
                    logger.warning(f"请求失败 {r.status_code}: {url}")
            except requests.RequestException as e:
                logger.warning(f"请求异常 (尝试 {attempt+1}): {e}")
            time.sleep(REQUEST_DELAY)
        return None

    def get_hot_stocks(self, use_akshare: bool = False) -> list[str]:
        """
        获取股票/指数代码列表

        Args:
            use_akshare: 是否用AKShare获取个股排行（默认False，使用大盘指数吧）
        """
        if use_akshare:
            try:
                import akshare as ak
                df = ak.stock_hot_tweet_xq(symbol="本周新增")
                if df is not None and len(df) > 0:
                    symbols = []
                    for _, row in df.head(MAX_STOCKS).iterrows():
                        code = row.get("股票代码", "")
                        if code.startswith("SH") or code.startswith("SZ"):
                            symbols.append(code.lower())
                        elif code.isdigit():
                            prefix = "sh" if code.startswith(("6", "9")) else "sz"
                            symbols.append(f"{prefix}{code}")
                    if symbols:
                        logger.info(f"从AKShare获取热门股票: {len(symbols)}只")
                        return symbols
            except Exception as e:
                logger.warning(f"AKShare获取失败: {e}")

        logger.info(f"使用大盘指数吧列表: {len(DEFAULT_HOT_STOCKS)}只")
        return DEFAULT_HOT_STOCKS

    def parse_stock_posts(self, html: str) -> list[dict]:
        """解析个股股吧页面，提取帖子列表"""
        if not html:
            return []

        posts = []
        # 帖子行：<tr class="listitem"> ... </tr>
        pattern = (
            r'<tr class="listitem">'
            r'.*?<div class="read">(\d+)</div>'
            r'.*?<div class="reply">(\d+)</div>'
            r'.*?data-postid="(\d+)".*?href="[^"]*[^>]*>(.*?)</a>'
            r'.*?<div class="author"><a[^>]*>(.*?)</a>'
            r'.*?<div class="update">(.*?)</div>'
            r'.*?</tr>'
        )
        matches = re.findall(pattern, html, re.DOTALL)

        for read_count, reply_count, post_id, title, author, update_time in matches:
            posts.append({
                "post_id": int(post_id),
                "title": self._clean_text(title),
                "author": self._clean_text(author),
                "read_count": int(read_count),
                "reply_count": int(reply_count),
                "update_time": update_time.strip(),
                "source": "guba_stock",
            })

        return posts

    def fetch_stock_posts(self, stock_code: str, count: int = None) -> list[dict]:
        """获取单只股票的股吧帖子"""
        if count is None:
            count = POSTS_PER_STOCK

        all_posts = []
        page = 1
        max_pages = 3  # 最多翻3页

        while len(all_posts) < count and page <= max_pages:
            url = f"{GUBA_BASE}/list,{stock_code}_{page}.html"
            logger.debug(f"正在采集 {stock_code} 第{page}页...")
            html = self._get(url)
            if not html:
                break

            posts = self.parse_stock_posts(html)
            if not posts:
                break

            all_posts.extend(posts)
            page += 1
            time.sleep(REQUEST_DELAY)

        # 截取需要的数量
        result = all_posts[:count]
        logger.info(f"股票 {stock_code}: 获取 {len(result)} 条帖子 (共{len(all_posts)}条)")
        return result

    def fetch_post_content(self, stock_code: str, news_id: int) -> Optional[dict]:
        """获取单条帖子的详细内容（正文）"""
        url = f"{GUBA_BASE}/news,{stock_code},{news_id}.html"
        html = self._get(url)
        if not html:
            return None

        # 提取 post_article JSON
        match = re.search(r"var post_article\s*=\s*(\{.*?\});", html, re.DOTALL)
        if not match:
            logger.warning(f"帖子 {news_id} 未找到 post_article")
            return None

        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            return None

        # 提取正文内容
        content = data.get("post_content", "")
        if content:
            content = re.sub(r"<[^>]+>", "", content)  # 去HTML标签
            content = content.replace("&nbsp;", " ").replace("&lt;", "<").replace("&gt;", ">")
            content = re.sub(r"\s+", " ", content).strip()
        else:
            # 试试 newstext class
            content_match = re.search(r'class="newstext">(.*?)</div>', html, re.DOTALL)
            if content_match:
                content = re.sub(r"<[^>]+>", "", content_match.group(1))
                content = re.sub(r"\s+", " ", content).strip()

        # 只保留有意义的内容（正文>=10字）
        if len(content) < 10:
            return None

        return {
            "post_id": data.get("post_id", news_id),
            "title": data.get("post_title", ""),
            "content": content[:2000],  # 截断到2000字
            "author": data.get("post_user", {}).get("user_nickname", ""),
            "pub_time": data.get("post_pub_time", ""),
            "click_count": data.get("post_click_count", 0),
            "reply_count": data.get("post_reply_count", 0),
        }

    def _clean_text(self, text: str) -> str:
        """清理文本中的多余空白"""
        return re.sub(r"\s+", " ", text).strip()


# ========== 基金吧采集 ==========

class FundGubaScraper:
    """东方财富基金吧采集器"""

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update(HEADERS)

    def _get(self, url: str) -> Optional[str]:
        for attempt in range(3):
            try:
                r = self.session.get(url, timeout=REQUEST_TIMEOUT)
                if r.status_code == 200:
                    return r.text
            except requests.RequestException as e:
                logger.warning(f"请求异常 (尝试 {attempt+1}): {e}")
            time.sleep(REQUEST_DELAY)
        return None

    def fetch_latest_posts(self, count: int = 50) -> list[dict]:
        """
        从基金吧首页获取最新帖子

        基金吧首页 jj.html 是服务端渲染的，帖子列表包含在 HTML 中。
        """
        url = f"{GUBA_BASE}/jj.html"
        html = self._get(url)
        if not html:
            logger.warning("基金吧首页获取失败")
            return []

        # 直接使用精简提取（原HTML的结构复杂，用简单正则更快）
        posts = self._extract_from_text(html)

        logger.info(f"基金吧: 获取 {len(posts)} 条帖子")
        return posts[:count]

    def _extract_from_text(self, html: str) -> list[dict]:
        """从原始HTML文本中提取基金帖子"""
        posts = []
        seen = set()

        # 用正则一次提取所有基金帖子
        # 匹配模式: /list,ofXXX.html ... /news,ofXXX,postid.html title="标题"
        for m in re.finditer(
            r'/list,(of\d+)\.html"[^>]*>([^<]+)</a>\].*?'
            r'/news,(of\d+),(\d+)\.html"[^>]*title="([^"]*)"',
            html
        ):
            fund_code = m.group(1)
            fund_name = m.group(2).rstrip("吧")
            news_code = m.group(3)
            post_id = m.group(4)
            title = m.group(5)

            if post_id in seen:
                continue
            seen.add(post_id)

            posts.append({
                "fund_code": fund_code,
                "fund_name": self._dehtml(fund_name),
                "post_id": int(post_id),
                "news_code": news_code,
                "title": self._dehtml(title),
                "source": "guba_fund",
            })

        return posts

    def _dehtml(self, text: str) -> str:
        """清理HTML编码"""
        import html
        text = html.unescape(text)
        return re.sub(r"\s+", " ", text).strip()


# ========== 统一采集入口 ==========

def run_guba_crawl(
    stock_only: bool = False,
    fund_only: bool = False,
    custom_stocks: list[str] = None,
    with_content: bool = False,
) -> dict:
    """
    执行完整的股吧/基金吧采集

    Args:
        stock_only: 只采集股吧
        fund_only: 只采集基金吧
        custom_stocks: 自定义股票代码列表
        with_content: 是否获取帖子正文内容

    Returns:
        {"posts": [...], "stats": {...}}
    """
    start_time = time.time()
    logger.info("=" * 50)
    logger.info("开始采集东方财富社区数据...")

    all_posts = []
    stats = {"guba_stock": 0, "guba_fund": 0, "stocks_scraped": 0, "errors": 0}

    # ====== 1. 股吧采集 ======
    if not fund_only:
        guba = GubaScraper()

        # 获取股票列表
        if custom_stocks:
            stock_list = custom_stocks
        else:
            stock_list = guba.get_hot_stocks()

        logger.info(f"准备采集 {len(stock_list)} 个指数/股票的股吧帖子")

        for stock_code in stock_list:
            try:
                posts = guba.fetch_stock_posts(stock_code)
                if posts:
                    # 可选择获取正文
                    if with_content:
                        for post in posts[:5]:  # 每只股票只取前5条正文
                            try:
                                content_data = guba.fetch_post_content(
                                    stock_code.replace("sh", "").replace("sz", ""),
                                    post["news_id"],
                                )
                                if content_data:
                                    post["content"] = content_data.get("content", "")
                                    post["pub_time"] = content_data.get("pub_time", "")
                                time.sleep(REQUEST_DELAY)
                            except Exception as e:
                                logger.warning(f"获取正文失败: {e}")

                    # 标记股票代码
                    for p in posts:
                        p["stock_code"] = stock_code
                    all_posts.extend(posts)
                    stats["guba_stock"] += len(posts)
                    stats["stocks_scraped"] += 1
            except Exception as e:
                logger.warning(f"采集股票 {stock_code} 失败: {e}")
                stats["errors"] += 1

            time.sleep(REQUEST_DELAY * 2)

    # ====== 2. 基金吧采集 ======
    if not stock_only:
        try:
            fund = FundGubaScraper()
            fund_posts = fund.fetch_latest_posts(count=50)
            all_posts.extend(fund_posts)
            stats["guba_fund"] = len(fund_posts)
        except Exception as e:
            logger.warning(f"基金吧采集失败: {e}")
            stats["errors"] += 1

    elapsed = round(time.time() - start_time, 1)
    logger.info(
        f"采集完成 ({elapsed}s): "
        f"股吧 {stats['guba_stock']}条/{stats['stocks_scraped']}只股票, "
        f"基金吧 {stats['guba_fund']}条"
    )

    return {
        "posts": all_posts,
        "stats": {**stats, "elapsed_seconds": elapsed, "total": len(all_posts)},
        "crawled_at": datetime.now().isoformat(),
    }


# ========== 集成到情绪分析 ==========

def analyze_guba_sentiment(posts: list[dict]) -> dict:
    """
    对采集到的帖子进行情感分析

    Args:
        posts: 帖子列表

    Returns:
        情感分析结果
    """
    from sentiment.analyzer import SentimentAnalyzer

    analyzer = SentimentAnalyzer()

    # 提取所有文本（优先用标题，有正文则用正文）
    texts = []
    for post in posts:
        text = post.get("content") or post.get("title", "")
        if len(text) >= 5:
            texts.append(text)

    if not texts:
        return {
            "avg_score": 0.5,
            "distribution": {"positive": 0, "neutral": 100, "negative": 0},
            "count": 0,
        }

    # 批量分析
    results = []
    for text in texts:
        result = analyzer.analyze_text(text)
        results.append(result)

    # 计算分布
    scores = [r["adjusted_score"] for r in results]
    labels = [r["label"] for r in results]
    total = len(labels)

    pos_count = labels.count("正面")
    neu_count = labels.count("中性")
    neg_count = labels.count("负面")

    return {
        "avg_score": round(sum(scores) / total, 4) if total else 0.5,
        "distribution": {
            "positive": round(pos_count / total * 100, 1) if total else 0,
            "neutral": round(neu_count / total * 100, 1) if total else 100,
            "negative": round(neg_count / total * 100, 1) if total else 0,
        },
        "count": total,
        "positive_count": pos_count,
        "neutral_count": neu_count,
        "negative_count": neg_count,
    }


# ========== 主入口 ==========

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="东方财富股吧/基金吧采集器")
    parser.add_argument("--stocks", type=str, help="指定股票代码，逗号分隔", default=None)
    parser.add_argument("--stock-only", action="store_true", help="只采股吧")
    parser.add_argument("--fund-only", action="store_true", help="只采基金吧")
    parser.add_argument("--with-content", action="store_true", help="获取帖子正文")
    parser.add_argument("--analyze", action="store_true", help="对结果进行情感分析")
    args = parser.parse_args()

    custom = args.stocks.split(",") if args.stocks else None

    result = run_guba_crawl(
        stock_only=args.stock_only,
        fund_only=args.fund_only,
        custom_stocks=custom,
        with_content=args.with_content,
    )

    print(f"\n✅ 采集完成: 共 {result['stats']['total']} 条帖子")
    print(f"   股吧: {result['stats']['guba_stock']} 条")
    print(f"   基金吧: {result['stats']['guba_fund']} 条")
    print(f"   耗时: {result['stats']['elapsed_seconds']}s")

    if args.analyze:
        sentiment = analyze_guba_sentiment(result["posts"])
        print(f"\n📊 情感分析结果:")
        print(f"   平均分: {sentiment['avg_score']:.4f}")
        print(f"   正面: {sentiment['distribution']['positive']}%")
        print(f"   中性: {sentiment['distribution']['neutral']}%")
        print(f"   负面: {sentiment['distribution']['negative']}%")

    # 打印前5条帖子
    if result["posts"]:
        print(f"\n📋 前5条帖子:")
        for i, post in enumerate(result["posts"][:5]):
            source = "基金吧" if post.get("source") == "guba_fund" else "股吧"
            title = post.get("title", "")[:60]
            author = post.get("author", "")
            print(f"  [{i+1}] [{source}] {title} - {author}")
