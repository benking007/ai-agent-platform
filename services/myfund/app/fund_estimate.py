# -*- coding: utf-8 -*-
"""场外基金净值估算引擎：策略路由 + ETF 联接血缘 + 数据源降级。"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable
from urllib.parse import quote

from . import config
from .db import get_conn
from .proxy import _client
from .quotes import now_iso, parse_ts
from .returns import nav_change as _nav_change
from .returns import period_returns as _period_returns
from .returns import to_nav_points

logger = logging.getLogger(__name__)

IFUND_BASE = os.getenv("MYFUND_IFUND_BASE", "http://127.0.0.1:8003").rstrip("/")
DISCLAIMER = "净值估算仅供参考，实际涨跌幅以基金公司公布为准，不构成投资建议"

NAV_STALE_SECONDS = 3600
REALTIME_QUOTES_TTL_SECONDS = 3.0

STRATEGIES = (
    "etf_linkage",
    "passive",
    "enhanced",
    "sector",
    "equity",
    "bond",
    "money",
    "gold",
    "qdii",
    "fof",
    "none",
)

_EMPTY_BREAKDOWN = {
    "top10": None,
    "industry": None,
    "market_adj": None,
    "bond": None,
    "cash": None,
    "fx": None,
}

_INDEX_ALIASES: list[tuple[tuple[str, ...], str]] = [
    (("沪深300", "hs300", "csi300"), "sh000300"),
    (("中证500", "csi500"), "sh000905"),
    (("中证1000", "csi1000"), "sh000852"),
    (("中证800",), "sh000906"),
    (("上证50",), "sh000016"),
    (("创业板",), "sz399006"),
    (("上证指数", "上证综指"), "sh000001"),
    (("中证转债",), "sh000832"),
    (("中证白酒", "白酒指数"), "sz399997"),
    (("中证银行",), "sz399986"),
    (("恒生",), "hkHSI"),
    (("纳斯达克100", "nasdaq100"), "usNDX"),
    (("纳斯达克", "nasdaq"), "usNDX"),
    (("标普500", "s&p 500", "spx"), "usSPX"),
    (("国债指数", "上证国债"), "sh000012"),
    (("企债指数",), "sh000013"),
]

# 申万 2021 一级 31 行业。已有 Tencent 实时代码的沿用 399；其余走 801xxx.SI（sector/sw）。
_SW_INDEX = {
    "农林牧渔": "801010.SI",
    "基础化工": "801030.SI",
    "钢铁": "801040.SI",
    "有色金属": "801050.SI",
    "电子": "sz399811",
    "家用电器": "801110.SI",
    "食品饮料": "sz399997",
    "纺织服饰": "801130.SI",
    "轻工制造": "801140.SI",
    "医药生物": "sz399989",
    "公用事业": "801160.SI",
    "交通运输": "801170.SI",
    "房地产": "801180.SI",
    "商贸零售": "801200.SI",
    "社会服务": "801210.SI",
    "综合": "801230.SI",
    "建筑材料": "801710.SI",
    "建筑装饰": "801720.SI",
    "电力设备": "sz399808",
    "国防军工": "801740.SI",
    "计算机": "sz399996",
    "传媒": "801760.SI",
    "通信": "sz399813",
    "银行": "sz399986",
    "非银金融": "sz399975",
    "汽车": "sz399637",
    "机械设备": "801890.SI",
    "煤炭": "801950.SI",
    "石油石化": "801960.SI",
    "环保": "801970.SI",
    "美容护理": "801980.SI",
}
_SW_INDEX_ALIASES = {
    "化工": "801030.SI",
    "电气设备": "sz399808",
    "证券": "sz399975",
    "非银": "sz399975",
}
_SW_REALTIME_ALIAS = {
    "食品饮料": "sz399997",
    "医药生物": "sz399989",
    "银行": "sz399986",
    "非银金融": "sz399975",
    "电子": "sz399811",
    "计算机": "sz399996",
    "通信": "sz399813",
    "电力设备": "sz399808",
    "汽车": "sz399637",
}
_CN_TZ = timezone(timedelta(hours=8))
_UNSET = object()
_ERROR_WINDOW = 20
_BIAS_APPLY_MIN_N = 5
_ENHANCED_THETA = 0.70

# 仅作估算缓存 TTL 的轻量兜底；精确交易日仍由 iFund trade-dates/latest 锚定。
_CN_HOLIDAY_DATES = frozenset(
    {
        date(2026, 1, 1),
        date(2026, 2, 16),
        date(2026, 2, 17),
        date(2026, 2, 18),
        date(2026, 4, 6),
        date(2026, 5, 1),
        date(2026, 6, 19),
        date(2026, 9, 25),
        date(2026, 10, 1),
        date(2026, 10, 2),
        date(2026, 10, 3),
        date(2026, 10, 5),
        date(2026, 10, 6),
        date(2026, 10, 7),
    }
)


def est_stale_seconds(now: datetime | None = None) -> int:
    """返回估算缓存 TTL：A 股盘中 90 秒，其余时段 1 小时。"""
    current = now or datetime.now(_CN_TZ)
    if current.tzinfo is None:
        current = current.replace(tzinfo=_CN_TZ)
    else:
        current = current.astimezone(_CN_TZ)
    if current.weekday() >= 5 or current.date() in _CN_HOLIDAY_DATES:
        return 3600
    current_time = current.time()
    in_morning = time(9, 30) <= current_time <= time(11, 30)
    in_afternoon = time(13, 0) <= current_time <= time(15, 0)
    return 90 if in_morning or in_afternoon else 3600


_REALTIME_QUOTES_CACHE: dict[tuple[str, ...], tuple[float, dict[str, dict]]] = {}


def clear_realtime_quotes_cache() -> None:
    """清空行情短 TTL 缓存；测试或服务热切换时可显式调用。"""
    _REALTIME_QUOTES_CACHE.clear()


def _copy_quote_map(quotes: dict[str, dict]) -> dict[str, dict]:
    # 调用方会给 quotes 注入行业指数等字段，不能让其修改缓存里的对象。
    return {key: dict(row) for key, row in quotes.items()}


_MONEY_KW = ("货币", "余额宝", "理财货币")
_GOLD_KW = ("黄金", "商品", "白银", "原油")
_QDII_KW = ("qdii", "纳斯达克", "标普500", "恒生", "全球股票", "德国", "dax")
_FOF_KW = ("fof", "基金中基金")
_BOND_KW = ("纯债", "短债", "中债", "信用债", "利率债", "国债", "转债", "债券")
_ENHANCED_KW = ("增强",)
_SECTOR_KW = (
    "白酒",
    "医药",
    "银行",
    "证券",
    "新能源",
    "消费",
    "行业",
    "主题",
    "芯片",
    "人工智能",
    "军工",
    "地产",
    "传媒",
)
_PASSIVE_KW = ("etf联接", "指数联接", "联接", "指数")
_BROAD_INDEX_KW = ("沪深300", "中证500", "中证1000", "中证800", "上证50", "创业板", "上证指数")


def _num(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(n):
        return None
    return n


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        n = _num(value)
        return None if n is None else int(n)


def _pct(value: Any) -> float | None:
    """把持仓占比统一成 0–100 的百分点。"""
    n = _num(value)
    if n is None:
        return None
    if 0 < abs(n) <= 1.5:
        return n * 100.0
    return n


def _as_frac(pct: float | None) -> float:
    if pct is None:
        return 0.0
    return pct / 100.0 if abs(pct) > 1.5 else pct


def bare_code(code: str) -> str:
    raw = (code or "").strip()
    body = re.sub(r"^(sh|sz|bj|hk|us)", "", raw, flags=re.I)
    body = body.split(".")[0]
    digits = "".join(ch for ch in body if ch.isdigit())
    return digits.zfill(6) if digits else body


def to_of_code(code: str) -> str:
    raw = (code or "").strip()
    if "." in raw:
        return raw.upper()
    digits = bare_code(raw)
    if len(digits) == 6 and digits[0] in "56":
        return f"{digits}.SH"
    if len(digits) == 6 and digits[0] == "1":
        return f"{digits}.SZ"
    return f"{digits}.OF"


def to_stock_symbol(asset_code: str) -> str | None:
    digits = "".join(ch for ch in (asset_code or "") if ch.isdigit())
    if len(digits) == 6:
        if digits[0] in "569":
            return f"sh{digits}"
        if digits[0] in "48":
            return f"bj{digits}"
        return f"sz{digits}"
    if len(digits) == 5:
        return f"hk{digits}"
    return None


def to_etf_qq_symbol(etf_code: str) -> str | None:
    """场内 ETF → 腾讯 qt 前缀：5 开头沪市 sh，1 开头深市 sz。"""
    raw = (etf_code or "").strip().lower()
    if raw.startswith(("sh", "sz")):
        digits = "".join(ch for ch in raw[2:] if ch.isdigit())
        prefix = raw[:2]
    else:
        digits = "".join(ch for ch in raw if ch.isdigit())
        prefix = ""
    if len(digits) != 6:
        return None
    if digits[0] == "5":
        return f"sh{digits}"
    if digits[0] == "1":
        return f"sz{digits}"
    if prefix in ("sh", "sz"):
        return f"{prefix}{digits}"
    return None


def _lower(text: str | None) -> str:
    return (text or "").strip().lower()


def classify_strategy(
    name: str = "",
    fund_type: str = "",
    ai: dict | None = None,
    benchmark: str = "",
    holdings: list | None = None,
    position_stock: float | None = None,
    position_bond: float | None = None,
    fund_class: str = "",
) -> str:
    """名称 + 类型 + AI + 基准 + 持仓集中度 → 策略路由名。

    fund_class：iFund /api/fund/list 的权威类型（股票型/混合型/债券型/货币型/QDII/指数型-*），
    优先于关键词推断；缺失时回退名称关键词兜底。
    """
    n = _lower(name)
    bm = _lower(benchmark)
    kind = _lower((ai or {}).get("fund_kind") if isinstance(ai, dict) else "")
    ftype = _lower(fund_type)
    blob = f"{n} {bm} {ftype}"
    fc = _lower(fund_class or "")

    # 权威类型优先（iFund list type）
    if fc:
        if fc.startswith("货币"):
            return "money"
        if fc.startswith("债券"):
            return "bond"
        if fc.startswith("qdii"):
            return "qdii"
        if "fof" in fc:
            return "fof"
        if fc.startswith("指数") or "指数" in fc:
            if any(k in n for k in _ENHANCED_KW):
                return "enhanced"
            if "海外" in fc or any(k in n for k in ("纳指", "标普", "恒生", "日经", "德国", "dax")):
                return "qdii"
            if any(k in n for k in _GOLD_KW) or any(k in bm for k in _GOLD_KW):
                return "gold"
            if any(k in n for k in _SECTOR_KW) and any(
                k in n for k in ("指数", "主题", "行业", "lof")
            ):
                return "sector"
            return "passive"

    if any(k in n or k in ftype for k in _MONEY_KW):
        return "money"
    if any(k in n or k in bm for k in _GOLD_KW) or "au99" in bm:
        return "gold"
    if "fof" in n or any(k in n for k in _FOF_KW):
        return "fof"
    if any(k in n or k in ftype for k in _QDII_KW):
        return "qdii"
    if any(k in n for k in _BOND_KW) and "混合" not in n and "股票" not in n:
        return "bond"
    if any(k in n for k in _ENHANCED_KW):
        return "enhanced"
    if any(k in n for k in _SECTOR_KW) and (
        kind == "sector" or any(k in n for k in ("指数", "主题", "行业", "lof"))
    ):
        return "sector"
    if kind == "sector" and any(k in n for k in ("指数", "主题", "行业")):
        return "sector"
    if any(k in n for k in _PASSIVE_KW) and any(k in n or k in bm for k in _BROAD_INDEX_KW):
        return "passive"
    if any(k in n for k in ("etf联接", "指数联接")) and "增强" not in n:
        return "passive"
    if any(k in n for k in ("指数", "etf")) and "增强" not in n and "混合" not in n:
        if any(k in n for k in _SECTOR_KW):
            return "sector"
        return "passive"
    if (position_bond or 0) >= 70 and (position_stock or 0) < 15:
        return "bond"
    if (position_stock or 0) >= 20 or (holdings and any(
        (h.get("holding_type") or "") == "stock" for h in holdings if isinstance(h, dict)
    )):
        return "equity"
    if "混合" in n or "股票" in n:
        return "equity"
    return "none"


def parse_index_symbol(text: str | None) -> str | None:
    blob = _lower(text)
    if not blob:
        return None
    for keys, symbol in _INDEX_ALIASES:
        if any(k in blob for k in keys):
            return symbol
    return None


def parse_nav_date(value: Any) -> date | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    digits = re.sub(r"[^0-9]", "", raw)
    if len(digits) >= 8:
        try:
            return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8]))
        except ValueError:
            return None
    return None


def format_nav_date(value: date | None) -> str | None:
    return value.isoformat() if value else None


def compute_period_returns(
    rows: list[dict],
    *,
    as_of: date | None = None,
) -> dict[str, float | None]:
    """用累计净值算 3/6/12 月收益率。委托 ``app.returns.period_returns``。"""
    points = to_nav_points(rows, nav_field="accum_nav", fallback=("nav", "unit_nav"))
    return _period_returns(points, as_of=as_of, months=(3, 6, 12))


def compute_nav_change(rows: list[dict]) -> dict[str, Any]:
    """最近两个交易日的单位净值涨跌。优先 unit_nav。委托 ``app.returns.nav_change``。"""
    points = to_nav_points(rows, nav_field="unit_nav", fallback=("accum_nav", "nav"))
    out = _nav_change(points)
    if out.get("nav_date") is None:
        return out
    last_d = parse_nav_date(out["nav_date"])
    unit_last = None
    acc_last = None
    for row in reversed(rows):
        if not isinstance(row, dict):
            continue
        if parse_nav_date(row.get("nav_date") or row.get("date")) == last_d:
            unit_last = _num(row.get("unit_nav"))
            acc_last = _num(
                row.get("accum_nav") if row.get("accum_nav") is not None else row.get("nav")
            )
            break
    out["unit_nav"] = unit_last if unit_last is not None else out.get("nav")
    out["accum_nav"] = acc_last
    return out


def _today() -> date:
    return datetime.now(_CN_TZ).date()


def _date_matches_trade_anchor(d: date | None, latest: str | None) -> bool:
    """行情日期是否锚定最近交易日；latest 为 None 时退回「==今天且工作日」。"""
    if d is None:
        return False
    if latest:
        anchor = parse_nav_date(latest)
        return anchor is not None and d == anchor
    return d == _today() and d.weekday() < 5


def _quarter_end(text: str) -> date | None:
    raw = str(text or "").strip()
    m = re.match(r"(\d{4})Q([1-4])", raw, flags=re.IGNORECASE)
    if not m:
        return None
    year, qn = int(m.group(1)), int(m.group(2))
    end_m = qn * 3
    last_day = 30 if end_m in (4, 6, 9, 11) else 31
    if end_m == 2:
        last_day = 29 if year % 4 == 0 else 28
    try:
        return date(year, end_m, last_day)
    except ValueError:
        return date(year, end_m, 28)


def holdings_age_days(holdings: list, today: date | None = None) -> int | None:
    """持仓陈旧天数。优先真实披露日；无日期返回 None（未知，不默认 60）。"""
    today = today or _today()
    found: list[date] = []
    for h in holdings or []:
        if not isinstance(h, dict):
            continue
        for key in ("ann_date", "report_date", "end_date", "holdings_asof"):
            parsed = parse_nav_date(h.get(key))
            if parsed:
                found.append(parsed)
        q = _quarter_end(str(h.get("quarter") or h.get("period") or ""))
        if q is not None:
            found.append(q)
    if not found:
        return None
    return max(0, (today - max(found)).days)


def empty_estimate(
    code: str,
    *,
    name: str = "",
    strategy: str = "none",
    nav_prev: float | None = None,
    nav_date: str | None = None,
    source: str | None = None,
    error: str | None = None,
) -> dict:
    return {
        "code": bare_code(code),
        "name": name,
        "nav_prev": nav_prev,
        "nav_date": nav_date,
        "est_nav": None,
        "est_change_pct": None,
        "est_time": None,
        "strategy": strategy,
        "breakdown": dict(_EMPTY_BREAKDOWN),
        "alpha": None,
        "confidence": 0.0,
        "bias": None,
        "bias_n": None,
        "disclaimer": DISCLAIMER,
        "source": source,
        "asof": now_iso(),
        "error": error,
    }


def _chg(quote: dict | None) -> float | None:
    if not quote:
        return None
    return _num(
        quote.get("change_percent")
        if quote.get("change_percent") is not None
        else quote.get("change_pct")
    )


def _quote_time(quotes: Iterable[dict | None]) -> str | None:
    for q in quotes:
        if isinstance(q, dict) and q.get("time"):
            return str(q.get("time"))
    return now_iso()


def _weighted_stock_return(
    holdings: list[dict],
    quotes: dict[str, dict],
) -> tuple[float | None, float]:
    """Σ p_i r_i / Σ p_i ；权重为 hold_ratio（百分点）。"""
    num = 0.0
    den = 0.0
    for h in holdings:
        if (h.get("holding_type") or "stock") not in ("stock", "", None):
            continue
        w = _holding_weight_pct(h)
        sym = to_stock_symbol(str(h.get("asset_code") or ""))
        r = _chg(quotes.get(sym or ""))
        if w is None or w <= 0 or r is None:
            continue
        num += w * r
        den += w
    if den <= 0:
        return None, 0.0
    return num / den, den


def _industry_return(
    holdings: list[dict],
    quotes: dict[str, dict],
    market_r: float | None,
) -> float | None:
    buckets: dict[str, float] = {}
    for h in holdings:
        sw = (h.get("sw_l1") or "").strip()
        w = _holding_weight_pct(h) or 0.0
        if not sw or w <= 0:
            continue
        buckets[sw] = buckets.get(sw, 0.0) + w
    if not buckets:
        return market_r
    num = 0.0
    den = 0.0
    for sw, w in buckets.items():
        r = _sw_quote_return(sw, quotes)
        if r is None:
            r = market_r
        if r is None:
            continue
        num += w * r
        den += w
    if den <= 0:
        return market_r
    return num / den


def _sw_quote_return(sw: str, quotes: dict[str, dict]) -> float | None:
    name = (sw or "").strip()
    if not name:
        return None
    candidates = [
        _SW_INDEX.get(name),
        _SW_INDEX_ALIASES.get(name),
        _SW_REALTIME_ALIAS.get(name),
        name,
    ]
    for key in candidates:
        if not key:
            continue
        r = _chg(quotes.get(key))
        if r is not None:
            return r
    return None


def _quote_trade_date(quotes: dict[str, dict]) -> date | None:
    for q in quotes.values():
        if not isinstance(q, dict):
            continue
        raw = q.get("time") or q.get("trade_date")
        if not raw:
            continue
        dt = parse_ts(str(raw))
        if dt is not None:
            return dt.astimezone(_CN_TZ).date()
        d = parse_nav_date(raw)
        if d:
            return d
    return None


def _inject_sw_quotes(quotes: dict[str, dict], payload: dict | None) -> None:
    for item in _items(payload):
        ts = str(item.get("ts_code") or "").strip()
        name = str(item.get("name") or "").strip()
        pct = _num(item.get("pct_change") if item.get("pct_change") is not None else item.get("pct_chg"))
        if pct is None:
            continue
        row = {
            "symbol": ts or name,
            "change_percent": pct,
            "time": item.get("trade_date") or item.get("time"),
        }
        if ts:
            quotes.setdefault(ts, row)
        if name:
            quotes.setdefault(name, row)
            mapped = _SW_INDEX.get(name) or _SW_INDEX_ALIASES.get(name)
            if mapped:
                quotes.setdefault(mapped, row)


def _style_proxy(holdings: list[dict], benchmark: str, name: str) -> str:
    parsed = parse_index_symbol(f"{benchmark} {name}")
    if parsed:
        return parsed
    codes = [str(h.get("asset_code") or "") for h in holdings if isinstance(h, dict)]
    if codes and all(c.startswith(("30", "68")) for c in codes if c):
        return "sz399006"
    if codes and sum(1 for c in codes if c.startswith(("00", "30"))) >= len(codes) / 2:
        return "sh000905"
    return "sh000300"


def _asset_code_of(row: dict) -> str:
    raw = str(
        row.get("asset_code")
        or row.get("symbol")
        or row.get("ts_code")
        or row.get("stk_code")
        or ""
    )
    digits = "".join(ch for ch in raw if ch.isdigit())
    if len(digits) >= 6:
        return digits[-6:]
    return digits or raw.strip()


def _latest_portfolio_rows(rows: list[dict]) -> list[dict]:
    """只保留一期持仓：优先最新完整披露（>=20 只），否则退回最新一期。"""
    dated = [r for r in rows if isinstance(r, dict)]
    if not dated:
        return []
    by_end: dict[str, list[dict]] = {}
    for r in dated:
        key = str(r.get("end_date") or r.get("ann_date") or "")
        by_end.setdefault(key, []).append(r)
    if not by_end:
        return dated
    keys = sorted((k for k in by_end if k), reverse=True)
    if not keys:
        return dated
    latest = by_end[keys[0]]
    if len(latest) >= 20:
        return latest
    for key in keys:
        if len(by_end[key]) >= 20:
            return by_end[key]
    return latest


def _holding_weight_pct(h: dict) -> float | None:
    """已归一化持仓用百分点；未标记的仍走 _pct 兼容小数。"""
    raw = h.get("hold_ratio")
    if raw is None:
        raw = h.get("stk_mkv_ratio")
    if h.get("_ratio_is_pct"):
        return _num(raw)
    return _pct(raw)


def _normalize_holding(row: dict, *, tushare: bool = False) -> dict:
    code = _asset_code_of(row)
    if tushare:
        ratio = _num(row.get("stk_mkv_ratio") if row.get("stk_mkv_ratio") is not None else row.get("hold_ratio"))
    else:
        ratio = _pct(row.get("hold_ratio") if row.get("hold_ratio") is not None else row.get("stk_mkv_ratio"))
    return {
        "asset_code": code,
        "name": str(row.get("name") or row.get("stk_name") or row.get("asset_name") or ""),
        "hold_ratio": ratio,
        "sw_l1": str(row.get("sw_l1") or row.get("industry") or row.get("industry_name") or "").strip(),
        "holding_type": str(row.get("holding_type") or "stock") or "stock",
        "ann_date": row.get("ann_date"),
        "report_date": row.get("report_date"),
        "end_date": row.get("end_date"),
        "quarter": row.get("quarter") or row.get("period"),
        "_ratio_is_pct": True,
    }


def merge_full_holdings(
    ifund_rows: list[dict] | None,
    tushare_rows: list[dict] | None,
    position_stock: float | None = None,
) -> list[dict]:
    """兼容历史离线合并测试；生产估算主链路已不再调用 Tushare 持仓。"""
    s_eq = _as_frac(position_stock) if position_stock is not None else 0.0
    merged: dict[str, dict] = {}
    ts_mapped = [
        _normalize_holding(r, tushare=True)
        for r in _latest_portfolio_rows(tushare_rows or [])
        if isinstance(r, dict)
    ]
    ts_mapped = [h for h in ts_mapped if h.get("asset_code")]
    ts_sum = sum(_num(h.get("hold_ratio")) or 0.0 for h in ts_mapped)
    if s_eq > 0 and ts_sum >= 80.0:
        for h in ts_mapped:
            if h.get("hold_ratio") is not None:
                h["hold_ratio"] = float(h["hold_ratio"]) * s_eq
    for h in ts_mapped:
        merged[str(h["asset_code"])] = h
    for raw in ifund_rows or []:
        if not isinstance(raw, dict):
            continue
        h = _normalize_holding(raw)
        key = str(h.get("asset_code") or "")
        if not key:
            continue
        if key in merged:
            if h.get("hold_ratio") is not None:
                merged[key]["hold_ratio"] = h["hold_ratio"]
            if h.get("sw_l1"):
                merged[key]["sw_l1"] = h["sw_l1"]
            for field in ("ann_date", "report_date", "end_date", "quarter", "name"):
                if h.get(field) and not merged[key].get(field):
                    merged[key][field] = h[field]
        else:
            merged[key] = h
    return list(merged.values())


def regress_fund_beta(
    nav_rows: list[dict] | None,
    index_rows: list[dict] | None,
    *,
    min_n: int = 20,
) -> float | None:
    """基金日收益对沪深300回归得 beta；样本不足返回 None。"""
    nav_map: dict[date, float] = {}
    for row in nav_rows or []:
        if not isinstance(row, dict):
            continue
        d = parse_nav_date(row.get("nav_date") or row.get("date"))
        v = _num(row.get("unit_nav") if row.get("unit_nav") is not None else (
            row.get("accum_nav") if row.get("accum_nav") is not None else row.get("nav")
        ))
        if d and v and v > 0:
            nav_map[d] = v
    idx_map: dict[date, float] = {}
    for row in index_rows or []:
        if not isinstance(row, dict):
            continue
        d = parse_nav_date(row.get("trade_date") or row.get("nav_date") or row.get("date"))
        if d is None:
            continue
        pct = _num(row.get("pct_chg") if row.get("pct_chg") is not None else row.get("pct_change"))
        if pct is not None:
            idx_map[d] = pct / 100.0
            continue
        close = _num(row.get("close"))
        pre = _num(row.get("pre_close"))
        if close and pre and pre > 0:
            idx_map[d] = close / pre - 1.0
    dates = sorted(nav_map)
    fund_rets: list[float] = []
    mkt_rets: list[float] = []
    for i in range(1, len(dates)):
        d1 = dates[i]
        if d1 not in idx_map:
            continue
        prev = nav_map[dates[i - 1]]
        if prev <= 0:
            continue
        fund_rets.append(nav_map[d1] / prev - 1.0)
        mkt_rets.append(idx_map[d1])
    n = len(fund_rets)
    if n < min_n:
        return None
    mean_f = sum(fund_rets) / n
    mean_m = sum(mkt_rets) / n
    var_m = sum((x - mean_m) ** 2 for x in mkt_rets)
    if var_m < 1e-12:
        return None
    cov = sum((f - mean_f) * (m - mean_m) for f, m in zip(fund_rets, mkt_rets))
    beta = cov / var_m
    return max(-0.5, min(3.0, beta))


def load_estimate_error_stats(code: str, limit: int = _ERROR_WINDOW) -> dict:
    """近 N 条 fund_estimate_error 聚合：bias / mae / hit_rate / n。"""
    empty = {"bias": None, "bias_n": 0, "mae": None, "hit_rate": None}
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT est_pct, actual_pct, err FROM fund_estimate_error
                WHERE code = ? AND date IS NOT NULL
                ORDER BY date DESC LIMIT ?
                """,
                (bare_code(code), limit),
            ).fetchall()
    except Exception:  # noqa: BLE001
        return empty
    if not rows:
        return empty
    errs = [_num(r["err"]) for r in rows]
    errs = [e for e in errs if e is not None]
    if not errs:
        return empty
    hits = 0
    usable = 0
    for r in rows:
        est = _num(r["est_pct"])
        act = _num(r["actual_pct"])
        if est is None or act is None:
            continue
        usable += 1
        if est * act > 0 or (est == 0 and act == 0):
            hits += 1
    n = len(errs)
    return {
        "bias": sum(errs) / n,
        "bias_n": n,
        "mae": sum(abs(e) for e in errs) / n,
        "hit_rate": (hits / usable) if usable else None,
    }


