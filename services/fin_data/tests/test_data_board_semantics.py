"""Focused contract tests for the data-board P0 semantic rules."""

from __future__ import annotations

from datetime import datetime, timezone

from composite_routes import data_board


class _OpsCursor:
    def __init__(self, table: str) -> None:
        self.table = table

    def execute(self, _sql, _params=None):
        return None

    def fetchone(self):
        if self.table == "ops_quality_checks":
            return {"present": 1}
        if self.table == "ops_quality_alerts":
            return {"d": None, "total": 16, "pending": 16}
        if self.table == "ops_job_steps":
            return {
                "status": "done",
                "started_at": datetime(2026, 9, 4, 15, 10, tzinfo=timezone.utc),
                "finished_at": datetime(2026, 9, 4, 15, 11, tzinfo=timezone.utc),
            }
        if self.table == "ops_job_leases":
            return {"active_count": 0, "d": None}
        return None

    def fetchall(self):
        if self.table == "ops_quality_results":
            return [
                {
                    "id": 1,
                    "run_at": datetime(2026, 9, 3, 21, 26, 57, tzinfo=timezone.utc),
                    "result": "pass",
                }
            ]
        return []


class _Connection:
    def __init__(self, cursor) -> None:
        self._cursor = cursor
        self.closed = False

    def cursor(self):
        return self._cursor

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()


def test_ops_semantic_states_remove_false_missing(monkeypatch):
    states = {}
    for table in data_board.OPS_SEMANTIC_TABLES:
        monkeypatch.setattr(
            data_board,
            "get_connection",
            lambda table=table: _Connection(_OpsCursor(table)),
        )
        states[table] = data_board._ops_table_state(table, 0)

    assert all(state["status"] != "missing" for state in states.values())
    assert states["ops_quality_alerts"]["status"] == "stale"
    assert states["ops_quality_alerts"]["pending_count"] == 16
    assert states["ops_job_leases"]["label"] == "无在途租约"
    assert states["ops_quality_results"]["semantic_status"] == "success"


def test_financial_freshness_and_lifecycle_contract():
    financial = data_board._status_for(
        "fundamental_financial_statement",
        "20260601",
        "20260903",
        100,
        "mixed",
    )
    daily = data_board._status_for(
        "some_daily_table", "20260601", "20260903", 100, "daily"
    )

    assert financial["status"] == "stale"
    assert daily["status"] == "missing"
    assert data_board._lifecycle_for("daily_kline") == {
        "lifecycle": "legacy",
        "retired_at": "2026-09-01",
        "lifecycle_reason": "读路径已迁至 market_daily_kline，且无独立增量任务",
        "included_in_health": False,
    }
    assert data_board._lifecycle_for("mirror_a_daily")["included_in_health"] is True
    assert data_board._fmt_ts("2026-09-04T15:10:03") == "20260904151003"


class _FinancialCursor:
    def __init__(self, executed: list[str]) -> None:
        self.executed = executed
        self.sql = ""

    def execute(self, sql, _params=None):
        self.sql = sql
        self.executed.append(sql)

    def fetchone(self):
        if "MAX(ann_date)" in self.sql:
            return {"d": "20260831"}
        if "MAX(end_date)" in self.sql:
            return {"d": "20260630"}
        return None

    def fetchall(self):
        if self.sql == "SHOW TABLES":
            return [{"table": "fundamental_financial_statement"}]
        if "information_schema.tables" in self.sql:
            return [{"t": "fundamental_financial_statement", "r": 904990}]
        return []


def test_financial_freshness_uses_separate_indexable_max_queries(monkeypatch):
    executed: list[str] = []
    cursor = _FinancialCursor(executed)
    monkeypatch.setattr(
        data_board, "get_connection", lambda: _Connection(cursor)
    )
    monkeypatch.setattr(data_board, "_financial_backfill_progress", dict)

    groups = data_board._tables_section("20260903")

    financial = next(
        source
        for sources in groups.values()
        for source in sources
        if source["table"] == "fundamental_financial_statement"
    )
    max_queries = [sql for sql in executed if sql.startswith("SELECT MAX(")]
    assert max_queries == [
        "SELECT MAX(ann_date) AS d FROM fundamental_financial_statement",
        "SELECT MAX(end_date) AS d FROM fundamental_financial_statement",
    ]
    assert financial["date_max"] == "20260831"
    assert financial["announcement_date_max"] == "20260831"
    assert financial["report_period_max"] == "20260630"


class _TaskCursor:
    def __init__(self) -> None:
        self.sql = ""

    def execute(self, sql, _params=None):
        self.sql = sql

    def fetchone(self):
        if "LOWER(status)" in self.sql:
            return {
                "started_at": datetime(2026, 9, 3, 9, 5, tzinfo=timezone.utc),
                "finished_at": datetime(2026, 9, 3, 9, 6, tzinfo=timezone.utc),
                "status": "error",
            }
        if "FROM cron_logs" in self.sql:
            return {
                "started_at": datetime(2026, 9, 4, 9, 5, tzinfo=timezone.utc),
                "finished_at": datetime(2026, 9, 4, 9, 6, tzinfo=timezone.utc),
                "status": "error",
            }
        return None

    def fetchall(self):
        if "FROM cron_tasks" in self.sql:
            return [
                {
                    "id": 63,
                    "source_id": "local_freshness",
                    "label": "财务新鲜度",
                    "cron_expr": "5 9 * * *",
                    "enabled": 1,
                }
            ]
        if "FROM ops_jobs" in self.sql:
            return [
                {
                    "id": 104,
                    "type": "incremental",
                    "scope": "daily_kline",
                    "status": "failed",
                    "created_at": datetime(2026, 9, 4, 15, 10, tzinfo=timezone.utc),
                    "started_at": datetime(2026, 9, 4, 15, 10, tzinfo=timezone.utc),
                    "finished_at": datetime(
                        2026, 9, 4, 15, 10, 3, tzinfo=timezone.utc
                    ),
                    "updated_at": datetime(
                        2026, 9, 4, 15, 10, 3, tzinfo=timezone.utc
                    ),
                }
            ]
        return []


def test_tasks_split_schedule_and_run_status_and_keep_failures(monkeypatch):
    monkeypatch.setattr(
        data_board, "get_connection", lambda: _Connection(_TaskCursor())
    )

    tasks, failed_tasks = data_board._tasks_section()

    assert tasks[0]["schedule_state"] == "enabled"
    assert tasks[0]["last_run_status"] == "failed"
    assert tasks[0]["last_failed_at"] == "20260903090600"
    assert "status" not in tasks[0]
    assert "last_status" not in tasks[0]
    assert {item["task_source"] for item in failed_tasks} == {"cron", "ops_job"}
    assert all(item["failed_at"] for item in failed_tasks)
