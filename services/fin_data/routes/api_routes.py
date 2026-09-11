#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
可扩展数据源 API 路由：/api/v1/sources 与 /api/v1/sources/{source_id}/...

新增数据源只需在 sources.py 注册，此处无需改代码。
"""

import json
import os
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from routes.param_desc import DESC_LIMIT
from clients.sources import get_source_handlers, list_sources
from clients.tushare_handler import TushareSkillUnavailable
from core._error_utils import safe_error
from core.db_connection import DatabaseUnavailableError

router = APIRouter(prefix="/api/v1/sources", tags=["sources"])
BEIJING_TZ = timezone(timedelta(hours=8))
NEWS_STALE_DAYS = max(1, int(os.getenv("FIN_DATA_NEWS_STALE_DAYS", "3")))

def _news_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            timestamp = float(value)
            if timestamp > 10_000_000_000:
                timestamp /= 1000
            return datetime.fromtimestamp(timestamp, tz=BEIJING_TZ).date()
        except (OSError, OverflowError, ValueError):
            return None
    text = str(value or "").strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None

def _news_health(items: list[dict], *, today: date | None = None) -> dict[str, Any]:
    dates: list[date] = []
    for item in items:
        for key in ("date", "createTime", "create_time", "time", "showTime"):
            parsed = _news_date(item.get(key))
            if parsed is not None:
                dates.append(parsed)
                break
    latest = max(dates) if dates else None
    current = today or datetime.now(BEIJING_TZ).date()
    lag_days = max(0, (current - latest).days) if latest else None
    if latest is None:
        status = "unknown"
    elif lag_days is not None and lag_days > NEWS_STALE_DAYS:
        status = "stalled"
    else:
        status = "healthy"
    return {
        "status": status,
        "latest_index_date": latest.isoformat() if latest else None,
        "lag_days": lag_days,
        "stale_after_days": NEWS_STALE_DAYS,
        "checked_date": current.isoformat(),
    }

def _global_news_fallback(keyword: str, limit: int) -> dict[str, Any]:
    """Use fin-data's existing Eastmoney 7x24 endpoint as first fallback."""
    from aspd_routes.em import aspd_news_global

    response = aspd_news_global(page_size=max(50, min(200, limit * 5)))
    if isinstance(response, JSONResponse):
        detail = json.loads(response.body or b"{}")
        raise RuntimeError(  # noqa: TRY004 - JSONResponse 表示备用上游调用失败
            str(detail.get("detail") or detail.get("error") or detail)
        )
    records = response.get("records") if isinstance(response, dict) else []
    needle = keyword.casefold().strip()
    matched = []
    for record in records or []:
        haystack = f"{record.get('title') or ''} {record.get('summary') or ''}".casefold()
        if needle and needle not in haystack:
            continue
        item = dict(record)
        item["source"] = "eastmoney_global"
        item["date"] = str(item.get("time") or "")[:10]
        matched.append(item)
        if len(matched) >= limit:
            break
    return {
        "source": "/api/v1/aspd/news/global",
        "count": len(matched),
        "items": matched,
    }