def insert_estimate_error(
    code: str,
    day: str,
    est_pct: float,
    actual_pct: float,
) -> bool:
    """写入估算误差；同 code+date 幂等（不覆盖）。err = est_pct - actual_pct。"""
    raw_code = bare_code(code)
    day_s = str(day or "").strip()[:10]
    if not raw_code or not day_s:
        return False
    err = float(est_pct) - float(actual_pct)
    try:
        with get_conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO fund_estimate_error(code, date, est_pct, actual_pct, err)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(code, date) DO NOTHING
                """,
                (raw_code, day_s, float(est_pct), float(actual_pct), err),
            )
            return cur.rowcount > 0
    except Exception as exc:  # noqa: BLE001
        logger.info("insert_estimate_error skip %s %s: %s", raw_code, day_s, exc)
        return False


def maybe_write_estimate_error(code: str, est: dict, actual_pct: float | None, actual_date: str | None) -> bool:
    est_pct = _num((est or {}).get("est_change_pct"))
    if est_pct is None or actual_pct is None or not actual_date:
        return False
    est_day = None
    est_t = None
    est_time = (est or {}).get("est_time")
    if est_time:
        dt = parse_ts(str(est_time))
        if dt is not None:
            local = dt.astimezone(_CN_TZ)
            est_day = local.date()
            est_t = local.time()
    nav_d = parse_nav_date(actual_date)
    if est_day is None or nav_d is None:
        return False
    # 盘中同日估算 vs 官方日涨跌会污染 bias；仅收盘后或对 T-1 写入。
    if est_day == nav_d:
        if est_t is None or est_t < time(15, 0):
            return False
    elif est_day != nav_d + timedelta(days=1):
        return False
    return insert_estimate_error(code, nav_d.isoformat(), est_pct, float(actual_pct))


def _confidence_from_stats(
    *,
    base: float,
    tau: int,
    error_stats: dict | None,
) -> float:
    age = max(0.0, 1.0 - 0.3 * (float(tau) / 120.0))
    conf = base * age
    stats = error_stats or {}
    n = int(stats.get("bias_n") or 0)
    if n >= _BIAS_APPLY_MIN_N:
        mae = _num(stats.get("mae"))
        hit = _num(stats.get("hit_rate"))
        if mae is not None:
            conf *= max(0.5, min(1.0, 1.0 - mae / 2.0))
        if hit is not None:
            conf *= 0.6 + 0.4 * max(0.0, min(1.0, hit))
    return max(0.0, min(1.0, conf))


def _finalize(
    code: str,
    name: str,
    strategy: str,
    nav_prev: float | None,
    nav_date: str | None,
    r_est: float | None,
    breakdown: dict,
    *,
    alpha: float | None,
    confidence: float,
    source: str | None,
    est_time: str | None,
    extra_note: str | None = None,
    bias: float | None = None,
    bias_n: int | None = None,
) -> dict:
    disclaimer = DISCLAIMER
    if extra_note:
        disclaimer = f"{DISCLAIMER}；{extra_note}"
    est_nav = None
    if r_est is not None and nav_prev is not None:
        est_nav = round(nav_prev * (1.0 + r_est / 100.0), 6)
    return {
        "code": bare_code(code),
        "name": name,
        "nav_prev": nav_prev,
        "nav_date": nav_date,
        "est_nav": est_nav,
        "est_change_pct": None if r_est is None else round(r_est, 4),
        "est_time": est_time or now_iso(),
        "strategy": strategy,
        "breakdown": {**_EMPTY_BREAKDOWN, **breakdown},
        "alpha": alpha,
        "confidence": round(confidence, 4),
        "bias": None if bias is None else round(float(bias), 4),
        "bias_n": bias_n,
        "disclaimer": disclaimer,
        "source": source,
        "asof": now_iso(),
        "error": None,
    }


def apply_strategy(
    strategy: str,
    *,
    name: str,
    benchmark: str,
    holdings: list[dict],
    quotes: dict[str, dict],
    position_stock: float | None,
    position_bond: float | None,
    position_cash: float | None,
    nav_prev: float | None,
    nav_date: str | None,
    code: str,
    source: str | None,
    gold_chg: float | None = None,
    gold_actual_fallback: bool = False,
    etf_chg: float | None = None,
    fx_chg: float | None = None,
    weekly_yield: float | None = None,
    yield_chg: float | None = None,
    ytm: float | None = None,
    child_returns: list[tuple[float, float]] | None = None,
    fund_beta: float | None = None,
    error_stats: dict | None = None,
    as_of: date | None = None,
) -> dict:
    """纯计算：给定行情与持仓，按策略出估算。r_* 均为百分点。"""
    s_eq = _as_frac(position_stock)
    b = _as_frac(position_bond)
    c = _as_frac(position_cash)
    if s_eq <= 0 and b <= 0 and c <= 0:
        if strategy == "passive":
            s_eq, c = (0.92, 0.08) if "联接" in name else (0.995, 0.005)
        elif strategy == "gold":
            s_eq, c = 0.95, 0.05
        elif strategy in ("qdii", "enhanced"):
            s_eq, c = 0.92, 0.08
        elif strategy == "bond":
            b, c = 0.95, 0.05
        elif strategy == "money":
            c = 1.0
        elif strategy in ("sector", "equity"):
            s_eq = 0.80
            c = 0.10
            b = 0.10

    r_cash = 0.0
    market_sym = "sh000300"
    r_market = _chg(quotes.get(market_sym))
    index_sym = parse_index_symbol(f"{benchmark} {name}") or market_sym
    r_index = _chg(quotes.get(index_sym))
    if r_index is None:
        r_index = r_market
    r_bond_idx = _chg(quotes.get("sh000012"))
    r_cb = _chg(quotes.get("sh000832"))
    r_top, p_top_pct = _weighted_stock_return(holdings, quotes)
    p_top = p_top_pct / 100.0
    r_ind = _industry_return(holdings, quotes, r_market if r_market is not None else r_index)
    est_time = _quote_time(quotes.values())
    extra = None

    if strategy == "etf_linkage":
        if etf_chg is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="跟踪 ETF 行情不可用",
            )
        r_est = etf_chg * 0.95
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"market_adj": round(r_est, 4)},
            alpha=1.0, confidence=0.9, source=source, est_time=est_time,
            extra_note="跟踪 ETF 实时价估算",
        )

    if strategy == "passive":
        w_stock = 0.92 if "联接" in name else 0.995
        if "etf" in _lower(name) and "联接" not in name:
            w_stock = 0.995
        if position_stock is not None and position_stock > 1:
            w_stock = min(0.995, max(0.80, s_eq))
        w_cash = max(0.0, 1.0 - w_stock)
        if r_index is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="跟踪指数行情不可用",
            )
        r_est = w_stock * r_index + w_cash * r_cash
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"market_adj": round(w_stock * r_index, 4), "cash": round(w_cash * r_cash, 4)},
            alpha=1.0, confidence=0.85, source=source, est_time=est_time,
        )

    if strategy == "enhanced":
        theta = _ENHANCED_THETA
        if r_index is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="基准指数行情不可用",
            )
        active = 0.0
        if r_top is not None:
            active = theta * (r_top - r_index)
        r_est = r_index + active
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"top10": None if r_top is None else round(active, 4), "market_adj": round(r_index, 4)},
            alpha=1.0,
            confidence=0.75 if r_top is not None else 0.55,
            source=source, est_time=est_time,
        )

    if strategy == "sector":
        if s_eq <= 0:
            s_eq = 0.90
        r_eq = None
        if r_top is not None and r_ind is not None and s_eq > 0:
            rest = max(0.0, s_eq - p_top)
            r_eq = (p_top * r_top + rest * r_ind) / s_eq
        elif r_top is not None:
            r_eq = r_top
        elif r_ind is not None:
            r_eq = r_ind
        elif r_index is not None:
            r_eq = r_index
        if r_eq is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="行业/重仓行情不可用",
            )
        kappa = 0.2
        market_adj = 0.0
        if r_market is not None and r_ind is not None:
            market_adj = kappa * (r_market - r_ind)
        r_bond = r_bond_idx or 0.0
        r_est = r_eq * s_eq + r_bond * b + r_cash * c + market_adj
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {
                "top10": None if r_top is None else round(r_top * p_top, 4),
                "industry": None if r_ind is None else round((r_eq * s_eq) - (r_top * p_top if r_top is not None else 0), 4),
                "market_adj": round(market_adj, 4),
                "bond": round(r_bond * b, 4),
                "cash": round(r_cash * c, 4),
            },
            alpha=1.0, confidence=0.7, source=source, est_time=est_time,
        )

    if strategy == "equity":
        tau = holdings_age_days(holdings, today=as_of)
        alpha = 1.0
        # 未知披露日不套用默认 60 天陈旧惩罚
        alpha_rest = 1.0 if tau is None else max(0.7, 1.0 - tau / 180.0)
        proxy_sym = _style_proxy(holdings, benchmark, name)
        r_proxy = _chg(quotes.get(proxy_sym))
        if r_proxy is None:
            r_proxy = r_index
        r_rest = _industry_return(holdings, quotes, None)
        if r_rest is None:
            r_rest = r_proxy
        if r_top is None and r_rest is None and r_index is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="重仓股与代理指数行情均不可用",
            )
        stock_part = (r_top * p_top) if r_top is not None else 0.0
        rest_eq = max(0.0, s_eq - p_top)
        rest_part = rest_eq * (r_rest if r_rest is not None else 0.0) * alpha_rest
        bond_part = b * (r_bond_idx or 0.0)
        cash_part = c * r_cash
        r_base = stock_part + rest_part + bond_part + cash_part
        coverage = (p_top / s_eq) if s_eq > 0 else 0.0
        if s_eq > 0 and coverage >= 0.6:
            kappa = 0.0
        elif s_eq > 0:
            kappa = min(0.5, max(0.0, 1.0 - coverage))
        else:
            kappa = 0.0
        ref = r_rest if r_rest is not None else r_proxy
        market_adj = 0.0
        if r_market is not None:
            if fund_beta is not None and r_index is not None:
                market_adj = kappa * fund_beta * (r_market - r_index)
            elif ref is not None:
                market_adj = kappa * (r_market - ref)
        r_est = r_base + market_adj
        stats = error_stats or {}
        bias = _num(stats.get("bias"))
        bias_n = int(stats.get("bias_n") or 0)
        if bias is not None and bias_n >= _BIAS_APPLY_MIN_N:
            r_est = r_est - bias
        base_conf = 0.65 if r_top is not None else 0.4
        confidence = _confidence_from_stats(
            base=base_conf, tau=0 if tau is None else tau, error_stats=stats
        )
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {
                "top10": round(stock_part, 4),
                "industry": round(rest_part, 4),
                "market_adj": round(market_adj, 4),
                "bond": round(bond_part, 4),
                "cash": round(cash_part, 4),
            },
            alpha=round(alpha, 4),
            confidence=confidence,
            source=source, est_time=est_time,
            bias=bias, bias_n=bias_n if bias_n else None,
        )

    if strategy == "gold":
        r_g = gold_chg if gold_chg is not None else _chg(quotes.get("hf_XAU"))
        if r_g is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="黄金行情不可用",
            )
        w_gold = 0.95 if position_stock is None else max(0.8, 1.0 - c)
        r_est = w_gold * r_g
        fx_part = 0.0
        if gold_actual_fallback:
            # 非交易时段（周末/盘后）：无当日金价，展示最近交易日实际净值涨幅
            extra = "非交易时段·最近交易日实际涨幅"
        if "qdii" in _lower(name) or "伦敦" in name:
            if fx_chg is not None:
                fx_part = fx_chg
                r_est = w_gold * (r_g + fx_part)
                extra = "估算基于最近可得行情"
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"top10": round(w_gold * r_g, 4), "fx": round(fx_part, 4), "cash": round(c * r_cash, 4)},
            alpha=1.0, confidence=0.8, source=source, est_time=est_time, extra_note=extra,
        )

    if strategy == "qdii":
        overseas_sym = parse_index_symbol(f"{benchmark} {name}") or "hkHSI"
        r_ov = _chg(quotes.get(overseas_sym))
        if r_ov is None:
            r_ov = r_index
        if r_ov is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="海外基准行情不可用",
            )
        w_eq = s_eq if s_eq > 0 else 0.90
        w_fx = min(0.25, max(0.0, 1.0 - w_eq))
        fx_part = fx_chg or 0.0
        r_est = w_eq * r_ov + w_fx * fx_part
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"market_adj": round(w_eq * r_ov, 4), "fx": round(fx_part, 4)},
            alpha=1.0, confidence=0.6, source=source, est_time=est_time,
            extra_note="估算基于最近可得行情",
        )

    if strategy == "fof":
        if child_returns:
            den = sum(w for w, _ in child_returns) or 0.0
            r_est = (sum(w * r for w, r in child_returns) / den) if den else None
            if r_est is None:
                return empty_estimate(
                    code, name=name, strategy=strategy, nav_prev=nav_prev,
                    nav_date=nav_date, source=source, error="底层基金估算不可用",
                )
            return _finalize(
                code, name, strategy, nav_prev, nav_date, r_est,
                {"top10": round(r_est, 4)},
                alpha=1.0, confidence=0.55, source=source, est_time=est_time,
            )
        # 季报穿透到股票时按权益兜底
        return apply_strategy(
            "equity",
            name=name, benchmark=benchmark, holdings=holdings, quotes=quotes,
            position_stock=position_stock, position_bond=position_bond,
            position_cash=position_cash, nav_prev=nav_prev, nav_date=nav_date,
            code=code, source=source,
            fund_beta=fund_beta, error_stats=error_stats, as_of=as_of,
        )

    if strategy == "bond":
        if "转债" in name:
            if r_cb is None:
                return empty_estimate(
                    code, name=name, strategy=strategy, nav_prev=nav_prev,
                    nav_date=nav_date, source=source, error="中证转债行情不可用",
                )
            w = 0.95
            r_est = w * r_cb
            return _finalize(
                code, name, strategy, nav_prev, nav_date, r_est,
                {"bond": round(r_est, 4)},
                alpha=1.0, confidence=0.75, source=source, est_time=est_time,
            )
        if "指数" in name and r_bond_idx is not None:
            w = 0.95
            r_est = w * r_bond_idx
            return _finalize(
                code, name, strategy, nav_prev, nav_date, r_est,
                {"bond": round(r_est, 4)},
                alpha=1.0, confidence=0.7, source=source, est_time=est_time,
            )
        duration = 4.0
        if "7-10" in name or "7－10" in name:
            duration = 7.5
        elif "1-3" in name or "短债" in name:
            duration = 2.0
        if yield_chg is not None:
            carry = (ytm or 2.0) / 365.0
            r_est = -duration * yield_chg * 100.0 + carry
            return _finalize(
                code, name, strategy, nav_prev, nav_date, r_est,
                {"bond": round(r_est, 4)},
                alpha=1.0, confidence=0.6, source=source, est_time=est_time,
            )
        if r_bond_idx is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="债市代理行情不可用",
            )
        r_est = 0.95 * r_bond_idx
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"bond": round(r_est, 4)},
            alpha=1.0, confidence=0.5, source=source, est_time=est_time,
        )

    if strategy == "money":
        if weekly_yield is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="七日年化不可用",
            )
        r_est = weekly_yield / 365.0
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"cash": round(r_est, 6)},
            alpha=1.0, confidence=0.9, source=source, est_time=now_iso(),
        )

    return empty_estimate(
        code, name=name, strategy=strategy or "none", nav_prev=nav_prev,
        nav_date=nav_date, source=source, error="未识别策略",
    )


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


async def _soft_get(url: str, params: dict | None = None, timeout: float = 8.0) -> Any:
    try:
        resp = await _client().get(url, params=params, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        logger.info("fund http skip %s: %s", url, exc)
        return None
    if resp.status_code >= 400:
        logger.info("fund http %s -> %s", url, resp.status_code)
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def _items(payload: Any) -> list:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("items", "holdings", "records", "data"):
        raw = payload.get(key)
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict)]
    return []


class FundDataClient:
    """iFund + fin-data 只读客户端；失败返回 None，不抛给调用方。"""

    def __init__(self, ifund_base: str | None = None, fin_base: str | None = None):
        self.ifund_base = (ifund_base or IFUND_BASE).rstrip("/")
        self.fin_base = (fin_base or config.FIN_DATA_BASE_URL).rstrip("/")
        self._latest_trade_date_memo: str | None | object = _UNSET
        self._latest_trade_date_memo_day: date | None = None
        self._latest_trade_date_lock = asyncio.Lock()

    async def latest_trade_date(self) -> str | None:
        """iFund /api/trade-dates/latest → YYYY-MM-DD；失败 None。按 CN 日历日失效。"""
        today = _today()
        if (
            self._latest_trade_date_memo is not _UNSET
            and self._latest_trade_date_memo_day == today
        ):
            return self._latest_trade_date_memo  # type: ignore[return-value]
        async with self._latest_trade_date_lock:
            if (
                self._latest_trade_date_memo is not _UNSET
                and self._latest_trade_date_memo_day == today
            ):
                return self._latest_trade_date_memo  # type: ignore[return-value]
            data = await _soft_get(f"{self.ifund_base}/api/trade-dates/latest")
            out: str | None = None
            if isinstance(data, dict):
                parsed = parse_nav_date(data.get("trade_date"))
                if parsed:
                    out = parsed.isoformat()
            self._latest_trade_date_memo = out
            self._latest_trade_date_memo_day = today
            return out

    async def ifund_detail(self, code: str) -> dict | None:
        data = await _soft_get(f"{self.ifund_base}/api/fund/{quote(bare_code(code), safe='')}")
        return data if isinstance(data, dict) and data.get("name") else None

    async def ifund_holdings(self, code: str) -> dict | None:
        data = await _soft_get(
            f"{self.ifund_base}/api/fund/{quote(bare_code(code), safe='')}/holdings",
            {"limit": 200},
        )
        return data if isinstance(data, dict) else None

    async def ifund_class(self, code: str) -> dict | None:
        """iFund /api/fund/list 的权威类型（type=股票型/混合型/债券型/货币型/QDII/指数型-*）+ 仓位。"""
        try:
            data = await _soft_get(
                f"{self.ifund_base}/api/fund/list",
                {"keyword": quote(bare_code(code), safe=""), "limit": 1},
            )
        except Exception:  # noqa: BLE001
            return None
        items = None
        if isinstance(data, dict):
            items = data.get("items") or data.get("list") or []
        elif isinstance(data, list):
            items = data
        if not items:
            return None
        target = bare_code(code)
        for it in items:
            if isinstance(it, dict) and str(it.get("code")) == target:
                return {
                    "type": str(it.get("type") or ""),
                    "position_stock": it.get("position_stock"),
                    "position_bond": it.get("position_bond"),
                }
        return None

    async def etf_linkage(self, code: str) -> str | None:
        """iFund /api/fund/{code}/linkage → etf_code；404/失败返回 None。"""
        data = await _soft_get(
            f"{self.ifund_base}/api/fund/{quote(bare_code(code), safe='')}/linkage"
        )
        if not isinstance(data, dict):
            return None
        etf = str(data.get("etf_code") or "").strip()
        return etf or None

    async def etf_realtime_change(self, etf_code: str) -> float | None:
        """ETF 二级市场涨幅（腾讯 qt / fin-data realtime），锚定最近交易日。

        行情 time 日期 == latest_trade_date() 才接受；接口失败时退回「==今天且工作日」。
        裸码无前缀时按 5→sh / 1→sz 补腾讯 symbol。
        """
        sym = to_etf_qq_symbol(etf_code)
        if not sym:
            return None
        quotes = await self.realtime_quotes([sym])
        q = quotes.get(sym)
        if not q:
            return None
        raw = q.get("time") or q.get("trade_date")
        d = None
        if raw:
            dt = parse_ts(str(raw))
            if dt is not None:
                d = dt.astimezone(_CN_TZ).date()
            else:
                d = parse_nav_date(raw)
        latest = await self.latest_trade_date()
        if not _date_matches_trade_anchor(d, latest):
            return None
        last = _num(q.get("last"))
        if last is not None and last <= 0:
            return None
        return _chg(q)

    async def ifund_nav(self, code: str, limit: int = 400) -> dict | None:
        data = await _soft_get(
            f"{self.ifund_base}/api/fund/{quote(bare_code(code), safe='')}/nav",
            {"limit": limit},
        )
        return data if isinstance(data, dict) else None

    async def tushare_nav(self, ts_code: str, limit: int = 400) -> dict | None:
        data = await _soft_get(
            f"{self.fin_base}/api/v1/tushare/fund/nav",
            {"ts_code": ts_code, "limit": limit},
            timeout=12.0,
        )
        return data if isinstance(data, dict) else None

    async def fund_dividends(self, ts_code: str, limit: int = 100) -> list[dict]:
        """Tushare fund/div 分红记录（已实施）。返回 [{'ex_date': 'YYYYMMDD', 'div_cash': float}, ...]。"""
        try:
            data = await _soft_get(
                f"{self.fin_base}/api/v1/tushare/fund/div",
                {"ts_code": ts_code, "limit": limit},
                timeout=12.0,
            )
        except Exception:  # noqa: BLE001
            return []
        items = []
        if isinstance(data, dict):
            items = data.get("items") or []
        out = []
        for it in items:
            if not isinstance(it, dict) or str(it.get("div_proc") or "") != "实施":
                continue
            cash = _num(it.get("div_cash"))
            if cash is None or cash <= 0:
                continue
            out.append({"ex_date": str(it.get("ex_date") or ""), "div_cash": cash})
        return out

    async def tushare_index_daily(
        self,
        ts_code: str,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 180,
    ) -> dict | None:
        end = end_date or _today().strftime("%Y%m%d")
        start = start_date or (_today() - timedelta(days=max(limit, 120) * 2)).strftime("%Y%m%d")
        data = await _soft_get(
            f"{self.fin_base}/api/v1/tushare/index/quote/daily",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": limit},
            timeout=12.0,
        )
        return data if isinstance(data, dict) else None

    async def tushare_sw_daily(
        self,
        *,
        trade_date: str | None = None,
        ts_code: str | None = None,
    ) -> dict | None:
        params: dict[str, str] = {}
        if trade_date:
            params["trade_date"] = trade_date
        if ts_code:
            params["ts_code"] = ts_code
        if not params:
            params["trade_date"] = _today().strftime("%Y%m%d")
        data = await _soft_get(
            f"{self.fin_base}/api/v1/tushare/index/sector/sw",
            params,
            timeout=12.0,
        )
        return data if isinstance(data, dict) else None

    async def realtime_quotes(self, symbols: Iterable[str]) -> dict[str, dict]:
        parts = sorted({str(s or "").strip() for s in symbols if str(s or "").strip()})
        if not parts:
            return {}
        cache_key = tuple(parts)
        now = _time.monotonic()
        cached = _REALTIME_QUOTES_CACHE.get(cache_key)
        if cached and now - cached[0] <= REALTIME_QUOTES_TTL_SECONDS:
            return _copy_quote_map(cached[1])
        out: dict[str, dict] = {}
        chunk_size = 12
        for i in range(0, len(parts), chunk_size):
            chunk = parts[i : i + chunk_size]
            data = await _soft_get(
                f"{self.fin_base}/api/v1/realtime/quotes",
                {"symbols": ",".join(chunk)},
                timeout=12.0,
            )
            for row in _items(data):
                key = str(row.get("symbol") or "").strip()
                if key:
                    out[key] = row
        _REALTIME_QUOTES_CACHE[cache_key] = (_time.monotonic(), _copy_quote_map(out))
        return _copy_quote_map(out)

    async def precious_metal_change(self) -> float | None:
        data = await _soft_get(
            f"{self.fin_base}/api/v1/realtime/precious-metals",
            {"products": "hf_XAU"},
        )
        if not isinstance(data, dict):
            return None
        items = data.get("items")
        if isinstance(items, list) and items:
            return _num(items[0].get("change_percent"))
        blob = data.get("data")
        if isinstance(blob, dict) and isinstance(blob.get("hf_XAU"), dict):
            return _num(blob["hf_XAU"].get("change_percent"))
        return None

    async def sge_gold_change(self) -> float | None:
        """上金所现货黄金 AU9999 涨幅（15:00 收盘口径），锚定最近交易日。

        国内黄金 ETF/ETF 联接跟踪 AU9999。date == latest_trade_date() 才接受并
        upsert gold_close_cache；接口失败时退回「==今天且工作日」。
        非交易日实时失败则读 gold_close_cache；无缓存返回 None（caller 回退）。
        """
        latest = await self.latest_trade_date()
        data = await _soft_get(
            f"{self.fin_base}/api/v1/realtime/sge",
            {"products": "AU9999"},
            timeout=10.0,
        )
        if not isinstance(data, dict):
            return _gold_cache_fallback("AU9999", latest)
        items = data.get("items")
        if not (isinstance(items, list) and items):
            return _gold_cache_fallback("AU9999", latest)
        it = items[0]
        raw_date = str(it.get("date") or "")
        d = parse_nav_date(raw_date)
        if not _date_matches_trade_anchor(d, latest):
            return _gold_cache_fallback("AU9999", latest)
        cp = _num(it.get("change_percent"))
        if cp is None:
            return _gold_cache_fallback("AU9999", latest)
        upsert_gold_close_cache("AU9999", d.isoformat(), float(cp))
        return cp

    async def autd_gold_change(self) -> float | None:
        """黄金 T+D 涨幅（15:30 收盘口径），锚定最近交易日。

        上海金黄金 ETF/联接按此口径。date 校验同 sge（最近交易日，失败退回今天）。
        数据源 change_percent 常为空，用 current_price/last_close 自行计算。
        15:30 收盘后快照定格为收盘价并缓存；夜盘（21:00-02:30）快照为夜盘实时价，
        与净值锚点（15:30 收盘）不符，优先 gold_close_cache，再回落 _TD_CLOSE_CACHE。
        """
        latest = await self.latest_trade_date()
        data = await _soft_get(
            f"{self.fin_base}/api/v1/realtime/precious-metals",
            {"products": "gds_AUTD"},
            timeout=10.0,
        )
        if not isinstance(data, dict):
            return _gold_cache_fallback("AUTD", latest)
        items = data.get("items")
        it = items[0] if isinstance(items, list) and items else None
        if not it:
            return _gold_cache_fallback("AUTD", latest)
        raw_date = str(it.get("date") or "")
        d = parse_nav_date(raw_date)
        if not _date_matches_trade_anchor(d, latest):
            return _gold_cache_fallback("AUTD", latest)
        date_key = d.isoformat()
        upd = _parse_hms(str(it.get("update_time") or ""))
        if upd is not None and (upd >= time(21, 0) or upd < time(9, 0)):
            # 夜盘/凌晨快照 = 夜盘实时价，非 15:30 收盘口径 → 持久化优先
            persisted = read_gold_close_cache("AUTD", date_key)
            if persisted is not None:
                return persisted
            cached = _TD_CLOSE_CACHE.get(date_key)
            if cached is not None:
                return cached
            return None
        cp = _num(it.get("change_percent"))
        if cp is None:
            cur = _num(it.get("current_price"))
            lc = _num(it.get("last_close"))
            if cur is not None and lc and lc > 0:
                cp = round((cur / lc - 1.0) * 100.0, 4)
        if cp is None:
            return _gold_cache_fallback("AUTD", latest)
        now_t = _now_time()
        if now_t >= time(15, 30) and (upd is None or upd <= time(15, 31)):
            _td_close_cache_set(date_key, cp)
        upsert_gold_close_cache("AUTD", date_key, float(cp))
        return cp


_TD_CLOSE_CACHE_MAX = 64
_TD_CLOSE_CACHE: dict[str, float] = {}  # date -> T+D 15:30 收盘涨幅（夜盘期间用）


def _td_close_cache_set(date_key: str, value: float) -> None:
    _TD_CLOSE_CACHE[date_key] = value
    extra = len(_TD_CLOSE_CACHE) - _TD_CLOSE_CACHE_MAX
    if extra > 0:
        for stale in list(_TD_CLOSE_CACHE)[:extra]:
            _TD_CLOSE_CACHE.pop(stale, None)


def upsert_gold_close_cache(product: str, trade_date: str, change_pct: float) -> None:
    """按 (product, trade_date) upsert 黄金收盘涨幅，不删历史。"""
    key = str(product or "").strip()
    day = str(trade_date or "").strip()[:10]
    if not key or not day:
        return
    try:
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO gold_close_cache (product, trade_date, change_pct, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(product, trade_date) DO UPDATE SET
                    change_pct = excluded.change_pct,
                    updated_at = excluded.updated_at
                """,
                (key, day, float(change_pct), now_iso()),
            )
    except Exception as exc:  # noqa: BLE001
        logger.info("upsert_gold_close_cache skip %s %s: %s", key, day, exc)


