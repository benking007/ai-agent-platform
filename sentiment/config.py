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

# ===== 私有金融数据 API =====
FIN_API_BASE = os.environ.get("FIN_API_BASE", "http://fin.iclaw.host:8000")
FIN_API_TIMEOUT = 10

# ===== 多因子模型配置 =====
# 五因子权重（总和 = 1.0）
FACTOR_WEIGHTS = {
    "text_sentiment": 0.25,   # 文本情绪
    "fund_flow": 0.20,        # 资金面
    "market_breadth": 0.25,   # 市场面
    "technical": 0.15,        # 技术面
    "emotion_strength": 0.15, # 情绪强度
}

# 北向资金评分阈值（亿元 → 分数）
NORTH_FUND_THRESHOLDS = [
    (100, 0.95), (50, 0.80), (20, 0.70), (0, 0.60),
    (-20, 0.40), (-50, 0.20), (float("-inf"), 0.10),
]

# 涨停池规模评分阈值
LIMIT_UP_THRESHOLDS = [
    (80, 0.90), (50, 0.70), (30, 0.55), (15, 0.40), (0, 0.30),
]

# 操作建议定义（基于逆向投资逻辑）
TRADING_ADVICE = [
    {
        "level": "极度恐慌", "min": 0.0, "max": 0.15,
        "action": "重仓买入", "direction": "强烈做多",
        "signal_icon": "⭐", "signal_color": "#1abc9c",
        "risk": "中", "confidence": "高",
        "reasoning": "市场极度恐慌，投资者非理性抛售，资产价格严重偏离内在价值。历史经验表明，极端恐慌往往是市场底部区域。「别人恐惧时贪婪」——这是逆向投资的黄金时机。",
        "tips": ["大幅低估时分批重仓买入优质标的", "关注基本面优秀但被错杀的个股", "设置明确的仓位上限，控制单一持仓风险"],
    },
    {
        "level": "恐慌", "min": 0.15, "max": 0.30,
        "action": "分批买入", "direction": "做多",
        "signal_icon": "🟢", "signal_color": "#27ae60",
        "risk": "中低", "confidence": "较高",
        "reasoning": "市场情绪悲观过度，多数参与者恐慌性卖出。从价值投资角度看，这是左侧建仓的好时机，但需控制买入节奏。",
        "tips": ["分3-5批逐步建仓，不要一次性满仓", "优先选择行业龙头和高股息标的", "预留一定现金应对可能的进一步下跌"],
    },
    {
        "level": "偏空", "min": 0.30, "max": 0.45,
        "action": "轻仓试探", "direction": "偏多",
        "signal_icon": "🟢", "signal_color": "#2ecc71",
        "risk": "中", "confidence": "中等",
        "reasoning": "市场情绪偏弱但尚未到极端恐慌。可以小仓位试探性买入，等待情绪进一步明朗。",
        "tips": ["控制总仓位不超过30%", "选择确定性高的板块和个股", "设置严格止损线"],
    },
    {
        "level": "中性", "min": 0.45, "max": 0.55,
        "action": "持仓观望", "direction": "观望",
        "signal_icon": "⚖️", "signal_color": "#f39c12",
        "risk": "中", "confidence": "低",
        "reasoning": "多空分歧较大，市场方向不明确。不宜大幅调仓，维持现有仓位等待方向信号。",
        "tips": ["维持现有仓位不变", "密切关注资金面和政策面变化", "制定多空两套应对预案"],
    },
    {
        "level": "偏多", "min": 0.55, "max": 0.70,
        "action": "持股待涨", "direction": "持有",
        "signal_icon": "🟡", "signal_color": "#f1c40f",
        "risk": "中", "confidence": "中等",
        "reasoning": "市场情绪偏乐观，趋势向好。顺势持有现有仓位，但需注意设置止盈点。",
        "tips": ["顺势持有，不宜追高加仓", "分批设置止盈点位", "关注成交量变化和板块轮动"],
    },
    {
        "level": "乐观", "min": 0.70, "max": 0.85,
        "action": "逐步减仓", "direction": "偏空",
        "signal_icon": "🟠", "signal_color": "#e67e22",
        "risk": "中高", "confidence": "较高",
        "reasoning": "市场情绪过热，追高风险增大。应逐步锁定利润，降低仓位。「别人贪婪时恐惧」——过度乐观往往是风险积累的信号。",
        "tips": ["分批减仓锁定利润", "优先减持涨幅过大的个股", "保留核心持仓，降低投机仓位"],
    },
    {
        "level": "极度乐观", "min": 0.85, "max": 1.0,
        "action": "减仓止盈", "direction": "谨慎",
        "signal_icon": "🔴", "signal_color": "#e74c3c",
        "risk": "高", "confidence": "高",
        "reasoning": "市场极度狂热，泡沫风险极高。历史上每一次极度乐观都伴随着后续的大幅回调。应果断减仓或清仓，保护已有利润。",
        "tips": ["果断减仓至半仓以下", "清仓投机性持仓", "保留现金等待回调后再入场"],
    },
]

# ===== API 服务配置 =====
API_HOST = os.environ.get("API_HOST", "0.0.0.0")
API_PORT = int(os.environ.get("API_PORT", "8080"))

# ===== 定时任务 & 缓存配置 =====
# 缓存目录
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache")

# 缓存文件名
CACHE_FILENAME = "latest_analysis.json"

# 定时间隔（分钟）
SCHEDULE_INTERVAL_MINUTES = 15

# A 股交易时段（用于判断是否执行定时任务）
TRADING_HOURS = [
    ("09:15", "11:35"),  # 盘前 + 上午盘（留 5 分钟余量）
    ("12:55", "15:35"),  # 午盘 + 盘后（留 5 分钟余量）
]

# 缓存最大有效期（秒），超过此时间 API 返回过期提示
CACHE_MAX_AGE_SECONDS = 3600  # 1 小时

# ===== 报告配置 =====
# 模板目录
TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")

# 默认输出目录
DEFAULT_OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")

# 报告文件名前缀
REPORT_FILENAME_PREFIX = "sentiment_report"

# 典型案例展示数量
TYPICAL_CASES_COUNT = 5
