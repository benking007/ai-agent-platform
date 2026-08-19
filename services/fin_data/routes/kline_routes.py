# -*- coding: utf-8 -*-
"""
红 K 线统计 API 路由：/api/v1/kline/...

提供按连红天数、红K天数、涨跌幅排序的便捷查询接口。
"""

import copy
import os
import time
from datetime import datetime

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from core.db import (
    get_kline_stats_latest,
    get_kline_stats_latest_date,
    list_kline_stats_by_date,
    list_kline_stats_dates,
    search_kline_stats,
    count_kline_stats_by_date,
    get_connection,
)

router = APIRouter(prefix="/api/v1/kline", tags=["kline"])

_KLINE_LATEST_DATE_CACHE: tuple[float, str | None] | None = None
_KLINE_TOP_CACHE: dict[tuple, tuple[float, dict]] = {}
_KLINE_SUMMARY_CACHE: dict[str, tuple[float, dict]] = {}


def _cache_ttl_seconds() -> int:
    try:
        return max(0, int(os.getenv("FIN_DATA_KLINE_CACHE_TTL_SECONDS", "60")))
    except (TypeError, ValueError):
        return 60


def _copy_payload(payload: dict) -> dict:
    return copy.deepcopy(payload)


def _get_latest_date() -> str | None:
    """获取最新数据日期"""
    global _KLINE_LATEST_DATE_CACHE
    ttl = _cache_ttl_seconds()
    now = time.time()
    if ttl > 0 and _KLINE_LATEST_DATE_CACHE and _KLINE_LATEST_DATE_CACHE[0] > now:
        return _KLINE_LATEST_DATE_CACHE[1]
    latest = get_kline_stats_latest_date(ensure_schema=False)
    if ttl > 0:
        _KLINE_LATEST_DATE_CACHE = (now + ttl, latest)
    return latest


def _valid_date(date: str) -> bool:
    try:
        return datetime.strptime(date, "%Y-%m-%d").strftime("%Y-%m-%d") == date
    except (TypeError, ValueError):
        return False


def _query_top_payload(
    *,
    target_date: str | None,
    order_by: str,
    by: str,
    limit: int,
    min_consecutive: int,
    min_red_days: int,
    min_period_days: int,
    with_volume: int,
) -> dict | None:
    from core.new_read import query_kline_top, try_new

    hit = try_new(
        None,
        query_kline_top,
        target_date,
        order_by,
        by,
        limit,
        min_consecutive,
        min_red_days,
        min_period_days,
        with_volume,
    )
    if hit is not None:
        return hit
    conn = get_connection()
    try:
        if not target_date:
            row = conn.execute(
                "SELECT date FROM kline_stats ORDER BY date DESC LIMIT 1"
            ).fetchone()
            target_date = row["date"] if row else None
        if not target_date:
            return None

        where = ["date = ?"]
        params: list = [target_date]
        if min_consecutive > 0:
            where.append("consecutive_red_days >= ?")
            params.append(int(min_consecutive))
        if min_red_days > 0:
            where.append("red_days_in_period >= ?")
            params.append(int(min_red_days))
        if min_period_days > 0:
            where.append("period_days >= ?")
            params.append(int(min_period_days))
        if with_volume:
            where.append("volume > volume_ma5 * 1.2")
        where_sql = " WHERE " + " AND ".join(where)

        rows = conn.execute(
            f"SELECT * FROM kline_stats{where_sql} ORDER BY {order_by} DESC, code ASC LIMIT ?",
            [*params, int(limit)],
        ).fetchall()
        count_row = conn.execute(
            f"SELECT COUNT(*) AS n FROM kline_stats{where_sql}",
            params,
        ).fetchone()
        total_filtered = int(count_row["n"] if count_row else 0)
        return {
            "date": target_date,
            "order_by": by,
            "count": len(rows),
            "total_filtered": total_filtered,
            "items": [dict(r) for r in rows],
        }
    finally:
        conn.close()


@router.get("/top")
def kline_top(
    by: str = Query("consecutive", description="排序字段: consecutive(连红天数) / red_days(红K天数) / change(30日涨幅)"),
    limit: int = Query(20, ge=1, le=500, description="返回条数"),
    min_consecutive: int = Query(0, ge=0, description="最少连红天数（过滤）"),
    min_red_days: int = Query(0, ge=0, description="最少红K天数（过滤）"),
    with_volume: int = Query(0, ge=0, le=1, description="是否只返回放量红K：1=volume > volume_ma5 * 1.2，0=不过滤"),
    date: str = Query(None, description="日期（默认最新）"),
):
    """
    📊 红 K 线排行榜

    按连红天数、红K天数或30日涨幅排序，支持最小值过滤。

    **示例:**
    - `/api/v1/kline/top?by=consecutive&min_consecutive=5` → 连红≥5天排行
    - `/api/v1/kline/top?by=consecutive&with_volume=1` → 放量红K排行
    - `/api/v1/kline/top?by=change&limit=20` → 30日涨幅 TOP20
    - `/api/v1/kline/top?by=red_days&min_red_days=20` → 红K≥20天排行
    """
    order_map = {
        "consecutive": "consecutive_red_days",
        "red_days": "natural_red_days",
        "change": "period_change_pct",
    }
    if by not in order_map:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_order_by", "valid": sorted(order_map.keys())},
        )
    order_by = order_map[by]

    if date and not _valid_date(date):
        return JSONResponse(
            status_code=400,
            content={"error": "bad_date", "message": "date 必须为 YYYY-MM-DD"},
        )

    min_period_days = 20 if by == "change" else 0
    ttl = _cache_ttl_seconds()
    cache_key = (date or "__latest__", by, limit, min_consecutive, min_red_days, min_period_days, with_volume)
    now = time.time()
    cached = _KLINE_TOP_CACHE.get(cache_key)
    if ttl > 0 and cached and cached[0] > now:
        return _copy_payload(cached[1])

    payload = _query_top_payload(
        target_date=date,
        order_by=order_by,
        by=by,
        limit=limit,
        min_consecutive=min_consecutive,
        min_red_days=min_red_days,
        min_period_days=min_period_days,
        with_volume=with_volume,
    )
    if payload is None:
        return JSONResponse(status_code=503, content={"error": "暂无数据，请等待定时任务执行"})
    if ttl > 0:
        _KLINE_TOP_CACHE[cache_key] = (now + ttl, _copy_payload(payload))
    return payload