def read_gold_close_cache(product: str, trade_date: str) -> float | None:
    key = str(product or "").strip()
    day = str(trade_date or "").strip()[:10]
    if not key or not day:
        return None
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT change_pct FROM gold_close_cache WHERE product = ? AND trade_date = ?",
                (key, day),
            ).fetchone()
    except Exception:  # noqa: BLE001
        return None
    return _num(row["change_pct"]) if row else None


def _gold_cache_fallback(product: str, latest: str | None) -> float | None:
    """非交易日实时失败时读最近交易日缓存；日历接口失败则不读缓存。"""
    if not latest:
        return None
    parsed = parse_nav_date(latest)
    if parsed is None:
        return None
    return read_gold_close_cache(product, parsed.isoformat())


def _parse_hms(s: str) -> time | None:
    """解析 'HH:MM:SS' / 'HH:MM' → time；失败返回 None。"""
    if not s:
        return None
    parts = s.strip().split(":")
    try:
        if len(parts) >= 3:
            return time(int(parts[0]), int(parts[1]), int(parts[2]))
        if len(parts) == 2:
            return time(int(parts[0]), int(parts[1]))
    except (TypeError, ValueError):
        return None
    return None


def _now_time() -> time:
    return datetime.now(_CN_TZ).time()


def _holding_list(detail: dict | None, holdings_payload: dict | None) -> list[dict]:
    rows: list[dict] = []
    if isinstance(holdings_payload, dict):
        rows = [h for h in (holdings_payload.get("holdings") or []) if isinstance(h, dict)]
    if not rows and isinstance(detail, dict):
        rows = [h for h in (detail.get("holdings") or []) if isinstance(h, dict)]
    return rows


