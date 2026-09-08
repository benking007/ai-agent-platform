"""fin-data FastAPI startup / shutdown 生命周期。"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, Coroutine

from fastapi import FastAPI

from core._runtime_state import startup_status
from core.db import get_connection
from core.db_connection import get_db_type


def _configure_sqlite_wal(log: logging.Logger) -> bool:
    """仅为 SQLite 连接设置 WAL；MySQL 等后端直接跳过。"""
    if get_db_type() != "sqlite":
        return False
    try:
        with get_connection() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
        log.info("fin-data: SQLite WAL 模式已启用, busy_timeout=10s")
        return True
    except Exception as exc:  # noqa: BLE001 - optional startup tuning
        log.warning("fin-data: WAL 模式设置失败: %s", exc)
        return False


def install_lifecycle(
    app: FastAPI,
    cron_available: bool,
) -> tuple[Callable[[], None], Callable[[], Coroutine[object, object, None]]]:
    @app.on_event("startup")
    def startup() -> None:
        log = logging.getLogger("uvicorn.error")
        errors: list[str] = []
        startup_status["started_at"] = datetime.now(
            timezone(timedelta(hours=8))
        ).strftime("%Y-%m-%dT%H:%M:%S+08:00")

        try:
            from core.db import init_db

            init_db()
            log.info("fin-data: 数据库初始化完成")
        except Exception as exc:  # noqa: BLE001 - aggregate startup health
            log.exception("fin-data: 数据库初始化失败: %s", exc)
            errors.append(f"db.init_db: {exc}")

        try:
            from industry_leaders import init_tables as init_industry_leaders

            init_industry_leaders()
            log.info("fin-data: 行业龙头池表初始化完成")
        except Exception as exc:  # noqa: BLE001 - aggregate startup health
            log.exception("fin-data: 行业龙头池表初始化失败: %s", exc)
            errors.append(f"industry_leaders.init_tables: {exc}")

        try:
            from data_mirror import ensure_mirror_tables

            ensure_mirror_tables()
            log.info("fin-data: 日线镜像表 (mirror_*) 初始化完成")
        except Exception as exc:  # noqa: BLE001 - optional startup component
            log.warning("fin-data: 日线镜像表初始化失败（非致命）: %s", exc)
            errors.append(f"data_mirror.ensure_tables: {exc}")

        if cron_available:
            try:
                from cron.cron_store import init_cron_tables
                from cron.scheduler import get_scheduler, start_scheduler

                init_cron_tables()
                start_scheduler()
                log.info("fin-data: 定时任务调度器已启动")
                try:
                    from data_mirror import register_cron as mirror_register_cron

                    if mirror_register_cron(get_scheduler()):
                        log.info(
                            "fin-data: 日线镜像 cron 已注册 (mon-fri 21:00)"
                        )
                except Exception as exc:  # noqa: BLE001 - optional cron
                    log.warning(
                        "fin-data: 日线镜像 cron 注册失败（非致命）: %s",
                        exc,
                    )
            except Exception as exc:  # noqa: BLE001 - optional scheduler
                log.warning(
                    "fin-data: 定时任务调度器启动失败（非致命）: %s",
                    exc,
                )

        try:
            from jobs.job_worker import start_worker

            start_worker()
            log.info("fin-data: ops job worker 已启动")
        except Exception as exc:  # noqa: BLE001 - optional worker
            log.warning("fin-data: job worker 启动失败（非致命）: %s", exc)

        _configure_sqlite_wal(log)

        startup_status["ok"] = len(errors) == 0
        startup_status["errors"] = errors
        if errors:
            log.error(
                "fin-data: 启动完成但有 %d 个组件失败: %s",
                len(errors),
                errors,
            )
        else:
            log.info("fin-data: 全部组件启动成功 ✓")

    @app.on_event("shutdown")
    async def shutdown() -> None:
        try:
            from jobs.job_worker import stop_worker

            stop_worker()
        except Exception:  # noqa: BLE001 - best-effort shutdown
            pass
        if cron_available:
            try:
                from cron.scheduler import shutdown_scheduler

                shutdown_scheduler()
            except Exception:  # noqa: BLE001 - best-effort shutdown
                pass
        try:
            from composite_routes._fetchers import close_client

            await close_client()
        except Exception:  # noqa: BLE001 - best-effort shutdown
            pass

    return startup, shutdown
