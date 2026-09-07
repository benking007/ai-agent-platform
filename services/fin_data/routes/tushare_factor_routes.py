"""Tushare 量化因子库专用端点。"""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from factors.service import FactorError, TushareFactorService

router = APIRouter(prefix="/api/v1/tushare/factor", tags=["tushare-factor"])
_service = TushareFactorService()


def _error(exc: FactorError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.code, "code": exc.code, "message": exc.message},
    )


@router.get("/list")
def factor_list(factor_type: str | None = Query(None)):
    """读取七天本地目录缓存；缺失/陈旧时全量刷新 factor_list。"""
    try:
        return _service.list_catalog(factor_type=factor_type)
    except FactorError as exc:
        return _error(exc)


@router.get("/value")
def factor_value(
    ts_code: str | None = Query(None),
    factor_name: str | None = Query(None),
    trade_date: str | None = Query(None),
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    with_pct: bool = Query(False),
):
    """查询长表因子值，含目录白名单、持久缓存、分页、退避与日更回退。"""
    try:
        return _service.query_values(
            ts_code=ts_code,
            factor_name=factor_name,
            trade_date=trade_date,
            start_date=start_date,
            end_date=end_date,
            with_pct=with_pct,
        )
    except FactorError as exc:
        return _error(exc)
