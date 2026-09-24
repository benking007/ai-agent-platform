"""Authenticated site endpoint; use existing JWT authentication and envelopes."""

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import channel_claim
from .auth import get_current_user
from .ext_watch_store import WatchError

router = APIRouter(prefix="/api/user", tags=["channel-claim"])


@router.post("/channel-claim-code")
def generate_code(request: Request):
    try:
        # Before auth/DB access so off means zero writes, including rate budgets.
        channel_claim.require_enabled()
        user = get_current_user(request)
        result = channel_claim.generate_code(
            int(user["id"]), request.client.host if request.client else "unknown"
        )
        return JSONResponse(
            {"code": "ok", "data": result}, headers={"Cache-Control": "no-store"}
        )
    except HTTPException as exc:
        code = "AUTH_REQUIRED" if exc.status_code == 401 else "AUTH_UNAVAILABLE"
        status, detail = exc.status_code, exc.detail
    except WatchError as exc:
        code, status, detail = exc.code, exc.status, exc.detail
    except Exception:  # noqa: BLE001 - never log SQL parameters or plaintext codes
        code, status, detail = "INTERNAL_ERROR", 500, "认领服务暂时不可用"
    return JSONResponse(
        {"code": code, "detail": detail},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )
