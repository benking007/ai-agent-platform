# -*- coding: utf-8 -*-
"""连接应用 HTTP：目录、我的连接、连接、断开、OAuth。凭证只进请求体，不进响应。"""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from .auth import get_current_user
from .connector_market import (
    ConnectorError,
    begin_google_install,
    begin_oauth,
    complete_oauth,
    connect_user,
    disconnect_user,
    list_catalog,
    list_connections,
)
from .connector_oauth import denied_message, public_base, trusted_authorize_url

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
    email = payload.get("email", "")
    provider = payload.get("provider", "")
    if not isinstance(slug, str) or not isinstance(token, str):
        raise HTTPException(status_code=400, detail="请求格式不正确")
    if not isinstance(email, str) or not isinstance(provider, str):
        raise HTTPException(status_code=400, detail="请求格式不正确")
    if len(email) > 254 or len(provider) > 40:
        raise HTTPException(status_code=400, detail="请求格式不正确")
    try:
        return connect_user(_uid(user), slug, token, email=email, provider=provider)
    except ConnectorError as exc:
        raise _http(exc) from None


@router.delete("/connections/{slug}")
def delete_connection(slug: str, user: dict = Depends(get_current_user)):
    try:
        return disconnect_user(_uid(user), slug)
    except ConnectorError as exc:
        raise _http(exc) from None


@router.post("/oauth/start")
async def post_oauth_start(request: Request, user: dict = Depends(get_current_user)):
    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="请求格式不正确") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="请求格式不正确")
    apps = payload.get("apps")
    try:
        if apps is not None:
            auth_url = begin_google_install(_uid(user), apps, public_base(request))
        elif isinstance(payload.get("slug"), str):
            auth_url = begin_oauth(_uid(user), payload["slug"], public_base(request))
        else:
            raise HTTPException(status_code=400, detail="请求格式不正确")
    except ConnectorError as exc:
        raise _http(exc) from None
    return {"auth_url": auth_url}


@router.get("/oauth/callback")
def get_oauth_callback(
    request: Request,
    code: str = "",
    authCode: str = "",
    state: str = "",
    error: str = "",
):
    if error:
        return RedirectResponse(_done("error", message=denied_message(error)), status_code=302)
    try:
        slug, continue_url = complete_oauth(code or authCode, state, public_base(request))
    except ConnectorError as exc:
        return RedirectResponse(_done("error", message=str(exc)), status_code=302)
    if continue_url:
        if not trusted_authorize_url(continue_url):
            return RedirectResponse(
                _done("error", message="登录入口不在受信任的地址上，请稍后再试。"),
                status_code=302,
            )
        return RedirectResponse(continue_url, status_code=302)
    return RedirectResponse(_done("ok", slug=slug), status_code=302)


def _done(status: str, slug: str = "", message: str = "") -> str:
    params = {"status": status}
    if slug:
        params["slug"] = slug
    if message:
        params["message"] = message[:80]
    return "/connectors/oauth/done?" + urlencode(params)
