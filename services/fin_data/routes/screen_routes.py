"""ScreenSpecV1 批量选股执行端点。"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from core._error_utils import safe_error
from services.screen_executor import (
    ScreenExecutionError,
    ScreenExecutor,
    ScreenSpecV1,
    ScreenStoreError,
)

router = APIRouter(prefix="/api/v1/screen", tags=["screen"])
_executor = ScreenExecutor()


@router.post("/execute")
def execute_screen(spec: ScreenSpecV1):
    """在 fin-data 规范只读表上确定性执行一个 ScreenSpecV1。"""
    try:
        return _executor.execute(spec)
    except ScreenExecutionError as exc:
        return JSONResponse(status_code=exc.status_code, content=exc.payload)
    except ScreenStoreError as exc:
        return safe_error("screen_store_unavailable", exc, status=503)
    except Exception as exc:  # noqa: BLE001 - API fault boundary
        return safe_error("screen_execution_error", exc, status=500)


__all__ = ["router"]
