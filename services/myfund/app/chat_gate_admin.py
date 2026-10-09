"""Administrator API for ordinary invest chat gate configuration."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .chat_gate_config import (
    get_chat_gate_config_document,
    save_chat_gate_config,
)
from .templates import get_admin_user

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/admin/chat-gate-config", tags=["chat-gate-config"])
AdminUser = Annotated[dict, Depends(get_admin_user)]


class ChatGateConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_concurrent_jobs: int | None = Field(default=None, ge=1, le=50)
    main_wall_timeout_sec: float | None = Field(default=None, ge=60, le=3600)
    finalization_timeout_sec: float | None = Field(default=None, ge=0, le=900)
    tool_timeout_sec: float | None = Field(default=None, ge=10, le=600)
    max_rounds: int | None = Field(default=None, ge=10, le=500)
    llm_error_400_max_attempts: int | None = Field(default=None, ge=0, le=10)
    tool_failure_streak_limit: int | None = Field(default=None, ge=1, le=20)
    orchestration_input_budget_tokens: int | None = Field(
        default=None, ge=50_000, le=2_000_000
    )
    orchestration_output_budget_tokens: int | None = Field(
        default=None, ge=8_000, le=200_000
    )
    orchestration_planner_input_reserve_tokens: int | None = Field(
        default=None, ge=0, le=500_000
    )
    orchestration_planner_output_reserve_tokens: int | None = Field(
        default=None, ge=0, le=100_000
    )
    orchestration_final_input_reserve_tokens: int | None = Field(
        default=None, ge=0, le=1_000_000
    )
    orchestration_final_output_reserve_tokens: int | None = Field(
        default=None, ge=0, le=100_000
    )
    orchestration_planner_timeout_sec: float | None = Field(
        default=None, ge=1, le=300
    )
    orchestration_child_timeout_soft_sec: float | None = Field(
        default=None, ge=10, le=600
    )
    orchestration_child_timeout_hard_sec: float | None = Field(
        default=None, ge=10, le=900
    )
    orchestration_child_max_rounds: int | None = Field(default=None, ge=1, le=50)
    orchestration_required_coverage_threshold: float | None = Field(
        default=None, ge=0, le=1
    )
    orchestration_guide_accountability_threshold: float | None = Field(
        default=None, ge=0, le=1
    )
    orchestration_request_coverage_threshold: float | None = Field(
        default=None, ge=0, le=1
    )
    humanizer_enabled: int | None = Field(default=None, ge=0, le=1)
    humanizer_timeout_sec: float | None = Field(default=None, ge=10, le=900)
    humanizer_max_output_tokens: int | None = Field(
        default=None, ge=1_024, le=64_000
    )


@router.get("")
def get_admin_chat_gate_config(_admin: AdminUser):
    return get_chat_gate_config_document().to_dict()


@router.put("")
def put_admin_chat_gate_config(
    body: ChatGateConfigUpdate,
    admin: AdminUser,
):
    payload = body.model_dump(exclude_unset=True, exclude_none=True)
    if not payload:
        raise HTTPException(status_code=422, detail="至少提供一个门控配置项")
    try:
        document = save_chat_gate_config(payload, updated_by=int(admin["id"]))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("save chat gate config failed", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail="门控配置表不可写，请检查 chat_gate_config 表权限",
        ) from exc
    return document.to_dict()
