"""共用错误响应 helper。

每个 router 之前都用 `JSONResponse(content={"error": "...", "detail": str(e)})`
直接外泄 SQL 片段、内部模块路径、文件名。统一改走 safe_error：客户端只
拿到 trace_id，运营者用它在服务端日志 grep 完整异常。

dev 模式（FIN_DATA_DEV=1）下仍包含 detail，便于排错。
"""
from __future__ import annotations

import logging
import os
import uuid

from fastapi.responses import JSONResponse

_log = logging.getLogger("fin-data.api")


def safe_error(error_code: str, exc: Exception | str, status: int = 500) -> JSONResponse:
    trace_id = uuid.uuid4().hex[:12]
    _log.error("[trace=%s] %s: %s", trace_id, error_code, exc)
    body: dict[str, object] = {"error": error_code, "trace_id": trace_id}
    if os.getenv("FIN_DATA_DEV") == "1":
        body["detail"] = str(exc)
    return JSONResponse(status_code=status, content=body)