def _search_ths_flash_with_fallback(
    handlers: dict[str, Any], keyword: str, limit: int
) -> dict[str, Any]:
    primary_items: list[dict] = []
    primary_error: Exception | None = None
    try:
        primary_items = handlers["search"](keyword, limit=limit)
    except DatabaseUnavailableError:
        # 保持现有 503 语义；myfund news 层会在 fin-data 不可用时继续网页兜底。
        raise
    except Exception as exc:  # noqa: BLE001 - fallback owns failure semantics
        primary_error = exc

    health_items: list[dict] = []
    health_error: Exception | None = None
    try:
        health_items = handlers["get_latest"](limit=1)
    except DatabaseUnavailableError:
        raise
    except Exception as exc:  # noqa: BLE001 - fallback owns failure semantics
        health_error = exc
    health = _news_health(health_items)

    if primary_error is None and health_error is None and health["status"] == "healthy":
        return {
            "source_id": "ths_flash",
            "keyword": keyword,
            "count": len(primary_items),
            "items": primary_items,
            "source_health": health,
            "source_stalled": False,
            "active_source": "ths_flash",
            "fallback": {"attempted": False},
        }

    fallback_error = ""
    try:
        fallback = _global_news_fallback(keyword, limit)
    except Exception as exc:  # noqa: BLE001 - response must declare failed fallback
        fallback = {"source": "/api/v1/aspd/news/global", "count": 0, "items": []}
        fallback_error = f"{exc.__class__.__name__}: {exc}"

    fallback_ok = not fallback_error
    if primary_error is not None and not fallback_ok:
        raise primary_error
    active_items = fallback["items"] if fallback_ok else primary_items
    active_source = fallback["source"] if fallback_ok else "ths_flash"
    declaration = (
        "ths_flash 查询不可用，已切换备用源"
        if primary_error is not None
        else "ths_flash 最新索引停滞，已切换备用源"
    )
    if health_error is not None:
        declaration = "ths_flash 最新索引探测失败，已切换备用源"
    return {
        "source_id": "ths_flash",
        "keyword": keyword,
        "count": len(active_items),
        "items": active_items,
        "primary_count": len(primary_items),
        "primary_items": primary_items,
        "source_health": health,
        "source_stalled": True,
        "declaration": declaration,
        "active_source": active_source,
        "fallback": {
            "attempted": True,
            "source": fallback["source"],
            "ok": fallback_ok,
            "error": fallback_error or None,
        },
    }

def _source_not_found(source_id: str) -> JSONResponse:
    """统一 404 响应：只暴露请求的 source_id（客户端原本就知道），不外泄
    内部 KeyError 字符串。"""
    return JSONResponse(status_code=404, content={
        "error": "source_not_found",
        "source_id": source_id,
    })

@router.get("")
def api_list_sources():
    """列出所有可用数据源，供前端下拉与扩展展示。"""
    return {"sources": list_sources()}

@router.get("/{source_id}/dates")
def api_source_dates(source_id: str):
    """某数据源已有数据日期列表。"""
    try:
        h = get_source_handlers(source_id)
        dates = h["list_dates"]()
        return {"source_id": source_id, "dates": dates, "count": len(dates)}
    except DatabaseUnavailableError as e:
        return safe_error("database_unavailable", e, status=503)
    except KeyError:
        return _source_not_found(source_id)
    except Exception as e:
        return safe_error("query_failed", e)

@router.get("/{source_id}/search")
def api_source_search(
    source_id: str,
    q: str = Query(..., description="关键词"),
    limit: int = Query(100, ge=1, le=500, description=DESC_LIMIT),
):
    """关键词检索。"""
    try:
        h = get_source_handlers(source_id)
        if source_id == "ths_flash":
            return _search_ths_flash_with_fallback(h, q, limit)
        items = h["search"](q, limit=limit)
        return {"source_id": source_id, "keyword": q, "count": len(items), "items": items}
    except DatabaseUnavailableError as e:
        return safe_error("database_unavailable", e, status=503)
    except KeyError:
        return _source_not_found(source_id)
    except Exception as e:
        return safe_error("query_failed", e)

@router.get("/{source_id}/premarket")
def api_source_premarket(
    source_id: str,
    date: str = Query(..., description="日期 YYYY-MM-DD"),
):
    """盘前快讯（当日 9:30 前）。"""
    try:
        h = get_source_handlers(source_id)
        items = h["list_premarket"](date)
        return {"source_id": source_id, "date": date, "premarket_count": len(items), "items": items}
    except DatabaseUnavailableError as e:
        return safe_error("database_unavailable", e, status=503)
    except KeyError:
        return _source_not_found(source_id)
    except Exception as e:
        return safe_error("query_failed", e)

