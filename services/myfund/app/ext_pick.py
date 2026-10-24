"""选股宝：五个角度的短清单。

因子角度按全市场分位筛，后一轮只和前一轮名单取交集。
趋势方向缓存每日标签，池子是沪深300 + 中证500，再按中期×近期九格收到最多 30 只。
用户看见的只有方法论、因子、股票清单。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sys
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

PICK_LIMIT = 30
TOP_PCT = 0.8
BOTTOM_PCT = 0.2
# fin-data 是内部服务，限制整个进程的日线并发，避免多个扫描请求打满上游。
TREND_CONCURRENCY = 16
TREND_TIMEOUT_SECONDS = 90
TREND_CACHE_MAXSIZE = 5000
_TREND_SEMAPHORE = asyncio.Semaphore(TREND_CONCURRENCY)
_TREND_CACHE: OrderedDict[tuple[str, str], dict[str, Any] | None] = OrderedDict()
_TREND_LOCKS: dict[tuple[str, str], tuple[asyncio.Lock, int]] = {}
_LOG = logging.getLogger(__name__)
_SH = ZoneInfo("Asia/Shanghai")
_UNAVAILABLE = "这次没能算完清单，请稍后再试。"
_TREND_UNIVERSE_UNAVAILABLE = "成分股数据暂时取不到，请稍后再试。"
_TREND_TIMEOUT = "这次扫描超时了，请稍后重试或改用趋势动量等角度。"
_A_SHARE_ONLY = "这个技能只覆盖 A 股，不出清单。"
_CLOSE_CONFIRM = (
    "没有单独的收盘确认，它并在趋势方向里。"
    "假突破、向下反转、上涨量能不足都在趋势方向的形态信号里。"
)

# 取数路径只留在服务端。响应、技能说明和下面的文案都不带这些字符串。
_FACTOR_VALUE_PATH = "/api/v1/findata/factor/value"
_STOCK_BASIC_PATH = "/api/v1/findata/stock/basic"
_BASIC_PARAMS = {"list_status": "L", "limit": 15000}
_INDEX_WEIGHT_PATH = "/api/v1/findata/index/weight"
_TREND_INDEXES = {"000300.SH": "沪深300", "000905.SH": "中证500"}

FactorFetcher = Callable[[str, str], Awaitable[Sequence[Mapping[str, Any]]]]
UniverseLoader = Callable[[], Awaitable[Sequence[Mapping[str, Any]]]]
BarsLoader = Callable[[str], Awaitable[Sequence[Mapping[str, Any]]]]

_TREND: Any = None

MEDIUM_ORDER = ("medium_up", "medium_down", "medium_flat")
RECENT_ORDER = ("recent_strong", "recent_weak", "recent_unclear")
CELLS = tuple((medium, recent) for medium in MEDIUM_ORDER for recent in RECENT_ORDER)

MEDIUM_LABEL = {
    "medium_up": "上升",
    "medium_down": "下降",
    "medium_flat": "震荡",
}
RECENT_LABEL = {
    "recent_strong": "偏强",
    "recent_weak": "偏弱",
    "recent_unclear": "不明确",
}
PHASE_LABEL = {
    "phase_ongoing": "持续中",
    "phase_new_turn": "新转向",
}
VOL_LABEL = {
    "vol_price_strong": "偏强待确认",
    "vol_price_weak": "偏弱",
    "vol_price_neutral": "震荡观察",
}
PATTERN_ORDER = (
    "pat_first_redk",
    "pat_breakout20",
    "pat_breakdown_false",
    "pat_reversal_up",
    "pat_reversal_down",
    "pat_pullback_trend",
    "pat_oversold_fix",
    "pat_weak_volume",
)
PATTERN_LABEL = {
    "pat_first_redk": "下跌后首次红K",
    "pat_breakout20": "20日高点突破",
    "pat_breakdown_false": "假突破",
    "pat_reversal_up": "向上反转",
    "pat_reversal_down": "向下反转",
    "pat_pullback_trend": "趋势回踩",
    "pat_oversold_fix": "超卖修复",
    "pat_weak_volume": "上涨量能不足",
}

_MEDIUM_INPUT = {
    "any": None,
    "不限": None,
    "up": "medium_up",
    "上升": "medium_up",
    "down": "medium_down",
    "下降": "medium_down",
    "flat": "medium_flat",
    "震荡": "medium_flat",
}
_RECENT_INPUT = {
    "any": None,
    "不限": None,
    "strong": "recent_strong",
    "偏强": "recent_strong",
    "weak": "recent_weak",
    "偏弱": "recent_weak",
    "unclear": "recent_unclear",
    "不明确": "recent_unclear",
}
_PHASE_INPUT = {
    "any": None,
    "不限": None,
    "ongoing": "phase_ongoing",
    "持续中": "phase_ongoing",
    "turn": "phase_new_turn",
    "新转向": "phase_new_turn",
}
_VOL_INPUT = {
    "any": None,
    "不限": None,
    "strong": "vol_price_strong",
    "偏强待确认": "vol_price_strong",
    "weak": "vol_price_weak",
    "偏弱": "vol_price_weak",
    "neutral": "vol_price_neutral",
    "震荡观察": "vol_price_neutral",
}
_PATTERN_INPUT = {
    "any": None,
    "不限": None,
    "first_redk": "pat_first_redk",
    "下跌后首次红k": "pat_first_redk",
    "breakout20": "pat_breakout20",
    "20日高点突破": "pat_breakout20",
    "breakdown_false": "pat_breakdown_false",
    "假突破": "pat_breakdown_false",
    "reversal_up": "pat_reversal_up",
    "向上反转": "pat_reversal_up",
    "reversal_down": "pat_reversal_down",
    "向下反转": "pat_reversal_down",
    "pullback_trend": "pat_pullback_trend",
    "趋势回踩": "pat_pullback_trend",
    "oversold_fix": "pat_oversold_fix",
    "超卖修复": "pat_oversold_fix",
    "weak_volume": "pat_weak_volume",
    "上涨量能不足": "pat_weak_volume",
}

_ANGLE_LINES = (
    ("红利价值", "留下分红厚、估值便宜、现金流扎实、负债又轻的。"),
    ("成长性价比", "留下利润和收入都在增长、赚钱效率高、价格相对五年成长不算贵的。"),
    ("趋势动量", "留下近一年和近一季都还在涨、趋势强度和换手也排在前面的。"),
    (
        "低波质量",
        "留下波动小、跟大盘不那么同起同落、同样波动下收益更好、赚钱效率和毛利率也高的。",
    ),
    (
        "趋势方向",
        "在沪深300 + 中证500 成分股里标中期方向、近期走势、变化过程、量价强弱和当天形态。",
    ),
)

# 方向 high：全市场分位前两成。low：后两成。positive：增速须大于零。
_ANGLES: dict[str, dict[str, Any]] = {
    "红利价值": {
        "methodology": (
            "按最近一个已公布的交易日，留下分红厚、估值便宜、现金流扎实、负债又轻的 A 股。"
            "这份清单不是买卖建议。"
        ),
        "factors": "股息率、盈利收益率、净资产/市值、现金流市值比、资产负债率。",
        "rounds": (
            ("dividend_yield_3y_avg", "high", False),
            ("earnings_to_price", "high", False),
            ("book_to_market", "high", False),
            ("ocf_to_market", "high", False),
            ("debt_asset_ratio", "low", False),
        ),
    },
    "成长性价比": {
        "methodology": (
            "按最近一个已公布的交易日，留下利润和收入都在增长、赚钱效率高、"
            "价格相对五年成长不算贵的 A 股。这份清单不是买卖建议。"
        ),
        "factors": "净利增速、营收增速、净资产收益率、五年成长性价比。",
        "rounds": (
            ("yoy_net_profit", "high", True),
            ("yoy_revenue", "high", True),
            ("roe_ttm", "high", False),
            ("pegh5", "high", False),
        ),
    },
    "趋势动量": {
        "methodology": (
            "按最近一个已公布的交易日，留下近一年和近一季都还在涨、"
            "趋势强度和换手也排在前面的 A 股。这份清单不是买卖建议。"
        ),
        "factors": "年动量、60日动量、阻力支撑相对强度、换手率。",
        "rounds": (
            ("return_252d", "high", False),
            ("return_63d", "high", False),
            ("rsrs", "high", False),
            ("avg_turnover_21d", "high", False),
        ),
    },
    "低波质量": {
        "methodology": (
            "按最近一个已公布的交易日，留下波动小、跟大盘不那么同起同落、"
            "同样波动下收益更好、赚钱效率和毛利率也高的 A 股。这份清单不是买卖建议。"
        ),
        "factors": "波动率、相对沪深300的贝塔、60日收益波动比、净资产收益率、毛利率。",
        "rounds": (
            ("return_std_21d", "low", False),
            ("beta_250d_000300", "low", False),
            ("sharpe_60d", "high", False),
            ("roe_ttm", "high", False),
            ("gpm_ttm", "high", False),
        ),
    },
}

_TREND_METHODOLOGY = (
    "按最近一个已完成日，标方向、变化、量价和当天形态。"
    "上升、下降、震荡，偏强、偏弱、不明确，以及假突破、向下反转、上涨量能不足都会留下。"
    "这份清单不是买卖建议。"
)
_TREND_FACTORS = "5日均线、20日均线、60日均线、60日均线相对20个交易日前的位置、近5日涨跌、五日量能比、当日形态。"
_OUT_OF_SCOPE = {
    "港股",
    "hk",
    "基金",
    "fund",
    "黄金",
    "白银",
    "黄金白银",
    "gold",
    "silver",
    "美股",
    "us",
}
_A_MARKETS = {"", "a", "cn", "a股", "沪深", "全a", "全a股", "sh", "sz", "bj"}
_EMPTY = "没有同时满足的股票"

router = APIRouter(prefix="/ext/v1", tags=["ext-pick"])


def universe_query() -> dict[str, Any]:
    """全 A 股列表的取数参数。不是指数成分，也不是连红K榜。"""
    return {"path": _STOCK_BASIC_PATH, "params": dict(_BASIC_PARAMS)}


def trend_module() -> Any:
    global _TREND
    if _TREND is not None:
        return _TREND
    scripts = Path(__file__).resolve().parent.parent / "templates" / "task_scripts"
    if str(scripts) not in sys.path:
        sys.path.append(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "myfund_stock_pick_trend_scan", scripts / "trend_scan.py"
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("趋势标签模块不可用")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    _TREND = module
    return module


def _finite(value: Any) -> float | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = float(str(value).replace(",", ""))
    except (TypeError, ValueError, OverflowError):
        return None
    if number != number or number in {float("inf"), float("-inf")}:  # noqa: PLR0124 -- NaN
        return None
    return number


def _clean(value: Any, limit: int = 40) -> str:
    text = " ".join(str(value).split()) if value is not None else ""
    return text[:limit]


def _display_code(ts_code: str) -> str:
    body = ts_code.split(".", 1)[0]
    return body if len(body) == 6 and body.isdigit() else ts_code


def _sort_key(ts_code: str) -> tuple[str, str]:
    return (_display_code(ts_code), ts_code)


def canonical_a_share(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return str(trend_module().stock_code(text, "cn"))
    except ValueError:
        return None


def _angle_prompt() -> str:
    lines = ["请选一个角度。", ""]
    lines.extend(f"{name}：{sentence}" for name, sentence in _ANGLE_LINES)
    return "\n".join(lines)


def _blocks(methodology: str, factors: str, stocks: str) -> str:
    return f"方法论\n{methodology}\n\n因子\n{factors}\n\n股票清单\n{stocks}"


def _parse_trade_date(raw: Any, now: datetime | None) -> str | None:
    text = str(raw or "").strip()
    if not text:
        current = now or datetime.now(_SH)
        return current.strftime("%Y%m%d")
    if len(text) != 8 or not text.isdigit():
        return None
    try:
        datetime.strptime(text, "%Y%m%d")  # noqa: DTZ007 -- 仅校验日期，不用于时间运算
    except ValueError:
        return None
    return text


def _lookup_choice(
    table: Mapping[str, str | None], raw: Any
) -> tuple[str | None, bool]:
    if raw is None:
        return None, True
    text = str(raw).strip()
    if not text:
        return None, True
    key = text.casefold()
    if key in table:
        return table[key], True
    if text in table:
        return table[text], True
    return None, False


def _parse_filters(args: Mapping[str, Any]) -> dict[str, str | None] | str:
    checks = (
        (
            "medium",
            ("medium", "filter_medium", "中期方向"),
            _MEDIUM_INPUT,
            "中期方向",
            "上升、下降、震荡",
        ),
        (
            "recent",
            ("recent", "filter_recent", "近期走势"),
            _RECENT_INPUT,
            "近期走势",
            "偏强、偏弱、不明确",
        ),
        (
            "phase",
            ("phase", "filter_phase", "变化过程"),
            _PHASE_INPUT,
            "变化过程",
            "持续中、新转向",
        ),
        (
            "volprice",
            ("volprice", "filter_volprice", "量价强弱"),
            _VOL_INPUT,
            "量价强弱",
            "偏强待确认、偏弱、震荡观察",
        ),
        (
            "pattern",
            ("pattern", "filter_pattern", "形态信号"),
            _PATTERN_INPUT,
            "形态信号",
            "下跌后首次红K、20日高点突破、假突破、向上反转、向下反转、趋势回踩、超卖修复、上涨量能不足",
        ),
    )
    chosen: dict[str, str | None] = {}
    for name, keys, table, title, options in checks:
        raw = None
        for key in keys:
            if key in args and args.get(key) not in (None, ""):
                raw = args.get(key)
                break
        value, ok = _lookup_choice(table, raw)
        if not ok:
            return f"{title}没有这个取值。可选：{options}。"
        chosen[name] = value
    return chosen


def _passers(
    items: Sequence[Mapping[str, Any]],
    *,
    direction: str,
    require_positive: bool,
) -> dict[str, str]:
    """全市场分位门槛。缺值剔除，不写成 0，也不在缩小后的池子里重算分位。"""
    found: dict[str, str] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        code = canonical_a_share(item.get("ts_code") or item.get("code"))
        if code is None:
            continue
        value = _finite(item.get("factor_value"))
        percentile = _finite(item.get("pct_rank"))
        if value is None or percentile is None:
            continue
        if require_positive and value <= 0:
            continue
        if direction == "high" and percentile < TOP_PCT:
            continue
        if direction == "low" and percentile > BOTTOM_PCT:
            continue
        name = _clean(item.get("name") or item.get("stock_name") or "")
        if code not in found or (name and not found[code]):
            found[code] = name
    return found


def _pattern_flags(raw: Any) -> dict[str, bool]:
    flags = {key: False for key in PATTERN_ORDER}
    if isinstance(raw, Mapping):
        for key in PATTERN_ORDER:
            flags[key] = bool(raw.get(key))
        for label, key in ((label, key) for key, label in PATTERN_LABEL.items()):
            if raw.get(label):
                flags[key] = True
        return flags
    if isinstance(raw, str):
        raw = [part for part in raw.replace("，", "、").split("、") if part.strip()]
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for part in raw:
            text = str(part).strip()
            if text in PATTERN_LABEL:
                flags[text] = True
            elif _PATTERN_INPUT.get(text):
                flags[str(_PATTERN_INPUT[text])] = True
    return flags


def label_bars(
    ts_code: str, name: str, bars: Sequence[Mapping[str, Any]]
) -> dict[str, Any] | None:
    """用趋势扫描的 analyze_bars 打五组标签。历史不足或量能算不出则不入选。"""
    code = canonical_a_share(ts_code)
    if code is None:
        return None
    try:
        result = trend_module().analyze_bars(list(bars))
    except (TypeError, ValueError):
        return None
    labels = result.get("labels") or []
    if len(labels) < 4 or any(label is None for label in labels[:4]):
        return None
    patterns = (
        result.get("patterns") if isinstance(result.get("patterns"), Mapping) else {}
    )
    return {
        "ts_code": code,
        "name": _clean(name),
        "medium": labels[0],
        "recent": labels[1],
        "phase": labels[2],
        "volprice": labels[3],
        "patterns": {key: bool(patterns.get(key)) for key in PATTERN_ORDER},
    }


def _normalize_labeled(row: Mapping[str, Any]) -> dict[str, Any] | None:
    code = canonical_a_share(row.get("ts_code") or row.get("code"))
    if code is None:
        return None
    medium = str(row.get("medium") or "")
    recent = str(row.get("recent") or "")
    phase = str(row.get("phase") or "")
    volprice = str(row.get("volprice") or "")
    if medium not in MEDIUM_LABEL or recent not in RECENT_LABEL:
        return None
    if phase not in PHASE_LABEL or volprice not in VOL_LABEL:
        return None
    return {
        "ts_code": code,
        "name": _clean(row.get("name") or ""),
        "medium": medium,
        "recent": recent,
        "phase": phase,
        "volprice": volprice,
        "patterns": _pattern_flags(row.get("patterns")),
    }


def select_trend_rows(
    rows: Sequence[Mapping[str, Any]],
    filters: Mapping[str, str | None],
    *,
    limit: int = PICK_LIMIT,
) -> list[dict[str, Any]]:
    """先收下全部已标 A 股，再收口。

    五个筛选都是不限时，按中期×近期九格轮流取，格内按代码排序。
    空格不从别的格补。任一筛选有具体值时，先取交集，再按代码取满。
    """
    prepared: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        item = _normalize_labeled(row)
        if item is None or item["ts_code"] in seen:
            continue
        seen.add(item["ts_code"])
        prepared.append(item)

    def matches(item: Mapping[str, Any]) -> bool:
        if filters.get("medium") and item["medium"] != filters["medium"]:
            return False
        if filters.get("recent") and item["recent"] != filters["recent"]:
            return False
        if filters.get("phase") and item["phase"] != filters["phase"]:
            return False
        if filters.get("volprice") and item["volprice"] != filters["volprice"]:
            return False
        pattern = filters.get("pattern")
        return not (pattern and not item["patterns"].get(pattern))

    matched = [item for item in prepared if matches(item)]
    pinned = any(
        filters.get(key) for key in ("medium", "recent", "phase", "volprice", "pattern")
    )
    if pinned:
        matched.sort(key=lambda item: _sort_key(item["ts_code"]))
        return matched[:limit]

    groups: dict[tuple[str, str], list[dict[str, Any]]] = {cell: [] for cell in CELLS}
    for item in matched:
        groups[(item["medium"], item["recent"])].append(item)
    for cell in CELLS:
        groups[cell].sort(key=lambda item: _sort_key(item["ts_code"]))

    picked: list[dict[str, Any]] = []
    indexes = {cell: 0 for cell in CELLS}
    while len(picked) < limit:
        progressed = False
        for cell in CELLS:
            bucket = groups[cell]
            index = indexes[cell]
            if index >= len(bucket):
                continue
            picked.append(bucket[index])
            indexes[cell] = index + 1
            progressed = True
            if len(picked) >= limit:
                break
        if not progressed:
            break
    return picked


def _pattern_text(flags: Mapping[str, bool]) -> str:
    names = [PATTERN_LABEL[key] for key in PATTERN_ORDER if flags.get(key)]
    return "、".join(names) if names else "无"


def _trend_methodology(filters: Mapping[str, str | None]) -> tuple[str, set[str]]:
    hidden: set[str] = set()
    pins: list[str] = []
    mapping = (
        ("medium", MEDIUM_LABEL, "中期方向"),
        ("recent", RECENT_LABEL, "近期走势"),
        ("phase", PHASE_LABEL, "变化过程"),
        ("volprice", VOL_LABEL, "量价强弱"),
        ("pattern", PATTERN_LABEL, "形态信号"),
    )
    for key, labels, title in mapping:
        chosen = filters.get(key)
        if not chosen:
            continue
        hidden.add(key if key != "pattern" else "pattern")
        pins.append(f"{title}只留下{labels[str(chosen)]}")
    if not pins:
        return _TREND_METHODOLOGY, hidden
    text = (
        "按最近一个已完成日，标方向、变化、量价和当天形态。"
        + "。".join(pins)
        + "。这份清单不是买卖建议。"
    )
    return text, hidden


def _render_factor_list(codes: Sequence[str], names: Mapping[str, str]) -> str:
    if not codes:
        return _EMPTY
    lines = []
    for code in codes:
        display = _display_code(code)
        name = names.get(code) or ""
        lines.append(f"{display} {name}".rstrip())
    return "\n".join(lines)


def _render_trend_list(rows: Sequence[Mapping[str, Any]], hidden: set[str]) -> str:
    if not rows:
        return _EMPTY
    columns = [
        ("代码", "code"),
        ("名称", "name"),
        ("中期方向", "medium"),
        ("近期走势", "recent"),
        ("变化过程", "phase"),
        ("量价强弱", "volprice"),
        ("形态信号", "pattern"),
    ]
    visible = [column for column in columns if column[1] not in hidden]
    lines = ["  ".join(title for title, _key in visible)]
    for row in rows:
        display = {
            "code": _display_code(row["ts_code"]),
            "name": row["name"] or _display_code(row["ts_code"]),
            "medium": MEDIUM_LABEL[row["medium"]],
            "recent": RECENT_LABEL[row["recent"]],
            "phase": PHASE_LABEL[row["phase"]],
            "volprice": VOL_LABEL[row["volprice"]],
            "pattern": _pattern_text(row["patterns"]),
        }
        lines.append("  ".join(display[key] for _title, key in visible))
    return "\n".join(lines)


def _out_of_scope(angle: str, market: str) -> bool:
    if angle.casefold() in _OUT_OF_SCOPE or angle in _OUT_OF_SCOPE:
        return True
    return bool(
        market and market.casefold() not in _A_MARKETS and market not in _A_MARKETS
    )


async def _default_factor_fetcher(
    factor_key: str, trade_date: str
) -> list[Mapping[str, Any]]:
    from .proxy import _proxy_get

    payload = await _proxy_get(
        _FACTOR_VALUE_PATH,
        {
            "factor_name": factor_key,
            "trade_date": trade_date,
            "with_pct": True,
        },
        timeout=60,
    )
    items = payload.get("items") if isinstance(payload, Mapping) else None
    if not isinstance(items, list):
        raise LookupError("factor payload")  # noqa: TRY004 -- 保持既有取数异常类型
    return [item for item in items if isinstance(item, Mapping)]


async def _default_universe_loader() -> list[dict[str, str]]:
    from .proxy import _proxy_get

    query = universe_query()
    payload = await _proxy_get(query["path"], query["params"], timeout=60)
    items = payload.get("items") if isinstance(payload, Mapping) else None
    if not isinstance(items, list):
        raise LookupError("universe payload")  # noqa: TRY004 -- 保持既有取数异常类型
    stocks: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, Mapping):
            continue
        code = canonical_a_share(item.get("ts_code") or item.get("code"))
        if code is None or code in seen:
            continue
        seen.add(code)
        stocks.append({"ts_code": code, "name": _clean(item.get("name") or "", 40)})
    return stocks


def _completed_day(now: datetime) -> datetime:
    current = now.astimezone(_SH)
    if (current.hour, current.minute) >= (15, 0):
        return current
    return current - timedelta(days=1)


async def _default_trend_universe_loader() -> tuple[
    list[dict[str, str]], dict[str, str]
]:
    """两个指数各取最新一期；任一个不可用都失败，不回退到全 A 股。"""
    from .proxy import _proxy_get

    query = universe_query()
    *payloads, basic = await asyncio.gather(
        *(
            _proxy_get(
                _INDEX_WEIGHT_PATH,
                {"index_code": index_code, "limit": 10000},
                timeout=10,
            )
            for index_code in _TREND_INDEXES
        ),
        _proxy_get(query["path"], query["params"], timeout=10),
        return_exceptions=True,
    )
    # 名称只是补充信息；请求失败、返回异常或缺项时仍扫描原成分池。
    basic_items = basic.get("items") if isinstance(basic, Mapping) else None
    names: dict[str, str] = {}
    if isinstance(basic_items, list):
        for item in basic_items:
            if not isinstance(item, Mapping):
                continue
            code = canonical_a_share(item.get("ts_code") or item.get("code"))
            if code:
                names[code] = _clean(item.get("name"))

    stocks: dict[str, dict[str, str]] = {}
    dates: dict[str, str] = {}
    for index_code, payload in zip(_TREND_INDEXES, payloads, strict=True):
        items = payload.get("items") if isinstance(payload, Mapping) else None
        if not isinstance(items, list) or not items:
            raise LookupError("index constituents unavailable")
        dated = [
            (item, _parse_trade_date(item["trade_date"], None))
            for item in items
            if isinstance(item, Mapping)
            and item.get("trade_date")
            and item.get("index_code") == index_code
        ]
        latest = max((day for _, day in dated if day), default=None)
        if latest is None:
            raise LookupError("index constituent date unavailable")
        members = {}
        for item, day in dated:
            if day != latest:
                continue
            code = canonical_a_share(item.get("con_code"))
            if code:
                members[code] = {"ts_code": code, "name": names.get(code, "")}
        if not members:
            raise LookupError("index constituents unavailable")
        stocks.update(members)
        dates[index_code] = latest
    return list(stocks.values()), dates


async def _default_bars_loader(ts_code: str, now: datetime) -> list[Mapping[str, Any]]:
    from .proxy import _proxy_get

    module = trend_module()
    end = _completed_day(now).date()
    start = end - timedelta(days=max(200, (60 + 40) * 2))
    payload = await _proxy_get(
        module.DAILY,
        {
            "ts_code": ts_code,
            "start_date": start.strftime("%Y%m%d"),
            "end_date": end.strftime("%Y%m%d"),
        },
        timeout=60,
    )
    items = payload.get("items") if isinstance(payload, Mapping) else None
    if not isinstance(items, list):
        raise LookupError("bars payload")  # noqa: TRY004 -- 保持既有取数异常类型
    return module.normalize_bars(items, ts_code, start, end)


async def _fill_names(
    names: dict[str, str],
    codes: Sequence[str],
    universe_loader: UniverseLoader | None,
) -> None:
    if all(names.get(code) for code in codes) or universe_loader is None:
        return
    try:
        stocks = await universe_loader()
    except Exception:  # noqa: BLE001 -- 名称补全失败不影响清单
        return
    for stock in stocks:
        if not isinstance(stock, Mapping):
            continue
        code = canonical_a_share(stock.get("ts_code") or stock.get("code"))
        name = _clean(stock.get("name") or "")
        if code and name and not names.get(code):
            names[code] = name


async def _run_factor_angle(
    spec: Mapping[str, Any],
    trade_date: str,
    factor_fetcher: FactorFetcher,
    universe_loader: UniverseLoader | None,
) -> str:
    chosen: set[str] | None = None
    names: dict[str, str] = {}
    for factor_key, direction, require_positive in spec["rounds"]:
        try:
            items = await factor_fetcher(factor_key, trade_date)
        except Exception:  # noqa: BLE001 -- 外部取数失败统一返回可读提示
            return _UNAVAILABLE
        passed = _passers(
            items, direction=str(direction), require_positive=bool(require_positive)
        )
        if chosen is None:
            chosen = set(passed)
        else:
            chosen &= set(passed)
        for code, name in passed.items():
            if name and not names.get(code):
                names[code] = name
    ordered = sorted(chosen or (), key=_sort_key)[:PICK_LIMIT]
    await _fill_names(names, ordered, universe_loader)
    return _blocks(
        str(spec["methodology"]),
        str(spec["factors"]),
        _render_factor_list(ordered, names),
    )


async def _label_universe(
    stocks: Sequence[Mapping[str, Any]],
    bars_loader: BarsLoader,
    trade_date: str,
) -> list[dict[str, Any]]:
    async def label(stock: Mapping[str, Any]) -> dict[str, Any] | None:
        code = canonical_a_share(stock.get("ts_code") or stock.get("code"))
        if code is None:
            return None
        try:
            row = await _cached_trend_label(code, trade_date, bars_loader)
        except Exception:  # noqa: BLE001 -- 单股失败不影响其余候选
            # 不输出上游异常正文，避免把 URL 或凭证带进日志。
            _LOG.debug("trend stock skipped code=%s day=%s", code, trade_date)
            return None
        return {**row, "name": _clean(stock.get("name"))} if row is not None else None

    rows = await asyncio.gather(*(label(stock) for stock in stocks))
    return [row for row in rows if row is not None]


async def _cached_trend_label(
    code: str, trade_date: str, bars_loader: BarsLoader
) -> dict[str, Any] | None:
    key = (code, trade_date)
    # 同一事件循环里注册/计数没有 await；最后一个使用者退出时移除锁，避免锁表增长。
    lock, users = _TREND_LOCKS.get(key, (asyncio.Lock(), 0))
    _TREND_LOCKS[key] = (lock, users + 1)
    try:
        async with lock:
            if key in _TREND_CACHE:
                _TREND_CACHE.move_to_end(key)
                _LOG.debug("trend cache hit code=%s day=%s", code, trade_date)
                return _TREND_CACHE[key]
            _LOG.debug("trend cache miss code=%s day=%s", code, trade_date)
            async with _TREND_SEMAPHORE:
                bars = await bars_loader(code)
                # 缓存标签而非日线，命中时也省掉指标计算；名称不属于每日标签。
                row = label_bars(code, "", bars)
            _TREND_CACHE[key] = row
            while len(_TREND_CACHE) > TREND_CACHE_MAXSIZE:
                _TREND_CACHE.popitem(last=False)
            return row
    finally:
        _, users = _TREND_LOCKS[key]
        if users == 1:
            del _TREND_LOCKS[key]
        else:
            _TREND_LOCKS[key] = (lock, users - 1)


async def _run_trend(
    args: Mapping[str, Any],
    *,
    universe_loader: UniverseLoader | None,
    bars_loader: BarsLoader | None,
    labeled_rows: Sequence[Mapping[str, Any]] | None,
    now: datetime,
) -> str:
    parsed = _parse_filters(args)
    if isinstance(parsed, str):
        return parsed
    trade_date = _completed_day(now).strftime("%Y%m%d")
    if labeled_rows is None:
        try:
            if universe_loader is None:
                stocks, dates = await _default_trend_universe_loader()
                pool = "沪深300 + 中证500 成分股"
                date_text = "、".join(
                    f"{_TREND_INDEXES[code]} {day}" for code, day in dates.items()
                )
            else:
                stocks = list(await universe_loader())
                pool, date_text = "注入候选池", "未提供"
            if not stocks:
                raise LookupError("empty trend universe")
        except Exception:  # noqa: BLE001 -- 成分缺失必须快速失败，不能回退全市场
            _LOG.warning("trend constituent data unavailable; scan aborted")
            return _TREND_UNIVERSE_UNAVAILABLE
        pool_size = len({stock["ts_code"] for stock in stocks})
        if bars_loader is None:

            async def bars_loader(
                ts_code: str, _now: datetime = now
            ) -> list[Mapping[str, Any]]:
                return await _default_bars_loader(ts_code, _now)

        try:
            labeled = await _label_universe(stocks, bars_loader, trade_date)
        except Exception:  # noqa: BLE001 -- 计算异常返回可读提示
            return _UNAVAILABLE
    else:
        labeled = list(labeled_rows)
        pool, date_text = "注入标签池", "未提供"
        pool_size = len({row.get("ts_code") for row in labeled})
    picked = select_trend_rows(labeled, parsed, limit=PICK_LIMIT)
    methodology, hidden = _trend_methodology(parsed)
    methodology = (
        f"在{pool}（去重 {pool_size} 只）里扫描。"
        f"成分数据日期：{date_text}；日线截止日期：{trade_date}。" + methodology
    )
    return _blocks(methodology, _TREND_FACTORS, _render_trend_list(picked, hidden))


async def run_pick(
    args: Mapping[str, Any] | None = None,
    *,
    factor_fetcher: FactorFetcher | None = None,
    universe_loader: UniverseLoader | None = None,
    bars_loader: BarsLoader | None = None,
    labeled_rows: Sequence[Mapping[str, Any]] | None = None,
    now: datetime | None = None,
) -> str:
    """直接算一份清单。不走按次付费，也不写盯盘。"""
    payload = dict(args or {})
    angle = _clean(payload.get("angle") or payload.get("风格") or "", limit=40)
    market = _clean(payload.get("market") or "", limit=20)
    if _out_of_scope(angle, market):
        return _A_SHARE_ONLY
    if angle in {"收盘确认", "收盘"}:
        return _CLOSE_CONFIRM
    if not angle:
        return _angle_prompt()
    if angle == "趋势方向":
        try:
            return await asyncio.wait_for(
                _run_trend(
                    payload,
                    universe_loader=universe_loader,
                    bars_loader=bars_loader,
                    labeled_rows=labeled_rows,
                    now=now or datetime.now(_SH),
                ),
                timeout=TREND_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            _LOG.warning(
                "trend scan timed out budget_seconds=%s", TREND_TIMEOUT_SECONDS
            )
            return _TREND_TIMEOUT
    spec = _ANGLES.get(angle)
    if spec is None:
        return _angle_prompt()
    trade_date = _parse_trade_date(payload.get("trade_date"), now)
    if trade_date is None:
        return "交易日应为 8 位数字。"
    fetcher = factor_fetcher or _default_factor_fetcher
    return await _run_factor_angle(spec, trade_date, fetcher, universe_loader)


def _read_object(raw: bytes) -> dict[str, Any] | str:
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        return "请求内容无法识别。"
    if not isinstance(data, dict):
        return "请求内容无法识别。"
    return data


@router.post("/pick")
async def pick(request: Request) -> JSONResponse:
    data = _read_object(await request.body())
    text = data if isinstance(data, str) else await run_pick(data)
    return JSONResponse({"text": text}, headers={"Cache-Control": "no-store"})
