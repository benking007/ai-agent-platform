# -*- coding: utf-8 -*-
"""
红 K 线统计 API 路由：/api/v1/kline/...

提供按连红天数、红K天数、涨跌幅排序的便捷查询接口。
"""

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from db import (
    get_kline_stats_latest,
    list_kline_stats_by_date,
    list_kline_stats_dates,
    search_kline_stats,
    count_kline_stats_by_date,
    init_db,
    get_connection,
)

router = APIRouter(prefix="/api/v1/kline", tags=["kline"])


def _get_latest_date() -> str | None:
    """获取最新数据日期"""
    dates = list_kline_stats_dates()
    return dates[0] if dates else None


@router.get("/top")
def kline_top(
    by: str = Query("consecutive", description="排序字段: consecutive(连红天数) / red_days(红K天数) / change(30日涨幅)"),
    limit: int = Query(20, ge=1, le=500, description="返回条数"),
    min_consecutive: int = Query(0, ge=0, description="最少连红天数（过滤）"),
    min_red_days: int = Query(0, ge=0, description="最少红K天数（过滤）"),
    date: str = Query(None, description="日期（默认最新）"),
):
    """
    📊 红 K 线排行榜

    按连红天数、红K天数或30日涨幅排序，支持最小值过滤。

    **示例:**
    - `/api/v1/kline/top?by=consecutive&min_consecutive=5` → 连红≥5天排行
    - `/api/v1/kline/top?by=change&limit=20` → 30日涨幅 TOP20
    - `/api/v1/kline/top?by=red_days&min_red_days=20` → 红K≥20天排行
    """
    order_map = {
        "consecutive": "consecutive_red_days",
        "red_days": "red_days_in_period",
        "change": "period_change_pct",
    }
    if by not in order_map:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_order_by", "valid": sorted(order_map.keys())},
        )
    order_by = order_map[by]

    target_date = date or _get_latest_date()
    if not target_date:
        return JSONResponse(status_code=503, content={"error": "暂无数据，请等待定时任务执行"})

    # 获取较多数据用于过滤
    fetch_limit = max(limit * 3, 500) if (min_consecutive > 0 or min_red_days > 0) else limit
    rows = list_kline_stats_by_date(target_date, order_by=order_by, limit=fetch_limit)

    # 过滤
    if min_consecutive > 0:
        rows = [r for r in rows if r.get("consecutive_red_days", 0) >= min_consecutive]
    if min_red_days > 0:
        rows = [r for r in rows if r.get("red_days_in_period", 0) >= min_red_days]

    items = rows[:limit]

    return {
        "date": target_date,
        "order_by": by,
        "count": len(items),
        "total_filtered": len(rows),
        "items": items,
    }


@router.get("/stock/{code}")
def kline_stock(code: str):
    """
    🔍 查询某只股票的红 K 线数据

    支持 6 位代码（如 600519）或带后缀代码（如 600519.SH）。
    返回所有可用日期的历史数据。
    """
    rows = search_kline_stats(code, limit=100)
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
    target_date = date or _get_latest_date()
    if not target_date:
        return JSONResponse(status_code=503, content={"error": "暂无数据"})

    total = count_kline_stats_by_date(target_date)
    if total == 0:
        return JSONResponse(status_code=503, content={"error": f"{target_date} 无数据"})

    # 获取全量计算摘要
    init_db()
    conn = get_connection()
    try:
        row = conn.execute("""
            SELECT
                COUNT(*) as total,
                MAX(consecutive_red_days) as max_consecutive,
                AVG(consecutive_red_days) as avg_consecutive,
                AVG(red_days_in_period) as avg_red_days,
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

        return summary
    finally:
        conn.close()


@router.get("/dates")
def kline_dates():
    """📅 有数据的日期列表"""
    dates = list_kline_stats_dates()
    return {"dates": dates, "count": len(dates)}