@router.get("/{source_id}/list")
def api_source_list(
    source_id: str,
    date: str | None = Query(None, description="单日 YYYY-MM-DD"),
    start: str | None = Query(None, description="起始日期"),
    end: str | None = Query(None, description="结束日期"),
    pool_name: str | None = Query(None, description="选股通全时可选：池类型 limit_up/limit_up_broken 等"),
    limit: int | None = Query(None, ge=1, le=5000, description="限制返回条数（列表型数据源）"),
):
    """按日或日期范围查询；选股通全支持 pool_name 按池筛选。"""
    try:
        h = get_source_handlers(source_id)
        if "list_by_date_or_range" in h:
            if source_id == "xuangubao_pool" and pool_name is not None:
                items = h["list_by_date_or_range"](date=date, start=start, end=end, pool_name=pool_name)
            elif source_id in ("yp_topic", "emo_mover_interpret"):
                items = h["list_by_date_or_range"](date=date, start=start, end=end, limit=limit)
            else:
                items = h["list_by_date_or_range"](date=date, start=start, end=end)
        else:
            if date:
                items = h["list_by_date"](date)
            elif start and end:
                items = h["list_by_date_range"](start, end)
            else:
                return JSONResponse(status_code=400, content={"error": "请提供 date 或 (start, end)"})
        if limit is not None and isinstance(items, list) and source_id != "yp_topic":
            items = items[:limit]
        # 选股通全可能返回 { date, pools } 或单池列表，count 需兼容
        count = len(items) if isinstance(items, list) else sum(len(v) for v in (items.get("pools") or {}).values())
        return {"source_id": source_id, "count": count, "items": items}
    except DatabaseUnavailableError as e:
        return safe_error("database_unavailable", e, status=503)
    except KeyError:
        return _source_not_found(source_id)
    except ValueError as e:
        # list_by_date_range 等抛 ValueError 表示日期窗口违规（见 db.py
        # 加上的硬上限）。这是用户可纠正的错误，给一条简短提示而不是 500。
        return JSONResponse(status_code=400, content={"error": "invalid_request", "message": str(e)[:200]})
    except Exception as e:
        return safe_error("query_failed", e)

@router.get("/{source_id}/latest")
def api_source_latest(
    source_id: str,
    limit: int = Query(20, ge=1, le=200, description=DESC_LIMIT),
):
    """最新 N 条。"""
    try:
        h = get_source_handlers(source_id)
        items = h["get_latest"](limit=limit)
        return {"source_id": source_id, "count": len(items), "items": items}
    except DatabaseUnavailableError as e:
        return safe_error("database_unavailable", e, status=503)
    except KeyError:
        return _source_not_found(source_id)
    except Exception as e:
        return safe_error("query_failed", e)

@router.get("/{source_id}/item/{item_id}")
def api_source_item(source_id: str, item_id: int):
    """按 id 查单条（若该源支持）。"""
    try:
        h = get_source_handlers(source_id)
        if "get_by_id" not in h:
            return JSONResponse(status_code=404, content={"error": "source does not support get_by_id"})
        item = h["get_by_id"](item_id)
        if item is None:
            return JSONResponse(status_code=404, content={"error": "not_found", "id": item_id})
        return item
    except DatabaseUnavailableError as e:
        return safe_error("database_unavailable", e, status=503)
    except KeyError:
        return _source_not_found(source_id)
    except Exception as e:
        return safe_error("query_failed", e)

@router.get("/tushare_finance/stock-info")
def api_tushare_stock_info(
    ts_code: str = Query(..., description="股票代码，如 000001.SZ"),
):
    try:
        h = get_source_handlers("tushare_finance")
        item = h["get_stock_info"](ts_code)
        return {"source_id": "tushare_finance", "ts_code": ts_code, "item": item}
    except TushareSkillUnavailable as e:
        return safe_error("tushare_unavailable", e, status=503)
    except Exception as e:
        return safe_error("query_failed", e)

