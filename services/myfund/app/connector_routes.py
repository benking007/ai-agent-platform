# -*- coding: utf-8 -*-
"""连接应用 HTTP：目录、我的连接、连接、断开。凭证只进请求体，不进响应。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from .auth import get_current_user
from .connector_market import (
    ConnectorError,
    connect_user,
    disconnect_user,
    list_catalog,
    list_connections,
)

router = APIRouter(prefix="/api/connectors", tags=["connectors"])


def _uid(user: dict) -> int:
    try:
        return int(user["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=401, detail="未登录") from exc


def _http(exc: ConnectorError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=str(exc))


@router.get("/catalog")
def get_catalog(user: dict = Depends(get_current_user)):
    return {"items": list_catalog(_uid(user))}


@router.get("/connections")
def get_connections(user: dict = Depends(get_current_user)):
    return list_connections(_uid(user))


@router.post("/connections")
async def post_connection(request: Request, user: dict = Depends(get_current_user)):
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="请求格式不正确") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求格式不正确")
    slug = payload.get("slug")
    token = payload.get("token")
    if not isinstance(slug, str) or not isinstance(token, str):
        raise HTTPException(status_code=400, detail="请求格式不正确")
    try:
        return connect_user(_uid(user), slug, token)
    except ConnectorError as exc:
        raise _http(exc) from None


@router.delete("/connections/{slug}")
def delete_connection(slug: str, user: dict = Depends(get_current_user)):
    try:
        return disconnect_user(_uid(user), slug)
    except ConnectorError as exc:
        raise _http(exc) from None