def _position(detail: dict | None, key: str, holdings: list[dict]) -> float | None:
    if isinstance(detail, dict):
        n = _num(detail.get(key))
        if n is not None:
            return n
    if key == "position_stock" and holdings:
        total = sum(_pct(h.get("hold_ratio")) or 0.0 for h in holdings)
        if total > 0:
            return min(99.0, total * 1.15) if total < 80 else total
    return None


def _weekly_yield_from_nav(rows: list[dict], detail: dict | None) -> float | None:
    """七日年化（%）。优先用近 8 个累计净值点年化，其次 iFund 近一月收益。"""
    points: list[tuple[date, float]] = []
    for row in rows:
        d = parse_nav_date(row.get("nav_date") or row.get("date"))
        acc = _num(row.get("accum_nav") if row.get("accum_nav") is not None else row.get("nav"))
        if d and acc and acc > 0:
            points.append((d, acc))
    points.sort()
    if len(points) >= 8:
        a, b = points[-8][1], points[-1][1]
        days = max(1, (points[-1][0] - points[-8][0]).days)
        if a > 0:
            annual = ((b / a) ** (365.0 / days) - 1.0) * 100.0
            if abs(annual) > 1e-6:
                return annual
    if isinstance(detail, dict):
        r1m = _num(detail.get("return_1m"))
        if r1m is not None and abs(r1m) > 1e-9:
            return r1m * 12.0
        r1y = _num(detail.get("return_1y"))
        if r1y is not None and abs(r1y) > 1e-9:
            return r1y
    return None


