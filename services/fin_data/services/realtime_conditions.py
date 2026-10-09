"""
条件选股接口封装：
- 通过第三方行情服务获取选股结果，实时性由 realtime / trading_session 表达。
- 不落库，仅作为 /api/v1/realtime/conditions 的上游调用封装。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import ssl
from contextlib import contextmanager
from datetime import datetime, time
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

import requests
from fastapi.responses import JSONResponse
from requests.adapters import HTTPAdapter

from .htsc_nl import clause_matches_confirmed_dialect as _clause_matches_confirmed_dialect
from .htsc_nl import translate_dialect as _translate_htsc_dialect

# 关键词配置文件路径（与当前脚本同目录）
_SCRIPT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONDITION_KEYWORDS_PATH = os.path.join(_SCRIPT_DIR, "config", "condition_keywords.json")

BEIJING_TZ = ZoneInfo("Asia/Shanghai")

CONDITION_URL = "https://mall.95579.com/pcmall/condition/1400006.do"
_LOGGER = logging.getLogger(__name__)
_UPSTREAM_TIMEOUT = 8.0


def _trading_session_metadata(now: datetime) -> dict[str, Any]:
    """时段近似，不证明源行情的新鲜度；上游无行情时间戳，data_time 保留 null。"""
    local = now.astimezone(BEIJING_TZ)
    clock = local.time()
    # 无交易日历依赖：仅周六日算非交易日，工作日节假日仍按普通工作日近似。
    # 时段采用左闭右开；09:25–09:30 无独立契约枚举，归 pre_open 并说明等待开盘。
    if local.weekday() >= 5:
        session, note = "non_trading_day", "非交易日（通常为上一交易日数据）"
    elif clock < time(9, 15):
        session, note = "pre_open", "盘前（通常为上一交易日数据）"
    elif clock < time(9, 25):
        session, note = "call_auction", "集合竞价（尚未进入连续交易）"
    elif clock < time(9, 30):
        session, note = "pre_open", "集合竞价结束，等待开盘"
    elif clock < time(11, 30):
        session, note = "morning", "盘中实时"
    elif clock < time(13):
        session, note = "lunch", "午间休市（通常为上午收盘数据）"
    elif clock < time(15):
        session, note = "afternoon", "盘中实时"
    else:
        session, note = "after_close", "盘后（通常为当日收盘数据）"
    return {
        "trading_session": session,
        "realtime": session in {"morning", "afternoon"},
        "session_note": note,
        "data_time": None,
    }


@contextmanager
def _timed_stage(timings: dict[str, float], stage: str):
    started = monotonic()
    try:
        yield
    finally:
        timings[stage] += (monotonic() - started) * 1000


def _make_legacy_ssl_session() -> requests.Session:
    """构造支持 legacy renegotiation 的 Session，用于连接海通等需该特性的服务器。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        # OP_LEGACY_SERVER_CONNECT = 0x4，Python 3.12+ 有常量，否则用数值
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    except (AttributeError, ValueError):
        pass

    class _LegacyAdapter(HTTPAdapter):
        def __init__(self, ssl_context: ssl.SSLContext, **kwargs):
            self._ssl_context = ssl_context
            super().__init__(**kwargs)

        def init_poolmanager(self, *args, **kwargs):
            kwargs["ssl_context"] = self._ssl_context
            return super().init_poolmanager(*args, **kwargs)

    s = requests.Session()
    s.mount("https://", _LegacyAdapter(ctx))
    return s


_LEGACY_SESSION: requests.Session | None = None


def _get_condition_session() -> requests.Session:
    global _LEGACY_SESSION
    if _LEGACY_SESSION is None:
        _LEGACY_SESSION = _make_legacy_ssl_session()
    return _LEGACY_SESSION


# 默认请求头，尽量模拟浏览器环境（除 Cookie 外）
DEFAULT_HEADERS: dict[str, str] = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
    # 显式限制为 gzip/deflate，避免 br/zstd 等编码带来的二进制上游内容
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
    "Origin": "https://mall.95579.com",
    "Referer": "https://mall.95579.com/pcmall/ivatargo/index.html",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Storage-Access": "active",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/146.0.0.0 Safari/537.36"
    ),
    "sec-ch-ua": '"Chromium";v="146", "Not-A.Brand";v="24", "Google Chrome";v="146"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
}

# 可选：从环境变量注入 Cookie，避免写死到代码里
ENV_COOKIE_VAR = "HT_MALL_COOKIE"


