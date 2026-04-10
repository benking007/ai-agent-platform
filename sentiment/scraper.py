"""
雪球数据采集模块
从雪球(xueqiu.com)获取社区热帖、讨论、行情等数据。
当 API 不可用时（如 WAF 限制），自动降级使用模拟数据。
"""

import json
import logging
import random
import re
import time
from datetime import datetime, timedelta
from typing import Optional

import requests

from sentiment import config

logger = logging.getLogger(__name__)


class XueqiuScraper:
    """雪球数据采集器"""

    def __init__(self, cookie: str = None):
        """
        初始化采集器

        Args:
            cookie: 手动提供的雪球 Cookie 字符串。
                    优先级: 参数 > get_xueqiu_cookie()（先 data/xueqiu_cookie.txt，再环境变量）> 自动访问首页
        """
        self.session = requests.Session()
        self.session.headers.update(config.HEADERS)
        self._cookies_initialized = False

        # 使用手动提供的 Cookie
        manual_cookie = cookie or config.get_xueqiu_cookie()
        if manual_cookie:
            self._set_cookie_from_string(manual_cookie)

    def _set_cookie_from_string(self, cookie_str: str):
        """从 Cookie 字符串设置 Session Cookie"""
        logger.info("使用手动提供的 Cookie")
        self.session.headers["Cookie"] = cookie_str.strip()
        self._cookies_initialized = True

    def _init_cookies(self) -> bool:
        """访问雪球首页自动获取 cookie"""
        if self._cookies_initialized:
            return True

        try:
            logger.info("正在访问雪球首页获取 cookie...")
            resp = self.session.get(
                config.XUEQIU_BASE_URL,
                timeout=config.REQUEST_TIMEOUT,
            )
            resp.raise_for_status()

            cookies = self.session.cookies.get_dict()
            if cookies:
                logger.info(f"成功获取 cookie，包含 {len(cookies)} 个字段")
                self._cookies_initialized = True
                return True
            else:
                logger.warning("未获取到 cookie")
                return False

        except requests.RequestException as e:
            logger.error(f"获取 cookie 失败: {e}")
            return False

    def _delay(self):
        """请求间随机延迟"""
        delay = random.uniform(config.REQUEST_DELAY_MIN, config.REQUEST_DELAY_MAX)
        time.sleep(delay)

    def _clean_html(self, text: str) -> str:
        """清理文本中的 HTML 标签"""
        if not text:
            return ""
        text = re.sub(r"<[^>]+>", "", text)
        text = re.sub(r"\s+", " ", text).strip()
        text = text.replace("&amp;", "&")
        text = text.replace("&lt;", "<")
        text = text.replace("&gt;", ">")
        text = text.replace("&quot;", '"')
        text = text.replace("&#39;", "'")
        text = text.replace("&nbsp;", " ")
        return text

    def _parse_timestamp(self, ts) -> Optional[str]:
        """将毫秒时间戳转换为可读时间字符串"""
        if not ts:
            return None
        try:
            dt = datetime.fromtimestamp(ts / 1000)
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except (ValueError, OSError, TypeError):
            return None

    def _request_with_retry(self, url: str, params: dict = None) -> Optional[dict]:
        """带重试的请求方法"""
        for attempt in range(config.MAX_RETRIES):
            try:
                if attempt > 0:
                    self._delay()

                resp = self.session.get(
                    url,
                    params=params,
                    timeout=config.REQUEST_TIMEOUT,
                )

                if resp.status_code == 400:
                    logger.warning(
                        f"请求返回 400 (尝试 {attempt + 1}/{config.MAX_RETRIES})"
                    )
                    self._cookies_initialized = False
                    self._init_cookies()
                    continue

                resp.raise_for_status()

                # 检查是否返回了 HTML（WAF 拦截）
                content_type = resp.headers.get("Content-Type", "")
                if "text/html" in content_type and "renderData" in resp.text:
                    logger.warning("请求被 WAF 拦截，返回了 HTML 而非 JSON")
                    return None

                return resp.json()

            except requests.RequestException as e:
                logger.warning(
                    f"请求失败 (尝试 {attempt + 1}/{config.MAX_RETRIES}): {e}"
                )
            except json.JSONDecodeError as e:
                logger.warning(
                    f"JSON 解析失败 (尝试 {attempt + 1}/{config.MAX_RETRIES}): {e}"
                )

        logger.error(f"请求 {url} 在 {config.MAX_RETRIES} 次重试后仍然失败")
        return None

    def get_stock_quote(self, symbols: list[str] = None) -> Optional[dict]:
        """
        获取股票实时行情（此 API 通常不受 WAF 限制）

        Args:
            symbols: 股票代码列表，如 ["SH000001", "SZ399001"]

        Returns:
            行情数据字典
        """
        if symbols is None:
            symbols = ["SH000001", "SZ399001", "SZ399006"]

        if not self._init_cookies():
            logger.warning("Cookie 初始化失败")

        params = {"symbol": ",".join(symbols)}

        url = f"{config.XUEQIU_STOCK_API}/v5/stock/realtime/quotec.json"
        data = self._request_with_retry(url, params)

        if data and "data" in data:
            logger.info(f"成功获取 {len(data['data'])} 个标的行情数据")
            return data["data"]
        return None

    def get_hot_posts(self, category: int = 105, count: int = None) -> list[dict]:
        """
        获取热帖列表

        注意: 此 API 可能受到 WAF 限制，如果失败会返回空列表

        Args:
            category: 帖子类别
            count: 获取数量

        Returns:
            帖子列表
        """
        if count is None:
            count = config.DEFAULT_POST_COUNT

        if not self._init_cookies():
            logger.warning("Cookie 初始化失败，将尝试直接请求")

        params = {
            "since_id": -1,
            "max_id": -1,
            "count": count,
            "category": category,
        }

        logger.info(f"正在获取热帖 (category={category}, count={count})...")
        data = self._request_with_retry(config.HOT_POSTS_URL, params)

        if not data:
            return []

        posts = []
        raw_list = data.get("list", data.get("statuses", []))

        if not raw_list:
            if isinstance(data, list):
                raw_list = data
            else:
                logger.warning("未找到帖子列表")
                return []

        for item in raw_list:
            # 热帖 API 的 data 字段是 JSON 字符串，需要解析
            parsed_item = self._unwrap_hot_post(item)
            post = self._parse_post(parsed_item)
            if post:
                posts.append(post)

        logger.info(f"成功获取 {len(posts)} 条热帖")
        return posts

    def _unwrap_hot_post(self, item: dict) -> dict:
        """
        解包热帖 API 返回的嵌套结构。
        热帖 API 的每条数据中 'data' 字段是一个 JSON 字符串，
        包含帖子的实际内容、用户信息等。
        """
        if not isinstance(item, dict):
            return item

        # 如果有 'data' 字段且是字符串，解析它
        data_str = item.get("data")
        if isinstance(data_str, str):
            try:
                inner = json.loads(data_str)
                if isinstance(inner, dict):
                    return inner
            except (json.JSONDecodeError, TypeError):
                pass

        # 如果有 'original_status' 字段，也尝试使用
        orig = item.get("original_status")
        if isinstance(orig, dict) and orig.get("text"):
            return orig

        return item

    def _parse_post(self, item: dict) -> Optional[dict]:
        """解析单条帖子数据"""
        if not isinstance(item, dict):
            return None

        # 优先用 description（摘要），其次 text（全文可能含HTML），最后 title
        text = ""
        for field in ["description", "text", "title", "content"]:
            val = item.get(field, "")
            if val:
                cleaned = self._clean_html(str(val))
                if len(cleaned) > len(text):
                    text = cleaned

        if not text or len(text) < 5:
            return None

        # 截断过长文本（保留前 500 字符用于分析）
        if len(text) > 500:
            text = text[:500]

        user_info = item.get("user", {}) or {}
        user_name = user_info.get(
            "screen_name", user_info.get("name", "匿名用户")
        )

        created_at = item.get("created_at")
        if isinstance(created_at, (int, float)):
            created_at_str = self._parse_timestamp(created_at)
        elif isinstance(created_at, str):
            created_at_str = created_at
        else:
            created_at_str = None

        post = {
            "id": item.get("id", ""),
            "text": text,
            "user": user_name,
            "created_at": created_at_str,
            "created_at_ts": created_at
            if isinstance(created_at, (int, float))
            else None,
            "like_count": item.get("like_count", item.get("fav_count", 0)) or 0,
            "reply_count": item.get(
                "reply_count", item.get("comments_count", 0)
            )
            or 0,
            "retweet_count": item.get(
                "retweet_count", item.get("share_count", 0)
            )
            or 0,
            "source": item.get("source", ""),
        }

        return post

    def fetch_all(self, count: int = None) -> dict:
        """
        获取所有可用数据

        Returns:
            包含 posts 和 market_data 的字典
        """
        if count is None:
            count = config.DEFAULT_POST_COUNT

        result = {
            "posts": [],
            "market_data": None,
            "is_mock": False,
        }

        # 1. 获取行情数据（通常可用）
        market_data = self.get_stock_quote()
        if market_data:
            result["market_data"] = market_data

        # 2. 尝试获取真实帖子
        for category in config.POST_CATEGORIES:
            posts = self.get_hot_posts(category=category, count=count)
            result["posts"].extend(posts)
            if posts:
                self._delay()

        # 3. 如果获取失败，使用模拟数据
        if not result["posts"]:
            logger.warning("无法获取真实帖子数据，使用模拟数据")
            result["posts"] = generate_mock_data()
            result["is_mock"] = True

        return result


