# -*- coding: utf-8 -*-
"""myfund 后端入口（FastAPI，端口 8010）。"""
import asyncio
import logging
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import config
from .admin_users import router as admin_users_router
from .agents_files import router as agents_files_router
from .guides_files import router as guides_files_router
from .artifacts import router as artifacts_router
from .auth import router as auth_router
from .auth import user_router
from .hard_rules import router as hard_rules_router
from .index_files import router as index_files_router
from .automation import router as automation_router
from .automation_admin import (
    member_router as automation_member_router,
    router as automation_admin_router,
)
from .channels import router as channels_router
from .chat import router as chat_router
from .chat_job_recovery import (
    CHAT_JOB_RESTART_ERROR,
    CHAT_JOB_SWEEP_INTERVAL_SECONDS,
    finalize_orphan_chat_jobs,
    sweep_orphan_chat_jobs,
)
from .chat_gate_admin import router as chat_gate_admin_router
from .db import get_conn, init_db
from .maintenance import is_maintenance_mode
from .maintenance import router as maintenance_router
from .models import router as models_router
from .notify import ADAPTER_REGISTRY
from .notify import router as notify_router
from .package_view import router as package_view_router
from .proxy import close_http_client
from .proxy import router as proxy_router
from .scheduler import scheduler_loop
from .templates import router as templates_router
from .fund_nav import router as fund_nav_router
from .watchlist import router as watchlist_router
from .watchlist import search_router as watchlist_search_router


logger = logging.getLogger(__name__)


_CN_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}$")
_CN_TS_KEYS = frozenset(
    {
        "created_at",
        "updated_at",
        "started_at",
        "finished_at",
        "completed_at",
        "sent_at",
        "approved_at",
        "last_run_at",
        "build_started_at",
        "occurred_at",
        "created",
        "updated",
    }
)


def _annotate_cn_ts(value):
    if isinstance(value, dict):
        annotated = {}
        for key, item in value.items():
            if key in _CN_TS_KEYS and isinstance(item, str) and _CN_TS_RE.match(item):
                annotated[key] = item + "+08:00"
            else:
                annotated[key] = _annotate_cn_ts(item)
        return annotated
    if isinstance(value, list):
        return [_annotate_cn_ts(item) for item in value]
    return value


class CNJSONResponse(JSONResponse):
    def render(self, content):
        return super().render(_annotate_cn_ts(content))


def cleanup_orphaned_automation_runs() -> int:
    """启动时收口上个进程遗留的 running 记录；失败不得阻断服务启动。

    当前生产部署明确为单实例，因此本实例启动时可以把全部 running 视为
    上个服务进程的孤儿；若未来改为多实例，需改成按 instance/lease 归属清理。
    """
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "UPDATE automation_run "
                "SET status = 'failed', error = ?, finished_at = CURRENT_TIMESTAMP "
                "WHERE status = 'running'",
                ("执行被服务重启中断",),
            )
            cleaned = max(0, int(getattr(cur, "rowcount", 0) or 0))
        if cleaned:
            logger.warning(
                "marked orphaned automation runs failed on startup count=%s",
                cleaned,
            )
        return cleaned
    except Exception as exc:  # noqa: BLE001 - DB 不可用不能阻断 FastAPI 启动
        logger.warning("cleanup orphaned automation runs skipped: %s", exc)
        return 0


def cleanup_orphaned_chat_jobs() -> int:
    """Finalize chat jobs left running by the previous single service instance."""

    try:
        cleaned = len(finalize_orphan_chat_jobs(CHAT_JOB_RESTART_ERROR))
        if cleaned:
            logger.warning(
                "marked orphaned chat jobs failed on startup count=%s",
                cleaned,
            )
        return cleaned
    except Exception as exc:  # noqa: BLE001 - DB/files unavailable must not block startup
        logger.warning("cleanup orphaned chat jobs skipped: %s", exc)
        return 0


