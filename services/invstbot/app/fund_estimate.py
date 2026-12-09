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
from .asset_identity import resolve_asset_identity
from .db import get_conn
from .fund_strategy_policy import (
    get_fund_strategy_policy,
    policy_calendar_status,
    policy_parameter_snapshot,
)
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
REALTIME_QUOTES_ATTEMPTS = 2
REALTIME_QUOTES_RETRY_BACKOFF_SECONDS = 0.2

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
_POLICY_CACHE_META_KEY = "_policy_metadata"

_UNSET = object()


def _policy(value: dict[str, Any] | None = None) -> dict[str, Any]:
    return value if value is not None else get_fund_strategy_policy()


def _cn_timezone(policy: dict[str, Any] | None = None) -> timezone:
    hours = float(_policy(policy)["trading_calendar"]["timezone_offset_hours"])
    return timezone(timedelta(hours=hours))


def est_stale_seconds(
    now: datetime | None = None,
    *,
    policy: dict[str, Any] | None = None,
) -> int:
    """返回估算缓存 TTL：A 股盘中 90 秒，其余时段 1 小时。"""
    effective = _policy(policy)
    calendar = effective["trading_calendar"]
    local_tz = _cn_timezone(effective)
    current = now or datetime.now(local_tz)
    if current.tzinfo is None:
        current = current.replace(tzinfo=local_tz)
    else:
        current = current.astimezone(local_tz)
    holidays = {date.fromisoformat(str(raw)) for raw in calendar["holidays"]}
    ttl = calendar["estimate_cache_ttl_seconds"]
    if current.weekday() >= 5 or current.date() in holidays:
        return int(ttl["out_of_session"])
    current_time = current.time()
    in_session = any(
        (_parse_hms(start) or time.min) <= current_time <= (_parse_hms(end) or time.max)
        for start, end in calendar["sessions"]
    )
    return int(ttl["in_session"] if in_session else ttl["out_of_session"])


_REALTIME_QUOTES_CACHE: dict[tuple[str, ...], tuple[float, dict[str, dict]]] = {}


def clear_realtime_quotes_cache() -> None:
    """清空行情短 TTL 缓存；测试或服务热切换时可显式调用。"""
    _REALTIME_QUOTES_CACHE.clear()


def _copy_quote_map(quotes: dict[str, dict]) -> dict[str, dict]:
    # 调用方会给 quotes 注入行业指数等字段，不能让其修改缓存里的对象。
    return {key: dict(row) for key, row in quotes.items()}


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
    """持仓比例按 0–100 百分点入库，计算侧一律换成 0–1；缺省为 0。"""
    if pct is None:
        return 0.0
    return float(pct) / 100.0


def bare_code(code: str) -> str:
    identity = resolve_asset_identity(code)
    return identity.normalized_code or (code or "").strip()


def to_of_code(code: str) -> str:
    identity = resolve_asset_identity(code, asset_kind="fund")
    return identity.output("ts_code")


def to_stock_symbol(asset_code: str) -> str | None:
    identity = resolve_asset_identity(asset_code, asset_kind="equity")
    return identity.output("realtime") or None


def to_etf_qq_symbol(etf_code: str) -> str | None:
    """场内 ETF → 腾讯 qt 前缀：5 开头沪市 sh，1 开头深市 sz。"""
    identity = resolve_asset_identity(
        etf_code, asset_kind="etf", listing_type="on_exchange"
    )
    return identity.output("realtime") or None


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
    policy: dict[str, Any] | None = None,
) -> str:
    """名称 + 类型 + AI + 基准 + 持仓集中度 → 策略路由名。

    fund_class：iFund /api/fund/list 的权威类型（股票型/混合型/债券型/货币型/QDII/指数型-*），
    优先于关键词推断；缺失时回退名称关键词兜底。
    """
    n = _lower(name)
    bm = _lower(benchmark)
    kind = _lower((ai or {}).get("fund_kind") if isinstance(ai, dict) else "")
    ftype = _lower(fund_type)
    fc = _lower(fund_class or "")
    rules = _policy(policy)["classification_rules"]
    keywords = rules["keywords"]
    thresholds = rules["thresholds"]

    def contains(group: str, *texts: str) -> bool:
        return any(key in text for key in keywords[group] for text in texts)

    def authoritative_fund_class() -> str | None:
        if not fc:
            return None
        if fc.startswith("货币"):
            return "money"
        if fc.startswith("债券"):
            return "bond"
        if fc.startswith("qdii"):
            return "qdii"
        if "fof" in fc:
            return "fof"
        if fc.startswith("指数") or "指数" in fc:
            if contains("enhanced", n):
                return "enhanced"
            if "海外" in fc or contains("overseas_index", n):
                return "qdii"
            if contains("gold", n, bm):
                return "gold"
            if contains("sector", n) and contains("sector_markers", n):
                return "sector"
            return "passive"
        return None

    def classify_rule(rule: str) -> str | None:
        if rule == "authoritative_fund_class":
            return authoritative_fund_class()
        if rule == "money_keywords" and contains("money", n, ftype):
            return "money"
        if rule == "gold_keywords" and (contains("gold", n, bm) or "au99" in bm):
            return "gold"
        if rule == "fof_keywords" and contains("fof", n):
            return "fof"
        if rule == "qdii_keywords" and contains("qdii", n, ftype):
            return "qdii"
        if rule == "bond_keywords" and contains("bond", n) and not contains(
            "equity_name", n
        ):
            return "bond"
        if rule == "enhanced_keywords" and contains("enhanced", n):
            return "enhanced"
        if rule == "sector_keywords" and contains("sector", n) and (
            kind == "sector" or contains("sector_markers", n)
        ):
            return "sector"
        if rule == "sector_ai_kind" and kind == "sector" and contains(
            "sector_markers", n
        ):
            return "sector"
        if rule == "passive_broad_index" and contains("passive", n) and contains(
            "broad_index", n, bm
        ):
            return "passive"
        if rule == "passive_linkage" and contains(
            "linkage_markers", n
        ) and not contains("enhanced", n):
            return "passive"
        if rule == "passive_index" and contains("index_markers", n) and not contains(
            "enhanced", n
        ) and "混合" not in n:
            return "sector" if contains("sector", n) else "passive"
        if rule == "equity_positions_or_holdings":
            bond_match = (position_bond or 0) >= float(
                thresholds["bond_position_min_pct"]
            ) and (position_stock or 0) < float(thresholds["bond_stock_max_pct"])
            if bond_match:
                return "bond"
            if (position_stock or 0) >= float(thresholds["equity_stock_min_pct"]) or (
                holdings
                and any(
                    (h.get("holding_type") or "") == "stock"
                    for h in holdings
                    if isinstance(h, dict)
                )
            ):
                return "equity"
        if rule == "equity_name" and contains("equity_name", n):
            return "equity"
        return None

    for rule in rules["priority"]:
        matched = classify_rule(str(rule))
        if matched:
            return matched
    return "none"


