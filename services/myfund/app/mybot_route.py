# -*- coding: utf-8 -*-
"""mybot L1 分流：日常默认留在 Bot，只有明确专家活才升级 ExpertCall。

分类不调工具、不碰计费；关键词组从 ``route_keyword`` 读取。
对话入口默认不再按这里的 expert 升级（``jev_demoted``）；本模块仍供回滚对照。
``MYFUND_MYBOT_LOCAL_ROUTING=0`` 只在 ``MYBOT_JEV_DEMOTED=0`` 时把每条消息送去专家。

规则（先匹配先胜）：

| 条件 | 去向 | reason |
|---|---|---|
| 长文 > 240 字 | expert | long_text |
| 点名专家 / 研报 / 尽调 / 深度分析 | expert | explicit_expert |
| 复盘、选股、因子、自动化/策略创建、盯盘提醒 | expert | deep_work |
| 美股日线 / 港美 daily_basic（本地没接） | expert | *_unsupported |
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
from .mybot_route_dicts import keyword_group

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

# 剥代码 / 指数名之后剩下的标点空白；不把「的 / 趋势 / 怎么看」当停用词。
# 关键词元组已迁到 route_keyword；本模块只保留代码形态解析。
_LOOKUP_NOISE_RE = re.compile(
    r"[\s\u3000！!。.?？,~，、；;：:…·・\-—_（）()【】\[\]「」“”\"'`/\\|]+"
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
    quote = keyword_group("quote")
    index = keyword_group("index")
    if quote.matches(lowered, message):
        return False
    leftover = lookup_text_remainder(message, extra_tokens=index.needles)
    if not leftover:
        return False
    symbols, _market = extract_symbols(message)
    return bool(symbols) or index.matches(lowered, message)


def classify_mybot_intent(text: str) -> RouteDecision:
    """明确专家活 → expert；其余日常（含未分类）→ local。

    关键词组从 ``route_keyword`` 加载。词表缺失时 fail-closed 到
    local/unclassified，不回退代码内置元组。
    """
    message = (text or "").strip()
    lowered = message.lower()
    symbols, market = extract_symbols(message)
    explicit = keyword_group("expert_explicit")
    deep = keyword_group("expert_deep")
    strategy = keyword_group("expert_strategy")
    stock_pick = keyword_group("expert_stock_pick")
    holdings = keyword_group("holdings")
    watchlist = keyword_group("watchlist")
    kline = keyword_group("kline")
    daily_basic = keyword_group("daily_basic")
    quote = keyword_group("quote")
    index = keyword_group("index")

    if len(message) > _LONG_TEXT_CHARS:
        return RouteDecision("expert", "expert", "long_text", symbols, market)

    if explicit.matches(lowered, message):
        return RouteDecision("expert", "expert", "explicit_expert", symbols, market)

    if (
        deep.matches(lowered, message)
        or strategy.matches(lowered, message)
        or stock_pick.matches(lowered, message)
    ):
        return RouteDecision("expert", "expert", "deep_work", symbols, market)

    if holdings.matches(lowered, message):
        return RouteDecision("local", "holdings", "holdings", symbols, market)

    if watchlist.matches(lowered, message):
        return RouteDecision("local", "watchlist", "watchlist", symbols, market)

    if kline.matches(lowered, message):
        if market == "us":
            return RouteDecision("expert", "expert", "kline_us_unsupported", symbols, market)
        return RouteDecision("local", "kline", "kline", symbols, market or "a")

    if daily_basic.matches(lowered, message):
        if market in {"hk", "us"}:
            return RouteDecision(
                "expert", "expert", "daily_basic_market_unsupported", symbols, market
            )
        return RouteDecision("local", "daily_basic", "daily_basic", symbols, market or "a")

    if quote.matches(lowered, message):
        resolved_market = market
        if resolved_market is None and index.matches(lowered, message):
            resolved_market = "index"
        return RouteDecision("local", "quote", "quote", symbols, resolved_market)

    # 指数名本身可以当行情；「上证怎么看」这类剩余问句留给 light chat。
    if index.matches(lowered, message) and not lookup_text_remainder(
        message, extra_tokens=index.needles
    ):
        return RouteDecision(
            "local", "quote", "quote", symbols, market or "index"
        )

    # 裸代码：剥掉代码和标点后必须几乎没剩。有「的趋势怎样」就不当行情卡。
    if symbols and not lookup_text_remainder(message):
        return RouteDecision("local", "quote", "bare_symbol", symbols, market)

    return RouteDecision("local", "chat", "unclassified", symbols, market)


def _norm_a(raw: str) -> str:
    digits = re.sub(r"(?i)[^0-9]", "", raw)
    return digits if len(digits) == 6 else ""


def _norm_hk(raw: str) -> str:
    digits = re.sub(r"(?i)[^0-9]", "", raw)
    if not digits:
        return ""
    return digits.zfill(5)
