"""Admin API for reviewing condition-screening bad cases."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .screen_badcase_store import list_screen_badcases, mark_reviewed
from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/screen-badcases", tags=["screen-badcases"])
AdminUser = Annotated[dict, Depends(get_admin_user)]


class ScreenBadcaseReview(BaseModel):
    review_note: str | None = Field(default=None, max_length=1024)


@router.get("")
def get_screen_badcases(
    _admin: AdminUser,
    reviewed: Annotated[bool | None, Query()] = None,
    fail_code: Annotated[str | None, Query(max_length=48)] = None,
    tool: Annotated[str | None, Query(max_length=64)] = None,
    from_dt: Annotated[datetime | None, Query(alias="from")] = None,
    to_dt: Annotated[datetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return list_screen_badcases(
        reviewed=reviewed,
        fail_code=fail_code,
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
