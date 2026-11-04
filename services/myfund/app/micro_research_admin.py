"""Administrator API for budgets of newly created micro research runs."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException

from .micro_research_config import (
    get_micro_research_config_document,
    save_micro_research_config,
)
from .templates import get_admin_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin/micro-research-config", tags=["micro-research-config"])
AdminUser = Annotated[dict, Depends(get_admin_user)]


@router.get("")
def get_admin_micro_research_config(_admin: AdminUser) -> dict[str, Any]:
    return get_micro_research_config_document()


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
