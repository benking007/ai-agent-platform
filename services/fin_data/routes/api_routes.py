#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
可扩展数据源 API 路由：/api/v1/sources 与 /api/v1/sources/{source_id}/...

新增数据源只需在 sources.py 注册，此处无需改代码。
"""

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from clients.sources import get_source_handlers, list_sources
from clients.tushare_handler import TushareSkillUnavailable
from core._error_utils import safe_error
from core.db_connection import DatabaseUnavailableError

router = APIRouter(prefix="/api/v1/sources", tags=["sources"])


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
    limit: int = Query(100, ge=1, le=500),
):
    """关键词检索。"""
    try:
        h = get_source_handlers(source_id)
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
    limit: int = Query(20, ge=1, le=200),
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
