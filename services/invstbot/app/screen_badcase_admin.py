"""Admin API for reviewing condition-screening bad cases."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .screen_badcase_store import list_screen_badcases, mark_reviewed, mark_verified
from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/screen-badcases", tags=["screen-badcases"])
AdminUser = Annotated[dict, Depends(get_admin_user)]


class ScreenBadcaseReview(BaseModel):
    review_note: str | None = Field(default=None, max_length=1024)


class ScreenBadcaseVerify(BaseModel):
    verified: bool = True
    review_note: str | None = Field(default=None, max_length=1024)
    owner: str | None = Field(default=None, max_length=64)
    fix_version: str | None = Field(default=None, max_length=128)
    regression_sample: str | None = Field(default=None, max_length=2048)


@router.get("")
def get_screen_badcases(
    _admin: AdminUser,
    reviewed: Annotated[bool | None, Query()] = None,
    verified: Annotated[bool | None, Query()] = None,
    fail_code: Annotated[str | None, Query(max_length=48)] = None,
    fail_category: Annotated[str | None, Query(max_length=32)] = None,
    tool: Annotated[str | None, Query(max_length=64)] = None,
    from_dt: Annotated[datetime | None, Query(alias="from")] = None,
    to_dt: Annotated[datetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return list_screen_badcases(
        reviewed=reviewed,
        verified=verified,
        fail_code=fail_code,
        fail_category=fail_category,
        tool=tool,
        from_dt=from_dt,
        to_dt=to_dt,
        limit=limit,
        offset=offset,
    )


@router.post("/{badcase_id}/review")
def review_screen_badcase(
    badcase_id: int,
    body: ScreenBadcaseReview,
    _admin: AdminUser,
):
    item = mark_reviewed(badcase_id, body.review_note)
    if item is None:
        raise HTTPException(status_code=404, detail="badcase 不存在")
    return {"ok": True, "item": item}


@router.post("/{badcase_id}/verify")
def verify_screen_badcase(
    badcase_id: int,
    body: ScreenBadcaseVerify,
    _admin: AdminUser,
):
    item = mark_verified(
        badcase_id,
        note=body.review_note,
        owner=body.owner,
        fix_version=body.fix_version,
        regression_sample=body.regression_sample,
        verified=body.verified,
    )
    if item is None:
        raise HTTPException(status_code=404, detail="badcase 不存在")
    return {"ok": True, "item": item}
