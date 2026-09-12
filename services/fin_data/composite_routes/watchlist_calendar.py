"""/api/v1/composite/watchlist-calendar — 持仓 + 观察池未来 N 天事件日历。

聚合维度：
  - 业绩预告 / 业绩快报 / 财报披露日
  - 限售解禁
  - 分红除权除息 / 派息
  - 港股通名单变更（如适用）
  - 公告披露（巨潮）

输入：?codes=000426.SZ,00700.HK,02722.HK&days=14
输出：按日期排序的事件列表 + 按 code 分组
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from ._fetchers import fetch_json

CODES_QUERY_DESC = (
    "必填参数 codes：逗号分隔、必带 .SH/.SZ/.BJ/.HK 后缀。"
    "示例：000426.SZ,00700.HK,02722.HK"
)
_MISSING_CODES_DETAIL = (
    "缺少必填参数 codes（逗号分隔、必带 .SH/.SZ/.BJ/.HK 后缀）"
)
_EMPTY_CODES_DETAIL = (
    "codes 解析后为空：请传入逗号分隔、必带 .SH/.SZ/.BJ/.HK 后缀的代码"
)


class _WatchlistCalendarRoute(APIRoute):
    """Query(...) 使 OpenAPI required=true；未传仍回 400 missing_codes。"""

    def get_route_handler(self):
        inner = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await inner(request)
            except RequestValidationError as exc:
                for err in exc.errors():
                    loc = err.get("loc") or ()
                    if "codes" in loc:
                        return JSONResponse(
                            status_code=400,
                            content={
                                "error": "missing_codes",
                                "detail": _MISSING_CODES_DETAIL,
                            },
                        )
                raise

        return handler


router = APIRouter(route_class=_WatchlistCalendarRoute)

BJ_TZ = timezone(timedelta(hours=8))


def _today_yyyymmdd() -> str:
    return datetime.now(BJ_TZ).strftime("%Y%m%d")


def _add_days_yyyymmdd(yyyymmdd: str, days: int) -> str:
    d = datetime.strptime(yyyymmdd, "%Y%m%d")
    return (d + timedelta(days=days)).strftime("%Y%m%d")


def _is_a_share(ts_code: str) -> bool:
    return ts_code.endswith(".SH") or ts_code.endswith(".SZ") or ts_code.endswith(".BJ")


def _is_hk(ts_code: str) -> bool:
    return ts_code.endswith(".HK")


async def _fetch_forecast_for_code(ts_code: str, start: str, end: str) -> list[dict[str, Any]]:
    """业绩预告 forecast 表（A 股）。"""
    if not _is_a_share(ts_code):
        return []
    try:
        data = await fetch_json(
            "/api/v1/tushare/fina/forecast",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": 5},
        )
    except Exception:
        return []
    items = (data or {}).get("items") or []
    out = []
    for it in items:
        out.append({
            "ts_code": ts_code,
            "event_type": "业绩预告",
            "event_date": it.get("ann_date") or it.get("end_date"),
            "details": {
                "type": it.get("type"),
                "p_change_min": it.get("p_change_min"),
                "p_change_max": it.get("p_change_max"),
                "net_profit_min": it.get("net_profit_min"),
                "net_profit_max": it.get("net_profit_max"),
                "summary": (it.get("summary") or "")[:200],
            },
            "_source": "tushare/fina/forecast",
        })
    return out


async def _fetch_express_for_code(ts_code: str, start: str, end: str) -> list[dict[str, Any]]:
    """业绩快报 express 表（A 股）。"""
    if not _is_a_share(ts_code):
        return []
    try:
        data = await fetch_json(
            "/api/v1/tushare/fina/express",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": 5},
        )
    except Exception:
        return []
    items = (data or {}).get("items") or []
    out = []
    for it in items:
        out.append({
            "ts_code": ts_code,
            "event_type": "业绩快报",
            "event_date": it.get("ann_date"),
            "details": {
                "revenue": it.get("revenue"),
                "revenue_yoy": it.get("yoy_sales"),
                "n_income": it.get("n_income"),
                "n_income_yoy": it.get("yoy_net_profit"),
                "eps": it.get("diluted_eps"),
            },
            "_source": "tushare/fina/express",
        })
    return out


async def _fetch_disclosure_for_code(ts_code: str, end: str) -> list[dict[str, Any]]:
    """财报披露计划 disclosure_date（A 股）。"""
    if not _is_a_share(ts_code):
        return []
    try:
        data = await fetch_json(
            "/api/v1/tushare/fina/disclosure-date",
            {"ts_code": ts_code, "limit": 5},
        )
    except Exception:
        return []
    items = (data or {}).get("items") or []
    out = []
    today = _today_yyyymmdd()
    for it in items:
        for k, label in [
            ("modify_date", "财报披露计划-修订"),
            ("pre_date", "财报披露计划-预约"),
            ("actual_date", "财报披露-实际"),
        ]:
            d = it.get(k)
            if d and today <= d <= end:
                out.append({
                    "ts_code": ts_code,
                    "event_type": label,
                    "event_date": d,
                    "details": {
                        "end_date": it.get("end_date"),
                    },
                    "_source": "tushare/fina/disclosure-date",
                })
    return out


async def _fetch_dividend_for_code(ts_code: str, start: str, end: str) -> list[dict[str, Any]]:
    """分红除权除息（A 股 dividend 表 + 港股 hk/income 都没好接口；先 A 股）。"""
    if not _is_a_share(ts_code):
        return []
    try:
        data = await fetch_json(
            "/api/v1/tushare/fina/dividend",
            {"ts_code": ts_code, "limit": 5},
        )
    except Exception:
        return []
    items = (data or {}).get("items") or []
    out = []
    today = _today_yyyymmdd()
    for it in items:
        # 关注未来 ex_date / pay_date
        for k, label in [
            ("ex_date", "除权除息日"),
            ("pay_date", "派息日"),
            ("record_date", "股权登记日"),
        ]:
            d = it.get(k)
            if d and start <= d <= end:
                out.append({
                    "ts_code": ts_code,
                    "event_type": label,
                    "event_date": d,
                    "details": {
                        "cash_div": it.get("cash_div"),
                        "stk_div": it.get("stk_div"),
                        "stk_bo_rate": it.get("stk_bo_rate"),
                        "stk_co_rate": it.get("stk_co_rate"),
                    },
                    "_source": "tushare/fina/dividend",
                })
    return out


async def _fetch_unlock_for_code(ts_code: str, start: str, end: str) -> list[dict[str, Any]]:
    """限售解禁（A 股 share_float 表）。"""
    if not _is_a_share(ts_code):
        return []
    try:
        data = await fetch_json(
            "/api/v1/tushare/fina/share-float",
            {"ts_code": ts_code, "start_date": start, "end_date": end, "limit": 5},
        )
    except Exception:
        return []
    items = (data or {}).get("items") or []
    out = []
    for it in items:
        out.append({
            "ts_code": ts_code,
            "event_type": "限售解禁",
            "event_date": it.get("float_date"),
            "details": {
                "float_share": it.get("float_share"),
                "float_ratio": it.get("float_ratio"),
                "holder_name": it.get("holder_name"),
                "share_type": it.get("share_type"),
            },
            "_source": "tushare/fina/share-float",
        })
    return out


async def _fetch_announcements_for_code(ts_code: str) -> list[dict[str, Any]]:
    """巨潮公告（A 股，参数是 6 位 code 不是 ts_code）— 近 7 天。"""
    if not _is_a_share(ts_code):
        return []
    code6 = ts_code.split(".", 1)[0]  # 600519.SH -> 600519
    try:
        data = await fetch_json("/api/v1/aspd/announcements", {"code": code6, "page_size": 5})
    except Exception:
        return []
    items = (data or {}).get("records") or []
    out = []
    today = _today_yyyymmdd()
    cutoff = _add_days_yyyymmdd(today, -7)
    for it in items:
        d_raw = it.get("date") or ""
        d = d_raw.replace("-", "")[:8]
        if d and d >= cutoff:
            out.append({
                "ts_code": ts_code,
                "event_type": "公告",
                "event_date": d,
                "details": {
                    "title": (it.get("title") or "")[:120],
                    "type": it.get("type"),
                    "url": it.get("url"),
                },
                "_source": "巨潮 (aspd/announcements)",
            })
    return out


async def _gather_one_code(ts_code: str, start: str, end: str) -> list[dict[str, Any]]:
    """为单个 ts_code 并发拉所有事件源。"""
    results = await asyncio.gather(
        _fetch_forecast_for_code(ts_code, start, end),
        _fetch_express_for_code(ts_code, start, end),
        _fetch_disclosure_for_code(ts_code, end),
        _fetch_dividend_for_code(ts_code, start, end),
        _fetch_unlock_for_code(ts_code, start, end),
        _fetch_announcements_for_code(ts_code),
        return_exceptions=True,
    )
    out: list[dict[str, Any]] = []
    for r in results:
        if isinstance(r, list):
            out.extend(r)
    return out


@router.get("/watchlist-calendar")
async def watchlist_calendar(
    codes: str = Query(..., description=CODES_QUERY_DESC),
    days: int = Query(14, ge=1, le=60, description="向后看的窗口（默认 14 天）"),
):
    """持仓 + 观察池未来 N 天事件日历。

    聚合：业绩预告 / 业绩快报 / 财报披露计划 / 限售解禁 / 分红除权除息 / 近期公告
    用途：weekly_review 的「下周关注」、morning_brief 的「今日预警」。

    必填 query：codes（逗号分隔，必须带 .SH/.SZ/.BJ/.HK 后缀）。
    未传 codes 与 codes 解析后为空均返回 400 missing_codes，文案使用参数名 codes。

    示例：
        GET /api/v1/composite/watchlist-calendar?codes=000426.SZ,00700.HK,01357.HK&days=14
    """
    code_list = [c.strip().upper() for c in codes.split(",") if c.strip()]
    if not code_list:
        return JSONResponse(
            status_code=400,
            content={"error": "missing_codes", "detail": _EMPTY_CODES_DETAIL},
        )
    if len(code_list) > 20:
        return JSONResponse(
            status_code=400,
            content={"error": "too_many_codes", "detail": "最多 20 个（防限频）"},
        )

    today = _today_yyyymmdd()
    end = _add_days_yyyymmdd(today, days)

    # 并发拉所有 code
    per_code_results = await asyncio.gather(
        *[_gather_one_code(c, today, end) for c in code_list],
        return_exceptions=True,
    )

    all_events: list[dict[str, Any]] = []
    for r in per_code_results:
        if isinstance(r, list):
            all_events.extend(r)

    # 按 event_date 升序排
    all_events.sort(key=lambda x: (x.get("event_date") or "99999999", x.get("ts_code") or ""))

    # 按 code 分组
    by_code: dict[str, list[dict[str, Any]]] = {}
    for ev in all_events:
        by_code.setdefault(ev["ts_code"], []).append(ev)

    # 按 event_type 统计
    type_counts: dict[str, int] = {}
    for ev in all_events:
        et = ev.get("event_type") or "未知"
        type_counts[et] = type_counts.get(et, 0) + 1

    # 标记是否含 HK / US 代码（提示用户：港股美股事件覆盖目前有限）
    hk_codes = [c for c in code_list if _is_hk(c)]
    a_codes = [c for c in code_list if _is_a_share(c)]
    other_codes = [c for c in code_list if not _is_a_share(c) and not _is_hk(c)]

    return {
        "scope": "持仓/观察池事件日历",
        "window": {"start": today, "end": end, "days": days},
        "input": {
            "codes": code_list,
            "n_a_share": len(a_codes),
            "n_hk": len(hk_codes),
            "n_other": len(other_codes),
        },
        "events": all_events,
        "by_code": by_code,
        "summary": {
            "total_events": len(all_events),
            "event_types": type_counts,
            "_note": (
                "当前覆盖：A 股的业绩预告/快报/披露计划/解禁/分红/公告。"
                "港股事件源 Tushare 较弱，目前主要覆盖巨潮 A 股；港股可后续补 aastock/etnet 爬取。"
                if hk_codes else None
            ),
        },
    }