def parse_index_symbol(
    text: str | None,
    policy: dict[str, Any] | None = None,
) -> str | None:
    blob = _lower(text)
    if not blob:
        return None
    registry = _policy(policy)["benchmark_proxy_registry"]
    for row in registry["aliases"]:
        if any(key in blob for key in row["keywords"]):
            return str(row["symbol"])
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


def _today(policy: dict[str, Any] | None = None) -> date:
    return datetime.now(_cn_timezone(policy)).date()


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
    policy: dict[str, Any] | None = None,
    data_as_of: date | None = None,
) -> dict:
    result = {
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
    return _attach_policy_metadata(
        result,
        policy=_policy(policy),
        strategy=strategy,
        data_as_of=data_as_of or parse_nav_date(nav_date),
    )


def _attach_policy_metadata(
    result: dict[str, Any],
    *,
    policy: dict[str, Any],
    strategy: str,
    data_as_of: date | None,
) -> dict[str, Any]:
    backtest = policy["backtest"]
    result.update(
        {
            "policy_version": policy["policy_version"],
            "policy_snapshot": policy_parameter_snapshot(
                policy,
                strategy,
                data_as_of=data_as_of,
            ),
            "backtest_status": backtest["status"],
            "data_as_of": data_as_of.isoformat() if data_as_of else None,
            "calendar_status": policy_calendar_status(policy, data_as_of),
        }
    )
    return result


def restore_estimate_policy_metadata(result: dict[str, Any]) -> dict[str, Any]:
    """Restore policy metadata embedded in ``breakdown_json`` without a schema change."""

    breakdown = dict(result.get("breakdown") or {})
    metadata = breakdown.pop(_POLICY_CACHE_META_KEY, None)
    result["breakdown"] = breakdown
    if isinstance(metadata, dict):
        result.update(metadata)
        return result
    return _attach_policy_metadata(
        result,
        policy=get_fund_strategy_policy(),
        strategy=str(result.get("strategy") or "none"),
        data_as_of=parse_nav_date(result.get("nav_date")),
    )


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
    policy: dict[str, Any] | None = None,
) -> float | None:
    buckets: dict[str, float] = {}
    for h in holdings:
        sw = (h.get("sw_l1") or "").strip()
        w = _holding_weight_pct(h) or 0.0
        if not sw or w <= 0:
            continue
        buckets[sw] = buckets.get(sw, 0.0) + w
    if not buckets:
        return None
    num = 0.0
    den = 0.0
    for sw, w in buckets.items():
        r = _sw_quote_return(sw, quotes, policy=policy)
        if r is None:
            continue
        num += w * r
        den += w
    if den <= 0:
        return None
    return num / den


def _sw_quote_return(
    sw: str,
    quotes: dict[str, dict],
    *,
    policy: dict[str, Any] | None = None,
) -> float | None:
    name = (sw or "").strip()
    if not name:
        return None
    registry = _policy(policy)["benchmark_proxy_registry"]
    candidates = [
        registry["industry_proxies"].get(name),
        registry["industry_aliases"].get(name),
        registry["realtime_industry_proxies"].get(name),
        name,
    ]
    for key in candidates:
        if not key:
            continue
        r = _chg(quotes.get(key))
        if r is not None:
            return r
    return None


def _quote_trade_date(
    quotes: dict[str, dict],
    *,
    policy: dict[str, Any] | None = None,
) -> date | None:
    for q in quotes.values():
        if not isinstance(q, dict):
            continue
        raw = q.get("time") or q.get("trade_date")
        if not raw:
            continue
        dt = parse_ts(str(raw))
        if dt is not None:
            return dt.astimezone(_cn_timezone(policy)).date()
        d = parse_nav_date(raw)
        if d:
            return d
    return None


def _inject_sw_quotes(
    quotes: dict[str, dict],
    payload: dict | None,
    *,
    policy: dict[str, Any] | None = None,
) -> None:
    registry = _policy(policy)["benchmark_proxy_registry"]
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
            mapped = registry["industry_proxies"].get(name) or registry[
                "industry_aliases"
            ].get(name)
            if mapped:
                quotes.setdefault(mapped, row)


def _style_proxy(
    holdings: list[dict],
    benchmark: str,
    name: str,
    *,
    policy: dict[str, Any] | None = None,
) -> str | None:
    effective = _policy(policy)
    parsed = parse_index_symbol(f"{benchmark} {name}", policy=effective)
    if parsed:
        return parsed
    codes = [str(h.get("asset_code") or "") for h in holdings if isinstance(h, dict)]
    if not codes:
        return None
    for rule in effective["benchmark_proxy_registry"]["style_rules"]:
        prefixes = tuple(str(prefix) for prefix in rule["prefixes"])
        matched = sum(1 for code in codes if code.startswith(prefixes))
        if matched / len(codes) >= float(rule["minimum_share"]):
            return str(rule["symbol"])
    return None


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
    min_n: int | None = None,
    policy: dict[str, Any] | None = None,
) -> float | None:
    """基金日收益对沪深300回归得 beta；样本不足返回 None。"""
    statistical = _policy(policy)["statistical_policy"]
    minimum = int(statistical["beta_min_samples"] if min_n is None else min_n)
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
    if n < minimum:
        return None
    mean_f = sum(fund_rets) / n
    mean_m = sum(mkt_rets) / n
    var_m = sum((x - mean_m) ** 2 for x in mkt_rets)
    if var_m < 1e-12:
        return None
    cov = sum((f - mean_f) * (m - mean_m) for f, m in zip(fund_rets, mkt_rets))
    beta = cov / var_m
    return max(
        float(statistical["beta_clip_min"]),
        min(float(statistical["beta_clip_max"]), beta),
    )


