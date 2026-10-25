# -*- coding: utf-8 -*-
"""mybot L1 分流：日常默认留在 Bot，只有明确专家活才升级 ExpertCall。

分类是纯函数，不调工具、不碰计费。执行在 ``mybot_local`` / ``create_expert_call``。
``MYFUND_MYBOT_LOCAL_ROUTING=0`` 关闭分流，回退到每条消息都走专家。

规则（先匹配先胜）：

| 条件 | 去向 | reason |
|---|---|---|
| 长文 > 240 字 | expert | long_text |
| 点名专家 / 研报 / 尽调 / 深度分析 | expert | explicit_expert |
| 复盘、选股、因子、自动化/策略创建、盯盘提醒 | expert | deep_work |
| 美股日线 / 港美 daily_basic（本地没接） | expert | *_unsupported |
| 招呼 / 你是谁 | local | identity |
| 持仓 / 自选 / 显式行情 / 日线 / 估值 | local | 对应 intent |
| 仅代码或仅指数名（剥码后无剩余） | local | quote / bare_symbol |
| 代码或指数名 + 剩余自然语言 | local | unclassified |
| 其余未分类日常 | local | unclassified |
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from . import config

Destination = Literal["local", "expert"]
Market = Literal["a", "hk", "us", "index"]

_LONG_TEXT_CHARS = 240

# A / 港股显式代码；美股只认 us 前缀或独立大写 ticker（避免误伤中文）。
_A_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z])((?:sz|sh|bj)?\d{6}(?:\.(?:SH|SZ|BJ))?)(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_HK_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z])((?:hk)?\d{5}(?:\.HK)?)(?![0-9A-Za-z])",
    re.IGNORECASE,
)
_US_PREFIX_RE = re.compile(r"(?<![0-9A-Za-z])us([A-Z]{1,5})(?![0-9A-Za-z])", re.I)
_US_TICKER_RE = re.compile(r"(?<![0-9A-Za-z\u4e00-\u9fff])([A-Z]{2,5})(?![0-9A-Za-z])")
_US_TICKER_STOP = frozenset(
    {
        "HTTP",
        "HTTPS",
        "JSON",
        "PE",
        "PB",
        "ROE",
        "ETF",
        "USD",
        "CNY",
        "HKD",
        "CEO",
        "IPO",
        "NAV",
        "AI",
    }
)

_EXPERT_EXPLICIT = (
    "专家",
    "叫专家",
    "请专家",
    "expertcall",
    "expert call",
    "深度分析",
    "深入研究",
    "全面分析",
    "详细分析",
    "深度研报",
    "写一份",
    "出一份",
    "研报",
    "投资报告",
    "尽调",
)
# 只保留明确专家活：复盘 / 选股 / 因子 / 自动化与盯盘创建。
# 「怎么看 / 公告 / 风险 / 基本面 / 分析」等日常口令不再升级。
_EXPERT_DEEP = (
    "复盘",
    "扫描全市场",
    "多因子",
    "因子",
    "factor",
    "自动化策略",
    "自动化",
    "automation",
    "技术分析",
    "stock_pick",
    "review",
    "盯盘",
    "盯着",
    "提醒",
    "定时",
)
_EXPERT_STRATEGY = re.compile(
    r"(做|建|创|写|定|配).{0,8}策略|策略.{0,6}(做|建|创|写|自动化)"
)
# 「自选股」含「选股」，不能当选股技能。
_EXPERT_STOCK_PICK = re.compile(r"(?<!自)选股")

_HOLDINGS = (
    "持仓",
    "仓位",
    "我的持仓",
    "我的仓位",
    "看仓位",
    "持仓怎么样",
    "我的股票",
    "我的基金",
    "my holdings",
)
_WATCHLIST = ("自选", "关注列表", "自选股", "我的自选", "watchlist")
_QUOTE = (
    "行情",
    "现价",
    "多少钱",
    "报价",
    "涨跌",
    "盘口",
    "股价",
    "最新价",
    "现价多少",
    "查个价",
    "查一下价",
)
_KLINE = ("日线", "日k", "日K", "k线", "K线", "kline")
_DAILY_BASIC = ("估值", "市盈率", "市净率", "换手", "总市值", "流通市值", " pe", " pb", "pe ", "pb ")
_INDEX = ("大盘", "上证", "深成", "创业板指", "指数行情")
# 剥代码 / 指数名之后剩下的标点空白；不把「的 / 趋势 / 怎么看」当停用词。
_LOOKUP_NOISE_RE = re.compile(
    r"[\s\u3000！!。.?？,~，、；;：:…·・\-—_（）()【】\[\]「」“”\"'`/\\|]+"
)
_IDENTITY = (
    "你好",
    "您好",
    "hello",
    "hi",
    "你是谁",
    "你能做什么",
    "你会什么",
    "帮助",
    "help",
    "能做什么",
)


@dataclass(frozen=True)
class RouteDecision:
    destination: Destination
    intent: str
    reason: str
    symbols: tuple[str, ...] = ()
    market: Market | None = None


def local_routing_enabled() -> bool:
    """运行时读环境，便于测试覆盖；默认开。"""
    return config._env_bool("MYFUND_MYBOT_LOCAL_ROUTING", True)


def extract_symbols(text: str) -> tuple[tuple[str, ...], Market | None]:
    raw = text or ""
    a_hits = [_norm_a(m.group(1)) for m in _A_CODE_RE.finditer(raw)]
    a_hits = [x for x in a_hits if x]
    if a_hits:
        return tuple(dict.fromkeys(a_hits)), "a"
    hk_hits = [_norm_hk(m.group(1)) for m in _HK_CODE_RE.finditer(raw)]
    hk_hits = [x for x in hk_hits if x]
    if hk_hits:
        return tuple(dict.fromkeys(hk_hits)), "hk"
    us_pref = [m.group(1).upper() for m in _US_PREFIX_RE.finditer(raw)]
    if us_pref:
        return tuple(dict.fromkeys(us_pref)), "us"
    us_hits = [
        m.group(1)
        for m in _US_TICKER_RE.finditer(raw)
        if m.group(1) not in _US_TICKER_STOP
    ]
    if us_hits:
        return tuple(dict.fromkeys(us_hits)), "us"
    return (), None


def lookup_text_remainder(
    text: str, *, extra_tokens: tuple[str, ...] = ()
) -> str:
    """去掉代码形态和可选指数名，再去掉标点空白。

    剩余即自然语言。Wave A 用「剩余是否为空」决定能否走裸行情，
    而不是再维护一张「趋势 / 怎么看」分析词表。
    """
    leftover = text or ""
    leftover = _A_CODE_RE.sub(" ", leftover)
    leftover = _HK_CODE_RE.sub(" ", leftover)
    leftover = _US_PREFIX_RE.sub(" ", leftover)
    leftover = _US_TICKER_RE.sub(" ", leftover)
    for token in sorted((item for item in extra_tokens if item), key=len, reverse=True):
        leftover = leftover.replace(token, " ")
        lowered = token.lower()
        if lowered != token:
            leftover = leftover.replace(lowered, " ")
    return _LOOKUP_NOISE_RE.sub("", leftover)


def is_quote_remainder_question(text: str) -> bool:
    """代码或指数名之外还有问句，且不是显式行情口令。"""
    message = text or ""
    lowered = message.lower()
    if _contains_any(lowered, _QUOTE):
        return False
    leftover = lookup_text_remainder(message, extra_tokens=_INDEX)
    if not leftover:
        return False
    symbols, _market = extract_symbols(message)
    return bool(symbols) or _contains_any(lowered, _INDEX)


def classify_mybot_intent(text: str) -> RouteDecision:
    """明确专家活 → expert；其余日常（含未分类）→ local。"""
    message = (text or "").strip()
    lowered = message.lower()
    symbols, market = extract_symbols(message)

    if len(message) > _LONG_TEXT_CHARS:
        return RouteDecision("expert", "expert", "long_text", symbols, market)

    if _contains_any(lowered, _EXPERT_EXPLICIT):
        return RouteDecision("expert", "expert", "explicit_expert", symbols, market)

    if (
        _contains_any(lowered, _EXPERT_DEEP)
        or _EXPERT_STRATEGY.search(message)
        or _EXPERT_STOCK_PICK.search(message)
    ):
        return RouteDecision("expert", "expert", "deep_work", symbols, market)

    if _is_identity(message, lowered):
        return RouteDecision("local", "identity", "identity", (), None)

    if _contains_any(lowered, _HOLDINGS):
        return RouteDecision("local", "holdings", "holdings", symbols, market)

    if _contains_any(lowered, _WATCHLIST):
        return RouteDecision("local", "watchlist", "watchlist", symbols, market)

    if _contains_any(lowered, _KLINE):
        if market == "us":
            return RouteDecision("expert", "expert", "kline_us_unsupported", symbols, market)
        return RouteDecision("local", "kline", "kline", symbols, market or "a")

    if _contains_any(lowered, _DAILY_BASIC):
        if market in {"hk", "us"}:
            return RouteDecision(
                "expert", "expert", "daily_basic_market_unsupported", symbols, market
            )
        return RouteDecision("local", "daily_basic", "daily_basic", symbols, market or "a")

    if _contains_any(lowered, _QUOTE):
        resolved_market = market
        if resolved_market is None and _contains_any(lowered, _INDEX):
            resolved_market = "index"
        return RouteDecision("local", "quote", "quote", symbols, resolved_market)

    # 指数名本身可以当行情；「上证怎么看」这类剩余问句留给 light chat。
    if _contains_any(lowered, _INDEX) and not lookup_text_remainder(
        message, extra_tokens=_INDEX
    ):
        return RouteDecision(
            "local", "quote", "quote", symbols, market or "index"
        )

    # 裸代码：剥掉代码和标点后必须几乎没剩。有「的趋势怎样」就不当行情卡。
    if symbols and not lookup_text_remainder(message):
        return RouteDecision("local", "quote", "bare_symbol", symbols, market)

    return RouteDecision("local", "chat", "unclassified", symbols, market)


def _is_identity(message: str, lowered: str) -> bool:
    compact = re.sub(r"[\s！!。.?？,~，、]+", "", lowered)
    if compact in {"你好", "您好", "hello", "hi", "help", "帮助"}:
        return True
    return _contains_any(lowered, _IDENTITY) and len(message) <= 24


def _contains_any(text: str, needles: tuple[str, ...]) -> bool:
    return any(needle and needle in text for needle in needles)


def _norm_a(raw: str) -> str:
    digits = re.sub(r"(?i)[^0-9]", "", raw)
    return digits if len(digits) == 6 else ""


def _norm_hk(raw: str) -> str:
    digits = re.sub(r"(?i)[^0-9]", "", raw)
    if not digits:
        return ""
    return digits.zfill(5)