def _number_with_reason(v: Any) -> tuple[float | None, str | None]:
    if v is None:
        return None, "missing"
    if isinstance(v, str) and not v.strip():
        return None, "empty"
    if isinstance(v, bool):
        return None, "invalid"
    try:
        value = float(v)
    except (TypeError, ValueError, OverflowError):
        return None, "invalid"
    if not math.isfinite(value):
        return None, "non_finite"
    return value, None


def _safe_float(v: Any) -> float | None:
    return _number_with_reason(v)[0]


def _json_safe(value: Any) -> Any:
    """原始调试字段也不能携带 NaN/Infinity，否则 JSONResponse 序列化失败。"""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


def _parse_items_from_upstream(upstream: Any) -> list[dict[str, Any]]:
    """
    从上游 JSON 结果中提取统一字段：
    - symbol: 带市场后缀的代码（如 600016.SH）
    - code: 纯代码（600016）
    - market: 市场后缀（SH/SZ/BJ 等）
    - name: 股票简称
    - last: 最新价（float | null）
    - change_percent: 最新涨跌幅（float | null，百分比数值，如 0.5 表示 0.5%）
    - missing / value_reason: 存在缺失值时返回 true 和逐字段原因
    """
    items: list[dict[str, Any]] = []
    if not isinstance(upstream, dict):
        return items

    # 支持两种格式：直接 results 或嵌套在 raw 中
    results = upstream.get("results")
    if not isinstance(results, dict):
        # 尝试从 errorNo 格式中提取
        if upstream.get("errorNo") == 0:
            results = upstream.get("results")
        else:
            return items

    if not isinstance(results, dict):
        return items

    datas = results.get("datas") or []
    if not isinstance(datas, list):
        return items

    for row in datas:
        if not isinstance(row, dict):
            continue
        code_full = str(row.get("股票代码") or "").strip()
        if not code_full:
            continue
        if "." in code_full:
            base, suffix = code_full.split(".", 1)
        else:
            base, suffix = code_full, ""
        name = str(row.get("股票简称") or "").strip()
        last, last_reason = _number_with_reason(row.get("最新价"))
        change_pct, change_reason = _number_with_reason(row.get("最新涨跌幅"))
        reasons = {
            field: reason
            for field, reason in (
                ("last", last_reason),
                ("change_percent", change_reason),
            )
            if reason is not None
        }
        items.append(
            {
                "symbol": code_full,
                "code": base,
                "market": suffix,
                "name": name,
                "last": last,
                "change_percent": change_pct,
                "raw": _json_safe(row),
                **({"missing": True, "value_reason": reasons} if reasons else {}),
            }
        )
    return items


# 预设策略 ID 与 query 文本的映射（海通接口只认这些预设中文）
STRATEGY_QUERIES: dict[str, str] = {
    "new_high": "创历史新高5日内",
    "new_low": "创历史新低5日内",
    "profit_growth": "净利润增长率连续3年大于10%",
    "pe_positive": "市盈率大于0",
    "pe_range": "市盈率10-30",
    "pb_range": "市净率3-10",
    "volume_ratio_range": "量比1.5-3",
    "turnover_consecutive": "换手率连续1天1%-5%",
    "float_cap_range": "流通市值50-200亿",
    "float_share_range": "流通股本5-10亿",
    "chip_profit_range": "筹码盈利比10%-30%",
    "roe_consecutive": "净资产收益率连续3年5%-15%",
    "gross_margin_consecutive": "销售毛利率连续3年5%-15%",
    "revenue_growth_consecutive": "营收增长率连续1年大于10%",
    "asset_liability_consecutive": "资产负债率连续3年小于50%",
    # 下游接口要求「均线均线」写法，少一字不生效，视为下游约定
    "ma_bull_align": "均线均线多头排列",
    "ma_converge": "均线均线粘合",
    "ma_5_cross_10": "均线5日上穿10日线",
    "price_above_250ma": "均线股价超过250日线",
    "change_consecutive_below_5": "涨跌幅连续5天小于-5%",
    "change_consecutive_above_5": "涨跌幅连续5天大于5%",
    "change_consecutive_neg5_0": "涨跌幅连续5天-5%-0%",
    "change_consecutive_0_5": "涨跌幅连续5天0%-5%",
    "boll_timed": "BOLL60分钟BOLL突破上轨",
    "macd_timed": "MACD日线MACD金叉",
    "box_breakout": "箱体突破",
    "laoya_head": "老鸭头",
    "w_bottom": "W底",
    "chushui_furong": "出水芙蓉",
    "duofang_pao": "多方炮",
    "macd_gold_volume": "MACD金叉 量价齐升",
    "earnings_jump": "业绩大幅预增",
    "low_pb_pe": "低市净率低市盈率",
    "inst_research": "机构密集调研",
    "ah_premium": "AH股价格比大于0，AH股价格比小于1.5",
    "pv": "光伏概念",
    "brain_machine": "脑机接口",
    "storage": "储能",
    "ai_agent": "AI智能体",
}