def generate_mock_data() -> list[dict]:
    """
    生成模拟数据，当无法从雪球获取真实数据时使用

    Returns:
        模拟帖子列表
    """
    logger.info("生成模拟数据...")

    mock_posts = [
        # === 正面情绪帖子（约 50-60%）===
        {
            "text": "今天大盘强势上攻，沪指站上3400点，量能持续放大，牛市格局逐步确立！看好后市继续上涨！",
            "user": "投资老手",
        },
        {
            "text": "半导体板块集体涨停，国产替代逻辑持续强化，科技股迎来历史性机遇，国产芯片崛起不可阻挡",
            "user": "科技研究员",
        },
        {
            "text": "港股互联网板块大涨，腾讯阿里领涨，外资持续流入，市场信心回归，恒指站稳两万点",
            "user": "港股投资人",
        },
        {
            "text": "新能源赛道重新走强，锂电池、光伏全线爆发，碳中和政策持续利好，绿色经济未来可期",
            "user": "新能源分析师",
        },
        {
            "text": "北向资金今天净流入超80亿，外资持续看好A股市场，底部已经确认无疑",
            "user": "资金面观察",
        },
        {
            "text": "消费板块复苏趋势明显，白酒、食品饮料集体上涨，内需恢复力度超预期",
            "user": "消费行业研究",
        },
        {
            "text": "今天的行情让人振奋，多个行业ETF创出新高，赚钱效应十分明显",
            "user": "ETF达人",
        },
        {
            "text": "政策利好不断释放，降准降息预期增强，宽松的流动性环境有力支撑股市",
            "user": "政策分析师",
        },
        {
            "text": "人工智能概念股持续活跃，算力需求大爆发，DeepSeek带动国产AI产业链全面提升",
            "user": "AI研究员",
        },
        {
            "text": "医药板块估值已到历史底部区域，创新药政策支持力度加大，现在正是布局良机",
            "user": "医药投资",
        },
        {
            "text": "军工板块强势拉升，订单增长确定性高，看好下半年的行情表现",
            "user": "军工研究",
        },
        {
            "text": "银行股集体上涨，高股息率优势明显，是稳健投资者的首选方向",
            "user": "价值投资者",
        },
        {
            "text": "今天满仓科技股，收益超过5%，这波行情太棒了！感觉到了赚钱的味道",
            "user": "短线高手",
        },
        {
            "text": "市场成交量突破万亿大关，交投活跃度大幅提升，后市行情值得期待",
            "user": "量能分析",
        },
        {
            "text": "两市飘红个股超3000只，赚钱效应持续扩散，可以适当加仓博取收益",
            "user": "技术分析师",
        },
        {
            "text": "低空经济概念爆发，eVTOL万亿市场正在开启，相关产业链值得深度挖掘",
            "user": "前沿科技",
        },
        {
            "text": "今天账户又创新高了，持股不动就是最好的策略，长期主义胜利",
            "user": "长线投资人",
        },
        {
            "text": "中字头央企全面改革，估值重塑逻辑通顺，国企改革红利释放中",
            "user": "国企分析",
        },
        {
            "text": "机器人概念持续走强，人形机器人量产在即，产业链爆发前夜！",
            "user": "机器人粉丝",
        },
        {
            "text": "外围市场也在上涨，全球股市共振向上，做多信心大大增强",
            "user": "全球视野",
        },
        {
            "text": "跨境电商板块大涨，出海逻辑被市场认可，中国品牌全球化加速",
            "user": "出海研究员",
        },
        {
            "text": "数据要素板块继续走高，数字经济大趋势不可逆，看好长期发展",
            "user": "数字经济",
        },
        {
            "text": "卫星互联网概念火爆，商业航天进入快车道，星链竞赛中国不会缺席",
            "user": "航天爱好者",
        },
        {
            "text": "固态电池技术突破，产业化进程加快，新能源汽车将迎来革命性升级",
            "user": "电池研究",
        },
        # === 中性情绪帖子（约 10-15%）===
        {
            "text": "今天大盘窄幅震荡，没有明确方向，建议观望为主，耐心等待信号",
            "user": "稳健交易者",
        },
        {
            "text": "市场分化明显，科技强而消费弱，需要精选个股，不宜盲目追高",
            "user": "行业分析",
        },
        {
            "text": "沪深两市成交额6800亿，较昨日基本持平，整体市场交投平淡",
            "user": "数据播报",
        },
        {
            "text": "央行今日进行1000亿MLF操作，利率维持不变，完全符合市场预期",
            "user": "宏观研究",
        },
        {
            "text": "美联储会议纪要显示官员对降息时机存在分歧，全球市场反应平淡",
            "user": "全球宏观",
        },
        {
            "text": "今天的盘面不上不下，持仓不动，等待方向明确再做操作",
            "user": "佛系投资",
        },
        {
            "text": "技术面来看，大盘在均线附近震荡整理，短期内可能继续维持盘整格局",
            "user": "技术派",
        },
        {
            "text": "下周解禁规模较大，需要密切关注资金面的压力变化",
            "user": "解禁监测",
        },
        # === 负面情绪帖子（约 25-35%）===
        {
            "text": "大盘又跌了，3200点保不住了，韭菜又被割了一茬，心态崩了",
            "user": "亏损散户",
        },
        {
            "text": "今天亏了2万多块钱，这行情太难做了，真的想清仓离场算了",
            "user": "绝望小李",
        },
        {
            "text": "市场毫无赚钱效应，满屏绿色，投资者信心已经完全崩溃",
            "user": "崩溃的基民",
        },
        {
            "text": "白酒板块又暴跌了，茅台跌破1300，消费股到底什么时候是个头啊",
            "user": "白酒套牢户",
        },
        {
            "text": "大盘缩量下跌，空头完全掌控了市场，短期内完全看不到任何希望",
            "user": "悲观派",
        },
        {
            "text": "北向资金今天又净流出50亿，外资在加速撤离A股市场，后市堪忧",
            "user": "资金流向",
        },
        {
            "text": "新股频繁破发，市场情绪已经跌到了冰点，打新都不赚钱了",
            "user": "IPO观察",
        },
        {
            "text": "地产股集体暴跌，多只个股跌停板，行业系统性风险仍在持续暴露",
            "user": "地产评论",
        },
        {
            "text": "今天的行情太惨了，两市跌停家数超过100只，恐慌情绪疯狂蔓延",
            "user": "市场温度计",
        },
        {
            "text": "基金净值又创了新低，被套了30%以上，真的已经不想再看了",
            "user": "基金亏损人",
        },
        {
            "text": "量化基金在疯狂砸盘，普通散户根本没法玩，市场太不公平了",
            "user": "散户维权",
        },
        {
            "text": "经济数据不及预期，制造业PMI跌破荣枯线，经济下行压力明显加大",
            "user": "宏观悲观",
        },
        {
            "text": "又是血亏的一天，回本已经遥遥无期了，心态快要完全崩溃了",
            "user": "绿色韭菜",
        },
        {
            "text": "妖股集体闪崩，追高的投资者全部被深套，投机风险实在太大了",
            "user": "闪崩受害者",
        },
    ]

    now = datetime.now()
    posts = []

    for i, mock in enumerate(mock_posts):
        # 生成随机时间偏移（最近 72 小时内，模拟多日数据）
        time_offset = random.randint(0, 72 * 3600)
        ts = int((now.timestamp() - time_offset) * 1000)

        post = {
            "id": f"mock_{i}",
            "text": mock["text"],
            "user": mock["user"],
            "created_at": datetime.fromtimestamp(ts / 1000).strftime(
                "%Y-%m-%d %H:%M:%S"
            ),
            "created_at_ts": ts,
            "like_count": random.randint(5, 800),
            "reply_count": random.randint(1, 150),
            "retweet_count": random.randint(0, 300),
            "source": "社区讨论",
        }
        posts.append(post)

    logger.info(f"生成了 {len(posts)} 条模拟帖子")
    return posts
