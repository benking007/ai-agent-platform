#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
基于 APScheduler 的定时任务调度：从 cron_tasks 表加载启用任务，按 cron 表达式触发执行。
"""

from typing import Optional

_scheduler = None


def get_scheduler():
    global _scheduler
    if _scheduler is None:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger

        _scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
    return _scheduler


def _job_run_task(task_id: int) -> None:
    from cron.cron_store import run_task_impl
    run_task_impl(task_id)


def reload_jobs(db_path: Optional[str] = None) -> None:
    """从数据库加载所有 enabled=1 的任务并替换当前调度器中的 job。"""
    from apscheduler.triggers.cron import CronTrigger
    from cron.cron_store import init_cron_tables, list_tasks

    init_cron_tables(db_path)
    tasks = list_tasks(db_path)
    enabled = [t for t in tasks if t.get("enabled") == 1]
    sched = get_scheduler()
    sched.remove_all_jobs()
    for t in enabled:
        job_id = f"task_{t['id']}"
        try:
            sched.add_job(
                _job_run_task,
                CronTrigger.from_crontab(t["cron_expr"], timezone="Asia/Shanghai"),
                id=job_id,
                args=[t["id"]],
                replace_existing=True,
            )
        except Exception as e:
            import logging
            logging.getLogger("fin-data.scheduler").warning(
                "跳过任务 %s (cron=%s): %s", t.get("label", job_id), t.get("cron_expr"), e
            )
    try:
        _register_ops_cron(sched)
    except Exception:
        pass
    return


def _enqueue_incremental_daily() -> None:
    """盘后增量：写入 ops.jobs pending，由 worker 消费。"""
    from jobs.job_manager import create_job
    from jobs.job_worker import wake_worker

    create_job(
        "incremental",
        "daily_kline",
        {"lookback_days": 2},
        cron_expr="5 21 * * 1-5",
    )
    wake_worker()


def _quality_cron_expr() -> str:
    import os
    return (os.environ.get("FIN_DATA_QUALITY_CRON") or "0 22 * * *").strip()


def _run_quality_daily_check() -> None:
    """盘后质量巡检：写 quality_results，必要时自动补全 + 告警。"""
    from quality.quality_runner import run_daily_check

    run_daily_check()


def _register_ops_cron(sched) -> None:
    from apscheduler.triggers.cron import CronTrigger

    sched.add_job(
        _enqueue_incremental_daily,
        CronTrigger.from_crontab("5 21 * * 1-5", timezone="Asia/Shanghai"),
        id="ops_incremental_daily",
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
    # 去掉旧周日占位，避免双注册
    try:
        sched.remove_job("ops_quality_weekly_placeholder")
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
        from jobs.job_worker import start_worker

        start_worker()
    except Exception as e:
        logger.warning("job worker 启动失败: %s", e)
    try:
        _register_ops_cron(sched)
        logger.info(
            "ops cron 已注册: incremental_daily 21:05 工作日, quality_daily_check %s",
            _quality_cron_expr(),
        )
    except Exception as e:
        logger.warning("ops cron 注册失败: %s", e)


def start_scheduler(db_path: Optional[str] = None) -> None:
    sched = get_scheduler()
    if not sched.running:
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
