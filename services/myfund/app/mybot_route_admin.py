# -*- coding: utf-8 -*-
"""mybot 路由样例审核 + 题库发版 + 关键词/触发词 + model release 的管理员 API。"""
from __future__ import annotations

import sqlite3
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from .db import IntegrityError
from .mybot_route_bank import (
    get_route_bank,
    list_route_banks,
    load_published_route_bank,
    propose_bank_from_accepted,
    publish_route_bank,
    save_route_bank,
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
from .mybot_route_dicts import (
    create_route_keyword,
    create_route_trigger,
    delete_route_keyword,
    delete_route_trigger,
    get_route_keyword,
    get_route_trigger,
    list_route_keywords,
    list_route_triggers,
    route_dict_meta,
    set_route_keyword_enabled,
    set_route_trigger_enabled,
    update_route_keyword,
    update_route_trigger,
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


class RouteKeywordCreate(BaseModel):
    group_name: str
    pattern: str
    match_type: str = "contains"
    destination: str
    intent: str
    reason: str
    enabled: bool = True
    priority: int = 0


class RouteKeywordPatch(BaseModel):
    group_name: str | None = None
    pattern: str | None = None
    match_type: str | None = None
    destination: str | None = None
    intent: str | None = None
    reason: str | None = None
    enabled: bool | None = None
    priority: int | None = None


class RouteTriggerCreate(BaseModel):
    group_name: str
    pattern: str
    match_type: str = "contains"
    gold_route: str
    source: str = "user_correct"
    enabled: bool = True
    priority: int = 0


class RouteTriggerPatch(BaseModel):
    group_name: str | None = None
    pattern: str | None = None
    match_type: str | None = None
    gold_route: str | None = None
    source: str | None = None
    enabled: bool | None = None
    priority: int | None = None


class RouteEnabledBody(BaseModel):
    enabled: bool


class RouteBankSave(BaseModel):
    bank: dict[str, Any]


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


@router.put("/route-bank/{version}")
def admin_save_route_bank(version: str, body: RouteBankSave, admin: AdminUser):
    try:
        saved = save_route_bank(
            version, body.bank, created_by=int(admin["id"])
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="题库版本不存在") from None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "item": saved}


@router.get("/route-dicts/meta")
def admin_route_dict_meta(_admin: AdminUser):
    return route_dict_meta()


@router.get("/route-keywords")
def admin_list_route_keywords(
    _admin: AdminUser,
    group_name: Annotated[str | None, Query(max_length=64)] = None,
    enabled: Annotated[bool | None, Query()] = None,
):
    return list_route_keywords(group_name=group_name, enabled=enabled)


@router.post("/route-keywords")
def admin_create_route_keyword(body: RouteKeywordCreate, _admin: AdminUser):
    try:
        item = create_route_keyword(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (IntegrityError, sqlite3.IntegrityError) as exc:
        raise HTTPException(status_code=409, detail="同组 pattern 已存在") from exc
    return {"ok": True, "item": item}


@router.patch("/route-keywords/{item_id}")
def admin_update_route_keyword(
    item_id: int, body: RouteKeywordPatch, _admin: AdminUser
):
    payload = {key: value for key, value in body.model_dump().items() if value is not None}
    if get_route_keyword(item_id) is None:
        raise HTTPException(status_code=404, detail="关键词不存在")
    try:
        item = update_route_keyword(item_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (IntegrityError, sqlite3.IntegrityError) as exc:
        raise HTTPException(status_code=409, detail="同组 pattern 已存在") from exc
    if item is None:
        raise HTTPException(status_code=404, detail="关键词不存在")
    return {"ok": True, "item": item}


@router.post("/route-keywords/{item_id}/enabled")
def admin_enable_route_keyword(
    item_id: int, body: RouteEnabledBody, _admin: AdminUser
):
    item = set_route_keyword_enabled(item_id, body.enabled)
    if item is None:
        raise HTTPException(status_code=404, detail="关键词不存在")
    return {"ok": True, "item": item}


@router.delete("/route-keywords/{item_id}")
def admin_delete_route_keyword(item_id: int, _admin: AdminUser):
    if not delete_route_keyword(item_id):
        raise HTTPException(status_code=404, detail="关键词不存在")
    return {"ok": True}


@router.get("/route-triggers")
def admin_list_route_triggers(
    _admin: AdminUser,
    group_name: Annotated[str | None, Query(max_length=64)] = None,
    enabled: Annotated[bool | None, Query()] = None,
):
    return list_route_triggers(group_name=group_name, enabled=enabled)


@router.post("/route-triggers")
def admin_create_route_trigger(body: RouteTriggerCreate, _admin: AdminUser):
    try:
        item = create_route_trigger(body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (IntegrityError, sqlite3.IntegrityError) as exc:
        raise HTTPException(status_code=409, detail="同组 pattern 已存在") from exc
    return {"ok": True, "item": item}


@router.patch("/route-triggers/{item_id}")
def admin_update_route_trigger(
    item_id: int, body: RouteTriggerPatch, _admin: AdminUser
):
    payload = {key: value for key, value in body.model_dump().items() if value is not None}
    if get_route_trigger(item_id) is None:
        raise HTTPException(status_code=404, detail="触发词不存在")
    try:
        item = update_route_trigger(item_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (IntegrityError, sqlite3.IntegrityError) as exc:
        raise HTTPException(status_code=409, detail="同组 pattern 已存在") from exc
    if item is None:
        raise HTTPException(status_code=404, detail="触发词不存在")
    return {"ok": True, "item": item}


@router.post("/route-triggers/{item_id}/enabled")
def admin_enable_route_trigger(
    item_id: int, body: RouteEnabledBody, _admin: AdminUser
):
    item = set_route_trigger_enabled(item_id, body.enabled)
    if item is None:
        raise HTTPException(status_code=404, detail="触发词不存在")
    return {"ok": True, "item": item}


@router.delete("/route-triggers/{item_id}")
def admin_delete_route_trigger(item_id: int, _admin: AdminUser):
    if not delete_route_trigger(item_id):
        raise HTTPException(status_code=404, detail="触发词不存在")
    return {"ok": True}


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
