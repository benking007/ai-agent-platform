"""Administrator API for budgets of newly created micro research runs."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from .micro_research_config import (
    get_micro_research_config_document,
    save_micro_research_config,
)
from .templates import get_admin_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin/micro-research-config", tags=["micro-research-config"])
health_router = APIRouter(prefix="/api/admin/micro-research", tags=["micro-research-config"])
AdminUser = Annotated[dict, Depends(get_admin_user)]


@router.get("")
def get_admin_micro_research_config(_admin: AdminUser) -> dict[str, Any]:
    return get_micro_research_config_document()


@router.get("/quality")
def get_admin_micro_research_quality(_admin: AdminUser):
    from .micro_research_quality_config import get_micro_research_quality_document
    return get_micro_research_quality_document()


@router.put("/quality")
def put_admin_micro_research_quality(admin: AdminUser, body: Annotated[dict[str, Any], Body()]):
    from .micro_research_quality_config import save_micro_research_quality
    try:
        return save_micro_research_quality(body, updated_by=int(admin["id"]))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception:
        logger.warning("micro research quality settings save failed", exc_info=True)
        raise HTTPException(503, "微投研视觉评审设置暂时无法保存") from None


@router.put("")
def put_admin_micro_research_config(
    admin: AdminUser,
    body: Annotated[dict[str, Any], Body()],
) -> dict[str, Any]:
    try:
        return save_micro_research_config(body, updated_by=int(admin["id"]))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("save micro research config failed", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail="微投研预算暂时无法保存，请稍后重试",
        ) from exc


@health_router.get("/health")
def get_admin_micro_research_health(
    _admin: AdminUser,
    hours: Annotated[int, Query(ge=1, le=336)] = 24,
) -> dict[str, Any]:
    """Run outcomes across processes plus this process's stage timings and browser pool."""
    from .micro_research_browser_pool import browser_health
    from .micro_research_golden_schedule import last_result
    from .micro_research_observability import METRICS, run_health
    return {"runs": run_health(hours), "process": METRICS.snapshot(), "browser": browser_health(),
            "golden": last_result()}


@health_router.post("/browser-probe")
async def probe_admin_micro_research_browser(_admin: AdminUser) -> dict[str, Any]:
    """Launch one sandboxed browser through the pool against a fixed static page."""
    import time

    from .micro_research_browser_pool import browser_health
    from .micro_research_validation import run_browser_check

    started = time.monotonic()
    result = await run_browser_check(_PROBE_HTML, mode="test")
    return {"ok": result.get("ok") is True, "errors": list(result.get("errors") or [])[:10],
            "duration_ms": int((time.monotonic() - started) * 1000), "browser": browser_health()}


_PROBE_HTML = ("<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
               "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><title>probe</title></head>"
               "<body><main><h1>browser probe</h1></main></body></html>")
