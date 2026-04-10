"""
情绪分析子包配置
仅包含情绪分析模块自身的配置参数
"""

import os
from typing import Optional

# ===== 社区数据采集配置 =====
XUEQIU_BASE_URL = "https://xueqiu.com"
XUEQIU_API_BASE = "https://xueqiu.com"
XUEQIU_STOCK_API = "https://stock.xueqiu.com"

HOT_POSTS_URL = f"{XUEQIU_API_BASE}/v4/statuses/public_timeline_by_category.json"
STOCK_COMMENTS_URL = f"{XUEQIU_API_BASE}/query/v1/symbol/search/status"
HOT_STOCKS_URL = f"{XUEQIU_STOCK_API}/v5/stock/hot_stock/list.json"


def _fin_data_root() -> str:
    """项目根目录（本文件位于 sentiment/config.py）。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read_cookie_first_line(path: str) -> Optional[str]:
    """读取文本文件第一条非空、非 # 注释行作为 Cookie。"""
    try:
        with open(path, encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                return line
    except OSError:
        return None
    return None


def get_xueqiu_cookie() -> Optional[str]:
    """
    雪球 Cookie（定时子进程每次运行会重新解析，改文件后无需重启 API）。

    优先级（文件优先于环境变量）：
    1) 项目根下 data/xueqiu_cookie.txt（首行有效内容）
    2) 环境变量 XUEQIU_COOKIE_FILE 指向的文件（首行有效内容）
    3) 环境变量 XUEQIU_COOKIE
    """
    default_path = os.path.join(_fin_data_root(), "data", "xueqiu_cookie.txt")
    c = _read_cookie_first_line(default_path)
    if c:
        return c
    path_override = os.environ.get("XUEQIU_COOKIE_FILE")
    if path_override and path_override.strip():
        c = _read_cookie_first_line(path_override.strip())
        if c:
            return c
    env_val = os.environ.get("XUEQIU_COOKIE")
    if env_val and env_val.strip():
        return env_val.strip()
    return None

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

REQUEST_DELAY_MIN = 1.0
REQUEST_DELAY_MAX = 3.0
REQUEST_TIMEOUT = 15
MAX_RETRIES = 3
DEFAULT_POST_COUNT = 50
POST_CATEGORIES = [104, 105]

# ===== 情感分析配置 =====
POSITIVE_THRESHOLD = 0.6
NEGATIVE_THRESHOLD = 0.4
TOP_KEYWORDS_COUNT = 20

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

SENTIMENT_LEVELS = [
    {"name": "极度恐慌", "min": 0.0, "max": 0.15, "color": "#c0392b"},
    {"name": "恐慌", "min": 0.15, "max": 0.30, "color": "#e74c3c"},
    {"name": "偏空", "min": 0.30, "max": 0.45, "color": "#e67e22"},
    {"name": "中性", "min": 0.45, "max": 0.55, "color": "#f39c12"},
    {"name": "偏多", "min": 0.55, "max": 0.70, "color": "#27ae60"},
    {"name": "乐观", "min": 0.70, "max": 0.85, "color": "#2ecc71"},
    {"name": "极度乐观", "min": 0.85, "max": 1.0, "color": "#1abc9c"},
]

TYPICAL_CASES_COUNT = 5

# ===== 多因子模型配置 =====
FACTOR_WEIGHTS = {
    "text_sentiment": 0.25,
    "fund_flow": 0.20,
    "market_breadth": 0.25,
    "technical": 0.15,
    "emotion_strength": 0.15,
}

NORTH_FUND_THRESHOLDS = [
    (100, 0.95), (50, 0.80), (20, 0.70), (0, 0.60),
    (-20, 0.40), (-50, 0.20), (float("-inf"), 0.10),
]

LIMIT_UP_THRESHOLDS = [
    (80, 0.90), (50, 0.70), (30, 0.55), (15, 0.40), (0, 0.30),
]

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

# ===== 报告配置 =====
TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
DEFAULT_OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
REPORT_FILENAME_PREFIX = "sentiment_report"