def load_estimate_error_stats(
    code: str,
    limit: int | None = None,
    *,
    policy: dict[str, Any] | None = None,
) -> dict:
    """近 N 条 fund_estimate_error 聚合：bias / mae / hit_rate / n。"""
    effective_limit = int(
        _policy(policy)["statistical_policy"]["error_window"]
        if limit is None
        else limit
    )
    empty = {"bias": None, "bias_n": 0, "mae": None, "hit_rate": None}
    try:
        with get_conn() as conn:
            rows = conn.execute(
                """
                SELECT est_pct, actual_pct, err FROM fund_estimate_error
                WHERE code = ? AND date IS NOT NULL
                ORDER BY date DESC LIMIT ?
                """,
                (bare_code(code), effective_limit),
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


def maybe_write_estimate_error(
    code: str,
    est: dict,
    actual_pct: float | None,
    actual_date: str | None,
    *,
    policy: dict[str, Any] | None = None,
) -> bool:
    est_pct = _num((est or {}).get("est_change_pct"))
    if est_pct is None or actual_pct is None or not actual_date:
        return False
    est_day = None
    est_t = None
    est_time = (est or {}).get("est_time")
    if est_time:
        dt = parse_ts(str(est_time))
        if dt is not None:
            local = dt.astimezone(_cn_timezone(policy))
            est_day = local.date()
            est_t = local.time()
    nav_d = parse_nav_date(actual_date)
    if est_day is None or nav_d is None:
        return False
    # 盘中同日估算 vs 官方日涨跌会污染 bias；仅收盘后或对 T-1 写入。
    if est_day == nav_d:
        sessions = _policy(policy)["trading_calendar"]["sessions"]
        close_time = _parse_hms(str(sessions[-1][1])) or time.max
        if est_t is None or est_t < close_time:
            return False
    elif est_day != nav_d + timedelta(days=1):
        return False
    return insert_estimate_error(code, nav_d.isoformat(), est_pct, float(actual_pct))


def _confidence_from_stats(
    *,
    base: float,
    tau: int,
    error_stats: dict | None,
    policy: dict[str, Any] | None = None,
) -> float:
    statistical = _policy(policy)["statistical_policy"]
    age = max(
        0.0,
        1.0
        - float(statistical["confidence_age_penalty"])
        * (float(tau) / float(statistical["confidence_age_days"])),
    )
    conf = base * age
    stats = error_stats or {}
    n = int(stats.get("bias_n") or 0)
    if n >= int(statistical["bias_apply_min_samples"]):
        mae = _num(stats.get("mae"))
        hit = _num(stats.get("hit_rate"))
        if mae is not None:
            conf *= max(
                float(statistical["confidence_mae_floor"]),
                min(1.0, 1.0 - mae / float(statistical["confidence_mae_scale"])),
            )
        if hit is not None:
            conf *= float(statistical["confidence_hit_base"]) + float(
                statistical["confidence_hit_weight"]
            ) * max(0.0, min(1.0, hit))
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
    policy: dict[str, Any] | None = None,
    data_as_of: date | None = None,
) -> dict:
    disclaimer = DISCLAIMER
    if extra_note:
        disclaimer = f"{DISCLAIMER}；{extra_note}"
    est_nav = None
    if r_est is not None and nav_prev is not None:
        est_nav = round(nav_prev * (1.0 + r_est / 100.0), 6)
    result = {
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
    return _attach_policy_metadata(
        result,
        policy=_policy(policy),
        strategy=strategy,
        data_as_of=data_as_of or parse_nav_date(nav_date),
    )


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
    policy: dict[str, Any] | None = None,
) -> dict:
    """纯计算：给定行情与持仓，按策略出估算。r_* 均为百分点。"""
    effective_policy = _policy(policy)
    strategy_table = effective_policy["fund_strategy_policy"]["strategies"]
    strategy_config = strategy_table.get(strategy, {})
    s_eq = _as_frac(position_stock)
    b = _as_frac(position_bond)
    c = _as_frac(position_cash)
    if s_eq <= 0 and b <= 0 and c <= 0:
        positions = strategy_config.get("default_positions") or {}
        if strategy == "passive" and "联接" in name:
            positions = strategy_config["feeder_positions"]
        s_eq = float(positions.get("stock") or 0.0)
        b = float(positions.get("bond") or 0.0)
        c = float(positions.get("cash") or 0.0)

    r_cash = 0.0
    registry = effective_policy["benchmark_proxy_registry"]
    assets = effective_policy["underlying_assets"]
    market_sym = str(registry["market_symbol"])
    r_market = _chg(quotes.get(market_sym))
    index_sym = parse_index_symbol(f"{benchmark} {name}", policy=effective_policy)
    r_index = _chg(quotes.get(index_sym)) if index_sym else None
    r_bond_idx = _chg(quotes.get(str(assets["bond_index"])))
    r_cb = _chg(quotes.get(str(assets["convertible_bond_index"])))
    r_top, p_top_pct = _weighted_stock_return(holdings, quotes)
    p_top = p_top_pct / 100.0
    r_ind = _industry_return(
        holdings,
        quotes,
        r_market if r_market is not None else r_index,
        policy=effective_policy,
    )
    est_time = _quote_time(quotes.values())
    extra = None

    if strategy == "etf_linkage":
        if etf_chg is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="跟踪 ETF 行情不可用",
                policy=effective_policy, data_as_of=as_of,
            )
        r_est = etf_chg * float(strategy_config["tracking_coefficient"])
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"market_adj": round(r_est, 4)},
            alpha=1.0,
            confidence=float(strategy_config["confidence"]),
            source=source,
            est_time=est_time,
            extra_note="跟踪 ETF 实时价估算",
            policy=effective_policy,
            data_as_of=as_of,
        )

    if strategy == "passive":
        weights = strategy_config["stock_weight"]
        w_stock = float(weights["feeder"] if "联接" in name else weights["default"])
        if "etf" in _lower(name) and "联接" not in name:
            w_stock = float(weights["etf"])
        if position_stock is not None and position_stock > 1:
            w_stock = min(
                float(weights["observed_max"]),
                max(float(weights["observed_min"]), s_eq),
            )
        w_cash = max(0.0, 1.0 - w_stock)
        if r_index is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="跟踪指数行情不可用",
                policy=effective_policy, data_as_of=as_of,
            )
        r_est = w_stock * r_index + w_cash * r_cash
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"market_adj": round(w_stock * r_index, 4), "cash": round(w_cash * r_cash, 4)},
            alpha=1.0,
            confidence=float(strategy_config["confidence"]),
            source=source,
            est_time=est_time,
            policy=effective_policy,
            data_as_of=as_of,
        )

    if strategy == "enhanced":
        theta = float(strategy_config["theta"])
        if r_index is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="基准指数行情不可用",
                policy=effective_policy, data_as_of=as_of,
            )
        active = 0.0
        if r_top is not None:
            active = theta * (r_top - r_index)
        r_est = r_index + active
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"top10": None if r_top is None else round(active, 4), "market_adj": round(r_index, 4)},
            alpha=1.0,
            confidence=float(
                strategy_config[
                    "confidence_with_holdings"
                    if r_top is not None
                    else "confidence_without_holdings"
                ]
            ),
            source=source, est_time=est_time,
            policy=effective_policy,
            data_as_of=as_of,
        )

    if strategy == "sector":
        if s_eq <= 0:
            s_eq = float(strategy_config["default_positions"]["stock"])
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
                policy=effective_policy, data_as_of=as_of,
            )
        kappa = float(strategy_config["industry_market_coefficient"])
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
            alpha=1.0,
            confidence=float(strategy_config["confidence"]),
            source=source,
            est_time=est_time,
            policy=effective_policy,
            data_as_of=as_of,
        )

    if strategy == "equity":
        tau = holdings_age_days(holdings, today=as_of)
        alpha = 1.0
        # 未知披露日不套用默认 60 天陈旧惩罚
        alpha_rest = 1.0 if tau is None else max(
            float(strategy_config["holdings_decay_floor"]),
            1.0 - tau / float(strategy_config["holdings_decay_days"]),
        )
        proxy_sym = _style_proxy(
            holdings,
            benchmark,
            name,
            policy=effective_policy,
        )
        r_proxy = _chg(quotes.get(proxy_sym)) if proxy_sym else None
        r_rest = _industry_return(holdings, quotes, None, policy=effective_policy)
        if r_rest is None:
            r_rest = r_proxy
        if r_top is None and r_rest is None and r_index is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="重仓股与代理指数行情均不可用",
                policy=effective_policy, data_as_of=as_of,
            )
        stock_part = (r_top * p_top) if r_top is not None else 0.0
        rest_eq = max(0.0, s_eq - p_top)
        rest_part = rest_eq * (r_rest if r_rest is not None else 0.0) * alpha_rest
        bond_part = b * (r_bond_idx or 0.0)
        cash_part = c * r_cash
        r_base = stock_part + rest_part + bond_part + cash_part
        coverage = (p_top / s_eq) if s_eq > 0 else 0.0
        if s_eq > 0 and coverage >= float(strategy_config["coverage_full_threshold"]):
            kappa = 0.0
        elif s_eq > 0:
            kappa = min(
                float(strategy_config["market_adjustment_max"]),
                max(0.0, 1.0 - coverage),
            )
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
        statistical = effective_policy["statistical_policy"]
        if (
            statistical["bias_correction_enabled"]
            and bias is not None
            and bias_n >= int(statistical["bias_apply_min_samples"])
        ):
            r_est = r_est - bias
        base_conf = float(
            strategy_config[
                "confidence_with_holdings"
                if r_top is not None
                else "confidence_without_holdings"
            ]
        )
        confidence = _confidence_from_stats(
            base=base_conf,
            tau=0 if tau is None else tau,
            error_stats=stats,
            policy=effective_policy,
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
            policy=effective_policy,
            data_as_of=as_of,
        )

    if strategy == "gold":
        r_g = gold_chg if gold_chg is not None else _chg(
            quotes.get(str(assets["gold"]["international"]))
        )
        if r_g is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="黄金行情不可用",
                policy=effective_policy, data_as_of=as_of,
            )
        w_gold = (
            float(strategy_config["default_positions"]["stock"])
            if position_stock is None
            else max(float(strategy_config["minimum_gold_weight"]), 1.0 - c)
        )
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
            alpha=1.0,
            confidence=float(strategy_config["confidence"]),
            source=source,
            est_time=est_time,
            extra_note=extra,
            policy=effective_policy,
            data_as_of=as_of,
        )

    if strategy == "qdii":
        overseas_sym = parse_index_symbol(
            f"{benchmark} {name}", policy=effective_policy
        ) or str(assets["overseas_default_index"])
        r_ov = _chg(quotes.get(overseas_sym))
        if r_ov is None:
            r_ov = r_index
        if r_ov is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="海外基准行情不可用",
                policy=effective_policy, data_as_of=as_of,
            )
        w_eq = s_eq if s_eq > 0 else float(strategy_config["fallback_equity_weight"])
        w_fx = min(
            float(strategy_config["maximum_fx_weight"]),
            max(0.0, 1.0 - w_eq),
        )
        fx_part = fx_chg or 0.0
        r_est = w_eq * r_ov + w_fx * fx_part
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"market_adj": round(w_eq * r_ov, 4), "fx": round(fx_part, 4)},
            alpha=1.0,
            confidence=float(strategy_config["confidence"]),
            source=source,
            est_time=est_time,
            extra_note="估算基于最近可得行情",
            policy=effective_policy,
            data_as_of=as_of,
        )

    if strategy == "fof":
        if child_returns:
            den = sum(w for w, _ in child_returns) or 0.0
            r_est = (sum(w * r for w, r in child_returns) / den) if den else None
            if r_est is None:
                return empty_estimate(
                    code, name=name, strategy=strategy, nav_prev=nav_prev,
                    nav_date=nav_date, source=source, error="底层基金估算不可用",
                    policy=effective_policy, data_as_of=as_of,
                )
            return _finalize(
                code, name, strategy, nav_prev, nav_date, r_est,
                {"top10": round(r_est, 4)},
                alpha=1.0,
                confidence=float(strategy_config["confidence"]),
                source=source,
                est_time=est_time,
                policy=effective_policy,
                data_as_of=as_of,
            )
        # 季报穿透到股票时按权益兜底
        return apply_strategy(
            "equity",
            name=name, benchmark=benchmark, holdings=holdings, quotes=quotes,
            position_stock=position_stock, position_bond=position_bond,
            position_cash=position_cash, nav_prev=nav_prev, nav_date=nav_date,
            code=code, source=source,
            fund_beta=fund_beta, error_stats=error_stats, as_of=as_of,
            policy=effective_policy,
        )

    if strategy == "bond":
        if "转债" in name:
            if r_cb is None:
                return empty_estimate(
                    code, name=name, strategy=strategy, nav_prev=nav_prev,
                    nav_date=nav_date, source=source, error="中证转债行情不可用",
                    policy=effective_policy, data_as_of=as_of,
                )
            w = float(strategy_config["tracking_coefficient"])
            r_est = w * r_cb
            return _finalize(
                code, name, strategy, nav_prev, nav_date, r_est,
                {"bond": round(r_est, 4)},
                alpha=1.0,
                confidence=float(strategy_config["convertible_confidence"]),
                source=source,
                est_time=est_time,
                policy=effective_policy,
                data_as_of=as_of,
            )
        if "指数" in name and r_bond_idx is not None:
            w = float(strategy_config["tracking_coefficient"])
            r_est = w * r_bond_idx
            return _finalize(
                code, name, strategy, nav_prev, nav_date, r_est,
                {"bond": round(r_est, 4)},
                alpha=1.0,
                confidence=float(strategy_config["index_confidence"]),
                source=source,
                est_time=est_time,
                policy=effective_policy,
                data_as_of=as_of,
            )
        duration = float(strategy_config["duration_default"])
        if "7-10" in name or "7－10" in name:
            duration = float(strategy_config["duration_long"])
        elif "1-3" in name or "短债" in name:
            duration = float(strategy_config["duration_short"])
        if yield_chg is not None:
            carry = (ytm or float(strategy_config["ytm_default"])) / float(
                strategy_config["annualization_days"]
            )
            r_est = -duration * yield_chg * 100.0 + carry
            return _finalize(
                code, name, strategy, nav_prev, nav_date, r_est,
                {"bond": round(r_est, 4)},
                alpha=1.0,
                confidence=float(strategy_config["duration_confidence"]),
                source=source,
                est_time=est_time,
                policy=effective_policy,
                data_as_of=as_of,
            )
        if r_bond_idx is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="债市代理行情不可用",
                policy=effective_policy, data_as_of=as_of,
            )
        r_est = float(strategy_config["tracking_coefficient"]) * r_bond_idx
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"bond": round(r_est, 4)},
            alpha=1.0,
            confidence=float(strategy_config["proxy_confidence"]),
            source=source,
            est_time=est_time,
            policy=effective_policy,
            data_as_of=as_of,
        )

    if strategy == "money":
        if weekly_yield is None:
            return empty_estimate(
                code, name=name, strategy=strategy, nav_prev=nav_prev,
                nav_date=nav_date, source=source, error="七日年化不可用",
                policy=effective_policy, data_as_of=as_of,
            )
        r_est = weekly_yield / float(strategy_config["annualization_days"])
        return _finalize(
            code, name, strategy, nav_prev, nav_date, r_est,
            {"cash": round(r_est, 6)},
            alpha=1.0,
            confidence=float(strategy_config["confidence"]),
            source=source,
            est_time=now_iso(),
            policy=effective_policy,
            data_as_of=as_of,
        )

    return empty_estimate(
        code, name=name, strategy=strategy or "none", nav_prev=nav_prev,
        nav_date=nav_date, source=source, error="未识别策略",
        policy=effective_policy, data_as_of=as_of,
    )


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


