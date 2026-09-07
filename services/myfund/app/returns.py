# -*- coding: utf-8 -*-
"""公募基金区间收益率 — 唯一计算标准（纯函数，无 IO / 无 db / 无网络）。

口径（所有收益率计算必须走本模块，禁止各自发明）：
- 累计净值优先：默认 ``accum_nav``，缺失时回退 ``nav`` / ``unit_nav``。
- 区间收益率 = (latest / base - 1) * 100，百分比，四位小数。
- 基准点按**日历月回退**（推荐，外部平台口径）：as_of 减 N 个日历月；
  跨年自动处理；日溢出取目标月末（如 3/31 减 1 月 → 2/28 或闰年 2/29）。
  例：8/28 三个月前 = 5/28，禁止用 90 自然日回退（会误取 5/29）。
- 基准 / 最新点取「<= 目标日最近净值点」；非交易日取前最近交易日。
- 历史不足（无 <= 目标日的点，或有效点不足两点）返回 None。
- ``days=`` 自然日回退仅为兼容旧行为，**不推荐**。
- ``start`` / ``end`` 显式区间日期。
"""
from __future__ import annotations

import calendar
import math
import re
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Sequence

NavPoint = tuple[date, float]


def parse_nav_date(value: Any) -> date | None:
    """解析 ``YYYYMMDD`` / ``YYYY-MM-DD`` 等日期；失败返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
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


def months_back(d: date, months: int) -> date:
    """日历月回退：8/28 - 3 月 → 5/28；跨年自动处理；日溢出取月末。"""
    m0 = d.month - 1 - months
    y = d.year + m0 // 12
    m = m0 % 12 + 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)


def to_nav_points(
    rows: Iterable[Any],
    *,
    nav_field: str = "accum_nav",
    fallback: Sequence[str] = ("nav", "unit_nav"),
    adj_offset: float | None = None,
) -> list[NavPoint]:
    """归一化任意行格式为 ``(date, nav)``：升序、同日去重（后者覆盖）、去无效。

    ``adj_offset``：前复权平移量（= 最新累计每份分红 C = accum_latest - unit_latest）。
    提供时返回前复权净值 ``nav - adj_offset``（平台「近 N 月涨跌幅」口径，如蚂蚁/天天）。
    """
    points: list[NavPoint] = []
    fields = (nav_field, *fallback)
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        d = parse_nav_date(row.get("nav_date") or row.get("date"))
        val = None
        for key in fields:
            val = _num(row.get(key))
            if val is not None:
                break
        if d is None or val is None:
            continue
        if adj_offset is not None:
            val = val - adj_offset
        points.append((d, val))
    points.sort(key=lambda x: x[0])
    uniq: dict[date, float] = {}
    for d, v in points:
        uniq[d] = v
    return [(d, uniq[d]) for d in sorted(uniq)]


def _on_or_before(points: Sequence[NavPoint], target: date) -> NavPoint | None:
    found: NavPoint | None = None
    for p in points:
        if p[0] <= target:
            found = p
        else:
            break
    return found


def interval_return(
    points: Sequence[NavPoint],
    *,
    as_of: date | None = None,
    months: int | None = None,
    days: int | None = None,
    start: date | None = None,
    end: date | None = None,
) -> float | None:
    """单段区间收益率（latest/base-1，百分比）。

    取基准点模式（优先级 ``start`` > ``months`` > ``days``）：
    - ``months``：日历月回退（默认推荐）
    - ``days``：自然日回退（不推荐，兼容旧行为）
    - ``start`` / ``end``：显式区间
    """
    if not points:
        return None
    ordered = list(points)
    as_of = as_of or (end if end is not None else ordered[-1][0])
    latest = _on_or_before(ordered, as_of)
    if latest is None:
        return None

    base_target: date | None = None
    if start is not None:
        base_target = start
        if end is not None:
            latest = _on_or_before(ordered, end) or latest
    elif months is not None:
        if months <= 0:
            return None
        base_target = months_back(as_of, months)
    elif days is not None:
        if days <= 0:
            return None
        base_target = as_of - timedelta(days=days)
    else:
        return None

    base = _on_or_before(ordered, base_target)
    if base is None or base[1] <= 0:
        return None
    if latest[0] < base[0]:
        return None
    return round((latest[1] / base[1] - 1.0) * 100.0, 4)


def period_returns(
    points: Sequence[NavPoint],
    *,
    as_of: date | None = None,
    months: Sequence[int] = (3, 6, 12),
) -> dict[str, float | None]:
    """多窗口批量，键名兼容 ``ret_3m`` / ``ret_6m`` / ``ret_12m``。"""
    out: dict[str, float | None] = {f"ret_{m}m": None for m in months}
    if len(points) < 2:
        return out
    for m in months:
        out[f"ret_{m}m"] = interval_return(points, as_of=as_of, months=m)
    return out


def nav_change(
    points: Sequence[NavPoint],
    *,
    as_of: date | None = None,
) -> dict[str, Any]:
    """相邻两点涨跌。``change`` 绝对值，``change_pct`` 百分比。

    输出保留外部兼容字段 ``nav_prev``（历史上实际等于最新点净值），并新增语义
    正确的 ``nav_current`` / ``previous_nav`` 与弃用标记。调用方可渐进迁移。
    """
    empty = {
        "nav": None,
        "nav_date": None,
        "unit_nav": None,
        "accum_nav": None,
        "change": None,
        "change_pct": None,
        "nav_prev": None,
        "nav_current": None,
        "previous_nav": None,
        "nav_prev_deprecated": True,
    }
    if not points:
        return empty
    ordered = list(points)
    as_of = as_of or ordered[-1][0]
    idx = None
    for i in range(len(ordered) - 1, -1, -1):
        if ordered[i][0] <= as_of:
            idx = i
            break
    if idx is None:
        idx = len(ordered) - 1
    last = ordered[idx]
    prev = ordered[idx - 1] if idx >= 1 else None
    change = (last[1] - prev[1]) if prev else None
    change_pct = ((last[1] / prev[1] - 1.0) * 100.0) if prev and prev[1] else None
    return {
        "nav": last[1],
        "nav_date": last[0].isoformat(),
        "unit_nav": last[1],
        "accum_nav": None,
        "change": None if change is None else round(change, 6),
        "change_pct": None if change_pct is None else round(change_pct, 4),
        "nav_prev": last[1],
        "nav_current": last[1],
        "previous_nav": prev[1] if prev else None,
        "nav_prev_deprecated": True,
    }


def annualized(ret_pct: float | None, days: int | float | None) -> float | None:
    """区间收益年化：``(1 + r)^(365/days) - 1``，百分比。无效输入返回 None。"""
    if ret_pct is None or days is None:
        return None
    try:
        d = float(days)
        r = float(ret_pct)
    except (TypeError, ValueError):
        return None
    if d <= 0 or not math.isfinite(d) or not math.isfinite(r):
        return None
    return round(((1.0 + r / 100.0) ** (365.0 / d) - 1.0) * 100.0, 4)
