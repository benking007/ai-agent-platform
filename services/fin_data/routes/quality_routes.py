#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""/api/v1/quality — Phase 3 质量巡检 API。"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from routes.param_desc import DESC_LIMIT
from routes.cron_routes import require_admin_password

from quality.quality_runner import build_report, run_daily_check
from quality.quality_store import list_checks, list_results, seed_default_checks

router = APIRouter(prefix="/api/v1/quality", tags=["quality"])

def _err(status: int, msg: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": msg})

@router.get("/checks")
def quality_checks():
    seed_default_checks()
    return {"items": list_checks()}

@router.get("/results")
def quality_results(
    scope: Optional[str] = Query(None),
    date: Optional[str] = Query(None, alias="date"),
    limit: int = Query(100, ge=1, le=500, description=DESC_LIMIT),
):
    return {"items": list_results(scope=scope, date_str=date, limit=limit)}

@router.get("/report")
def quality_report():
    return build_report()

@router.post("/run", dependencies=[Depends(require_admin_password)])
def quality_run(scope: Optional[str] = Query(None)):
    try:
        return run_daily_check(scope=scope)
    except Exception as ex:  # noqa: BLE001
        return _err(500, str(ex)[:400])