def _nav_rows_from_tushare(payload: dict | None) -> list[dict]:
    rows = []
    for item in _items(payload):
        acc = item.get("accum_nav")
        if acc is None:
            acc = item.get("adj_nav")
        rows.append(
            {
                "nav_date": item.get("nav_date"),
                "unit_nav": item.get("unit_nav"),
                "accum_nav": acc,
                "nav": item.get("unit_nav") if item.get("unit_nav") is not None else acc,
            }
        )
    return rows


def _nav_rows_from_ifund(payload: dict | None) -> list[dict]:
    rows = []
    for item in _items(payload):
        rows.append(
            {
                "nav_date": item.get("date") or item.get("nav_date"),
                "unit_nav": item.get("unit_nav"),
                "accum_nav": item.get("nav"),
                "adj_nav": item.get("adj_nav"),
                "nav": item.get("nav"),
            }
        )
    return rows


async def load_nav_history(code: str, client: FundDataClient | None = None) -> dict:
    """iFund 累计净值优先（主源，公募基金一律 iFund）；不足/失败时 Tushare 兜底。

    - 最新净值（nav）= 单位净值（对齐三方平台展示，非复权）
    - 日涨幅（change_pct）= 单位净值口径（(今-昨)/昨，对齐平台规则）；iFund 无 unit 时补 Tushare limit=8
    - 区间收益率（ret_3m/6m/12m）= **直读 fund_details**（蛋卷口径 return_3m/6m/1y，
      2026-09-01 数据唯一性调整）；fund_details 缺失时回退 iFund 复权净值（adj_nav）自算兜底
    """
    client = client or FundDataClient()
    # Tushare 基金表统一用 .OF（to_of_code 会按 A 股规则给 519981 判成 .SH，导致 fund 接口查空）
    ts = f"{bare_code(code)}.OF"
    ifund = await client.ifund_nav(bare_code(code), limit=400)
    rows = _nav_rows_from_ifund(ifund)
    source = "ifund" if rows else None
    if not rows or len(rows) < 30:
        tushare = await client.tushare_nav(ts, limit=400)
        alt = _nav_rows_from_tushare(tushare)
        if alt and (not rows or len(alt) > len(rows)):
            rows = alt
            source = "tushare"
    change = compute_nav_change(rows)
    # 日涨幅对齐平台（单位净值口径）：仅当 iFund 无 unit_nav 时，用 Tushare limit=8 的 unit 序列重算。
    # 注意：unit==accum（无分红基金）是正常现象，不再触发重算覆盖 iFund 更新的净值。
    if not change.get("unit_nav"):
        try:
            tsh8 = await client.tushare_nav(ts, limit=8)
            urows = _nav_rows_from_tushare(tsh8)
            up = to_nav_points(urows, nav_field="unit_nav", fallback=())
            if len(up) >= 2:
                change = _nav_change(up)
                change["unit_nav"] = up[-1][1]
                change["accum_nav"] = _num(rows[-1].get("accum_nav")) if rows else None
                change["nav"] = change["unit_nav"]
                # iFund 滞后时（Tushare 有更新交易日）：补最新缺失点进序列，保证区间收益基准日对齐平台
                latest_i = max((str(x.get("nav_date") or "") for x in rows), default="")
                added = False
                for ur in urows:
                    if str(ur.get("nav_date") or "") > latest_i and _num(ur.get("unit_nav")) is not None:
                        rows.append({**ur, "adj_nav": None})
                        added = True
                if added:
                    rows.sort(key=lambda x: str(x.get("nav_date") or ""))
        except Exception:  # noqa: BLE001
            pass
    # 区间收益（数据唯一性 2026-09-01）：直读 fund_details（蛋卷口径 return_3m/6m/1y）。
    # fund_details 缺失该字段（蛋卷数据不全）时回退 iFund 复权净值（adj_nav）自算兜底；
    # 不再用 Tushare 分红数据做 C 平移近似（iFund 已有复权净值，无需该路径）。
    rets = {"ret_3m": None, "ret_6m": None, "ret_12m": None}
    try:
        detail = await client.ifund_detail(bare_code(code))
        if isinstance(detail, dict):
            from_detail = {
                "ret_3m": _num(detail.get("return_3m")),
                "ret_6m": _num(detail.get("return_6m")),
                "ret_12m": _num(detail.get("return_1y")),
            }
            if any(v is not None for v in from_detail.values()):
                rets = from_detail
    except Exception:  # noqa: BLE001 - 直读失败回退自算
        pass
    if not any(v is not None for v in rets.values()):
        raw_points = to_nav_points(rows)
        adj_points = to_nav_points(rows, nav_field="adj_nav", fallback=())
        if len(adj_points) >= 2:
            rets = _period_returns(adj_points)
        else:
            rets = _period_returns(raw_points)
    return {
        "code": bare_code(code),
        "rows": rows,
        "source": source,
        **change,
        **rets,
    }


