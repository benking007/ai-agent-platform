"""盯盘宝 API：独立 install 认证与统一错误信封。"""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import channel_claim
from . import ext_watch_connect as connect
from . import ext_watch_store as store
from .channel_claim_api import router as channel_claim_router
from .ext_install import require_install

watch_router = APIRouter(prefix="/ext/v1", tags=["ext-watch"])


def dispatch(
    request: Request, raw: bytes, action: str, watch_id: str | None
) -> JSONResponse:
    try:
        if action == "claim":
            # authenticate updates last_seen_at: off must short-circuit before it.
            channel_claim.require_enabled()
        install_id = None
        if action != "register":
            install_id = require_install(
                request.headers, request.method, request.url.path, raw
            )
        if len(raw) > 65536:
            raise store.WatchError("INVALID_REQUEST", "请求内容过长", 413)
        try:
            data = json.loads(raw) if raw else {}
        except (ValueError, UnicodeError):
            raise store.WatchError("INVALID_REQUEST", "请求须为 JSON 对象") from None
        if not isinstance(data, dict):
            raise store.WatchError("INVALID_REQUEST", "请求须为 JSON 对象")
        if action == "register":
            result = store.register(data)
        elif action == "claim":
            result = channel_claim.claim(
                install_id, data, request.client.host if request.client else "unknown"
            )
        elif action == "connect_start":
            if set(data) != {"platform"}:
                raise store.WatchError("INVALID_REQUEST", "仅支持 platform 字段")
            result = connect.start(install_id, data["platform"])
        elif action == "connect_list":
            result = connect.listing(install_id)
        elif action in ("connect_status", "connect_remove"):
            platform = store.connect_platform(request.query_params.get("platform"))
            handler = connect.status if action == "connect_status" else connect.remove
            result = handler(install_id, platform)
        elif action == "create":
            result = store.create_watch(install_id, data)
        elif action == "list":
            result = store.list_watches(
                install_id, request.query_params.get("include_deleted") == "1"
            )
        elif action == "events":
            try:
                limit = int(request.query_params.get("limit", "50"))
            except ValueError:
                raise store.WatchError("INVALID_REQUEST", "limit 须为整数") from None
            result = store.list_events(
                install_id,
                request.query_params.get("since"),
                limit,
                request.query_params.get("watch_id"),
            )
        elif action == "show":
            result = store.get_watch(install_id, watch_id)
        else:
            result = store.update_watch(
                install_id, watch_id, data, delete=action == "delete"
            )
        return JSONResponse(
            {"code": "ok", "data": result}, headers={"Cache-Control": "no-store"}
        )
    except connect.ConnectError:
        return JSONResponse(
            {
                "code": "CONNECT_UPSTREAM_ERROR",
                "detail": "渠道服务暂时不可用，请稍后重试",
            },
            status_code=502,
        )
    except store.WatchError as exc:
        return JSONResponse(
            {"code": exc.code, "detail": exc.detail}, status_code=exc.status
        )
    except Exception:  # noqa: BLE001 - isolate failures without leaking credentials
        # DB/HTTP exceptions may embed credentials: never echo or log their text.
        return JSONResponse(
            {"code": "INTERNAL_ERROR", "detail": "盯盘服务暂时不可用"}, status_code=500
        )


async def handle(
    request: Request, action: str, watch_id: str | None = None
) -> JSONResponse:
    return await run_in_threadpool(
        dispatch, request, await request.body(), action, watch_id
    )


@watch_router.post("/install/register")
async def register(request: Request):
    return await handle(request, "register")


@watch_router.post("/watch")
async def create(request: Request):
    return await handle(request, "create")


@watch_router.post("/install/claim")
async def claim(request: Request):
    return await handle(request, "claim")


@watch_router.post("/install/connect/start")
async def connect_start(request: Request):
    return await handle(request, "connect_start")


@watch_router.get("/install/connect/status")
async def connect_status(request: Request):
    return await handle(request, "connect_status")


@watch_router.get("/install/connect")
async def connect_list(request: Request):
    return await handle(request, "connect_list")


@watch_router.delete("/install/connect")
async def connect_remove(request: Request):
    return await handle(request, "connect_remove")


@watch_router.get("/watch")
async def listing(request: Request):
    return await handle(request, "list")


# Static route must precede /watch/{watch_id}.
@watch_router.get("/watch/events")
async def events(request: Request):
    return await handle(request, "events")


@watch_router.get("/watch/{watch_id}")
async def show(request: Request, watch_id: str):
    return await handle(request, "show", watch_id)


@watch_router.patch("/watch/{watch_id}")
async def update(request: Request, watch_id: str):
    return await handle(request, "update", watch_id)


@watch_router.delete("/watch/{watch_id}")
async def delete(request: Request, watch_id: str):
    return await handle(request, "delete", watch_id)


# Export the router already mounted by main; keep site and HMAC auth separate.
router = APIRouter()
router.include_router(watch_router)
router.include_router(channel_claim_router)