@router.get("/tushare_finance/stock-daily", deprecated=True)
def api_tushare_stock_daily(
    ts_code: str = Query(..., description="股票代码，如 000001.SZ"),
    start_date: str = Query(..., description="开始日期 YYYY-MM-DD 或 YYYYMMDD"),
    end_date: str = Query(..., description="结束日期 YYYY-MM-DD 或 YYYYMMDD"),
):
    try:
        h = get_source_handlers("tushare_finance")
        items = h["get_stock_daily"](ts_code, start_date, end_date)
        return {"source_id": "tushare_finance", "ts_code": ts_code, "start_date": start_date, "end_date": end_date, "count": len(items), "items": items}
    except TushareSkillUnavailable as e:
        return safe_error("tushare_unavailable", e, status=503)
    except Exception as e:
        return safe_error("query_failed", e)

@router.get("/tushare_finance/index-daily", deprecated=True)
def api_tushare_index_daily(
    ts_code: str = Query(..., description="指数代码，如 000300.SH"),
    start_date: str = Query(..., description="开始日期 YYYY-MM-DD 或 YYYYMMDD"),
    end_date: str = Query(..., description="结束日期 YYYY-MM-DD 或 YYYYMMDD"),
):
    try:
        h = get_source_handlers("tushare_finance")
        items = h["get_index_daily"](ts_code, start_date, end_date)
        return {"source_id": "tushare_finance", "ts_code": ts_code, "start_date": start_date, "end_date": end_date, "count": len(items), "items": items}
    except TushareSkillUnavailable as e:
        return safe_error("tushare_unavailable", e, status=503)
    except Exception as e:
        return safe_error("query_failed", e)

def _legacy_tushare_finance_payload(
    result,
    endpoint: str,
    ts_code: str,
    start_date: str,
    end_date: str,
):
    """Keep the old /sources/tushare_finance/* envelope while delegating to B2."""
    if isinstance(result, JSONResponse):
        return result
    payload = dict(result or {})
    payload.setdefault("source_id", "tushare_finance")
    payload.setdefault("ts_code", ts_code)
    payload.setdefault("start_date", start_date)
    payload.setdefault("end_date", end_date)
    payload["_proxy"] = endpoint
    return payload

@router.get("/tushare_finance/financial-indicator", deprecated=True)
def api_tushare_financial_indicator(
    ts_code: str = Query(..., description="股票代码，如 000001.SZ"),
    start_date: str = Query(..., description="开始日期 YYYY-MM-DD 或 YYYYMMDD"),
    end_date: str = Query(..., description="结束日期 YYYY-MM-DD 或 YYYYMMDD"),
):
    try:
        from routes.tushare_fina_routes import fina_indicator_route

        result = fina_indicator_route(
            ts_code=ts_code,
            ann_date=None,
            start_date=start_date,
            end_date=end_date,
            period=None,
            fields=None,
            limit=500,
        )
        return _legacy_tushare_finance_payload(
            result,
            "/api/v1/tushare/fina/indicator",
            ts_code,
            start_date,
            end_date,
        )
    except TushareSkillUnavailable as e:
        return safe_error("tushare_unavailable", e, status=503)
    except Exception as e:
        return safe_error("query_failed", e)

@router.get("/tushare_finance/income", deprecated=True)
def api_tushare_income(
    ts_code: str = Query(..., description="股票代码，如 000001.SZ"),
    start_date: str = Query(..., description="开始日期 YYYY-MM-DD 或 YYYYMMDD"),
    end_date: str = Query(..., description="结束日期 YYYY-MM-DD 或 YYYYMMDD"),
):
    try:
        from routes.tushare_fina_routes import fina_income

        result = fina_income(
            ts_code=ts_code,
            ann_date=None,
            f_ann_date=None,
            start_date=start_date,
            end_date=end_date,
            period=None,
            report_type=None,
            comp_type=None,
            fields=None,
            limit=500,
        )
        return _legacy_tushare_finance_payload(
            result,
            "/api/v1/tushare/fina/income",
            ts_code,
            start_date,
            end_date,
        )
    except TushareSkillUnavailable as e:
        return safe_error("tushare_unavailable", e, status=503)
    except Exception as e:
        return safe_error("query_failed", e)
