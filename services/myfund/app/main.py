# -*- coding: utf-8 -*-
"""后端入口（FastAPI，端口 8010）：myfund 与 InvstBot 两个部署 profile。"""
import asyncio
import html
import logging
import os
import re
import threading
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from . import config
from .admin_users import router as admin_users_router
from .agent_prompt_templates import router as agent_prompt_templates_router
from .agents_files import router as agents_files_router
from .api_versioning import ApiV1Middleware, v1_openapi
from .artifacts import router as artifacts_router
from .auth import router as auth_router
from .auth import user_router
from .data_platform_sso import router as data_platform_sso_router
from .investment_context import router as investment_context_router
from .instrument_detail import router as instrument_detail_router
from .product_catalog import router as product_catalog_router
from .automation import cancel_v1_router as automation_cancel_v1_router
from .automation import router as automation_router
from .automation_admin import (
    member_router as automation_member_router,
)
from .automation_admin import (
    router as automation_admin_router,
)
from .background_tasks import drain_background_tasks, set_background_tasks_accepting
from .channel_claim_api import router as channel_claim_router
from .channels import router as channels_router
from .chat import router as chat_router
from .chat_gate_admin import router as chat_gate_admin_router
from .chat_job_recovery import (
    CHAT_JOB_RESTART_ERROR,
    CHAT_JOB_SWEEP_INTERVAL_SECONDS,
    finalize_orphan_chat_jobs,
    sweep_orphan_chat_jobs,
)
from .db import get_conn, init_db
from .db_engine import warm_pool
from .ext_pick import router as ext_pick_router
from .ext_router import router as ext_router
from .ext_watch import router as ext_watch_router
from .ext_watch_engine import start_engine, stop_engine
from .factors_files import router as factors_files_router
from .fund_nav import router as fund_nav_router
from .fund_strategy_admin import router as fund_strategy_admin_router
from .guides_files import router as guides_files_router
from .hard_rules import router as hard_rules_router
from .harness_admin import router as harness_admin_router
from .micro_research_admin import health_router as micro_research_health_router
from .micro_research_admin import router as micro_research_admin_router
from .holdings import router as holdings_router
from .index_files import router as index_files_router
from .knowledge_routes import router as knowledge_router
from .maintenance import is_maintenance_mode
from .maintenance import router as maintenance_router
from .models import router as models_router
from .mybot_models import router as mybot_models_router
from .user_llm import router as user_llm_router
from .mybot import router as mybot_router
from .invstbot_approvals_api import router as invstbot_approvals_router
from .routine_webhooks import public_router as routine_hooks_router
from .routine_webhooks import router as routine_webhooks_router
from .mybot_page_shares import router as mybot_page_shares_router
from .micro_research import router as micro_research_router
from .mybot_search import router as mybot_search_router
from .mybot_memo import admin_router as mybot_memo_admin_router
from .connector_routes import router as connector_router
from .notify import ADAPTER_REGISTRY, notification_retry_loop
from .notify import router as notify_router
from .package_view import router as package_view_router
from .payment import router as payment_router
from .proxy import close_http_client
from .proxy import router as proxy_router
from .scheduler import scheduler_loop
from .screen_badcase_admin import router as screen_badcase_admin_router
from .share_routes import _active_share_title
from .share_routes import router as share_router
from .skills_files import router as skills_files_router
from .bot_skills import router as bot_skills_router, admin_router as skill_registry_router
from .strategy_platform import router as strategy_platform_router
from .subagent_admin import router as subagent_admin_router
from .templates import router as templates_router
from .time_semantics import format_timestamp_for_timezone
from .watchlist import router as watchlist_router
from .watchlist import search_router as watchlist_search_router

logger = logging.getLogger(__name__)

_RUNTIME_COMPONENTS: dict[str, str] = {}
_RUNTIME_COMPONENTS_LOCK = threading.Lock()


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
        "timestamp",
    }
)


def _annotate_cn_ts(value):
    if isinstance(value, dict):
        annotated = {}
        for key, item in value.items():
            if key in _CN_TS_KEYS and isinstance(item, str):
                annotated[key] = format_timestamp_for_timezone(item) or item
            else:
                annotated[key] = _annotate_cn_ts(item)
        return annotated
    if isinstance(value, list):
        return [_annotate_cn_ts(item) for item in value]
    return value


