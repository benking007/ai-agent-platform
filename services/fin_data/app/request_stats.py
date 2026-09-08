"""进程内 API 请求计数与管理端点。"""

from __future__ import annotations

from collections import defaultdict
from time import time

from fastapi import APIRouter, Depends, FastAPI, Request

from routes.cron_routes import require_admin_password

_request_stats: defaultdict[str, int] = defaultdict(int)
_stat_start = time()

router = APIRouter(dependencies=[Depends(require_admin_password)])


async def count_requests(request: Request, call_next):
    path = request.url.path
    is_probe = request.headers.get("X-Fin-Data-Probe") == "1"
    if path.startswith("/api/") and not is_probe:
        _request_stats[path] += 1
    return await call_next(request)


@router.get("/api/v1/admin/stats/usage")
async def usage_stats():
    elapsed = max(time() - _stat_start, 1)
    total = sum(_request_stats.values())
    top = sorted(_request_stats.items(), key=lambda item: -item[1])[:50]
    return {
        "elapsed_sec": round(elapsed),
        "total_requests": total,
        "unique_paths": len(_request_stats),
        "top_50": [
            {
                "path": path,
                "count": count,
                "rpm": round(count / elapsed * 60, 2),
            }
            for path, count in top
        ],
    }


@router.post("/api/v1/admin/stats/reset")
async def reset_stats():
    global _stat_start
    _request_stats.clear()
    _stat_start = time()
    return {"ok": True}


def install_request_stats(app: FastAPI) -> None:
    app.middleware("http")(count_requests)
    app.include_router(router)
