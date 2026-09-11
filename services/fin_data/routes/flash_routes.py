"""/flash* 端点 — 同花快讯查询。

路径保持与原 query_api 内联实现 1:1（不带 router prefix）：
  /flash               按日期 / 日期范围列出
  /flash/premarket     盘前快讯
  /flash/search        关键词检索
  /flash/latest        最新 N 条
  /flash/{id}          按 ID 单条
  /flash/meta/dates    已有数据日期列表
  /flash/meta/count    某日条数
"""

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from routes.param_desc import DESC_LIMIT
from core._error_utils import safe_error
from core.db import (
    count_by_date,
    get_by_id,
    get_latest,
    list_by_date,
    list_by_date_range,
    list_dates,
    list_premarket,
    search,
)
from core.db_connection import DatabaseUnavailableError

router = APIRouter(tags=["flash"])

def _database_unavailable(exc: DatabaseUnavailableError) -> JSONResponse:
    return safe_error("database_unavailable", exc, status=503)

@router.get("/flash", deprecated=True)
def api_list_by_date(
    date: str | None = Query(None, description="日期 YYYY-MM-DD"),
    start: str | None = Query(None, description="起始日期（与 end 一起用）"),
    end: str | None = Query(None, description="结束日期"),
):
    try:
        if date:
            items = list_by_date(date)
            return {"date": date, "count": len(items), "items": items}
        if start and end:
            items = list_by_date_range(start, end)
            return {"start": start, "end": end, "count": len(items), "items": items}
    except DatabaseUnavailableError as exc:
        return _database_unavailable(exc)
    except ValueError as e:
        # db.list_by_date_range 在窗口 > MAX_FLASH_RANGE_DAYS 时抛
        # ValueError 防 DoS——把它转成 400 让用户知道窗口超限。
        return JSONResponse(
            status_code=400,
            content={
                "error": "invalid_request",
                "message": str(e)[:200],
            },
        )
    return JSONResponse(
        status_code=400,
        content={"error": "请提供 date 或 (start, end)"},
    )

@router.get("/flash/premarket", deprecated=True)
def api_premarket(date: str = Query(..., description="日期 YYYY-MM-DD")):
    try:
        items = list_premarket(date)
    except DatabaseUnavailableError as exc:
        return _database_unavailable(exc)
    return {"date": date, "premarket_count": len(items), "items": items}

@router.get("/flash/search", deprecated=True)
def api_search(
    q: str = Query(..., description="关键词"),
    limit: int = Query(100, ge=1, le=500, description=DESC_LIMIT),
):
    try:
        items = search(q, limit=limit)
    except DatabaseUnavailableError as exc:
        return _database_unavailable(exc)
    return {"keyword": q, "count": len(items), "items": items}

@router.get("/flash/latest", deprecated=True)
def api_latest(limit: int = Query(20, ge=1, le=200, description=DESC_LIMIT)):
    try:
        items = get_latest(limit=limit)
    except DatabaseUnavailableError as exc:
        return _database_unavailable(exc)
    return {"count": len(items), "items": items}

@router.get("/flash/{flash_id:int}", deprecated=True)
def api_get_by_id(flash_id: int):
    try:
        item = get_by_id(flash_id)
    except DatabaseUnavailableError as exc:
        return _database_unavailable(exc)
    if item is None:
        return JSONResponse(
            status_code=404, content={"error": "not_found", "id": flash_id}
        )
    return item

@router.get("/flash/meta/dates", deprecated=True)
def api_dates():
    try:
        dates = list_dates()
    except DatabaseUnavailableError as exc:
        return _database_unavailable(exc)
    return {"dates": dates, "count": len(dates)}

@router.get("/flash/meta/count", deprecated=True)
def api_count_by_date(date: str = Query(..., description="日期 YYYY-MM-DD")):
    try:
        n = count_by_date(date)
    except DatabaseUnavailableError as exc:
        return _database_unavailable(exc)
    return {"date": date, "count": n}