@router.get("/stock/{code}")
def kline_stock(code: str):
    """
    🔍 查询某只股票的红 K 线数据

    支持 6 位代码（如 600519）或带后缀代码（如 600519.SH）。
    返回所有可用日期的历史数据。
    """
    rows = search_kline_stats(code, limit=100, ensure_schema=False)
    if not rows:
        return JSONResponse(status_code=404, content={"error": f"未找到 {code} 的红K线数据"})

    return {
        "code": code,
        "count": len(rows),
        "items": rows,
    }


@router.get("/summary")
def kline_summary(
    date: str = Query(None, description="日期（默认最新）"),
):
    """
    📈 全市场红 K 线摘要

    返回市场整体的红K线统计概览。
    """
    if date and not _valid_date(date):
        return JSONResponse(
            status_code=400,
            content={"error": "bad_date", "message": "date 必须为 YYYY-MM-DD"},
        )

    target_date = date or _get_latest_date()
    if not target_date:
        return JSONResponse(status_code=503, content={"error": "暂无数据"})

    ttl = _cache_ttl_seconds()
    now = time.time()
    cached = _KLINE_SUMMARY_CACHE.get(target_date)
    if ttl > 0 and cached and cached[0] > now:
        return _copy_payload(cached[1])

    from core.new_read import kline_stats_summary, try_new

    new_summary = try_new(None, kline_stats_summary, target_date)
    if new_summary is not None:
        if ttl > 0:
            _KLINE_SUMMARY_CACHE[target_date] = (now + ttl, _copy_payload(new_summary))
        return new_summary

    total = count_kline_stats_by_date(target_date, ensure_schema=False)
    if total == 0:
        return JSONResponse(status_code=503, content={"error": f"{target_date} 无数据"})

    conn = get_connection()
    try:
        row = conn.execute("""
            SELECT
                COUNT(*) as total,
                MAX(consecutive_red_days) as max_consecutive,
                AVG(consecutive_red_days) as avg_consecutive,
                AVG(red_days_in_period) as avg_red_days,
                AVG(natural_red_days) as avg_natural_red_days,
                SUM(limit_up_days) as limit_up_days,
                SUM(pseudo_red_days) as pseudo_red_days,
                AVG(weighted_red_score) as avg_weighted_red_score,
                AVG(period_change_pct) as avg_change,
                SUM(CASE WHEN period_change_pct > 0 THEN 1 ELSE 0 END) as up_count,
                SUM(CASE WHEN period_change_pct < 0 THEN 1 ELSE 0 END) as down_count,
                SUM(CASE WHEN period_change_pct = 0 THEN 1 ELSE 0 END) as flat_count,
                SUM(CASE WHEN consecutive_red_days >= 3 THEN 1 ELSE 0 END) as streak_3_plus,
                SUM(CASE WHEN consecutive_red_days >= 5 THEN 1 ELSE 0 END) as streak_5_plus,
                SUM(CASE WHEN consecutive_red_days >= 8 THEN 1 ELSE 0 END) as streak_8_plus,
                MAX(period_change_pct) as max_change,
                MIN(period_change_pct) as min_change
            FROM kline_stats WHERE date = ?
        """, (target_date,)).fetchone()

        def _round_or_none(value, digits):
            return round(value, digits) if value is not None else None

        summary = {
            "date": target_date,
            "total_stocks": row["total"],
            "max_consecutive_red": row["max_consecutive"],
            "avg_consecutive_red": _round_or_none(row["avg_consecutive"], 1),
            "avg_red_days": _round_or_none(row["avg_red_days"], 1),
            "avg_natural_red_days": _round_or_none(row["avg_natural_red_days"], 1),
            "limit_up_days": row["limit_up_days"],
            "pseudo_red_days": row["pseudo_red_days"],
            "avg_weighted_red_score": _round_or_none(row["avg_weighted_red_score"], 2),
            "avg_change_pct": _round_or_none(row["avg_change"], 2),
            "up_count": row["up_count"],
            "down_count": row["down_count"],
            "flat_count": row["flat_count"],
            "streak_3_plus": row["streak_3_plus"],
            "streak_5_plus": row["streak_5_plus"],
            "streak_8_plus": row["streak_8_plus"],
            "max_change_pct": _round_or_none(row["max_change"], 2),
            "min_change_pct": _round_or_none(row["min_change"], 2),
        }

        if ttl > 0:
            _KLINE_SUMMARY_CACHE[target_date] = (now + ttl, _copy_payload(summary))
        return summary
    finally:
        conn.close()


@router.get("/dates")
def kline_dates():
    """📅 有数据的日期列表"""
    dates = list_kline_stats_dates(ensure_schema=False)
    return {"dates": dates, "count": len(dates)}