async def _soft_get(url: str, params: dict | None = None, timeout: float = 8.0) -> Any:
    from urllib.parse import urlparse

    from .open_cutover import try_read
    from .open_financedb import OpenFinanceDbError

    path = urlparse(url).path if "://" in url else url
    if path.startswith("/api/v1/") or path.startswith("/v1/"):
        try:
            opened = await asyncio.to_thread(try_read, path, params or {})
        except OpenFinanceDbError as exc:
            logger.info("open read skip %s: %s", path, exc)
            return None
        if opened is not None:
            return opened
        # 待金融库纳入：下面继续请求原来的 fin-data 地址。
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
    for key in ("rows", "items", "holdings", "records", "data"):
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
                d = dt.astimezone(_cn_timezone()).date()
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
        from .open_financedb import OpenFinanceDbError
        from .open_masterdata import fetch_point

        try:
            data = await asyncio.to_thread(
                fetch_point, "fund_nav", code=ts_code, limit=limit
            )
        except OpenFinanceDbError:
            return None
        return data if isinstance(data, dict) else None

    async def fund_dividends(self, ts_code: str, limit: int = 100) -> list[dict]:
        """Tushare fund/div 分红记录（已实施）。返回 [{'ex_date': 'YYYYMMDD', 'div_cash': float}, ...]。"""
        from .open_financedb import OpenFinanceDbError
        from .open_masterdata import fetch_point

        try:
            data = await asyncio.to_thread(
                fetch_point, "fund_div", code=ts_code, limit=limit
            )
        except (OpenFinanceDbError, Exception):  # noqa: BLE001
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
        from .quotes import global_index_code

        named = global_index_code(ts_code)
        page_limit = min(int(limit), 1000)
        if named in {"HSI", "NDX", "SPX"}:
            # NDX 读不到就缺着，不换成 IXIC。
            data = await _soft_get(
                f"{self.fin_base}/api/v1/findata/index/quote/global",
                {"ts_code": named, "start_date": start, "end_date": end, "limit": page_limit},
                timeout=12.0,
            )
            return data if isinstance(data, dict) else None
        data = await _soft_get(
            f"{self.fin_base}/api/v1/findata/index/quote/daily",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": page_limit},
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
            f"{self.fin_base}/api/v1/findata/index/sector/sw",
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
        failed = False
        from .quotes import (
            classify_watchlist_symbols,
            global_index_code,
            load_index_global_quote,
            load_precious_quotes,
            load_us_daily_quotes,
            load_watchlist_open_quotes,
        )

        realtime, us, precious, pending = classify_watchlist_symbols(parts)
        # 待金融库上线：rt_global_idx。恒指盘中用 02800.HK，日线用 index_global。
        # NDX、SPX 的日线读 index_global。名单外的指数仍走原来的 fin-data。
        named_pending = []
        still_pending = []
        for symbol in pending:
            named = global_index_code(symbol)
            if named in {"HSI", "NDX", "SPX"}:
                named_pending.append(symbol)
            else:
                still_pending.append(symbol)
        pending = still_pending
        try:
            opened: dict[str, dict] = {}
            if realtime:
                _rows, mapped = await asyncio.to_thread(load_watchlist_open_quotes, realtime)
                opened.update(mapped)
            if us:
                opened.update(await asyncio.to_thread(load_us_daily_quotes, us))
            if precious:
                _rows, mapped = await asyncio.to_thread(load_precious_quotes, precious)
                opened.update(mapped)
            for key, row in opened.items():
                out[key] = row
                symbol = str(row.get("symbol") or "").strip()
                if symbol:
                    out[symbol] = row
            hsi_symbols = [
                symbol for symbol in named_pending if global_index_code(symbol) == "HSI"
            ]
            if hsi_symbols:
                _rows, mapped = await asyncio.to_thread(
                    load_watchlist_open_quotes, ["02800.HK"]
                )
                proxy = mapped.get("02800.hk")
                if proxy:
                    for symbol in hsi_symbols:
                        row = {
                            **proxy,
                            "symbol": symbol,
                            "quote_source": "open_financedb:rt_hk_k:02800.HK",
                        }
                        out[symbol.strip().lower()] = row
                        out[symbol] = row
            for symbol in named_pending:
                if symbol.strip().lower() in out or symbol in out:
                    continue
                row = await asyncio.to_thread(load_index_global_quote, symbol)
                if not row:
                    continue
                out[symbol.strip().lower()] = row
                out[symbol] = row
        except Exception as exc:  # noqa: BLE001
            logger.info("fund estimate open quotes skip: %s", exc)
        leftovers = [symbol for symbol in parts if symbol.strip().lower() not in out and symbol in pending]
        # 待金融库上线：rt_global_idx、rt_us_k。对不上已写明过渡读法的代码仍读 fin-data。
        chunk_size = 12
        for i in range(0, len(leftovers), chunk_size):
            chunk = leftovers[i : i + chunk_size]
            data = None
            for attempt in range(1, REALTIME_QUOTES_ATTEMPTS + 1):
                data = await _soft_get(
                    f"{self.fin_base}/api/v1/realtime/quotes",
                    {"symbols": ",".join(chunk)},
                    timeout=12.0,
                )
                if data is not None:
                    break
                if attempt < REALTIME_QUOTES_ATTEMPTS:
                    logger.warning(
                        "realtime quotes timeout/transient failure, retry %s/%s symbols=%s",
                        attempt,
                        REALTIME_QUOTES_ATTEMPTS,
                        ",".join(chunk),
                    )
                    await asyncio.sleep(REALTIME_QUOTES_RETRY_BACKOFF_SECONDS)
            if data is None:
                failed = True
                logger.warning(
                    "realtime quotes chunk failed after %s attempts symbols=%s",
                    REALTIME_QUOTES_ATTEMPTS,
                    ",".join(chunk),
                )
                continue
            for row in _items(data):
                key = str(row.get("symbol") or "").strip()
                if key:
                    out[key] = row
        if failed:
            previous = cached[1] if cached and cached[1] else {}
            merged = dict(previous)
            merged.update(out)
            if merged:
                logger.warning(
                    "realtime quotes degraded to last good cache symbols=%s",
                    ",".join(parts),
                )
                stored = _copy_quote_map(merged)
                _REALTIME_QUOTES_CACHE[cache_key] = (_time.monotonic(), stored)
                return _copy_quote_map(stored)
            return {}
        if not out:
            # 上游成功但没有报价：丢掉该 key 的旧缓存，避免继续把过期价当成有效行情。
            _REALTIME_QUOTES_CACHE.pop(cache_key, None)
            return {}
        stored = _copy_quote_map(out)
        _REALTIME_QUOTES_CACHE[cache_key] = (_time.monotonic(), stored)
        return _copy_quote_map(stored)

    async def precious_metal_change(self) -> float | None:
        from .quotes import load_precious_quotes

        try:
            _raw, mapped = await asyncio.to_thread(load_precious_quotes, ["XAUUSD"])
        except Exception as exc:  # noqa: BLE001
            logger.info("rt_precious XAUUSD skip: %s", exc)
            return None
        row = mapped.get("xauusd") or {}
        return _num(row.get("change_percent"))

    async def sge_gold_change(self) -> float | None:
        """上金所现货黄金 AU9999 涨幅（15:00 收盘口径），锚定最近交易日。

        国内黄金 ETF/ETF 联接跟踪 AU9999。date == latest_trade_date() 才接受并
        upsert gold_close_cache；接口失败时退回「==今天且工作日」。
        非交易日实时失败则读 gold_close_cache；无缓存返回 None（caller 回退）。
        现价读 rt_precious，不再读 fin-data 的上金所实时。
        """
        from .quotes import load_precious_quotes

        product = str(
            get_fund_strategy_policy()["underlying_assets"]["gold"]["domestic_spot"]
        )
        latest = await self.latest_trade_date()
        try:
            raw, _mapped = await asyncio.to_thread(load_precious_quotes, ["AU9999"])
        except Exception as exc:  # noqa: BLE001
            logger.info("rt_precious AU9999 skip: %s", exc)
            raw = []
        it = next(
            (
                row
                for row in raw
                if str(row.get("ts_code") or "").upper() == "AU9999"
                and row.get("stale") is not True
            ),
            None,
        )
        if not it:
            return _gold_cache_fallback(product, latest)
        raw_date = str(it.get("date") or "")
        d = parse_nav_date(raw_date)
        if not _date_matches_trade_anchor(d, latest):
            return _gold_cache_fallback(product, latest)
        cp = _num(it.get("change_percent"))
        if cp is None:
            return _gold_cache_fallback(product, latest)
        upsert_gold_close_cache(product, d.isoformat(), float(cp))
        return cp

    async def autd_gold_change(self) -> float | None:
        """黄金 T+D 涨幅（15:30 收盘口径），锚定最近交易日。

        待金融库上线：rt_precious 的 AUTD。上线前仍读现在的 fin-data。
        上海金黄金 ETF/联接按此口径。date 校验同 sge（最近交易日，失败退回今天）。
        数据源 change_percent 常为空，用 current_price/last_close 自行计算。
        15:30 收盘后快照定格为收盘价并缓存；夜盘（21:00-02:30）快照为夜盘实时价，
        与净值锚点（15:30 收盘）不符，优先 gold_close_cache，再回落 _TD_CLOSE_CACHE。
        """
        gold_assets = get_fund_strategy_policy()["underlying_assets"]["gold"]
        product = str(gold_assets["domestic_deferred"])
        cache_product = str(gold_assets["deferred_cache_product"])
        latest = await self.latest_trade_date()
        data = await _soft_get(
            f"{self.fin_base}/api/v1/realtime/precious-metals",
            {"products": product},
            timeout=10.0,
        )
        if not isinstance(data, dict):
            return _gold_cache_fallback(cache_product, latest)
        items = data.get("items")
        it = items[0] if isinstance(items, list) and items else None
        if not it:
            return _gold_cache_fallback(cache_product, latest)
        raw_date = str(it.get("date") or "")
        d = parse_nav_date(raw_date)
        if not _date_matches_trade_anchor(d, latest):
            return _gold_cache_fallback(cache_product, latest)
        date_key = d.isoformat()
        upd = _parse_hms(str(it.get("update_time") or ""))
        if upd is not None and (upd >= time(21, 0) or upd < time(9, 0)):
            # 夜盘/凌晨快照 = 夜盘实时价，非 15:30 收盘口径 → 持久化优先
            persisted = read_gold_close_cache(cache_product, date_key)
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
            return _gold_cache_fallback(cache_product, latest)
        now_t = _now_time()
        if now_t >= time(15, 30) and (upd is None or upd <= time(15, 31)):
            _td_close_cache_set(date_key, cp)
        upsert_gold_close_cache(cache_product, date_key, float(cp))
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
    return datetime.now(_cn_timezone()).time()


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
    _ = holdings
    return None


def _weekly_yield_from_nav(
    rows: list[dict],
    detail: dict | None,
    *,
    policy: dict[str, Any] | None = None,
) -> float | None:
    """七日年化（%）。优先用近 8 个累计净值点年化，其次 iFund 近一月收益。"""
    points: list[tuple[date, float]] = []
    for row in rows:
        d = parse_nav_date(row.get("nav_date") or row.get("date"))
        acc = _num(row.get("accum_nav") if row.get("accum_nav") is not None else row.get("nav"))
        if d and acc and acc > 0:
            points.append((d, acc))
    points.sort()
    settings = _policy(policy)["fund_strategy_policy"]["strategies"]["money"]
    point_count = int(settings["weekly_nav_points"])
    if len(points) >= point_count:
        a, b = points[-point_count][1], points[-1][1]
        days = max(1, (points[-1][0] - points[-point_count][0]).days)
        if a > 0:
            annual = (
                (b / a) ** (float(settings["annualization_days"]) / days) - 1.0
            ) * 100.0
            if abs(annual) > 1e-6:
                return annual
    if isinstance(detail, dict):
        r1m = _num(detail.get("return_1m"))
        if r1m is not None and abs(r1m) > 1e-9:
            return r1m * float(settings["monthly_to_annual_multiplier"])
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


def _nav_candidate_metadata(source: str, rows: list[dict]) -> dict[str, Any]:
    parsed_dates = [
        parsed
        for row in rows
        if (parsed := parse_nav_date(row.get("nav_date") or row.get("date")))
        is not None
    ]
    usable = sum(
        1
        for row in rows
        if _num(row.get("unit_nav")) is not None
        or _num(row.get("accum_nav")) is not None
        or _num(row.get("nav")) is not None
    )
    unit = sum(1 for row in rows if _num(row.get("unit_nav")) is not None)
    accum = sum(1 for row in rows if _num(row.get("accum_nav")) is not None)
    return {
        "source": source,
        "latest_date": max(parsed_dates).isoformat() if parsed_dates else None,
        "quality": {
            "row_count": len(rows),
            "usable_rows": usable,
            "unit_nav_rows": unit,
            "accum_nav_rows": accum,
        },
    }


def _select_nav_candidate(
    candidates: list[tuple[str, list[dict]]],
    *,
    policy: dict[str, Any],
) -> tuple[str | None, list[dict], dict[str, Any]]:
    settings = policy["nav_source_policy"]
    priorities = {
        source: len(settings["source_priority"]) - index
        for index, source in enumerate(settings["source_priority"])
    }
    described = [
        (source, rows, _nav_candidate_metadata(source, rows))
        for source, rows in candidates
        if rows
    ]
    if not described:
        return None, [], {"selected": None, "candidates": []}

    def rank(item: tuple[str, list[dict], dict[str, Any]]) -> tuple[Any, ...]:
        source, _rows, metadata = item
        quality = metadata["quality"]
        values = {
            "latest_date": parse_nav_date(metadata["latest_date"]) or date.min,
            "source_priority": priorities.get(source, 0),
            "quality": (
                quality["usable_rows"],
                quality["unit_nav_rows"],
                quality["accum_nav_rows"],
                quality["row_count"],
            ),
        }
        return tuple(values[str(key)] for key in settings["selection_order"])

    selected = max(described, key=rank)
    return selected[0], selected[1], {
        "selected": selected[2],
        "selection_order": list(settings["selection_order"]),
        "candidates": [item[2] for item in described],
    }


async def load_nav_history(
    code: str,
    client: FundDataClient | None = None,
    *,
    policy: dict[str, Any] | None = None,
) -> dict:
    """iFund 累计净值优先（主源，公募基金一律 iFund）；不足/失败时 Tushare 兜底。

    - 最新净值（nav）= 单位净值（对齐三方平台展示，非复权）
    - 日涨幅（change_pct）= 单位净值口径（(今-昨)/昨，对齐平台规则）；iFund 无 unit 时补 Tushare limit=8
    - 区间收益率（ret_3m/6m/12m）= **直读 fund_details**（蛋卷口径 return_3m/6m/1y，
      2026-09-01 数据唯一性调整）；fund_details 缺失时回退 iFund 复权净值（adj_nav）自算兜底
    """
    effective_policy = _policy(policy)
    nav_policy = effective_policy["nav_source_policy"]
    client = client or FundDataClient()
    # Tushare 基金表统一用 .OF（to_of_code 会按 A 股规则给 519981 判成 .SH，导致 fund 接口查空）
    ts = f"{bare_code(code)}.OF"
    history_limit = int(nav_policy["history_limit"])
    ifund = await client.ifund_nav(bare_code(code), limit=history_limit)
    ifund_rows = _nav_rows_from_ifund(ifund)
    candidates: list[tuple[str, list[dict]]] = [("ifund", ifund_rows)]
    if not ifund_rows or len(ifund_rows) < int(nav_policy["primary_min_history_rows"]):
        tushare = await client.tushare_nav(ts, limit=history_limit)
        alt = _nav_rows_from_tushare(tushare)
        candidates.append(("tushare", alt))
    source, rows, selection_metadata = _select_nav_candidate(
        candidates,
        policy=effective_policy,
    )
    change = compute_nav_change(rows)
    # 日涨幅对齐平台（单位净值口径）：仅当 iFund 无 unit_nav 时，用 Tushare limit=8 的 unit 序列重算。
    # 注意：unit==accum（无分红基金）是正常现象，不再触发重算覆盖 iFund 更新的净值。
    if not change.get("unit_nav"):
        try:
            tsh8 = await client.tushare_nav(
                ts,
                limit=int(nav_policy["unit_nav_fallback_limit"]),
            )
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
        "source_selection": selection_metadata,
        "policy_version": effective_policy["policy_version"],
        "nav_source_policy_version": nav_policy["version"],
        **change,
        **rets,
    }