class CNJSONResponse(JSONResponse):
    def render(self, content):
        return super().render(_annotate_cn_ts(content))


def _set_component_status(name: str, status: str) -> None:
    with _RUNTIME_COMPONENTS_LOCK:
        _RUNTIME_COMPONENTS[str(name)] = str(status)


def runtime_component_status() -> dict[str, str]:
    with _RUNTIME_COMPONENTS_LOCK:
        return dict(_RUNTIME_COMPONENTS)


def monitor_runtime_task(task: asyncio.Task, name: str) -> asyncio.Task:
    """Expose an unexpected long-running component exit through health status."""

    def completed(done: asyncio.Task) -> None:
        if done.cancelled():
            return
        _set_component_status(name, "degraded")
        try:
            error = done.exception()
        except asyncio.CancelledError:
            return
        if error is None:
            logger.warning("runtime component stopped unexpectedly name=%s", name)
        else:
            logger.error(
                "runtime component crashed name=%s error=%r",
                name,
                error,
            )

    task.add_done_callback(completed)
    return task


async def start_optional_components(
    starters: list[tuple[str, Callable[[], Awaitable[bool]]]],
) -> dict[str, str]:
    """逐个启动可选组件；一个失败不短路其余组件。"""
    results: dict[str, str] = {}
    for name, starter in starters:
        try:
            ready = bool(await starter())
        except Exception:  # noqa: BLE001 - optional component failure is isolated
            logger.warning("optional component start failed name=%s", name, exc_info=True)
            ready = False
        status = "ready" if ready else "degraded"
        _set_component_status(name, status)
        results[name] = status
    return results


async def stop_optional_components(
    stoppers: list[tuple[str, Callable[[], Awaitable[None]]]],
) -> None:
    """逐个关闭可选组件；一个关闭异常不妨碍其余资源释放。"""
    for name, stopper in stoppers:
        try:
            await stopper()
        except Exception:  # noqa: BLE001 - continue closing remaining resources
            logger.warning("optional component shutdown failed name=%s", name, exc_info=True)


def cleanup_orphaned_automation_runs() -> int:
    """启动时收口上个进程遗留的 running 记录；失败不得阻断服务启动。

    当前生产部署明确为单实例，因此本实例启动时可以把全部 running 视为
    上个服务进程的孤儿。未发出通知的 schedule 档会标记一次补跑；已经发出
    或可能已发出的不再补跑。
    """
    try:
        with get_conn() as conn:
            from .automation_runner import finalize_orphaned_runs

            cleaned = finalize_orphaned_runs(
                conn, clear_all_leases=True, only_unleased=False
            )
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


def cleanup_orphaned_mybot_runs() -> int:
    """Pin or finalize runs persisted without a WorkTurn row; V2 recovers the rest."""
    try:
        from .mybot_turn_worker import adopt_unpinned_runs

        return adopt_unpinned_runs()
    except Exception:
        logger.warning("cleanup orphaned mybot runs skipped", exc_info=True)
        return 0


async def mybot_run_sweeper_loop() -> None:
    from .mybot_run_lifecycle import RUN_SWEEP_SECONDS

    while True:
        await asyncio.sleep(RUN_SWEEP_SECONDS)
        await asyncio.to_thread(cleanup_orphaned_mybot_runs)
        try:
            from .mybot_turn_worker import recover_and_drain
            await recover_and_drain()
        except Exception:
            logger.warning("work-turn recovery deferred", exc_info=True)
        try:
            from .micro_research_generation import recover_expired_generations
            await recover_expired_generations()
        except Exception:
            logger.warning("micro research recovery deferred", exc_info=True)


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


_RUNTIME_SHUTDOWN_SECONDS = 25.0
_SHUTDOWN_CLEANUP_TASKS: set[asyncio.Task] = set()


def _observe_shutdown_cleanup(task: asyncio.Task) -> None:
    _SHUTDOWN_CLEANUP_TASKS.discard(task)
    if not task.cancelled():
        # Consume late completion errors after a step's bounded wait expired.
        task.exception()


async def _run_shutdown_step(
    name: str, action: Callable[[], Awaitable[object]], *, deadline: float,
    timeout: float = 5.0,
) -> bool:
    """Bound one cleanup without awaiting a cancellation-resistant stopper."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    allowance = min(max(0.0, float(timeout)), max(0.0, deadline - started))
    logger.info("runtime shutdown step started name=%s timeout=%.3fs", name, allowance)
    if allowance <= 0:
        logger.warning("runtime shutdown step skipped name=%s reason=deadline duration=0.000s", name)
        return False
    task = None
    try:
        task = asyncio.create_task(action(), name=f"shutdown-{name}")
        _SHUTDOWN_CLEANUP_TASKS.add(task)
        task.add_done_callback(_observe_shutdown_cleanup)
        done, _pending = await asyncio.wait({task}, timeout=allowance)
        if not done:
            if not task.cancelling():
                task.cancel()
            logger.warning("runtime shutdown step timed out name=%s duration=%.3fs", name, loop.time() - started)
            return False
        if task.cancelled():
            logger.info("runtime shutdown step cancelled name=%s duration=%.3fs", name, loop.time() - started)
            return False
        if task.result() is False:
            logger.warning("runtime shutdown step incomplete name=%s duration=%.3fs", name, loop.time() - started)
            return False
    except asyncio.CancelledError:
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()
        raise
    except Exception:
        logger.warning("runtime shutdown step failed name=%s duration=%.3fs", name, loop.time() - started, exc_info=True)
        return False
    logger.info("runtime shutdown step completed name=%s duration=%.3fs", name, loop.time() - started)
    return True


async def _shutdown_runtime_components(*, producers, ext_watch_task=None, wechat=None) -> None:
    """Stop producers first, then drain work and close loop-owned resources."""
    from .jobs import drain_chat_jobs
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + _RUNTIME_SHUTDOWN_SECONDS
    tasks = [task for task in producers if task is not None]
    for task in tasks:
        if not task.done() and not task.cancelling():
            task.cancel()
    if ext_watch_task is not None:
        # The engine owns cooperative thread-stop signaling in its finally.
        # Invoke its stop API once while all other producers are also stopping.
        task = asyncio.create_task(stop_engine(ext_watch_task), name="shutdown-ext-watch-stop")
        _SHUTDOWN_CLEANUP_TASKS.add(task)
        task.add_done_callback(_observe_shutdown_cleanup)
        tasks.append(task)
    if wechat is not None and hasattr(wechat, "stop"):
        async def stop_wechat():
            stopped = wechat.stop()
            if asyncio.iscoroutine(stopped):
                await stopped
        # Stop inbound polling alongside the other producers, before draining
        # accepted work. Calling stop a second time could interrupt its finally.
        task = asyncio.create_task(stop_wechat(), name="shutdown-wechat-stop")
        _SHUTDOWN_CLEANUP_TASKS.add(task)
        task.add_done_callback(_observe_shutdown_cleanup)
        tasks.append(task)
    async def join_producers():
        if not tasks:
            return
        done, pending = await asyncio.wait(tasks, timeout=min(3.0, max(0.0, deadline - loop.time())))
        for task in done:
            if not task.cancelled():
                error = task.exception()
                if error is not None:
                    logger.warning("runtime producer stop failed name=%s error=%r", task.get_name(), error)
        if pending:
            logger.warning("runtime producers still stopping names=%s", sorted(task.get_name() for task in pending))
            return False
        return True
    await _run_shutdown_step("producers", join_producers, deadline=deadline, timeout=3.2)
    # Independent registries can drain concurrently after admission is closed.
    await asyncio.gather(
        _run_shutdown_step("chat_jobs", lambda: drain_chat_jobs(timeout=5.0), deadline=deadline, timeout=7.0),
        _run_shutdown_step("background_tasks", lambda: drain_background_tasks(timeout=5.0), deadline=deadline, timeout=6.0),
    )
    stoppers = []
    try:
        from .agent_tools import shutdown_ifund_mcp, shutdown_user_data_mcp
        stoppers.extend((("user_data_mcp", shutdown_user_data_mcp, 5.0),
                         ("ifund_mcp", shutdown_ifund_mcp, 5.0)))
    except Exception:
        logger.warning("MCP shutdown functions could not be imported", exc_info=True)
    stoppers.append(("fin_data_http", close_http_client, 3.0))
    try:
        from .llm import close_http_client as close_llm_http_client
    except Exception:
        logger.warning("LLM HTTP shutdown function could not be imported", exc_info=True)
    else:
        stoppers.append(("llm_http", close_llm_http_client, 3.0))
    await asyncio.gather(*(_run_shutdown_step(name, stopper, deadline=deadline, timeout=timeout)
                           for name, stopper, timeout in stoppers))
    logger.info("runtime shutdown cleanup finished duration=%.3fs pending=%s",
                loop.time() - started,
                sorted(task.get_name() for task in _SHUTDOWN_CLEANUP_TASKS if not task.done()))


@asynccontextmanager
async def _worker_lifespan(_app: FastAPI, *, on_shutdown: Callable[[], None]):
    from .runtime_shutdown import begin_shutdown, is_shutting_down
    sched = ext_watch_task = chat_sweeper = mybot_sweeper = None
    notification_retries = skill_review_task = qq_listener = None
    extra_components = []
    wechat = None
    try:
        # 首次启动自动建表（幂等）；退出时关闭复用的 httpx 客户端
        config.validate_runtime_config()
        if config.DB_ENGINE == "mysql":
            await asyncio.to_thread(warm_pool, config)
        from .service_role import current_role, control_components
        if current_role() == "combined":
            await asyncio.to_thread(init_db)
            from .skill_service import bootstrap_creator
            await asyncio.to_thread(bootstrap_creator)
        else:
            from .control_process import validate_split_schema
            await asyncio.to_thread(validate_split_schema)
        _set_component_status("database", "ready")
        from .notify import settle_interrupted_deliveries

        await asyncio.to_thread(settle_interrupted_deliveries)
        await asyncio.to_thread(cleanup_orphaned_automation_runs)
        await asyncio.to_thread(cleanup_orphaned_chat_jobs)
        await asyncio.to_thread(cleanup_orphaned_mybot_runs)
        try:
            from .micro_research_generation import recover_expired_generations
            await recover_expired_generations()
        except Exception:
            logger.warning("micro research startup recovery deferred", exc_info=True)
        try:
            from .points import reconcile_point_reservations

            await asyncio.to_thread(reconcile_point_reservations)
        except Exception:  # noqa: BLE001 - reservation reconcile must not block startup
            logger.warning("point reservation reconcile skipped", exc_info=True)
        from .automation_runner import validate_automation_agent_config

        validate_automation_agent_config()
        try:
            from .agent_tools import register_ifund_mcp, register_user_data_mcp
        except Exception:  # noqa: BLE001 - import failure still must not block API startup
            logger.warning("optional MCP components could not be imported", exc_info=True)
            _set_component_status("user_data_mcp", "degraded")
            _set_component_status("ifund_mcp", "degraded")
        else:
            await start_optional_components(
                [
                    ("user_data_mcp", register_user_data_mcp),
                    ("ifund_mcp", register_ifund_mcp),
                ]
            )
        sched = None
        if config.SCHEDULER_ENABLED:
            sched = monitor_runtime_task(
                asyncio.create_task(scheduler_loop(), name="myfund-scheduler"),
                "scheduler",
            )
            _set_component_status("scheduler", "ready")
        else:
            _set_component_status("scheduler", "disabled")
        from .jobs import set_chat_jobs_accepting

        if is_shutting_down():
            raise RuntimeError("shutdown requested during startup")
        set_background_tasks_accepting(True)
        from .mybot_turn_worker import recover_and_drain
        await recover_and_drain()
        if current_role() == "control":
            from .service_commands import consume_commands
            extra_components.append(monitor_runtime_task(asyncio.create_task(consume_commands(_app),name="service-command-consumer"),"service_commands"))
        for name,factory in control_components().items():
            extra_components.append(monitor_runtime_task(asyncio.create_task(factory(),name=name),name))
        if is_shutting_down():
            raise RuntimeError("shutdown requested during startup")
        ext_watch_task = start_engine()
        set_chat_jobs_accepting(True)
        chat_sweeper = monitor_runtime_task(
            asyncio.create_task(
                chat_job_sweeper_loop(), name="myfund-chat-job-sweeper"
            ),
            "chat_job_sweeper",
        )
        _set_component_status("chat_job_sweeper", "ready")
        mybot_sweeper = monitor_runtime_task(
            asyncio.create_task(mybot_run_sweeper_loop(), name="myfund-mybot-run-sweeper"),
            "mybot_run_sweeper",
        )
        _set_component_status("mybot_run_sweeper", "ready")
        notification_retries = monitor_runtime_task(
            asyncio.create_task(
                notification_retry_loop(), name="myfund-notification-retries"
            ),
            "notification_retries",
        )
        _set_component_status("notification_retries", "ready")
        from .skill_service import review_worker
        skill_review_task = monitor_runtime_task(asyncio.create_task(review_worker(), name="skill-review-worker"), "skill_review")
        _set_component_status("skill_review", "ready")
        qq_listener = None
        try:
            # Lazy import keeps this optional dependency out of the default startup path.
            import os

            if os.getenv("MYFUND_QQ_LISTENER", "").strip().lower() in {"on", "1"}:
                from .qq_listener import run_qq_listener

                qq_listener = monitor_runtime_task(
                    asyncio.create_task(run_qq_listener(), name="myfund-qq-listener"),
                    "qq_listener",
                )
                _set_component_status("qq_listener", "ready")
            else:
                _set_component_status("qq_listener", "disabled")
        except Exception as exc:  # noqa: BLE001 - listener must not block the API
            logger.warning("qq listener startup failed error_type=%s", type(exc).__name__)
            _set_component_status("qq_listener", "degraded")
        wechat = ADAPTER_REGISTRY.get("wechat")
        if wechat is not None and hasattr(wechat, "start"):
            try:
                wechat.start()
                _set_component_status(
                    "wechat",
                    "ready" if getattr(wechat, "_running", True) else "disabled",
                )
            except Exception:  # noqa: BLE001 - optional notification adapter is isolated
                logger.warning("wechat adapter start failed", exc_info=True)
                _set_component_status("wechat", "degraded")
        else:
            _set_component_status("wechat", "disabled")
        if is_shutting_down():
            raise RuntimeError("shutdown requested during startup")
        _app.state.control_tasks=[task for task in [*extra_components,mybot_sweeper,notification_retries,sched] if task is not None]
        yield
    finally:
        begin_shutdown("lifespan_cleanup")
        on_shutdown()
        await _shutdown_runtime_components(
            producers=[*extra_components, skill_review_task, qq_listener, chat_sweeper,
                       mybot_sweeper, notification_retries, sched],
            ext_watch_task=ext_watch_task, wechat=wechat,
        )


@asynccontextmanager
async def _service_lifespan(_app: FastAPI, *, on_shutdown: Callable[[], None]):
    from .service_role import current_role
    role=current_role()
    if role == "api":
        # No init_db, global recovery, account reset, scheduler, listeners, MCP,
        # model registry bootstrap or draining another process's tasks.
        from .control_process import validate_split_schema
        config.validate_runtime_config()
        await asyncio.to_thread(validate_split_schema)
        _set_component_status("database","ready")
        _set_component_status("execution","disabled")
        try: yield
        finally:
            on_shutdown()
            await close_http_client()
        return
    from .control_process import ControlProcessLock
    config.validate_runtime_config()
    lock=await asyncio.to_thread(ControlProcessLock().acquire)
    watchdog=asyncio.create_task(lock.watch(),name="control-owner-watchdog")
    def lost_owner(task):
        if task.cancelled() or task.exception() is None: return
        logger.error("control ownership lost; stopping this process")
        on_shutdown()
        if role == "combined":
            import signal
            os.kill(os.getpid(),signal.SIGTERM)
    watchdog.add_done_callback(lost_owner)
    if _app is not None: _app.state.control_guard_task=watchdog
    try:
        async with _worker_lifespan(_app,on_shutdown=on_shutdown):
            yield
    finally:
        watchdog.cancel()
        await asyncio.gather(watchdog,return_exceptions=True)
        await asyncio.to_thread(lock.close)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Install pre-drain notification and always restore Uvicorn's handlers."""
    from .jobs import set_chat_jobs_accepting
    from .runtime_shutdown import (begin_shutdown, install_shutdown_signal_handlers,
                                   reset_shutdown_state)
    def close_admission():
        # These setters do no DB/network work and are safe for the pre-drain hook.
        set_chat_jobs_accepting(False)
        set_background_tasks_accepting(False)
    reset_shutdown_state()
    close_admission()
    restore_handlers = lambda: None
    try:
        restore_handlers = install_shutdown_signal_handlers(close_admission)
        async with _service_lifespan(_app, on_shutdown=close_admission):
            yield
    finally:
        try:
            begin_shutdown("lifespan_exit")
            close_admission()
        finally:
            restore_handlers()


