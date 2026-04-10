"""
雪球市场情绪追踪报告 - 配置文件
"""

import os

# ===== 雪球 API 配置 =====
XUEQIU_BASE_URL = "https://xueqiu.com"
XUEQIU_API_BASE = "https://xueqiu.com"
XUEQIU_STOCK_API = "https://stock.xueqiu.com"

# 热帖 API
HOT_POSTS_URL = f"{XUEQIU_API_BASE}/v4/statuses/public_timeline_by_category.json"

# 股票评论搜索 API
STOCK_COMMENTS_URL = f"{XUEQIU_API_BASE}/query/v1/symbol/search/status"

# 热门股票 API
HOT_STOCKS_URL = f"{XUEQIU_STOCK_API}/v5/stock/hot_stock/list.json"

# ===== Cookie 配置 =====
# 从浏览器获取的雪球 Cookie（设为 None 则自动从首页获取）
# 获取方式：浏览器打开 xueqiu.com → F12 → Network → 复制请求中的 Cookie
XUEQIU_COOKIE = os.environ.get("XUEQIU_COOKIE", None)

# ===== 请求配置 =====
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://xueqiu.com/",
    "Origin": "https://xueqiu.com",
    "X-Requested-With": "XMLHttpRequest",
}

# 请求延迟范围（秒）
REQUEST_DELAY_MIN = 1.0
REQUEST_DELAY_MAX = 3.0

# 请求超时（秒）
REQUEST_TIMEOUT = 15

# 最大重试次数
MAX_RETRIES = 3

# ===== 数据采集配置 =====
# 默认获取帖子数量
DEFAULT_POST_COUNT = 50

# 帖子类别（category 参数）
# 常见类别: 104=沪深, 105=话题, 111=基金, 102=港股, 101=美股
POST_CATEGORIES = [104, 105]

# ===== 情感分析配置 =====
# 情感分数阈值
POSITIVE_THRESHOLD = 0.6  # > 此值为正面
NEGATIVE_THRESHOLD = 0.4  # < 此值为负面

# 关键词提取数量
TOP_KEYWORDS_COUNT = 20

# 停用词（金融领域常见无意义词）
STOP_WORDS = {
    "的", "了", "是", "在", "我", "有", "和", "就", "不", "人",
    "都", "一", "一个", "上", "也", "很", "到", "说", "要", "去",
    "你", "会", "着", "没有", "看", "好", "自己", "这", "他", "她",
    "吗", "什么", "那", "个", "还是", "还", "能", "对", "把", "让",
    "吧", "被", "比", "从", "大", "但", "当", "得", "等", "跟",
    "给", "过", "还", "后", "或", "几", "将", "就是", "可以", "里",
    "两", "么", "每", "没", "哪", "那个", "呢", "请", "却", "如果",
    "所以", "它", "太", "为", "下", "想", "向", "又", "怎么", "这个",
    "只", "做", "而", "来", "多", "已经", "已", "啊", "及", "其",
    "最", "中", "与", "以", "更", "之", "不是", "因为", "所", "如",
    "其他", "关于", "通过", "一些", "然后", "这样", "那样", "可能",
    "应该", "需要", "觉得", "知道", "时候", "现在", "今天", "明天",
}

# 情绪等级定义
SENTIMENT_LEVELS = [
    {"name": "极度恐慌", "min": 0.0, "max": 0.15, "color": "#c0392b"},
    {"name": "恐慌", "min": 0.15, "max": 0.30, "color": "#e74c3c"},
    {"name": "偏空", "min": 0.30, "max": 0.45, "color": "#e67e22"},
    {"name": "中性", "min": 0.45, "max": 0.55, "color": "#f39c12"},
    {"name": "偏多", "min": 0.55, "max": 0.70, "color": "#27ae60"},
    {"name": "乐观", "min": 0.70, "max": 0.85, "color": "#2ecc71"},
    {"name": "极度乐观", "min": 0.85, "max": 1.0, "color": "#1abc9c"},
]

# ===== 报告配置 =====
# 模板目录
TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")

# 默认输出目录
DEFAULT_OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")

# 报告文件名前缀
REPORT_FILENAME_PREFIX = "sentiment_report"

# 典型案例展示数量
TYPICAL_CASES_COUNT = 5
