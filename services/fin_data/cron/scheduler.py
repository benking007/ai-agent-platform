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
    return


def start_scheduler(db_path: Optional[str] = None) -> None:
    sched = get_scheduler()
    if not sched.running:
        reload_jobs(db_path)
        sched.start()


def shutdown_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
