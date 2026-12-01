"""Administrator API for the live fund estimation strategy policy."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException

from app.fund_strategy_policy import (
    get_fund_strategy_policy_snapshot,
    save_fund_strategy_policy_override,
)
from app.templates import get_admin_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin", tags=["fund-strategy-admin"])


@router.get("/fund-strategy-policy")
def get_admin_fund_strategy_policy(
    _admin: Annotated[dict, Depends(get_admin_user)],
):
    return get_fund_strategy_policy_snapshot()


@router.put("/fund-strategy-policy")
def put_admin_fund_strategy_policy(
    body: dict[str, Any],
    _admin: Annotated[dict, Depends(get_admin_user)],
):
    try:
        return save_fund_strategy_policy_override(body)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OSError as exc:
        logger.warning("save fund strategy policy failed", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail=f"基金估值策略写入失败：{exc}",
        ) from exc
