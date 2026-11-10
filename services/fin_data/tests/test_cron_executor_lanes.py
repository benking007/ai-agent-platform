"""实时任务、长任务、普通任务各用自己的线程池，长任务占满时实时任务不排队。"""

from __future__ import annotations

import pytest


@pytest.fixture
def scheduler(monkeypatch):
    from cron import scheduler as module

    monkeypatch.setattr(module, "_scheduler", None)
    yield module
    if module._scheduler is not None and module._scheduler.running:
        module._scheduler.shutdown(wait=False)
    module._scheduler = None


def test_tasks_are_routed_by_frequency_and_timeout(scheduler):
    assert scheduler.task_executor("ths_flash", "*/10 * * * *") == scheduler.EXECUTOR_REALTIME
    assert scheduler.task_executor("rt_a_stock_feed", "*/2 9-11,13-15 * * 0-4") == scheduler.EXECUTOR_REALTIME
    assert scheduler.task_executor("health_probe_full", "0 * * * *") == scheduler.EXECUTOR_DEFAULT
    assert scheduler.task_executor("a_stock_basic", "10 16 * * 0-4") == scheduler.EXECUTOR_DEFAULT
    assert scheduler.task_executor("mkt_hk_metrics", "26 22 * * *") == scheduler.EXECUTOR_BULK
    from open_products.supplementary_catalog import CATALOG

    assert scheduler.task_executor(CATALOG[0]["source_id"], "*/5 * * * *") == scheduler.EXECUTOR_BULK
    assert scheduler.task_executor("anything", "not a cron") == scheduler.EXECUTOR_DEFAULT


def test_executor_sizes_come_from_env(scheduler, monkeypatch):
    monkeypatch.setenv("FIN_DATA_CRON_BULK_WORKERS", "2")
    monkeypatch.setenv("FIN_DATA_CRON_REALTIME_WORKERS", "oops")
    sched = scheduler.get_scheduler()
    sched.start(paused=True)
    sizes = {name: sched._lookup_executor(name)._pool._max_workers for name in scheduler._EXECUTOR_WORKERS}
    assert sizes == {scheduler.EXECUTOR_REALTIME: 6, scheduler.EXECUTOR_BULK: 2, scheduler.EXECUTOR_DEFAULT: 8}


def test_registered_task_job_uses_its_lane(scheduler):
    sched = scheduler.get_scheduler()
    scheduler._add_task_job(sched, {"id": 1, "source_id": "mkt_hk_metrics", "cron_expr": "26 22 * * *"})
    scheduler._add_task_job(sched, {"id": 2, "source_id": "ths_flash", "cron_expr": "*/10 * * * *"})
    sched.start(paused=True)
    assert sched.get_job("task_1").executor == scheduler.EXECUTOR_BULK
    assert sched.get_job("task_2").executor == scheduler.EXECUTOR_REALTIME
    assert sched.get_job("task_1").max_instances == 1 and sched.get_job("task_1").coalesce is True