_MAINTENANCE_ALLOW_EXACT = frozenset(
    {
        "/api/health",
        "/api/health/ready",
        "/api/pay/callback",
        "/api/auth/login",
        # 生产登录强制图形码；不放行 captcha 则维护期间管理员也登不进来关维护。
        "/api/auth/captcha",
        "/api/auth/login/code",
        "/api/auth/login/code/verify",
        "/api/auth/me",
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


def health(request: Request = None):
    build_id = None
    try:
        from .service_role import current_role
        assets = FRONTEND_DIST / "assets"
        if current_role()=="combined" and assets.is_dir():
            js = sorted(assets.glob("index-*.js"))
            if js:
                build_id = js[-1].stem.replace("index-", "")
    except Exception:
        pass
    components = runtime_component_status()
    payload = {
        "status": (
            "degraded" if any(value == "degraded" for value in components.values()) else "ok"
        ),
        "frontend_build": build_id,
        "service_role": current_role(),
    }
    if components:
        payload["components"] = components
    if config.DEBUG:
        payload["service"] = getattr(request.app.state, "profile", "myfund") if request is not None else "myfund"
    return payload


# InvstBot 产品面：账户与 BYOK、Bot、自选、连接器、例行任务（自动化）、微投研，
# 以及这些功能共用的 agent 运行时管理端。元组顺序即路由匹配优先级。
INVSTBOT_ROUTES: tuple[tuple[APIRouter, str], ...] = (
    (auth_router, "/api"),
    (payment_router, ""),
    (channel_claim_router, ""),
    (user_router, "/api"),
    (data_platform_sso_router, ""),
    (investment_context_router, "/api"),
    (instrument_detail_router, ""),
    (product_catalog_router, ""),
    (watchlist_router, "/api"),
    (watchlist_search_router, "/api"),
    (fund_nav_router, "/api"),
    # 静态 /stats、/runs/failed、/runs/success 须先于 /{task_id}
    (automation_member_router, ""),
    (automation_router, ""),
    (automation_cancel_v1_router, ""),
    (automation_admin_router, ""),
    (package_view_router, ""),
    (channels_router, ""),  # 旧 PUT /api/channels/{type}（message_channel 占位）
    (notify_router, ""),  # 新 GET/POST/PATCH /api/channels + test/unbind
    (proxy_router, ""),  # 行情/检索代理：/api/search、/api/quote、/api/kline…
    (mybot_router, ""),
    (routine_webhooks_router, ""),
    (routine_hooks_router, ""),
    (invstbot_approvals_router, ""),
    (mybot_page_shares_router, ""),
    (micro_research_router, ""),
    (mybot_search_router, ""),
    (mybot_memo_admin_router, ""),
    (connector_router, ""),
    (share_router, ""),  # 对话分享：鉴权管理 + token 公开只读
    (chat_gate_admin_router, ""),
    (harness_admin_router, ""),
    (micro_research_admin_router, ""),
    (micro_research_health_router, ""),
    (artifacts_router, ""),
    (models_router, ""),
    (mybot_models_router, ""),
    (user_llm_router, ""),
    (admin_users_router, ""),
    (maintenance_router, ""),
    (agents_files_router, ""),
    (agent_prompt_templates_router, ""),
    (guides_files_router, ""),
    (skills_files_router, ""),
    (bot_skills_router, ""),
    (skill_registry_router, ""),
    (hard_rules_router, ""),
    (screen_badcase_admin_router, ""),
    (subagent_admin_router, ""),
)

# myfund 专属（myfund-web 工作台、ext CLI、持仓与基金策略、首页 chat）。
# myfund 下线前由同一进程继续提供；InvstBot 功能链不得依赖这些路由。
MYFUND_LEGACY_ROUTES: tuple[tuple[APIRouter, str], ...] = (
    (ext_router, ""),
    (ext_watch_router, ""),
    (ext_pick_router, ""),
    (holdings_router, "/api"),
    (fund_strategy_admin_router, ""),
    (factors_files_router, ""),
    (strategy_platform_router, ""),
    (chat_router, ""),
    (templates_router, ""),
    (index_files_router, ""),
    (knowledge_router, ""),
)

# InvstBot / MyBot 产品面默认读 mybot-web 产物；可用 FRONTEND_DIST 覆盖绝对路径。
_FRONTEND_DIST_ENV = (os.getenv("FRONTEND_DIST") or "").strip()
FRONTEND_DIST = (
    Path(_FRONTEND_DIST_ENV)
    if _FRONTEND_DIST_ENV
    else (
        Path(__file__).resolve().parent.parent.parent.parent
        / "apps"
        / "mybot-web"
        / "dist"
    )
)

_SPA_INDEX_CACHE_HEADERS = {"Cache-Control": "no-cache, no-store, must-revalidate"}
SHARE_PAGE_DEFAULT_TITLE = "AI 投研对话分享"
_SHARE_META_TITLE_MAX = 120
_TITLE_RE = re.compile(r"<title\b[^>]*>.*?</title>", re.IGNORECASE | re.DOTALL)
_HEAD_CLOSE_RE = re.compile(r"</head>", re.IGNORECASE)
_SHARE_META_REPLACE_KEYS = (
    "og:site_name",
    "og:description",
    "og:title",
    "og:type",
    "og:url",
    "twitter:card",
    "description",
)
_CONFLICTING_META_RE = re.compile(
    r"""[ \t]*<meta\b[^>]*?(?:property|name)\s*=\s*["'](?:"""
    + "|".join(re.escape(key) for key in _SHARE_META_REPLACE_KEYS)
    + r""")["'][^>]*?/?>[ \t]*(?:\r?\n)?""",
    re.IGNORECASE,
)
_INDEX_HTML_CACHE: tuple[float, str] | None = None


def _read_frontend_index_html() -> str | None:
    """Read apps/mybot-web/dist/index.html; cache by mtime to avoid per-request I/O."""
    global _INDEX_HTML_CACHE
    path = FRONTEND_DIST / "index.html"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    cached = _INDEX_HTML_CACHE
    if cached is not None and cached[0] == mtime:
        return cached[1]
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    _INDEX_HTML_CACHE = (mtime, text)
    return text


def _share_page_title(raw: str | None) -> str:
    """Strip, drop newlines, truncate, then HTML-escape. Empty → default copy."""
    if raw is None:
        text = ""
    else:
        text = str(raw).strip().replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    if not text:
        text = SHARE_PAGE_DEFAULT_TITLE
    return html.escape(text[:_SHARE_META_TITLE_MAX], quote=True)


def _share_absolute_url(request: Request, token: str) -> str:
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    proto = forwarded.lower() if forwarded else request.url.scheme
    if proto not in {"http", "https"}:
        proto = "https" if request.url.scheme == "https" else "http"
    host = (request.headers.get("host") or request.url.netloc or "").split(",")[0]
    host = "".join(host.split())
    if not host:
        host = request.url.netloc
    return f"{proto}://{host}/share/{token}"


def _inject_share_head(html_text: str, escaped_title: str, page_url: str) -> str:
    """Replace <title>, drop conflicting baseline meta, then insert one OG set."""
    if _TITLE_RE.search(html_text) is None or _HEAD_CLOSE_RE.search(html_text) is None:
        return html_text
    # repl 用函数而不是字符串：标题里的反斜杠（Windows 路径、LaTeX、正则）会被
    # re.sub 当作转义序列解析，\U / \g<…> 直接抛 re.error。
    title_tag = f"<title>{escaped_title} · 麦复 myfund</title>"
    titled = _TITLE_RE.sub(lambda _m: title_tag, html_text, count=1)
    stripped = _CONFLICTING_META_RE.sub("", titled)
    escaped_url = html.escape(page_url, quote=True)
    meta_block = (
        f'<meta name="description" content="{escaped_title}">\n'
        f'<meta property="og:site_name" content="麦复 myfund">\n'
        f'<meta property="og:type" content="article">\n'
        f'<meta property="og:title" content="{escaped_title}">\n'
        f'<meta property="og:description" content="{escaped_title}">\n'
        f'<meta property="og:url" content="{escaped_url}">\n'
        f'<meta name="twitter:card" content="summary">\n'
    )
    head_close = meta_block + "</head>"
    return _HEAD_CLOSE_RE.sub(lambda _m: head_close, stripped, count=1)


def _share_index_response(html_text: str | None):
    if html_text is None:
        return FileResponse(
            FRONTEND_DIST / "index.html",
            headers=_SPA_INDEX_CACHE_HEADERS,
        )
    return HTMLResponse(html_text, headers=_SPA_INDEX_CACHE_HEADERS)


async def share_page(request: Request, token: str):
    """SPA share URL with session title injected for IM link unfurling."""
    if not FRONTEND_DIST.is_dir():
        return JSONResponse(
            {"detail": "前端未构建：请先 cd apps/mybot-web && npm run build"},
            status_code=404,
        )
    html_text = _read_frontend_index_html()
    if html_text is None:
        return _share_index_response(None)
    escaped_title = _share_page_title(_active_share_title(token))
    injected = _inject_share_head(
        html_text, escaped_title, _share_absolute_url(request, token)
    )
    return _share_index_response(injected)


async def spa_fallback(full_path: str):
    if full_path.startswith("api/"):
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    if not FRONTEND_DIST.is_dir():
        return JSONResponse(
            {"detail": "前端未构建：请先 cd apps/mybot-web && npm run build"},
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
        headers=_SPA_INDEX_CACHE_HEADERS,
    )


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def build_app(profile: str = "myfund", *, mount_myfund_legacy: bool | None = None) -> FastAPI:
    """Build the API for one deployment profile.

    ``myfund`` is the historical all-in-one app.  ``invstbot`` is the InvstBot
    deployment unit (``services/invstbot``): InvstBot routes plus, while myfund
    is still being retired, the legacy myfund routes
    (``INVSTBOT_MOUNT_MYFUND_LEGACY``, default on).  Both share one lifespan;
    background workers assume a single instance per database, so run exactly
    one of the two profiles against a database.
    """
    if profile not in {"myfund", "invstbot"}:
        raise ValueError(f"unknown app profile: {profile}")
    from .service_role import current_role
    role=current_role()
    if role=="gateway": raise RuntimeError("Gateway must use the private gateway entrypoint, not the public app")
    if role != "combined" and (profile != "invstbot" or mount_myfund_legacy is True):
        raise RuntimeError("Split api/control requires the InvstBot profile without legacy MyFund routes")
    invstbot = profile == "invstbot"
    if not invstbot:
        mount_myfund_legacy = True
    elif role != "combined":
        mount_myfund_legacy = False
    elif mount_myfund_legacy is None:
        mount_myfund_legacy = _env_flag("INVSTBOT_MOUNT_MYFUND_LEGACY", True)

    application = FastAPI(
        title="InvstBot API" if invstbot else "myfund API",
        description=(
            "InvstBot 理财 Bot 平台 API（公开契约见 /api/v1/openapi.json）"
            if invstbot
            else "自选股 / 自选基金 + 诊断自动化 后端服务"
        ),
        version="0.1.0",
        lifespan=lifespan,
        default_response_class=CNJSONResponse,
    )
    application.state.profile = profile
    application.state.myfund_legacy = mount_myfund_legacy
    application.state.service_role = role

    origins = list(config.CORS_ORIGINS or [])
    if mount_myfund_legacy:
        origins.append(config.MYFUND_PUBLIC_BASE_URL)
    origins = list(dict.fromkeys(origin for origin in origins if origin))
    if origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "InvstBot-Contract", "Last-Event-ID", "Idempotency-Key"],
        )
    application.middleware("http")(maintenance_middleware)
    from .service_commands import api_command_middleware, router as command_router
    application.middleware("http")(api_command_middleware)
    application.include_router(command_router)
    application.get("/api/health")(health)

    routes = INVSTBOT_ROUTES + (MYFUND_LEGACY_ROUTES if mount_myfund_legacy else ())
    for router, prefix in routes:
        application.include_router(router, prefix=prefix)

    def openapi_v1():
        return JSONResponse(v1_openapi(application.openapi(), title="InvstBot API"))

    application.get("/api/v1/openapi.json", include_in_schema=False)(openapi_v1)
    application.add_middleware(ApiV1Middleware)

    if mount_myfund_legacy:
        # ---- 前端静态伺服（无域名/无 nginx 时单端口 8010 直接可用）----
        application.get("/share/{token}", include_in_schema=False)(share_page)
        application.get("/{full_path:path}", include_in_schema=False)(spa_fallback)
    return application


from .service_role import current_role
app = build_app("myfund") if current_role()=="combined" else build_app("invstbot",mount_myfund_legacy=False)
