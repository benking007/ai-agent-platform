#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trading-date utility for ASH / HK / US markets.

Eliminates ad-hoc T-day arithmetic and example-date hardcoding in prompts.
All date math is deterministic and lives here; LLMs only consume pre-rendered labels.

# Market definitions (口径)

| 市场 | 日历来源 (fin-data) | 时区 | 收市时点（T 日"完成"判定） |
|---|---|---|---|
| ASH | /api/v1/findata/stock/trade-cal | CST (UTC+8) | 15:00 CST |
| HK  | /api/v1/findata/hk/trade-cal    | HKT (UTC+8) | 16:10 HKT |
| US  | /api/v1/findata/us/trade-cal    | ET (UTC-4/5) | 16:00 ET |

The "T day" is the **most recent trading day whose close has passed at ref_time**.
For markets still in session (e.g. HK at 14:00 HKT), T = today (in-session counts).
For markets not yet open (e.g. US at 02:00 ET = pre-market dead zone) → last closed day.

Public API:
    t_day(market)                  → "YYYYMMDD"
    t_minus(market, n)             → "YYYYMMDD"
    is_trading_day(market, yyyymmdd) → bool
    format_md(yyyymmdd, wd=True)   → "6/10 周二"
    label_for_date(market, yyyymmdd) → "T-1 (6/10 周二)"
    data_dates_map(market, n=5)    → {"T": "6/11 周三", "T-1": "6/10 周二", ...}
    session_active(market)         → bool (盘中?)
