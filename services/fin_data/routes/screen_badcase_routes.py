"""管理员条件选股 badcase 复盘端点。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from routes.param_desc import DESC_LIMIT
from routes.cron_routes import require_admin_password
from services.screen_badcase_store import list_screen_badcases, mark_reviewed

router = APIRouter(
    prefix="/api/v1/admin/screen-badcases",
    tags=["admin-screen-badcases"],
    dependencies=[Depends(require_admin_password)],
)

class ScreenBadcaseReview(BaseModel):
    review_note: str = Field(max_length=1024)

@router.get("")
def get_screen_badcases(
    reviewed: bool | None = None,
    fail_code: Annotated[str | None, Query(max_length=48)] = None,
    from_dt: Annotated[datetime | None, Query(alias="from")] = None,
    to_dt: Annotated[datetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=500, description=DESC_LIMIT)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return list_screen_badcases(
        reviewed=reviewed,
        fail_code=fail_code,
        from_dt=from_dt,
        to_dt=to_dt,
        limit=limit,
        offset=offset,
    )

@router.post("/{id}/review")
def review_screen_badcase(id: int, body: ScreenBadcaseReview):
    if not mark_reviewed(id, body.review_note):
        raise HTTPException(status_code=404, detail="screen badcase not found")
    return {"ok": True, "id": id, "reviewed": True}

__all__ = ["router"]