async def estimate(
    code: str,
    *,
    client: FundDataClient | None = None,
    depth: int = 0,
    write_cache: bool = False,
) -> dict:
    """估算单只基金净值。数据源失败时 est=null，不抛错。"""
    client = client or FundDataClient()
    code = bare_code(code)
    try:
        return await _estimate_inner(code, client=client, depth=depth, write_cache=write_cache)
    except Exception as exc:  # noqa: BLE001
        logger.warning("fund estimate failed %s: %s", code, exc)
        return empty_estimate(code, error=str(exc)[:200])


async def _estimate_inner(
    code: str,
    *,
    client: FundDataClient,
    depth: int,
    write_cache: bool,
) -> dict:
    detail, holdings_payload, cls_info, nav_bundle, etf_code = await asyncio.gather(
        client.ifund_detail(code),
        client.ifund_holdings(code),
        client.ifund_class(code),
        load_nav_history(code, client=client),
        client.etf_linkage(code),
    )
    holdings = _holding_list(detail, holdings_payload)
    name = ""
    benchmark = ""
    fund_type = ""
    ai: dict = {}
    if isinstance(detail, dict):
        name = str(detail.get("name") or detail.get("fund_name") or "")
        benchmark = str(detail.get("benchmark") or "")
        fund_type = str(detail.get("fund_type") or "")
        ai = detail.get("ai") if isinstance(detail.get("ai"), dict) else {}

    nav_prev = nav_bundle.get("unit_nav") or nav_bundle.get("nav")
    nav_date = nav_bundle.get("nav_date")
    source = "ifund" if detail else nav_bundle.get("source")

    fund_class = ""
    if isinstance(cls_info, dict):
        fund_class = str(cls_info.get("type") or "")
    pos_s = _position(detail, "position_stock", holdings)
    pos_b = _position(detail, "position_bond", holdings)
    pos_c = _position(detail, "position_cash", holdings)
    # iFund list 的权威仓位优先（detail 的 position_* 常为 None）
    if isinstance(cls_info, dict):
        if pos_s is None and cls_info.get("position_stock") is not None:
            pos_s = float(cls_info["position_stock"])
        if pos_b is None and cls_info.get("position_bond") is not None:
            pos_b = float(cls_info["position_bond"])

    if pos_s is None and holdings:
        pos_s = min(99.0, sum(_holding_weight_pct(x) or 0.0 for x in holdings[:80]))

    strategy = classify_strategy(
        name=name,
        fund_type=fund_type,
        ai=ai,
        benchmark=benchmark,
        holdings=holdings,
        position_stock=pos_s,
        position_bond=pos_b,
        fund_class=fund_class,
    )

    symbols: list[str] = ["sh000300", "sh000905", "sh000852", "sz399006", "sh000001",
                          "sh000012", "sh000013", "sh000832", "hkHSI", "usNDX"]
    idx = parse_index_symbol(f"{benchmark} {name}")
    if idx:
        symbols.append(idx)
    for h in holdings:
        sym = to_stock_symbol(str(h.get("asset_code") or ""))
        if sym:
            symbols.append(sym)
        sw = (h.get("sw_l1") or "").strip()
        for key in (_SW_INDEX.get(sw), _SW_INDEX_ALIASES.get(sw), _SW_REALTIME_ALIAS.get(sw)):
            if key and not str(key).endswith(".SI"):
                symbols.append(key)
    for alias in _SW_REALTIME_ALIAS.values():
        symbols.append(alias)

    async def _resolve_gold() -> tuple[float | None, bool]:
        if strategy not in ("gold", "qdii"):
            return None, False
        cross = "qdii" in _lower(name) or "伦敦" in _lower(name) or "全球" in _lower(name)
        if strategy == "gold" and not cross:
            if "上海金" in name:
                # 上海金 ETF/联接 → 黄金 T+D（gds_AUTD）
                autd = await client.autd_gold_change()
                gold = autd if autd is not None else await client.sge_gold_change()
            else:
                # 其他黄金 ETF/联接 → 上金所现货 AU9999
                sge = await client.sge_gold_change()
                gold = sge if sge is not None else await client.autd_gold_change()
        else:
            gold = await client.precious_metal_change()
        if gold is None and strategy == "gold":
            # 非交易时段（周末/盘后）无当日金价：回落最近交易日实际净值涨幅，标注来源
            gold = nav_bundle.get("change_pct")
            return gold, gold is not None
        return gold, False

    # ETF、指数/个股行情、黄金与汇率互相独立；ETF 命中后仍丢弃无关的黄金结果。
    etf_chg, quotes, gold_result, fx_map, index_daily = await asyncio.gather(
        client.etf_realtime_change(etf_code) if etf_code else asyncio.sleep(0, result=None),
        client.realtime_quotes(dict.fromkeys(symbols)),
        _resolve_gold() if strategy in ("gold", "qdii") else asyncio.sleep(0, result=(None, False)),
        client.realtime_quotes(["USDCNY", "usdcny"])
        if strategy in ("gold", "qdii")
        else asyncio.sleep(0, result={}),
        client.tushare_index_daily("000300.SH"),
    )
    if etf_code and etf_chg is not None:
        strategy = "etf_linkage"
    gold_chg, gold_actual_fallback = gold_result
    fx_chg = _chg(fx_map.get("USDCNY") or fx_map.get("usdcny"))

    quote_day = _quote_trade_date(quotes) or _today()

    async def _load_sw_payload() -> dict | None:
        for offset in range(5):
            day = quote_day - timedelta(days=offset)
            if day.weekday() >= 5:
                continue
            payload = await client.tushare_sw_daily(trade_date=day.strftime("%Y%m%d"))
            if _items(payload):
                return payload
        return None

    weekly = None
    if strategy == "money":
        weekly = _weekly_yield_from_nav(nav_bundle.get("rows") or [], detail)

    async def _load_child_returns() -> list[tuple[float, float]] | None:
        if strategy != "fof" or depth >= 2:
            return None
        child_inputs: list[tuple[float, Any]] = []
        for h in holdings[:8]:
            htype = (h.get("holding_type") or "").lower()
            asset = str(h.get("asset_code") or "")
            w = _pct(h.get("hold_ratio")) or 0.0
            if htype == "stock" or to_stock_symbol(asset) and htype != "fund":
                continue
            if len(re.sub(r"\D", "", asset)) != 6:
                continue
            child_inputs.append(
                (w, estimate(asset, client=client, depth=depth + 1, write_cache=False))
            )
        if not child_inputs:
            return None
        children = await asyncio.gather(*(coro for _, coro in child_inputs))
        child_returns: list[tuple[float, float]] = []
        for (w, _), child in zip(child_inputs, children):
            if child.get("est_change_pct") is not None and w > 0:
                child_returns.append((w, float(child["est_change_pct"])))
        return child_returns or None

    sw_payload, child_returns = await asyncio.gather(
        _load_sw_payload(),
        _load_child_returns(),
    )
    _inject_sw_quotes(quotes, sw_payload)
    fund_beta = regress_fund_beta(nav_bundle.get("rows") or [], _items(index_daily))
    error_stats = load_estimate_error_stats(code)

    result = apply_strategy(
        strategy,
        name=name,
        benchmark=benchmark,
        holdings=holdings,
        quotes=quotes,
        position_stock=pos_s,
        position_bond=pos_b,
        position_cash=pos_c,
        nav_prev=nav_prev,
        nav_date=nav_date,
        code=code,
        source=source,
        gold_chg=gold_chg,
        gold_actual_fallback=gold_actual_fallback,
        etf_chg=etf_chg,
        fx_chg=fx_chg,
        weekly_yield=weekly,
        child_returns=child_returns,
        fund_beta=fund_beta,
        error_stats=error_stats,
        as_of=quote_day,
    )
    if result.get("bias") is None and error_stats.get("bias") is not None:
        result["bias"] = round(float(error_stats["bias"]), 4)
        result["bias_n"] = error_stats.get("bias_n")
    elif result.get("bias_n") is None and error_stats.get("bias_n"):
        result["bias_n"] = error_stats.get("bias_n")
    maybe_write_estimate_error(
        code, result, _num(nav_bundle.get("change_pct")), nav_bundle.get("nav_date")
    )
    if write_cache:
        upsert_estimate_cache(result)
    return result


def is_est_stale(
    updated_at: str | None,
    stale_seconds: int | None = None,
    *,
    now: datetime | None = None,
) -> bool:
    dt = parse_ts(updated_at)
    if dt is None:
        return True
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    else:
        reference = reference.astimezone(timezone.utc)
    ttl = est_stale_seconds(now) if stale_seconds is None else stale_seconds
    return (reference - dt).total_seconds() > ttl


def upsert_nav_cache(row: dict) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO fund_nav_cache (
                code, name, nav, nav_date, unit_nav, accum_nav,
                change, change_pct, ret_3m, ret_6m, ret_12m, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                name = excluded.name,
                nav = excluded.nav,
                nav_date = excluded.nav_date,
                unit_nav = excluded.unit_nav,
                accum_nav = excluded.accum_nav,
                change = excluded.change,
                change_pct = excluded.change_pct,
                ret_3m = excluded.ret_3m,
                ret_6m = excluded.ret_6m,
                ret_12m = excluded.ret_12m,
                updated_at = excluded.updated_at
            """,
            (
                row["code"],
                row.get("name") or "",
                _num(row.get("nav")),
                row.get("nav_date"),
                _num(row.get("unit_nav")),
                _num(row.get("accum_nav")),
                _num(row.get("change")),
                _num(row.get("change_pct")),
                _num(row.get("ret_3m")),
                _num(row.get("ret_6m")),
                _num(row.get("ret_12m")),
                row.get("updated_at") or now_iso(),
            ),
        )


def upsert_estimate_cache(est: dict) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO fund_estimate_cache (
                code, strategy, nav_prev, est_nav, est_change_pct, est_time,
                breakdown_json, alpha, confidence, bias, bias_n, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                strategy = excluded.strategy,
                nav_prev = excluded.nav_prev,
                est_nav = excluded.est_nav,
                est_change_pct = excluded.est_change_pct,
                est_time = excluded.est_time,
                breakdown_json = excluded.breakdown_json,
                alpha = excluded.alpha,
                confidence = excluded.confidence,
                bias = excluded.bias,
                bias_n = excluded.bias_n,
                updated_at = excluded.updated_at
            """,
            (
                est["code"],
                est.get("strategy"),
                _num(est.get("nav_prev")),
                _num(est.get("est_nav")),
                _num(est.get("est_change_pct")),
                est.get("est_time"),
                json.dumps(est.get("breakdown") or {}, ensure_ascii=False),
                _num(est.get("alpha")),
                _num(est.get("confidence")),
                _num(est.get("bias")),
                _int_or_none(est.get("bias_n")),
                now_iso(),
            ),
        )


