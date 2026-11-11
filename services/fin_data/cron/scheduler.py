#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
基于 APScheduler 的定时任务调度：从 cron_tasks 表加载启用任务，按 cron 表达式触发执行。

进程内 ops cron（Asia/Shanghai）：
- incremental：周一至周六 15:10 / 16:40 / 22:10（三个独立 CronTrigger，禁止笛卡尔积）
- quality：每日 23:30（可用 FIN_DATA_QUALITY_CRON 覆盖）
"""

import logging
from typing import Any, Optional

_scheduler = None
_log = logging.getLogger("fin-data.scheduler")
_registration_health: dict[str, Any] = {
    "status": "not_run",
    "ops_cron": {"status": "not_run", "error": None},
    "versioned_sync_cron": {"status": "not_run", "error": None},
}


def get_registration_health() -> dict[str, Any]:
    """Return a copy suitable for health endpoints and diagnostics."""
    return {
        "status": _registration_health["status"],
        "ops_cron": dict(_registration_health["ops_cron"]),
        "versioned_sync_cron": dict(_registration_health["versioned_sync_cron"]),
    }


# 三个执行器互不抢线程：实时任务（至少每 30 分钟一次）不会排在长任务后面，
# 长任务（超时 >= 3000 秒）最多同时跑 FIN_DATA_CRON_BULK_WORKERS 个，其余排队。
EXECUTOR_REALTIME = "realtime"
EXECUTOR_BULK = "bulk"
EXECUTOR_DEFAULT = "default"
_EXECUTOR_WORKERS = {
    EXECUTOR_REALTIME: ("FIN_DATA_CRON_REALTIME_WORKERS", 6),
    EXECUTOR_BULK: ("FIN_DATA_CRON_BULK_WORKERS", 3),
    EXECUTOR_DEFAULT: ("FIN_DATA_CRON_DEFAULT_WORKERS", 8),
}
REALTIME_MIN_DAILY_FIRES = 48
BULK_MIN_TIMEOUT_SECONDS = 3000


def _executor_workers(name: str) -> int:
    import os

    env, default = _EXECUTOR_WORKERS[name]
    raw = os.environ.get(env, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        _log.warning("忽略无效的 %s=%r，改用默认 %s", env, raw, default)
        return default
    return value if value > 0 else default


def get_scheduler():
    global _scheduler
    if _scheduler is None:
        from apscheduler.executors.pool import ThreadPoolExecutor
        from apscheduler.schedulers.background import BackgroundScheduler

        _scheduler = BackgroundScheduler(
            timezone="Asia/Shanghai",
            executors={name: ThreadPoolExecutor(_executor_workers(name)) for name in _EXECUTOR_WORKERS},
            job_defaults={"coalesce": True, "max_instances": 1},
        )
    return _scheduler


def _daily_fires(cron_expr: str) -> int:
    """在一个参考交易日（周一）内触发的次数，到 REALTIME_MIN_DAILY_FIRES 即停止计数。"""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from apscheduler.triggers.cron import CronTrigger

    zone = ZoneInfo("Asia/Shanghai")
    trigger = CronTrigger.from_crontab(cron_expr, timezone=zone)
    start = datetime(2026, 11, 9, tzinfo=zone)
    end = start + timedelta(days=1)
    fires, previous, current = 0, None, start - timedelta(microseconds=1)
    while fires < REALTIME_MIN_DAILY_FIRES:
        current = trigger.get_next_fire_time(previous, current + timedelta(microseconds=1))
        if current is None or current >= end:
            break
        fires += 1
        previous = current
    return fires


def task_executor(source_id: str, cron_expr: str) -> str:
    from cron.cron_store import _TASK_TIMEOUTS

    if _TASK_TIMEOUTS.get(source_id, 1800) >= BULK_MIN_TIMEOUT_SECONDS:
        return EXECUTOR_BULK
    try:
        if _daily_fires(cron_expr) >= REALTIME_MIN_DAILY_FIRES:
            return EXECUTOR_REALTIME
    except ValueError:
        pass
    return EXECUTOR_DEFAULT


def _job_run_task(task_id: int) -> None:
    from cron.cron_store import get_task, run_task_impl

    task = get_task(task_id)
    if not task or int(task.get("enabled") or 0) != 1:
        # A row disabled or deleted outside the API (scripts/apply_task_decisions.py)
        # stops at its next fire instead of running until the next restart.
        _log.info("cron: task %s is disabled or gone, unscheduling", task_id)
        unschedule_task(task_id)
        return
    run_task_impl(task_id)


def _task_job_id(task_id: int) -> str:
    return f"task_{task_id}"


def task_next_run_times() -> Optional[dict[int, Any]]:
    """cron_tasks 各行在调度器里的下次触发时间；调度器没在跑时返回 None。不会新建调度器。"""
    if _scheduler is None or not _scheduler.running:
        return None
    out: dict[int, Any] = {}
    for job in _scheduler.get_jobs():
        prefix, _, raw_id = job.id.partition("_")
        if prefix == "task" and raw_id.isdigit():
            out[int(raw_id)] = job.next_run_time
    return out


def validate_cron_expr(cron_expr: str) -> None:
    """与调度器同一套解析；不合法时抛 ValueError。"""
    from apscheduler.triggers.cron import CronTrigger

    CronTrigger.from_crontab(cron_expr, timezone="Asia/Shanghai")


def _add_task_job(sched, task: dict) -> None:
    from apscheduler.triggers.cron import CronTrigger

    sched.add_job(
        _job_run_task,
        CronTrigger.from_crontab(task["cron_expr"], timezone="Asia/Shanghai"),
        id=_task_job_id(task["id"]),
        args=[task["id"]],
        replace_existing=True,
        executor=task_executor(str(task.get("source_id") or ""), task["cron_expr"]),
        # [2026-08-20] 业务 cron 增加 misfire 宽限：服务重启错过整点后 1h 内补火
        # （此前 29/31/32 因错过整点 + 无宽限从未执行）
        misfire_grace_time=3600,
    )


def unschedule_task(task_id: int) -> None:
    sched = get_scheduler()
    if sched.get_job(_task_job_id(task_id)) is not None:
        sched.remove_job(_task_job_id(task_id))


def reschedule_task(task_id: int, db_path: Optional[str] = None) -> bool:
    """按库里的当前行同步一个任务的 job，不 seed、不动其它 job。返回是否已挂上。"""
    from cron.cron_store import get_task

    task = get_task(task_id, db_path)
    if not task or int(task.get("enabled") or 0) != 1:
        unschedule_task(task_id)
        return False
    _add_task_job(get_scheduler(), task)
    return True


def reload_jobs(db_path: Optional[str] = None) -> None:
    """从数据库加载所有 enabled=1 的任务并替换当前调度器中的 job。不写 cron_tasks。"""
    from cron.cron_store import init_cron_tables, list_tasks

    init_cron_tables(db_path)
    tasks = list_tasks(db_path)
    enabled = [t for t in tasks if t.get("enabled") == 1]
    sched = get_scheduler()
    sched.remove_all_jobs()
    for t in enabled:
        try:
            _add_task_job(sched, t)
        except Exception as e:
            _log.warning(
                "跳过任务 %s (cron=%s): %s",
                t.get("label", _task_job_id(t["id"])), t.get("cron_expr"), e,
            )
    registration_health: dict[str, Any] = {
        "status": "ok",
        "ops_cron": {"status": "ok", "error": None},
        "versioned_sync_cron": {"status": "ok", "error": None},
    }
    try:
        _register_ops_cron(sched)
    except Exception as exc:  # noqa: BLE001 - keep remaining registrations independent
        _log.exception("ops cron 注册失败")
        registration_health["status"] = "degraded"
        registration_health["ops_cron"] = {
            "status": "error",
            "error": str(exc)[:300],
        }
    try:
        registered = _register_versioned_sync_cron(sched)
        registration_health["versioned_sync_cron"]["registered"] = registered
    except Exception as exc:  # noqa: BLE001 - keep legacy/ops jobs available
        _log.exception("versioned sync cron 注册失败")
        registration_health["status"] = "degraded"
        registration_health["versioned_sync_cron"] = {
            "status": "error",
            "error": str(exc)[:300],
        }
    global _registration_health
    _registration_health = registration_health
    _register_cron_log_sweeper(sched)
    return


def _sweep_stale_cron_logs() -> None:
    """把卡在 running 超过 N 小时的 cron_logs 标成 abandoned。"""
    import os

    from cron.cron_store import DEFAULT_ABANDON_HOURS, abandon_stale_running_logs

    try:
        hours = int(os.environ.get("FIN_DATA_CRON_ABANDON_HOURS", str(DEFAULT_ABANDON_HOURS)))
    except ValueError:
        hours = DEFAULT_ABANDON_HOURS
    try:
        abandoned = abandon_stale_running_logs(max_age_hours=hours)
    except Exception:
        _log.exception("cron_logs sweeper failed")
        return
    if abandoned:
        _log.info(
            "cron_logs sweeper marked %s running rows abandoned (>%sh)",
            abandoned,
            hours,
        )


def _register_cron_log_sweeper(sched) -> None:
    """每小时扫一次孤儿 running。reload 会清空 job，所以在这里重新挂上。"""
    try:
        from apscheduler.triggers.interval import IntervalTrigger

        sched.add_job(
            _sweep_stale_cron_logs,
            IntervalTrigger(hours=1),
            id="cron_log_abandon_sweeper",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
    except Exception:
        _log.exception("cron_logs sweeper 注册失败")


# 三个独立时段：分钟不同，不能写成单个 '10,40 15,16,22'（会笛卡尔积出 6 个错误时刻）
# APScheduler from_crontab 的 0 是周一。原先 1-5 是周二至周六，周一没有这三档主表写入。
# a_eod_bundle 是 0-4（周一至周五）但保持 enabled=0，不在本调度里打开。
# 21:00 data_mirror 是 mon-fri，周一主表原先几乎只靠它的 sink。
# 0-5 = 周一至周六：补上周一，保留周六对最近交易日的补拉。钟点不变。
_INCREMENTAL_SLOTS = (
    ("ops_incremental_daily_1510", "10 15 * * 0-5"),
    ("ops_incremental_daily_1640", "40 16 * * 0-5"),
    ("ops_incremental_daily_2210", "10 22 * * 0-5"),
)
_INCREMENTAL_CRON_META = "10 15 * * 0-5 / 40 16 * * 0-5 / 10 22 * * 0-5"


def _has_active_incremental_job() -> bool:
    """已有 pending/running 的 incremental 则视为在途，避免三时段叠加入队。"""
    from jobs.job_manager import list_jobs

    for status in ("pending", "running"):
        found = list_jobs(status=status, job_type="incremental", page_size=1)
        if found.get("total", 0) > 0:
            return True
    return False


def _enqueue_incremental_daily() -> None:
    """盘后增量：写入 ops_jobs pending，由 worker 消费。三时段共用，在途则跳过。"""
    import logging

    from jobs.job_manager import create_job
    from jobs.job_worker import wake_worker

    logger = logging.getLogger("fin-data.scheduler")
    try:
        if _has_active_incremental_job():
            logger.info("跳过 incremental 入队: 已有 pending/running 任务")
            return
    except Exception as e:
        logger.warning("incremental 在途检查失败，继续入队: %s", e)

    create_job(
        "incremental",
        "daily_kline",
        {"markets": ["A"]},
        cron_expr=_INCREMENTAL_CRON_META,
    )
    wake_worker()


def _quality_cron_expr() -> str:
    import os
    return (os.environ.get("FIN_DATA_QUALITY_CRON") or "30 23 * * *").strip()


def _run_quality_daily_check() -> None:
    """盘后质量巡检：写 quality_results，必要时自动补全 + 告警。"""
    from quality.quality_runner import run_daily_check

    run_daily_check()


def _enqueue_sync_definition(definition_key: str, version: int) -> None:
    """Persist a due definition as ops_jobs + ops_sync_runs, then wake worker."""

    from jobs.job_worker import wake_worker
    from jobs.sync_runtime import enqueue_definition

    job = enqueue_definition(definition_key, version, trigger_kind="schedule")
    if job:
        wake_worker()


def _register_versioned_sync_cron(sched) -> int:
    """Load only operator-activated definitions from the database."""

    from apscheduler.triggers.cron import CronTrigger

    from jobs.sync_definitions import list_sync_definitions

    definitions = list_sync_definitions(active_only=True)
    registered = 0
    for definition in definitions:
        cron_expr = definition.get("cron_expr")
        if not cron_expr:
            continue
        key = str(definition["definition_key"])
        version = int(definition["version"])
        sched.add_job(
            _enqueue_sync_definition,
            CronTrigger.from_crontab(cron_expr, timezone="Asia/Shanghai"),
            id=f"syncdef_{key}_v{version}",
            args=[key, version],
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
        registered += 1
    return registered


def _register_ops_cron(sched) -> None:
    from apscheduler.triggers.cron import CronTrigger

    for job_id, cron_expr in _INCREMENTAL_SLOTS:
        sched.add_job(
            _enqueue_incremental_daily,
            CronTrigger.from_crontab(cron_expr, timezone="Asia/Shanghai"),
            id=job_id,
            replace_existing=True,
            misfire_grace_time=3600,
        )
    quality_expr = _quality_cron_expr()
    sched.add_job(
        _run_quality_daily_check,
        CronTrigger.from_crontab(quality_expr, timezone="Asia/Shanghai"),
        id="ops_quality_daily_check",
        replace_existing=True,
        misfire_grace_time=3600,
    )
    # 去掉旧单一时段 / 周日占位，避免双注册
    for stale_id in ("ops_incremental_daily", "ops_quality_weekly_placeholder"):
        try:
            sched.remove_job(stale_id)
        except Exception:
            pass


def _start_ops_engine(sched) -> None:
    import logging

    logger = logging.getLogger("fin-data.scheduler")
    try:
        from quality.quality_store import seed_default_checks

        n = seed_default_checks()
        logger.info("quality_checks 默认规则已 seed (inserted~=%s)", n)
    except Exception as e:
        logger.warning("quality_checks seed 失败: %s", e)
    try:
        from jobs.sync_definitions import seed_sync_definitions

        seeded = seed_sync_definitions()
        logger.info("phase2a sync definitions seeded: %s", seeded)
    except Exception as e:
        logger.warning("phase2a sync definitions seed 失败: %s", e)
    try:
        from jobs.job_worker import start_worker

        start_worker()
    except Exception as e:
        logger.warning("job worker 启动失败: %s", e)
    try:
        _register_ops_cron(sched)
        sync_registered = _register_versioned_sync_cron(sched)
        ops_jobs = sorted(
            (j for j in sched.get_jobs() if str(j.id).startswith("ops_")),
            key=lambda j: str(j.id),
        )
        job_list = ", ".join(
            f"{j.id} next={j.next_run_time}" for j in ops_jobs
        )
        msg = (
            "ops cron 已注册: incremental_daily 15:10/16:40/22:10 周一至周六 "
            "(ids=%s), quality_daily_check %s, active_sync_definitions=%s | %s"
            % (
                ",".join(job_id for job_id, _ in _INCREMENTAL_SLOTS),
                _quality_cron_expr(),
                sync_registered,
                job_list,
            )
        )
        logger.info(msg)
        logging.getLogger("uvicorn.error").info("fin-data: %s", msg)
    except Exception as e:
        logger.warning("ops cron 注册失败: %s", e)


def start_scheduler(db_path: Optional[str] = None) -> None:
    # 先清掉上次进程留下的 running，再挂周期扫描。
    try:
        from jobs.sync_definitions import ensure_sqlite_ops_schema, seed_sync_definitions

        ensure_sqlite_ops_schema()
        seed_sync_definitions()
    except Exception:
        _log.exception("ops schema/seed before scheduler reload failed")
    _sweep_stale_cron_logs()
    sched = get_scheduler()
    if not sched.running:
        if db_path is None:
            try:
                from cron.cron_store import seed_builtin_cron_tasks

                _log.info("builtin cron seed: %s", seed_builtin_cron_tasks())
            except Exception:
                _log.exception("builtin cron seed failed")
        reload_jobs(db_path)
        sched.start()
    _start_ops_engine(sched)


def shutdown_scheduler() -> None:
    global _scheduler
    try:
        from jobs.job_worker import stop_worker

        stop_worker()
    except Exception:
        pass
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
