# -*- coding: utf-8 -*-
"""mybot 路由样例审核 + 题库发版 + model release 的管理员 API。"""
from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .mybot_route_bank import (
    get_route_bank,
    list_route_banks,
    load_published_route_bank,
    propose_bank_from_accepted,
    publish_route_bank,
)
from .mybot_route_calibrate import (
    activate_route_model_release,
    calibrate_and_release,
    list_route_model_releases,
)
from .mybot_route_correction import (
    get_route_example,
    list_route_examples,
    review_route_example,
)
from .templates import get_admin_user

router = APIRouter(prefix="/api/admin", tags=["mybot-route-admin"])
AdminUser = Annotated[dict, Depends(get_admin_user)]


class RouteBankPropose(BaseModel):
    criteria_patches: dict[str, str] | None = None
    min_examples: int = Field(default=2, ge=1, le=50)


class RouteReleaseCalibrate(BaseModel):
    min_samples: int = Field(default=30, ge=1, le=10_000)
    force: bool = False
    activate: bool = False
    mark_used: bool = False


@router.get("/route-examples")
def admin_list_route_examples(
    _admin: AdminUser,
    status: Annotated[str | None, Query(max_length=32)] = "pending_review",
    gold_route: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    try:
        return list_route_examples(
            status=status,
            gold_route=gold_route,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/route-examples/{example_id}/accept")
def admin_accept_route_example(example_id: int, _admin: AdminUser):
    return _review(example_id, "accepted")


@router.post("/route-examples/{example_id}/reject")
def admin_reject_route_example(example_id: int, _admin: AdminUser):
    return _review(example_id, "rejected")


@router.get("/route-bank")
def admin_list_route_banks(_admin: AdminUser):
    return list_route_banks()


@router.get("/route-bank/published")
def admin_published_route_bank(_admin: AdminUser):
    bank = load_published_route_bank()
    if bank is None:
        raise HTTPException(status_code=404, detail="没有已发布的 route_question_bank")
    return {"ok": True, "bank": bank}


@router.post("/route-bank/propose")
def admin_propose_route_bank(body: RouteBankPropose, admin: AdminUser):
    proposed = propose_bank_from_accepted(
        criteria_patches=body.criteria_patches,
        created_by=int(admin["id"]),
        min_examples=body.min_examples,
    )
    return {"ok": True, "item": proposed}


@router.post("/route-bank/{version}/publish")
def admin_publish_route_bank(version: str, admin: AdminUser):
    try:
        published = publish_route_bank(version, created_by=int(admin["id"]))
    except KeyError:
        raise HTTPException(status_code=404, detail="题库版本不存在") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "item": published}


@router.get("/route-bank/{version}")
def admin_get_route_bank(version: str, _admin: AdminUser):
    item = get_route_bank(version)
    if item is None:
        raise HTTPException(status_code=404, detail="题库版本不存在")
    return item


@router.get("/route-releases")
def admin_list_route_releases(
    _admin: AdminUser,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
):
    return list_route_model_releases(limit=limit)


@router.post("/route-releases/calibrate")
def admin_calibrate_route_release(body: RouteReleaseCalibrate, _admin: AdminUser):
    return calibrate_and_release(
        min_samples=body.min_samples,
        force=body.force,
        activate=body.activate,
        mark_used=body.mark_used,
    )


@router.post("/route-releases/{release_id}/activate")
def admin_activate_route_release(release_id: int, _admin: AdminUser):
    item = activate_route_model_release(release_id)
    if item is None:
        raise HTTPException(status_code=404, detail="release 不存在")
    return {"ok": True, "item": item}


def _review(example_id: int, status: str) -> dict[str, Any]:
    if get_route_example(example_id) is None:
        raise HTTPException(status_code=404, detail="样例不存在")
    try:
        item = review_route_example(example_id, status=status)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="样例不存在")
    return {"ok": True, "item": item}