async def chat_job_sweeper_loop() -> None:
    """Periodically sweep stale DB jobs while the service process stays alive."""

    while True:
        await asyncio.sleep(CHAT_JOB_SWEEP_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(sweep_orphan_chat_jobs)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - sweeper failure must not stop the service
            logger.warning("chat job orphan sweep failed", exc_info=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 首次启动自动建表（幂等）；退出时关闭复用的 httpx 客户端
    config.validate_runtime_config()
    init_db()
    cleanup_orphaned_automation_runs()
    cleanup_orphaned_chat_jobs()
    from .automation_runner import validate_automation_agent_config

    validate_automation_agent_config()
    try:
        from .agent_tools import register_ifund_mcp, register_user_data_mcp

        await register_user_data_mcp()
        await register_ifund_mcp()
    except Exception:
        pass
    sched = None
    if config.SCHEDULER_ENABLED:
        sched = asyncio.create_task(scheduler_loop())
    from .jobs import drain_chat_jobs, set_chat_jobs_accepting

    set_chat_jobs_accepting(True)
    chat_sweeper = asyncio.create_task(chat_job_sweeper_loop())
    wechat = ADAPTER_REGISTRY.get("wechat")
    if wechat is not None and hasattr(wechat, "start"):
        wechat.start()
    try:
        yield
    finally:
        # Reject new submissions before any other service component begins shutdown.
        set_chat_jobs_accepting(False)
        try:
            await drain_chat_jobs()
        except Exception:  # noqa: BLE001 - continue closing remaining resources
            logger.warning("chat job shutdown drain failed", exc_info=True)
        chat_sweeper.cancel()
        try:
            await chat_sweeper
        except asyncio.CancelledError:
            pass
        if wechat is not None and hasattr(wechat, "stop"):
            stop = wechat.stop()
            if asyncio.iscoroutine(stop):
                try:
                    await stop
                except asyncio.CancelledError:
                    pass
        if sched is not None:
            sched.cancel()
            try:
                await sched
            except asyncio.CancelledError:
                pass
        try:
            from .agent_tools import shutdown_ifund_mcp, shutdown_user_data_mcp

            await shutdown_user_data_mcp()
            await shutdown_ifund_mcp()
        except Exception:
            pass
        await close_http_client()


app = FastAPI(
    title="myfund API",
    description="自选股 / 自选基金 + 诊断自动化 后端服务",
    version="0.1.0",
    lifespan=lifespan,
    default_response_class=CNJSONResponse,
)

_cors_origins = list(dict.fromkeys(
    [*(config.CORS_ORIGINS or []), config.MYFUND_PUBLIC_BASE_URL]
))
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

_MAINTENANCE_ALLOW_EXACT = frozenset(
    {
        "/api/health",
        "/api/auth/login",
        "/api/auth/register",
        "/api/admin/maintenance",
        "/docs",
        "/openapi.json",
        "/api/chat/status",
    }
)
_MAINTENANCE_DETAIL = "系统维护中，请稍后再访问"


def _maintenance_allowed(path: str) -> bool:
    """登录页 / 探活 / 管理开关自身不拦截。"""
    if path in _MAINTENANCE_ALLOW_EXACT:
        return True
    return path.startswith("/api/admin/maintenance/")


@app.middleware("http")
async def maintenance_middleware(request: Request, call_next):
    """维护开启时拦截 /api（放行列表除外），返回 503 JSON。"""
    path = request.url.path
    if path.startswith("/api") and not _maintenance_allowed(path):
        if is_maintenance_mode():
            return JSONResponse(
                status_code=503,
                content={"detail": _MAINTENANCE_DETAIL},
            )
    return await call_next(request)


@app.get("/api/health")
def health():
    build_id = None
    try:
        assets = FRONTEND_DIST / "assets"
        if assets.is_dir():
            js = sorted(assets.glob("index-*.js"))
            if js:
                build_id = js[-1].stem.replace("index-", "")
    except Exception:
        pass
    payload = {
        "status": "ok",
        "frontend_build": build_id,
    }
    if config.DEBUG:
        payload["service"] = "myfund"
    return payload


app.include_router(auth_router, prefix="/api")
app.include_router(user_router, prefix="/api")
app.include_router(watchlist_router, prefix="/api")
app.include_router(watchlist_search_router, prefix="/api")
app.include_router(fund_nav_router, prefix="/api")
app.include_router(
    automation_member_router
)  # 静态 /stats、/runs/failed、/runs/success 须先于 /{task_id}
app.include_router(automation_router)  # 路由内已含 /api/automations 前缀
app.include_router(automation_admin_router)
app.include_router(package_view_router)  # 任务包只读 tree/file
app.include_router(channels_router)    # 旧 PUT /api/channels/{type}（message_channel 占位）
app.include_router(notify_router)      # 新 GET/POST/PATCH /api/channels + test/unbind
app.include_router(proxy_router)  # 路由内已含 /api 前缀
app.include_router(chat_router)   # 路由内已含 /api 前缀
app.include_router(chat_gate_admin_router)
app.include_router(artifacts_router)  # 路由内已含 /api/artifacts 前缀
app.include_router(templates_router)
app.include_router(models_router)
app.include_router(admin_users_router)
app.include_router(maintenance_router)
app.include_router(agents_files_router)
app.include_router(guides_files_router)
app.include_router(hard_rules_router)
app.include_router(index_files_router)

# ---- 前端静态伺服（无域名/无 nginx 时单端口 8010 直接可用）----
from pathlib import Path

FRONTEND_DIST = (
    Path(__file__).resolve().parent.parent.parent.parent
    / "apps" / "myfund-web" / "dist"
)


@app.get("/{full_path:path}", include_in_schema=False)
async def spa_fallback(full_path: str):
    if full_path.startswith("api/"):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    if not FRONTEND_DIST.is_dir():
        return JSONResponse(
            {"detail": "前端未构建：请先 cd apps/myfund-web && npm run build"},
            status_code=404,
        )
    target = (FRONTEND_DIST / full_path).resolve()
    if target.is_file() and target.is_relative_to(FRONTEND_DIST.resolve()):
        # 指纹资源（assets/* 文件名含 hash）可长缓存；其余静态文件短缓存
        headers = {}
        if full_path.startswith("assets/"):
            headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            headers["Cache-Control"] = "no-cache"
        return FileResponse(target, headers=headers)
    # SPA fallback：index.html 必须 no-cache，避免发版后 CDN/浏览器引用旧资源白屏
    return FileResponse(
        FRONTEND_DIST / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )
