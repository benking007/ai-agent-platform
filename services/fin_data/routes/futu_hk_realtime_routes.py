"""Authenticated, private HK quote routes backed by a local Futu OpenD gateway."""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from services.futu_hk_quotes import (
    FutuConfigurationError,
    FutuProviderDisabled,
    FutuUnavailable,
    get_futu_hk_provider,
)

router = APIRouter(prefix="/api/v1/realtime/hk-futu", tags=["realtime"])


@router.get("/health")
def futu_hk_health():
    """Report only provider state; no orders, credentials, or quote values."""

    return get_futu_hk_provider().probe()


@router.get("/quotes")
def futu_hk_quotes(
    symbols: str | None = Query(
        None,
        description="可选逗号分隔 HK 代码；只能请求 FIN_DATA_FUTU_SYMBOLS 中预授权的 watchlist。",
    ),
):
    """Return current snapshots for the configured private HK watchlist."""

    requested = None
    if symbols is not None:
        requested = [item.strip() for item in symbols.split(",") if item.strip()]
    try:
        return get_futu_hk_provider().fetch(requested)
    except FutuProviderDisabled as exc:
        return JSONResponse(status_code=503, content={"error": exc.error_code})
    except FutuConfigurationError as exc:
        return JSONResponse(status_code=400, content={"error": exc.error_code})
    except FutuUnavailable as exc:
        return JSONResponse(status_code=503, content={"error": exc.error_code})