def _load_condition_keywords() -> tuple[
    list[tuple[str, str]], list[tuple[re.Pattern, str]]
]:
    """
    从 condition_keywords.json 加载：
    - (关键词, strategy) 列表，按关键词长度降序，最长匹配优先；
    - (正则 pattern, strategy) 列表，优先于关键词匹配（如 创历史新低n日内）。
    """
    kw_out: list[tuple[str, str]] = []
    pat_out: list[tuple[re.Pattern, str]] = []
    if not os.path.isfile(CONDITION_KEYWORDS_PATH):
        return kw_out, pat_out
    try:
        with open(CONDITION_KEYWORDS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return kw_out, pat_out
    entries = data.get("condition_keywords") or []
    for ent in entries:
        strategy = (ent.get("strategy") or "").strip()
        if not strategy:
            continue
        for pat_str in ent.get("patterns") or []:
            p = (pat_str or "").strip()
            if p:
                try:
                    pat_out.append((re.compile(p), strategy))
                except re.error:
                    pass
        for kw in ent.get("keywords") or []:
            k = (kw or "").strip()
            if k:
                kw_out.append((k, strategy))
    kw_out.sort(key=lambda x: len(x[0]), reverse=True)
    return kw_out, pat_out


_KEYWORD_STRATEGY_LIST, _PATTERN_STRATEGY_LIST = _load_condition_keywords()


def _normalize_q(q: str) -> str:
    """简单归一化：去首尾空白、全角空格转半角。"""
    if not q:
        return ""
    s = (q or "").strip().replace("\u3000", " ")
    return s


_COMPOUND_Q_CONNECTOR_RE = re.compile(r"且|和|同时")
_COMPOUND_Q_CONDITION_TERMS = (
    "新高",
    "新低",
    "净利润增长率",
    "市盈率",
    "市净率",
    "量比",
    "振幅",
    "换手率",
    "流通市值",
    "流通股本",
    "筹码盈利比",
    "净资产收益率",
    "销售毛利率",
    "营收增长率",
    "资产负债率",
    "涨跌幅",
    "均线",
    "BOLL",
    "MACD",
    "箱体",
    "老鸭头",
    "W底",
    "双底",
    "出水芙蓉",
    "多方炮",
    "量价",
    "业绩",
    "机构调研",
    "AH股价格比",
)


def _is_compound_q(q: str) -> bool:
    """判断 q 是否明显包含多个需由上游共同解析的选股条件。"""
    qn = _normalize_q(q)
    if not qn:
        return False
    if _COMPOUND_Q_CONNECTOR_RE.search(qn):
        return True
    qn_upper = qn.upper()
    matched_terms = {
        term for term in _COMPOUND_Q_CONDITION_TERMS if term.upper() in qn_upper
    }
    return len(matched_terms) >= 2


def resolve_q_to_strategy(q: str | None) -> str | None:
    """
    根据自由文本 q 做匹配：先尝试 patterns（如 创历史新低n日内），再关键词最长匹配；
    命中一个 strategy 即返回。
    """
    qn = _normalize_q(q or "")
    if not qn:
        return None
    for pattern, strategy in _PATTERN_STRATEGY_LIST:
        if pattern.search(qn):
            return strategy
    for keyword, strategy in _KEYWORD_STRATEGY_LIST:
        if keyword in qn:
            return strategy
    return None


def _filter_pe_range(items: list[dict], q: str | None) -> list[dict]:
    """
    如果查询条件包含市盈率范围（如"市盈率 10-20"），则过滤结果。
    """
    if not q:
        return items

    import re

    # 匹配"市盈率 X-Y"或"市盈率 X到Y"等模式
    match = re.search(r"市盈率\s*(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)", q)
    if not match:
        return items

    pe_min = float(match.group(1))
    pe_max = float(match.group(2))

    filtered = []
    for item in items:
        raw = item.get("raw", {})
        # 查找市盈率字段（可能是任意日期的）
        pe_value = None
        for key in raw:
            if "市盈率" in key or "pe" in key.lower():
                try:
                    pe_value = float(raw[key])
                    break
                except (ValueError, TypeError):
                    continue

        if pe_value is not None and pe_min <= pe_value <= pe_max:
            filtered.append(item)

    return filtered


def _resolve_query(strategy: str | None, q: str | None) -> tuple[str | None, str]:
    """保留原预设参数与方言兼容逻辑；执行覆盖由规划层逐条核对。"""
    strategy = (strategy or "").strip() or None
    if strategy and strategy not in STRATEGY_QUERIES:
        raise ValueError(f"unknown_strategy: {strategy}")
    query_text: str | None = None
    if strategy and strategy in STRATEGY_QUERIES:
        query_text = STRATEGY_QUERIES[strategy]
    if not query_text and q:
        qn = _normalize_q(q)
        # NL→海通方言: 强等价预设优先(复合条件也尝试预设——预设语义更精确,
        # 避免复杂长句透传上游返回空);未命中走方言改写,方言也没有且语义明确超出时拒绝透传。
        resolved = resolve_q_to_strategy(qn)
        if resolved and resolved in STRATEGY_QUERIES:
            strategy = resolved
            query_text = STRATEGY_QUERIES[strategy]
            # new_low：上游必须带「n日内」，若 q 已含则用整句，否则默认「创历史新低5日内」
            if strategy == "new_low":
                m = re.search(r"创历史新低\s*\d+\s*日内", qn)
                if m:
                    query_text = m.group(0).strip().replace(" ", "")
                else:
                    query_text = "创历史新低5日内"
            # profit_growth：上游必须带「连续n年大于x%」，若 q 已含则用整句，否则默认 n=3、x=10
            elif strategy == "profit_growth":
                m = re.search(r"净利润增长率连续\s*\d+\s*年大于\s*\d+\s*%", qn)
                if m:
                    query_text = m.group(0).strip().replace(" ", "")
                else:
                    query_text = "净利润增长率连续3年大于10%"
            # pe_range：上游为「市盈率n-n1」，若 q 已含则用整句（支持 - ~ 至 到），否则默认 10-30
            elif strategy == "pe_range":
                m = re.search(r"市盈率\s*\d+\s*[-~至到]\s*\d+", qn)
                if m:
                    query_text = (
                        m.group(0)
                        .strip()
                        .replace(" ", "")
                        .replace("~", "-")
                        .replace("至", "-")
                        .replace("到", "-")
                    )
                else:
                    query_text = "市盈率10-30"
            # pb_range：上游为「市净率n-n1」，n/n1 可为小数，若 q 已含则用整句，否则默认 3-10
            elif strategy == "pb_range":
                m = re.search(r"市净率\s*[\d.]+\s*[-~至到]\s*[\d.]+", qn)
                if m:
                    query_text = (
                        m.group(0)
                        .strip()
                        .replace(" ", "")
                        .replace("~", "-")
                        .replace("至", "-")
                        .replace("到", "-")
                    )
                else:
                    query_text = "市净率3-10"
            # volume_ratio_range：上游为「量比n-n1」，n/n1 可为小数，若 q 已含则用整句，否则默认 1.5-3
            elif strategy == "volume_ratio_range":
                m = re.search(r"量比\s*[\d.]+\s*[-~至到]\s*[\d.]+", qn)
                if m:
                    query_text = (
                        m.group(0)
                        .strip()
                        .replace(" ", "")
                        .replace("~", "-")
                        .replace("至", "-")
                        .replace("到", "-")
                    )
                else:
                    query_text = "量比1.5-3"
            # turnover_consecutive：上游为「换手率连续n天x%-x1%」，若 q 已含则用整句，否则默认 n=1、x=1、x1=5
            elif strategy == "turnover_consecutive":
                m = re.search(
                    r"换手率连续\s*(\d+)\s*天\s*([\d.]+)%\s*[-~至到]\s*([\d.]+)%", qn
                )
                if m:
                    n_d, x_d, x1_d = m.group(1), m.group(2), m.group(3)
                    query_text = f"换手率连续{n_d}天{x_d}%-{x1_d}%"
                else:
                    query_text = "换手率连续1天1%-5%"
            # float_cap_range：上游为「流通市值x-x1亿」，x/x1 可为小数，若 q 已含则用整句，否则默认 50-200
            elif strategy == "float_cap_range":
                m = re.search(r"流通市值\s*[\d.]+\s*[-~至到]\s*[\d.]+\s*亿", qn)
                if m:
                    query_text = (
                        m.group(0)
                        .strip()
                        .replace(" ", "")
                        .replace("~", "-")
                        .replace("至", "-")
                        .replace("到", "-")
                    )
                else:
                    query_text = "流通市值50-200亿"
            # float_share_range：上游为「流通股本n-n1亿」，n/n1 可为小数，若 q 已含则用整句，否则默认 5-10
            elif strategy == "float_share_range":
                m = re.search(r"流通股本\s*[\d.]+\s*[-~至到]\s*[\d.]+\s*亿", qn)
                if m:
                    query_text = (
                        m.group(0)
                        .strip()
                        .replace(" ", "")
                        .replace("~", "-")
                        .replace("至", "-")
                        .replace("到", "-")
                    )
                else:
                    query_text = "流通股本5-10亿"
            # chip_profit_range：上游为「筹码盈利比x%-x1%」，若 q 已含则用整句，否则默认 10-30
            elif strategy == "chip_profit_range":
                m = re.search(r"筹码盈利比\s*[\d.]+\s*%\s*[-~至到]\s*[\d.]+\s*%", qn)
                if m:
                    query_text = (
                        m.group(0)
                        .strip()
                        .replace(" ", "")
                        .replace("~", "-")
                        .replace("至", "-")
                        .replace("到", "-")
                    )
                else:
                    query_text = "筹码盈利比10%-30%"
            # roe_consecutive：上游为「净资产收益率连续n年x%-x1%」，若 q 已含则用整句，否则默认 n=3、x=5、x1=15
            elif strategy == "roe_consecutive":
                m = re.search(
                    r"净资产收益率连续\s*(\d+)\s*年\s*([\d.]+)%\s*[-~至到]\s*([\d.]+)%",
                    qn,
                )
                if m:
                    n_d, x_d, x1_d = m.group(1), m.group(2), m.group(3)
                    query_text = f"净资产收益率连续{n_d}年{x_d}%-{x1_d}%"
                else:
                    query_text = "净资产收益率连续3年5%-15%"
            # gross_margin_consecutive：上游为「销售毛利率连续n年x%-x1%」，若 q 已含则用整句，否则默认 n=3、x=5、x1=15
            elif strategy == "gross_margin_consecutive":
                m = re.search(
                    r"销售毛利率连续\s*(\d+)\s*年\s*([\d.]+)%\s*[-~至到]\s*([\d.]+)%",
                    qn,
                )
                if m:
                    n_d, x_d, x1_d = m.group(1), m.group(2), m.group(3)
                    query_text = f"销售毛利率连续{n_d}年{x_d}%-{x1_d}%"
                else:
                    query_text = "销售毛利率连续3年5%-15%"
            # revenue_growth_consecutive：上游为「营收增长率连续n年大于x%」，若 q 已含则用整句，否则默认 n=1、x=10
            elif strategy == "revenue_growth_consecutive":
                m = re.search(r"营收增长率连续\s*(\d+)\s*年大于\s*([\d.]+)%", qn)
                if m:
                    n_d, x_d = m.group(1), m.group(2)
                    query_text = f"营收增长率连续{n_d}年大于{x_d}%"
                else:
                    query_text = "营收增长率连续1年大于10%"
            # asset_liability_consecutive：上游必须带「资产负债率连续n年小于x%」，若 q 已含则用整句，否则默认 n=3、x=50
            elif strategy == "asset_liability_consecutive":
                m = re.search(r"资产负债率连续\s*\d+\s*年小于\s*\d+\s*%", qn)
                if m:
                    query_text = m.group(0).strip().replace(" ", "")
                else:
                    query_text = "资产负债率连续3年小于50%"
            # 涨跌幅连续n天四类：若 q 含「涨跌幅连续n天...」则用整句，否则 n 默认 5
            elif strategy == "change_consecutive_below_5":
                m = re.search(r"涨跌幅连续\s*(\d+)\s*天\s*小于\s*-5%", qn)
                n = int(m.group(1)) if m else 5
                query_text = f"涨跌幅连续{n}天小于-5%"
            elif strategy == "change_consecutive_above_5":
                m = re.search(r"涨跌幅连续\s*(\d+)\s*天\s*大于\s*5%", qn)
                n = int(m.group(1)) if m else 5
                query_text = f"涨跌幅连续{n}天大于5%"
            elif strategy == "change_consecutive_neg5_0":
                m = re.search(r"涨跌幅连续\s*(\d+)\s*天\s*-5%\s*-\s*0%", qn)
                n = int(m.group(1)) if m else 5
                query_text = f"涨跌幅连续{n}天-5%-0%"
            elif strategy == "change_consecutive_0_5":
                m = re.search(r"涨跌幅连续\s*(\d+)\s*天\s*0%\s*-\s*5%", qn)
                n = int(m.group(1)) if m else 5
                query_text = f"涨跌幅连续{n}天0%-5%"
            # boll_timed：BOLLn分钟BOLL突破中轨/上轨（n 默认 60）或 BOLL日线/周线/月线BOLL突破中轨/上轨，否则默认 BOLL60分钟BOLL突破上轨
            elif strategy == "boll_timed":
                m_min = re.search(
                    r"BOLL\s*(\d+)\s*分钟\s*BOLL\s*突破\s*(中轨|上轨)", qn
                )
                m_period = re.search(
                    r"BOLL\s*(日线|周线|月线)\s*BOLL\s*突破\s*(中轨|上轨)", qn
                )
                if m_min:
                    n_val = int(m_min.group(1))
                    rail = m_min.group(2)
                    query_text = f"BOLL{n_val}分钟BOLL突破{rail}"
                elif m_period:
                    query_text = m_period.group(0).strip().replace(" ", "")
                else:
                    rail = "中轨" if "中轨" in qn else "上轨"
                    query_text = f"BOLL60分钟BOLL突破{rail}"
            # macd_timed：MACDn分钟MACD金叉/上升/底背离 或 MACD日线/周线/月线MACD金叉/上升/底背离，否则默认 MACD日线MACD金叉
            elif strategy == "macd_timed":
                m = re.search(
                    r"MACD\s*\d+\s*分钟\s*MACD\s*(?:金叉|上升|底背离)", qn
                ) or re.search(
                    r"MACD\s*(?:日线|周线|月线)\s*MACD\s*(?:金叉|上升|底背离)", qn
                )
                if m:
                    query_text = m.group(0).strip().replace(" ", "")
                else:
                    query_text = "MACD日线MACD金叉"
        else:
            # 预设未命中: 方言改写 → 明确拒绝 → 原样兜底
            dialect_text, dialect_note = _translate_htsc_dialect(qn)
            if dialect_text:
                strategy = None
                query_text = dialect_text
            elif dialect_note:
                raise ValueError(f"query_unsupported: {dialect_note}")
            else:
                strategy = None
                query_text = qn
    if not query_text:
        query_text = (q or "").strip() or None
    if not query_text:
        raise ValueError("query_is_empty")

    return strategy, query_text


def _split_constraint_clauses(q: str) -> list[str]:
    """保留原片段；空格仅在新条件开头处分隔，避免拆开「市盈率 10-20」。"""
    q = _normalize_q(q)
    if q in STRATEGY_QUERIES.values() or any(
        q == kw for kw, _ in _KEYWORD_STRATEGY_LIST
    ):
        return [q]
    starts = (
        r"(?:今日|当前|近\d+|\d+日新|量比|振幅|换手率|市盈率|市净率|"
        r"市值|流通市值|排除|剔除|MACD|BOLL|PE|PB|成交|涨幅|收盘价|250日均线)"
    )
    parts = re.split(r"并且|而且|以及|同时|且|和|[，,；;、]|\s+(?=" + starts + r")", q)
    clauses = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        # 无连接符的「储能量比大于2」也要留下剩余谓词。
        for keyword, _ in _KEYWORD_STRATEGY_LIST:
            if part.startswith(keyword) and re.match(starts, part[len(keyword) :]):
                clauses.extend([keyword, part[len(keyword) :]])
                break
        else:
            clauses.append(part)
    return clauses


def _coverage_status(
    clause: str, strategy: str | None, query: str
) -> tuple[str, str | None]:
    """宁可显式标注近似映射，也不把被改写掉的时间/数值限定标成已执行。"""
    if re.search(r"分位|百分位|振幅|乖离|次新|上市|滞涨|滞胀", clause):
        return "unsupported", "上游不支持该完整条件；返回结果可能仅采用近似条件"
    compact = (
        re.sub(r"\s+", "", clause)
        .replace("~", "-")
        .replace("至", "-")
        .replace("到", "-")
    )
    compact = re.sub(r"^(?:请)?(?:筛选|查找|找出)?(?:今日|当前)?", "", compact)
    compact = re.sub(r"(?:的)?股票$", "", compact)
    if compact == re.sub(r"\s+", "", query):
        return "executed", None
    if any(
        token in compact and token not in query
        for token in ("周线", "月线", "上升", "底背离", "下轨")
    ):
        return "dropped", f"预设「{query}」未保留指定周期或技术形态"
    if strategy and any(
        compact == re.sub(r"\s+", "", kw) and key == strategy
        for kw, key in _KEYWORD_STRATEGY_LIST
    ):
        return "executed", None
    if strategy is None and compact in {"成交额放大", "成交额放量", "估值低"}:
        return "executed", None
    if strategy is None and re.fullmatch(
        r"(?:股价|收盘价)?(?:突破|上穿|站上|超过)(?:年线|250日线|250日均线)", compact
    ):
        return "executed", None
    if _clause_matches_confirmed_dialect(clause, query):
        return "executed", None
    return "dropped", f"仅执行近似条件「{query}」，未保留原条件的完整限定"


def _plan_conditions(
    strategy: str | None, q: str | None
) -> tuple[str | None, str, list[dict]]:
    explicit = (strategy or "").strip() or None
    if explicit:
        resolved, query = _resolve_query(explicit, q)
        constraints = [{"clause": query, "status": "executed"}]
        for clause in _split_constraint_clauses(q or ""):
            status, reason = _coverage_status(clause, resolved, query)
            item = {"clause": clause, "status": status}
            if reason:
                item["reason"] = "显式 strategy 优先；" + reason
            constraints.append(item)
        return resolved, query, constraints

    clauses = _split_constraint_clauses(q or "")
    if not clauses:
        raise ValueError("query_is_empty")
    constraints = []
    queries = []
    strategies = []
    for clause in clauses:
        try:
            resolved, query = _resolve_query(None, clause)
        except ValueError as exc:
            if not str(exc).startswith("query_unsupported:"):
                raise
            constraints.append(
                {
                    "clause": clause,
                    "status": "unsupported",
                    "reason": str(exc).split(":", 1)[1].strip(),
                }
            )
            continue
        if resolved is None and query == clause:
            if len(clauses) > 1 and not _clause_matches_confirmed_dialect(
                clause, query
            ):
                constraints.append(
                    {
                        "clause": clause,
                        "status": "dropped",
                        "reason": "复合查询中尚无可确认的条件映射",
                    }
                )
                continue
            # 原样透传仅说明已提交全部文本，不保证第三方正确理解自然语言。
            status, reason = "executed", None
        else:
            status, reason = _coverage_status(clause, resolved, query)
        item = {"clause": clause, "status": status}
        if reason:
            item["reason"] = reason
        constraints.append(item)
        if query not in queries:
            queries.append(query)
            strategies.append(resolved)
    # 无可执行条件时仍返回逐条说明，不向上游发空查询或伪造已执行的空集。
    return (
        (strategies[0] if len(queries) == 1 else None),
        " ".join(queries),
        constraints,
    )


def _upstream_error(
    message: str,
    *,
    upstream_status: int | None = None,
    retryable: bool = True,
    timeout: bool = False,
) -> JSONResponse:
    code = "upstream_timeout" if timeout else "upstream_error"
    return JSONResponse(
        status_code=504 if timeout else 502,
        content={
            "error": "realtime_upstream_timeout"
            if timeout
            else "realtime_conditions_upstream_error",
            "error_code": code,
            "upstream_status": upstream_status,
            "retryable": retryable,
            "message": message,
        },
    )


def _validate_upstream(upstream: Any) -> str | None:
    if not isinstance(upstream, dict):
        return "条件选股上游响应必须为对象"
    if "errorNo" in upstream and (
        type(upstream["errorNo"]) not in (int, str)
        or upstream["errorNo"] not in (0, "0")
    ):
        return "条件选股上游返回业务错误"
    results = upstream.get("results")
    if not isinstance(results, dict) or not isinstance(results.get("datas"), list):
        return "条件选股上游缺少有效 results.datas 列表"
    if any(
        not isinstance(row, dict) or not str(row.get("股票代码") or "").strip()
        for row in results["datas"]
    ):
        return "条件选股上游数据行结构异常"
    return None


def _total_matched(upstream: dict[str, Any]) -> int | None:
    """仅使用上游显式总数字段，不把 datas 页长度或 count 当成全量命中数。"""
    for container in (upstream["results"], upstream):
        for key in ("total", "totalCount", "total_count", "totalNum"):
            value = container.get(key)
            if type(value) is int and value >= 0:
                return value
            if isinstance(value, str) and value.isascii() and value.isdecimal():
                return int(value)
    return None


def fetch_realtime_conditions(
    strategy: str | None = None,
    q: str | None = None,
    limit: int = 200,
    add_index: int = 1,
    timeout: float = _UPSTREAM_TIMEOUT,
    debug: bool = False,
    deadline: float | None = None,
) -> dict[str, Any] | JSONResponse:
    """
    调用 mall.95579 条件选股接口，返回统一 JSON 结构（debug 可启用原始 JSON）。
    错误返回 JSONResponse，使现有路由直接保留 HTTP 状态与结构化字段。

    :param strategy: 预设策略 ID（如 box_breakout / laoya_head 等）
    :param q: 自由文本条件（strategy 未提供或为空时使用；未知 strategy 拒绝）
    :param limit: 最大返回条数，转给上游并在本地过滤后硬裁剪
    :param add_index: 是否附加指数，映射到上游的 add_index（通常为 1）
    :param debug: 是否返回 upstream_raw；默认保留字段但值为 null
    :param timeout: 上游预算上限（默认 8 秒），包含翻译耗时
    :param deadline: 调用方传入的单调时钟绝对上游截止时间
    """
    started = monotonic()
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be finite and positive")
    if deadline is not None and not math.isfinite(deadline):
        raise ValueError("deadline must be finite")
    deadline = (
        min(started + timeout, deadline) if deadline is not None else started + timeout
    )
    timings = {"translation_ms": 0.0, "upstream_ms": 0.0, "parse_ms": 0.0}
    try:
        result = _fetch_conditions(
            strategy, q, limit, add_index, debug, deadline, timings
        )
        if isinstance(result, dict):
            # 当前只复用 HTTP Session，不缓存结果。时段在每次调用返回前现算，
            # 不从 fetched_at 推导，也不放进未来可能增加的上游结果缓存。
            # source=realtime_market 是兼容旧客户端的来源标识，不表示此刻 live。
            result = {**result, **_trading_session_metadata(datetime.now(BEIJING_TZ))}
        return result
    finally:
        _LOGGER.info(
            "realtime_conditions timings translation_ms=%.3f upstream_ms=%.3f "
            "parse_ms=%.3f total_ms=%.3f",
            timings["translation_ms"],
            timings["upstream_ms"],
            timings["parse_ms"],
            (monotonic() - started) * 1000,
        )


def _fetch_conditions(strategy, q, limit, add_index, debug, deadline, timings):
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    with _timed_stage(timings, "translation_ms"):
        strategy, query_text, constraints = _plan_conditions(strategy, q)
    warnings = [
        f"条件「{item['clause']}」未被执行：{item['reason']}"
        for item in constraints
        if item["status"] != "executed"
    ]
    if not query_text:
        return {
            "source": "realtime_market",
            "strategy": strategy,
            "query": query_text,
            "limit": limit,
            "add_index": add_index,
            "upstream_status": None,
            "fetched_at": datetime.now(BEIJING_TZ).isoformat(),
            "upstream_raw": None,
            "items": [],
            "returned_count": 0,
            "total_matched": None,
            "constraints": constraints,
            "warnings": warnings,
            "execution_status": "not_executed",
        }

    # 使用 requests + legacy SSL 连接海通（避免子进程 curl 在部分环境下 SSL 35 / legacy renegotiation 错误）
    try:
        with _timed_stage(timings, "upstream_ms"):
            session = _get_condition_session()
            remaining = deadline - monotonic()
            if remaining <= 0:
                return _upstream_error("条件选股上游预算已耗尽", timeout=True)
            # requests 标量 timeout 会分别用于连接/读取；拆分后两者合计才是剩余预算。
            connect_timeout = min(2.0, remaining * 0.25)
            resp = session.post(
                CONDITION_URL,
                data={"query": query_text, "limit": limit, "add_index": add_index},
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                },
                timeout=(connect_timeout, remaining - connect_timeout),
                allow_redirects=False,
            )
        with _timed_stage(timings, "parse_ms"):
            if monotonic() >= deadline:
                return _upstream_error("条件选股上游请求超时", timeout=True)
            status = resp.status_code
            if not 200 <= status < 300:
                return _upstream_error(
                    "条件选股上游 HTTP 请求失败",
                    upstream_status=status,
                    retryable=status in {408, 425, 429} or status >= 500,
                    timeout=status in {408, 504},
                )
            try:
                upstream = json.loads(resp.text)
            except (ValueError, TypeError):
                return _upstream_error(
                    "条件选股上游返回无效 JSON", upstream_status=status
                )
            error = _validate_upstream(upstream)
            if error:
                return _upstream_error(error, upstream_status=status)

            fetched_at = datetime.now(BEIJING_TZ).isoformat()
            items = _parse_items_from_upstream(upstream)

            # 只过滤实际执行的查询，避免显式 strategy 下又偷偷应用被忽略的 q。
            if "市盈率" in query_text:
                items = _filter_pe_range(items, query_text)
            items = items[:limit]

            return {
                "source": "realtime_market",
                "constraints": constraints,
                "warnings": warnings,
                "strategy": strategy,
                "query": query_text,
                "limit": limit,
                "add_index": add_index,
                "upstream_status": status,
                "fetched_at": fetched_at,
                "upstream_raw": _json_safe(upstream) if debug else None,
                "items": items,
                "returned_count": len(items),
                "total_matched": _total_matched(upstream),
            }
    except requests.Timeout:
        return _upstream_error("条件选股上游请求超时", timeout=True)
    except requests.RequestException:
        return _upstream_error("条件选股上游连接失败")


__all__ = ["STRATEGY_QUERIES", "fetch_realtime_conditions", "resolve_q_to_strategy"]
