# -*- coding: utf-8 -*-
"""HTTP surface for InvstBot approvals: Bot approval profile and tool-call cards."""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .auth import get_current_user
from .db import get_conn
from .invstbot_approvals import (
    CATEGORY_LABELS,
    MODES,
    ApprovalError,
    ApprovalPolicy,
    decide_approval,
    list_approvals,
    load_policy,
    policy_catalog,
    save_policy,
)

from .mybot_internal import reject_internal_actor
router = APIRouter(prefix="/api/mybots", tags=["approvals"],dependencies=[Depends(reject_internal_actor)])


class ApprovalPolicyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["never", "auto", "ask"]
    allow: list[str] = Field(default_factory=list, max_length=200)
    block: list[str] = Field(default_factory=list, max_length=200)
    external_strict: bool = True


class ApprovalDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    remember: bool = False


def _own_bot(user: dict, bot_id: int) -> int:
    uid = int(user["id"])
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM mybot WHERE id = ? AND user_id = ?", (int(bot_id), uid)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="bot 不存在")
    return uid


def _policy_payload(uid: int, bot_id: int, policy: ApprovalPolicy) -> dict:
    return {
        "policy": policy.as_dict(),
        "modes": list(MODES),
        "categories": CATEGORY_LABELS,
        "tools": policy_catalog(uid, int(bot_id)),
    }


@router.get("/{bot_id}/approval-policy")
def get_approval_policy(bot_id: int, user: dict = Depends(get_current_user)):
    uid = _own_bot(user, bot_id)
    return _policy_payload(uid, bot_id, load_policy(uid, int(bot_id)))


@router.put("/{bot_id}/approval-policy")
def put_approval_policy(bot_id: int, body: ApprovalPolicyIn, user: dict = Depends(get_current_user)):
    uid = _own_bot(user, bot_id)
    policy = ApprovalPolicy.from_dict(body.model_dump())
    return _policy_payload(uid, bot_id, save_policy(uid, int(bot_id), policy))


@router.get("/{bot_id}/tool-approvals")
def get_tool_approvals(bot_id: int, status: Literal["pending", "all"] = "pending", limit: int = 50,
                       user: dict = Depends(get_current_user)):
    uid = _own_bot(user, bot_id)
    items = list_approvals(uid, int(bot_id), status=None if status == "all" else status, limit=limit)
    return {"items": items, "pending_count": sum(1 for item in items if item["status"] == "pending")}


async def _decide(bot_id: int, approval_id: int, action: str, body: ApprovalDecisionIn | None, user: dict):
    uid = await asyncio.to_thread(_own_bot, user, bot_id)
    try:
        result = await decide_approval(uid, int(bot_id), int(approval_id), action,
                                       remember=bool(body and body.remember))
    except ApprovalError as exc:
        raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
    plan = result.pop("plan", None)
    if plan is not None:
        from .mybot_public_delivery import public_turn_plan
        result["plan"] = public_turn_plan(plan)
    return result


@router.post("/{bot_id}/tool-approvals/{approval_id}/approve")
async def approve_tool_call(bot_id: int, approval_id: int, body: ApprovalDecisionIn | None = None,
                            user: dict = Depends(get_current_user)):
    """User HTTP approval: execute the stored call once, then resume the parked turn."""
    return await _decide(bot_id, approval_id, "approve", body, user)


@router.post("/{bot_id}/tool-approvals/{approval_id}/reject")
async def reject_tool_call(bot_id: int, approval_id: int, body: ApprovalDecisionIn | None = None,
                           user: dict = Depends(get_current_user)):
    return await _decide(bot_id, approval_id, "reject", body, user)
