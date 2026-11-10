"""A row disabled outside the API stops at its next fire."""
from cron import cron_store, scheduler


def test_disabled_row_is_unscheduled_instead_of_run(monkeypatch):
    ran, dropped = [], []
    monkeypatch.setattr(cron_store, "get_task", lambda task_id, db_path=None: {"id": task_id, "enabled": 0})
    monkeypatch.setattr(cron_store, "run_task_impl", lambda task_id: ran.append(task_id))
    monkeypatch.setattr(scheduler, "unschedule_task", lambda task_id: dropped.append(task_id))
    scheduler._job_run_task(7)
    assert (ran, dropped) == ([], [7])

    monkeypatch.setattr(cron_store, "get_task", lambda task_id, db_path=None: {"id": task_id, "enabled": 1})
    scheduler._job_run_task(7)
    assert ran == [7]
