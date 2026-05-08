"""/health 端点 — 健康检查（API + 数据库 + 启动状态）。

用于：负载均衡探活 / deploy.sh status / systemd ExecStartPost 自检。
"""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from db import get_connection
from _runtime_state import startup_status

router = APIRouter(tags=["system"])


@router.get("/health")
def health_check():
    """200: 正常；503: 启动时有组件失败。"""
    checks = {
        "api": True,
        "database": False,
        "startup": startup_status.get("ok", False),
    }
    db_error = None
    try:
        conn = get_connection()
        conn.execute("SELECT 1").fetchone()
        conn.close()
        checks["database"] = True
    except Exception as e:
        db_error = str(e)

    healthy = all(checks.values())
    result = {
        "status": "ok" if healthy else "degraded",
        "started_at": startup_status.get("started_at"),
        "checks": checks,
        "startup_errors": startup_status.get("errors") or [],
    }
    if db_error:
        result["db_error"] = db_error
    if not healthy:
        return JSONResponse(status_code=503, content=result)
    return result