def read_nav_cache(code: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM fund_nav_cache WHERE code = ?", (bare_code(code),)
        ).fetchone()
    return dict(row) if row else None


def read_nav_cache_many(codes: list[str]) -> dict[str, dict]:
    cleaned = [bare_code(c) for c in codes if bare_code(c)]
    if not cleaned:
        return {}
    placeholders = ",".join("?" * len(cleaned))
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM fund_nav_cache WHERE code IN ({placeholders})",
            cleaned,
        ).fetchall()
    return {row["code"]: dict(row) for row in rows}


def read_estimate_cache(code: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM fund_estimate_cache WHERE code = ?", (bare_code(code),)
        ).fetchone()
    if row is None:
        return None
    data = dict(row)
    raw = data.get("breakdown_json") or "{}"
    try:
        data["breakdown"] = json.loads(raw)
    except json.JSONDecodeError:
        data["breakdown"] = dict(_EMPTY_BREAKDOWN)
    return data


def read_estimate_cache_many(codes: list[str]) -> dict[str, dict]:
    cleaned = [bare_code(c) for c in codes if bare_code(c)]
    if not cleaned:
        return {}
    placeholders = ",".join("?" * len(cleaned))
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM fund_estimate_cache WHERE code IN ({placeholders})",
            cleaned,
        ).fetchall()
    out: dict[str, dict] = {}
    for row in rows:
        data = dict(row)
        raw = data.get("breakdown_json") or "{}"
        try:
            data["breakdown"] = json.loads(raw)
        except json.JSONDecodeError:
            data["breakdown"] = dict(_EMPTY_BREAKDOWN)
        out[data["code"]] = data
    return out


async def refresh_fund_row(code: str, name: str = "", client: FundDataClient | None = None) -> dict:
    """刷新净值缓存 + 估算缓存。"""
    client = client or FundDataClient()
    nav = await load_nav_history(code, client=client)
    est = await estimate(code, client=client, write_cache=True)
    nav["name"] = est.get("name") or name or nav.get("name") or ""
    nav["updated_at"] = now_iso()
    upsert_nav_cache(nav)
    return {"nav": nav, "est": est}