async def estimate(
    code: str,
    *,
    client: FundDataClient | None = None,
    depth: int = 0,
    write_cache: bool = False,
    policy: dict[str, Any] | None = None,
) -> dict:
    """估算单只基金净值。数据源失败时 est=null，不抛错。"""
    client = client or FundDataClient()
    code = bare_code(code)
    effective_policy = _policy(policy)
    try:
        return await _estimate_inner(
            code,
            client=client,
            depth=depth,
            write_cache=write_cache,
            policy=effective_policy,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("fund estimate failed %s: %s", code, exc)
        return empty_estimate(code, error=str(exc)[:200], policy=effective_policy)


async def _estimate_inner(
    code: str,
    *,
    client: FundDataClient,
    depth: int,
    write_cache: bool,
    policy: dict[str, Any],
) -> dict:
    detail, holdings_payload, cls_info, nav_bundle, etf_code = await asyncio.gather(
        client.ifund_detail(code),
        client.ifund_holdings(code),
        client.ifund_class(code),
        load_nav_history(code, client=client, policy=policy),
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
        policy=policy,
    )

    registry = policy["benchmark_proxy_registry"]
    assets = policy["underlying_assets"]
    symbols: list[str] = [str(item) for item in assets["quote_basket"]]
    idx = parse_index_symbol(f"{benchmark} {name}", policy=policy)
    if idx:
        symbols.append(idx)
    for h in holdings:
        sym = to_stock_symbol(str(h.get("asset_code") or ""))
        if sym:
            symbols.append(sym)
        sw = (h.get("sw_l1") or "").strip()
        for key in (
            registry["industry_proxies"].get(sw),
            registry["industry_aliases"].get(sw),
            registry["realtime_industry_proxies"].get(sw),
        ):
            if key and not str(key).endswith(".SI"):
                symbols.append(key)
    symbols.extend(registry["realtime_industry_proxies"].values())

    async def _resolve_gold() -> tuple[float | None, bool]:
        if strategy not in ("gold", "qdii"):
            return None, False
        gold_assets = assets["gold"]
        cross = any(
            keyword in _lower(name)
            for keyword in gold_assets["international_name_keywords"]
        )
        if strategy == "gold" and not cross:
            if any(keyword in name for keyword in gold_assets["deferred_name_keywords"]):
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
        client.realtime_quotes(assets["fx_symbols"])
        if strategy in ("gold", "qdii")
        else asyncio.sleep(0, result={}),
        client.tushare_index_daily(str(assets["beta_benchmark"])),
    )
    if etf_code and etf_chg is not None:
        strategy = "etf_linkage"
    gold_chg, gold_actual_fallback = gold_result
    fx_quote = next(
        (fx_map.get(str(symbol)) for symbol in assets["fx_symbols"] if fx_map.get(str(symbol))),
        None,
    )
    fx_chg = _chg(fx_quote)

    quote_day = (
        _quote_trade_date(quotes, policy=policy)
        or parse_nav_date(nav_date)
        or _today(policy)
    )

    async def _load_sw_payload() -> dict | None:
        for offset in range(int(assets["industry_history_lookback_days"])):
            day = quote_day - timedelta(days=offset)
            if day.weekday() >= 5:
                continue
            payload = await client.tushare_sw_daily(trade_date=day.strftime("%Y%m%d"))
            if _items(payload):
                return payload
        return None

    weekly = None
    if strategy == "money":
        weekly = _weekly_yield_from_nav(
            nav_bundle.get("rows") or [],
            detail,
            policy=policy,
        )

    async def _load_child_returns() -> list[tuple[float, float]] | None:
        fof_policy = policy["fund_strategy_policy"]["strategies"]["fof"]
        if strategy != "fof" or depth >= int(fof_policy["maximum_depth"]):
            return None
        child_inputs: list[tuple[float, Any]] = []
        for h in holdings[: int(fof_policy["maximum_children"])]:
            htype = (h.get("holding_type") or "").lower()
            asset = str(h.get("asset_code") or "")
            w = _pct(h.get("hold_ratio")) or 0.0
            if htype == "stock" or to_stock_symbol(asset) and htype != "fund":
                continue
            if len(re.sub(r"\D", "", asset)) != 6:
                continue
            child_inputs.append(
                (
                    w,
                    estimate(
                        asset,
                        client=client,
                        depth=depth + 1,
                        write_cache=False,
                        policy=policy,
                    ),
                )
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
    _inject_sw_quotes(quotes, sw_payload, policy=policy)
    fund_beta = regress_fund_beta(
        nav_bundle.get("rows") or [],
        _items(index_daily),
        policy=policy,
    )
    error_stats = load_estimate_error_stats(code, policy=policy)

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
        policy=policy,
    )
    if result.get("bias") is None and error_stats.get("bias") is not None:
        result["bias"] = round(float(error_stats["bias"]), 4)
        result["bias_n"] = error_stats.get("bias_n")
    elif result.get("bias_n") is None and error_stats.get("bias_n"):
        result["bias_n"] = error_stats.get("bias_n")
    maybe_write_estimate_error(
        code,
        result,
        _num(nav_bundle.get("change_pct")),
        nav_bundle.get("nav_date"),
        policy=policy,
    )
    if write_cache:
        upsert_estimate_cache(result)
    return result


def is_est_stale(
    updated_at: str | None,
    stale_seconds: int | None = None,
    *,
    now: datetime | None = None,
    policy: dict[str, Any] | None = None,
) -> bool:
    dt = parse_ts(updated_at)
    if dt is None:
        return True
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    else:
        reference = reference.astimezone(timezone.utc)
    ttl = (
        est_stale_seconds(now, policy=policy)
        if stale_seconds is None
        else stale_seconds
    )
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
    if not est.get("policy_version"):
        est = restore_estimate_policy_metadata(dict(est))
    breakdown = dict(est.get("breakdown") or {})
    breakdown[_POLICY_CACHE_META_KEY] = {
        key: est.get(key)
        for key in (
            "policy_version",
            "policy_snapshot",
            "backtest_status",
            "data_as_of",
            "calendar_status",
        )
    }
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
                json.dumps(breakdown, ensure_ascii=False),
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