"""

from __future__ import annotations

import threading
import time as _time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, time as dtime, date as ddate
from functools import lru_cache
from typing import Dict, List, Literal, Optional

from common import query_fin_data

Market = Literal["ASH", "HK", "US"]

# Time zones (compatible with stdlib only, no zoneinfo dependency surprises)
CST = timezone(timedelta(hours=8))      # A 股 / 港股 (HKT 同 CST)
ET_STD = timezone(timedelta(hours=-5))  # EST
ET_DST = timezone(timedelta(hours=-4))  # EDT
# US DST 2026 transitions (approximate hardcoded — Tushare's us_tradecal is the source of truth for trading days; DST only matters for "is past 16:00 ET" check, off-by-1h rarely matters near boundaries)
# Use March 8 → November 1 2026 (DST active)
_DST_START_2026 = datetime(2026, 3, 8, tzinfo=timezone.utc)
_DST_END_2026 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def _now_et() -> datetime:
    """Approximate current ET (handles 2026 DST window)."""
    now_utc = datetime.now(timezone.utc)
    if _DST_START_2026 <= now_utc < _DST_END_2026:
        return now_utc.astimezone(ET_DST)
    return now_utc.astimezone(ET_STD)


def _now_cst() -> datetime:
    return datetime.now(CST)


# ---- Calendar cache ----
@dataclass
class _CalCache:
    cal_dates: List[str]  # sorted ASC list of "YYYYMMDD" for open days
    fetched_at: float


_CAL_TTL = 24 * 3600  # 24 hours
_CAL: Dict[Market, Optional[_CalCache]] = {"ASH": None, "HK": None, "US": None}
_CAL_LOCK = threading.Lock()


def _endpoint_for(market: Market) -> str:
    return {
        "ASH": "/api/v1/findata/stock/trade-cal",
        "HK":  "/api/v1/findata/hk/trade-cal",
        "US":  "/api/v1/findata/us/trade-cal",
    }[market]


# 本地权威非交易日数据目录（按年存储），优先级 > Tushare
_LOCAL_NTD_DIR = "/root/workspace/ai-agent-platform/agents/portfolio-tracker/data/non_trading_days"

# 本地 closed_days 缓存：year -> market -> set[YYYYMMDD]
_LOCAL_NTD_CACHE: Dict[int, Dict[str, set]] = {}


def _load_local_non_trading_days(year: int) -> Optional[Dict[str, set]]:
    """加载 <year>.json，返回 {market: set[YYYYMMDD closed]}。文件不存在返回 None。"""
    import json as _json
    import os as _os
    if year in _LOCAL_NTD_CACHE:
        return _LOCAL_NTD_CACHE[year]
    path = _os.path.join(_LOCAL_NTD_DIR, f"{year}.json")
    if not _os.path.isfile(path):
        return None
    try:
        with open(path) as f:
            data = _json.load(f)
    except Exception:
        return None
    out: Dict[str, set] = {}
    for m, blob in (data.get("markets") or {}).items():
        cd = blob.get("closed_days") if isinstance(blob, dict) else None
        if isinstance(cd, list):
            out[m] = set(cd)
    _LOCAL_NTD_CACHE[year] = out
    return out


def _derive_open_days_from_local(
    market: Market,
    start_yyyymmdd: str,
    end_yyyymmdd: str,
) -> Optional[List[str]]:
    """用本地 closed_days 推 [start, end] 区间的 open day list。

    若区间内任何一年没有本地数据 → 返回 None（让 caller 退回 Tushare）。
    """
    s_y, s_m, s_d = int(start_yyyymmdd[:4]), int(start_yyyymmdd[4:6]), int(start_yyyymmdd[6:8])
    e_y, e_m, e_d = int(end_yyyymmdd[:4]), int(end_yyyymmdd[4:6]), int(end_yyyymmdd[6:8])
    start_d = ddate(s_y, s_m, s_d)
    end_d = ddate(e_y, e_m, e_d)
    years_needed = list(range(start_d.year, end_d.year + 1))
    closed_union: set = set()
    for y in years_needed:
        local = _load_local_non_trading_days(y)
        if local is None or market not in local:
            return None  # 本年度缺失 → 退回 Tushare
        closed_union |= local[market]
    out: List[str] = []
    cur = start_d
    while cur <= end_d:
        ymd = cur.strftime("%Y%m%d")
        if ymd not in closed_union:
            out.append(ymd)
        cur = cur + timedelta(days=1)
    return out


def _fetch_calendar(market: Market) -> List[str]:
    """拉取 ±180 天交易日历，返回排序的 YYYYMMDD open-day 列表。

    优先用本地 `data/non_trading_days/<year>.json`，缺失时退回 Tushare trade-cal。
    """
    today = _now_cst().date()
    start = (today - timedelta(days=180)).strftime("%Y%m%d")
    end = (today + timedelta(days=180)).strftime("%Y%m%d")
    # 本地数据优先
    local_open = _derive_open_days_from_local(market, start, end)
    if local_open is not None:
        return local_open
    # Tushare 回退
    resp = query_fin_data(_endpoint_for(market), {"start_date": start, "end_date": end})
    items = resp.get("items") or []
    return sorted(
        c["cal_date"] for c in items
        if isinstance(c, dict) and c.get("is_open") and c.get("cal_date")
    )


def _get_calendar(market: Market) -> List[str]:
    """进程级 24h 缓存的交易日列表。"""
    now = _time.time()
    with _CAL_LOCK:
        cached = _CAL[market]
        if cached and (now - cached.fetched_at) < _CAL_TTL:
            return cached.cal_dates
        # 缓存失效 — 拉取
        try:
            dates = _fetch_calendar(market)
        except Exception:
            # 拉取失败：用旧缓存兜底（如果有）
            if cached:
                return cached.cal_dates
            raise
        _CAL[market] = _CalCache(cal_dates=dates, fetched_at=now)
        return dates


# ---- 收市判定 ----
def session_close_passed(market: Market, ref: Optional[datetime] = None) -> bool:
    """ref 时刻该市场今日收市是否已过。

    ref 默认为当前时间（带时区的 datetime）。
    """
    if market == "ASH":
        now = (ref or _now_cst()).astimezone(CST)
        return now.time() >= dtime(15, 0)
    if market == "HK":
        now = (ref or _now_cst()).astimezone(CST)  # HKT == CST
        return now.time() >= dtime(16, 10)
    if market == "US":
        now = (ref or _now_et()).astimezone(ET_DST if _DST_START_2026 <= datetime.now(timezone.utc) < _DST_END_2026 else ET_STD)
        return now.time() >= dtime(16, 0)
    raise ValueError(f"unknown market: {market}")


def session_active(market: Market, ref: Optional[datetime] = None) -> bool:
    """ref 时刻是否在该市场盘中（已开盘且未收盘）。"""
    if market == "ASH":
        now = (ref or _now_cst()).astimezone(CST)
        if now.weekday() >= 5:
            return False
        t = now.time()
        return (dtime(9, 30) <= t < dtime(11, 30)) or (dtime(13, 0) <= t < dtime(15, 0))
    if market == "HK":
        now = (ref or _now_cst()).astimezone(CST)
        if now.weekday() >= 5:
            return False
        t = now.time()
        return (dtime(9, 30) <= t < dtime(12, 0)) or (dtime(13, 0) <= t < dtime(16, 10))
    if market == "US":
        now = (ref or _now_et())
        if now.weekday() >= 5:
            return False
        t = now.time()
        return dtime(9, 30) <= t < dtime(16, 0)
    raise ValueError(f"unknown market: {market}")


# ---- T 日核心 ----
def _ref_date_for(market: Market) -> str:
    """Return the calendar reference date (YYYYMMDD) for this market based on now."""
    if market == "US":
        return _now_et().strftime("%Y%m%d")
    return _now_cst().strftime("%Y%m%d")


def t_day(market: Market) -> str:
    """该市场当前 T 日。规则：
    - 若 ref 日是交易日且**已开盘**（盘中 or 已收盘）→ T = 该日
    - 否则 T = ref 日之前最近一个交易日
    """
    ref = _ref_date_for(market)
    cal = _get_calendar(market)
    # 是交易日 + 已开盘 → 用本日
    if ref in cal:
        # 检查是否已开盘（A 股 9:30 / HK 9:30 / US 9:30 ET）
        if market == "ASH":
            now = _now_cst()
            if now.time() >= dtime(9, 15):  # 含集合竞价
                return ref
        elif market == "HK":
            now = _now_cst()
            if now.time() >= dtime(9, 0):
                return ref
        elif market == "US":
            now = _now_et()
            if now.time() >= dtime(9, 30):
                return ref
    # 否则取之前最近一个交易日
    prev = [d for d in cal if d < ref]
    if not prev:
        raise RuntimeError(f"no trading day before {ref} for {market}")
    return prev[-1]


def t_minus(market: Market, n: int) -> str:
    """T-N 交易日。n=0 等价于 t_day。"""
    if n < 0:
        raise ValueError("n must be >= 0")
    if n == 0:
        return t_day(market)
    cal = _get_calendar(market)
    td = t_day(market)
    # 找到 td 在 cal 中的索引（向后兼容：td 可能不在 cal 中——理论不应发生，但兜底）
    try:
        idx = cal.index(td)
    except ValueError:
        # td 不在 cal 中：找最接近的更早交易日
        prev = [d for d in cal if d <= td]
        if not prev:
            raise
        idx = cal.index(prev[-1])
    if idx - n < 0:
        raise RuntimeError(f"calendar window too small for T-{n} in {market}")
    return cal[idx - n]


def t_plus(market: Market, n: int) -> str:
    """T+N 交易日（向后看的交易日，用于结算 / 解禁 / 除权日推算）。"""
    if n < 0:
        raise ValueError("n must be >= 0")
    if n == 0:
        return t_day(market)
    cal = _get_calendar(market)
    td = t_day(market)
    try:
        idx = cal.index(td)
    except ValueError:
        future = [d for d in cal if d >= td]
        if not future:
            raise
        idx = cal.index(future[0])
    if idx + n >= len(cal):
        raise RuntimeError(f"calendar window too small for T+{n} in {market}")
    return cal[idx + n]


def cross_check_with_tushare(market: Market) -> Dict[str, List[str]]:
    """对照本地 closed_days 与 Tushare trade-cal 的差异（诊断用）。

    返回 {"only_in_local": [...], "only_in_tushare": [...], "window": "YYYYMMDD-YYYYMMDD"}
    only_in_local: 本地标记为非交易日，但 Tushare 标记为开市
    only_in_tushare: Tushare 标记为非交易日，但本地标记为开市
    """
    today = _now_cst().date()
    start = (today - timedelta(days=180)).strftime("%Y%m%d")
    end = (today + timedelta(days=180)).strftime("%Y%m%d")
    local_open = _derive_open_days_from_local(market, start, end)
    if local_open is None:
        return {"_error": ["local data not available"], "only_in_local": [], "only_in_tushare": []}
    resp = query_fin_data(_endpoint_for(market), {"start_date": start, "end_date": end})
    items = resp.get("items") or []
    tushare_open = set(
        c["cal_date"] for c in items
        if isinstance(c, dict) and c.get("is_open") and c.get("cal_date")
    )
    local_open_set = set(local_open)
    return {
        "window": f"{start}-{end}",
        "only_in_local_open":   sorted(local_open_set - tushare_open),  # 本地开市 Tushare 不开市
        "only_in_tushare_open": sorted(tushare_open - local_open_set),  # Tushare 开市 本地不开市
    }


def is_trading_day(market: Market, yyyymmdd: str) -> bool:
    return yyyymmdd in _get_calendar(market)


# ---- 格式化 ----
_WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def format_md(yyyymmdd: str, with_weekday: bool = True) -> str:
    """"20260610" → "6/10 周二"（with_weekday=False 时只返回 "6/10"）。"""
    if not yyyymmdd or len(yyyymmdd) != 8:
        return yyyymmdd or ""
    try:
        y, m, d = int(yyyymmdd[:4]), int(yyyymmdd[4:6]), int(yyyymmdd[6:8])
        date = ddate(y, m, d)
    except ValueError:
        return yyyymmdd
    md = f"{m}/{d}"
    if with_weekday:
        md += " " + _WEEKDAY_CN[date.weekday()]
    return md


def label_for_date(market: Market, yyyymmdd: str) -> str:
    """该日期相对该市场当前 T 的标签，如 "T-1 (6/10 周二)"。

    若不在交易日历范围 → 仅返回 format_md 结果。
    """
    md = format_md(yyyymmdd)
    if not is_trading_day(market, yyyymmdd):
        return md
    cal = _get_calendar(market)
    td = t_day(market)
    try:
        idx_t = cal.index(td)
        idx_d = cal.index(yyyymmdd)
    except ValueError:
        return md
    delta = idx_d - idx_t
    if delta == 0:
        tag = "T"
    elif delta < 0:
        tag = f"T{delta}"  # delta is negative, e.g. T-1
    else:
        tag = f"T+{delta}"
    return f"{tag} ({md})"


def data_dates_map(market: Market, n: int = 5, include_t_plus: int = 0) -> Dict[str, str]:
    """返回该市场最近 n 个交易日（T → T-(n-1)）+ 未来 include_t_plus 个交易日的标签映射。

    Returns:
        {"T": "6/11 周三", "T-1": "6/10 周二", ...}
        美股加 "(美东)" 后缀以消除跨时区歧义。
    """
    out: Dict[str, str] = {}
    suffix = " (美东)" if market == "US" else ""
    for i in range(n):
        try:
            d = t_minus(market, i)
        except Exception:
            continue
        key = "T" if i == 0 else f"T-{i}"
        out[key] = format_md(d) + suffix
    for j in range(1, include_t_plus + 1):
        cal = _get_calendar(market)
        try:
            idx = cal.index(t_day(market))
            if idx + j < len(cal):
                out[f"T+{j}"] = format_md(cal[idx + j]) + suffix
        except Exception:
            continue
    return out


def annotate_with_label(
    market: Market,
    obj: dict,
    date_field: str = "trade_date",
    out_md_field: str = "_date_md",
    out_label_field: str = "_t_label",
) -> dict:
    """给一个字典就地插入 _date_md 和 _t_label 字段（基于其 trade_date）。

    用法：
        annotate_with_label("ASH", south_today)
        # south_today 现在多了 "_date_md": "6/10 周二", "_t_label": "T-1 (6/10 周二)"
    """
    if not isinstance(obj, dict):
        return obj
    td = obj.get(date_field)
    if td and isinstance(td, str) and len(td) == 8:
        try:
            obj[out_md_field] = format_md(td)
            obj[out_label_field] = label_for_date(market, td)
        except Exception:
            pass
    return obj


__all__ = [
    "Market",
    "t_day",
    "t_minus",
    "t_plus",
    "is_trading_day",
    "session_active",
    "session_close_passed",
    "format_md",
    "label_for_date",
    "data_dates_map",
    "annotate_with_label",
    "cross_check_with_tushare",
]
