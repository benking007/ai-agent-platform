"""因子日更：交易日判断，以及写入 ops_jobs / ops_sync_runs。"""

from __future__ import annotations

import json

from factors.run_record import (
    _connect,
    _ensure_sqlite,
    finish_factor_run,
    is_a_share_trading_day,
    main,
    start_factor_run,
)
from factors.window_pipeline import WarmWindowError


def _insert_calendar(db_path: str, day: str, is_trade_day: int) -> None:
    _ensure_sqlite(db_path)
    conn = _connect(db_path)
    try:
        conn.execute(
            "INSERT INTO core_trade_calendar (market, trade_date, is_trade_day) "
            "VALUES (%s, %s, %s)",
            ("SH", day, is_trade_day),
        )
        conn.commit()
    finally:
        conn.close()


def _sync_row(db_path: str, run_id: int) -> dict:
    conn = _connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM ops_sync_runs WHERE id = %s", (run_id,))
        row = cur.fetchone()
        assert row is not None
        return {key: row[key] for key in row.keys()}
    finally:
        conn.close()


def _job_row(db_path: str, job_id: int) -> dict:
    conn = _connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM ops_jobs WHERE id = %s", (job_id,))
        row = cur.fetchone()
        assert row is not None
        return {key: row[key] for key in row.keys()}
    finally:
        conn.close()


def test_closed_calendar_guard_exits_10_and_records_skipped(tmp_path, monkeypatch, capsys):
    db_path = str(tmp_path / "runs.db")
    monkeypatch.setenv("FIN_DATA_FACTOR_RUN_DB", db_path)
    _insert_calendar(db_path, "2026-10-01", 0)

    code = main(["guard", "--job", "gold_factors", "--date", "20261001"])
    captured = capsys.readouterr()
    assert code == 10
    assert "skipped" in captured.err
    assert captured.out == ""

    conn = _connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, status, job_id, summary FROM ops_sync_runs")
        row = cur.fetchone()
    finally:
        conn.close()
    assert row["status"] == "skipped"
    summary = json.loads(row["summary"])
    assert summary["trade_date"] == "20261001"
    assert summary["row_count"] == 0
    job = _job_row(db_path, int(row["job_id"]))
    assert job["status"] == "done"
    assert job["type"] == "factor"
    assert job["scope"] == "gold_factors"


def test_trading_day_finish_marks_job_done(tmp_path, monkeypatch, capsys):
    db_path = str(tmp_path / "runs.db")
    monkeypatch.setenv("FIN_DATA_FACTOR_RUN_DB", db_path)
    _insert_calendar(db_path, "2026-10-09", 1)

    code = main(["guard", "--job", "window_factors", "--date", "20261009"])
    assert code == 0
    run_id = int(capsys.readouterr().out.strip())
    finish_code = main(
        [
            "finish",
            "--run-id",
            str(run_id),
            "--status",
            "success",
            "--row-count",
            "5123",
            "--coverage",
            "0.97",
        ]
    )
    assert finish_code == 0
    sync = _sync_row(db_path, run_id)
    assert sync["status"] == "success"
    assert sync["definition_key"] == "factor.window_daily"
    assert sync["gap_count"] == 0
    summary = json.loads(sync["summary"])
    assert summary["row_count"] == 5123
    assert summary["coverage"] == 0.97
    job = _job_row(db_path, int(sync["job_id"]))
    assert job["status"] == "done"
    assert job["status"] != "pending"


def test_unknown_calendar_does_not_count_as_holiday(tmp_path, monkeypatch, capsys):
    db_path = str(tmp_path / "runs.db")
    monkeypatch.setenv("FIN_DATA_FACTOR_RUN_DB", db_path)
    monkeypatch.setattr("factors.run_record._lazy_trade_cal", lambda *_a, **_k: None)

    code = main(["guard", "--job", "gold_factors", "--date", "20261009"])
    assert code == 0
    assert capsys.readouterr().out.strip().isdigit()


def test_trade_cal_fallback_distinguishes_closed_and_unknown(tmp_path):
    db_path = str(tmp_path / "empty.db")
    _ensure_sqlite(db_path)

    def closed(api_name, **_kwargs):
        assert api_name == "trade_cal"
        return [{"cal_date": "20261001", "is_open": 0}]

    def empty(*_args, **_kwargs):
        return []

    assert is_a_share_trading_day("20261001", call_fn=closed, db_path=db_path) is False
    assert is_a_share_trading_day("20261001", call_fn=empty, db_path=db_path) is None
    assert is_a_share_trading_day("2026", call_fn=closed, db_path=db_path) is None


def test_failed_finish_keeps_error_and_does_not_leave_pending(tmp_path):
    db_path = str(tmp_path / "runs.db")
    run_id = start_factor_run("window_factors", "20261009", db_path=db_path)
    assert run_id is not None
    finish_factor_run(run_id, "failed", error="bars_incomplete", db_path=db_path)
    sync = _sync_row(db_path, run_id)
    assert sync["status"] == "failed"
    assert sync["error_message"] == "bars_incomplete"
    assert sync["gap_count"] == 1
    job = _job_row(db_path, int(sync["job_id"]))
    assert job["status"] == "failed"


def test_window_cli_holiday_exits_zero_without_warming(tmp_path, monkeypatch, capsys):
    db_path = str(tmp_path / "runs.db")
    monkeypatch.setenv("FIN_DATA_FACTOR_RUN_DB", db_path)
    _insert_calendar(db_path, "2026-10-01", 0)
    import scripts.warm_window_factors as warm_mod

    monkeypatch.setattr(
        warm_mod,
        "warm_window_factors",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("休市日不应预热")),
    )
    code = warm_mod.main(["--date", "20261001", "--lookback", "2"])
    captured = capsys.readouterr()
    assert code == 0
    body = json.loads(captured.out)
    assert body["status"] == "skipped"
    assert body["reason"] == "not_a_trading_day"
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT status FROM ops_sync_runs").fetchone()
    finally:
        conn.close()
    assert row["status"] == "skipped"


def test_window_cli_trade_cal_closed_exits_zero(tmp_path, monkeypatch, capsys):
    db_path = str(tmp_path / "runs.db")
    monkeypatch.setenv("FIN_DATA_FACTOR_RUN_DB", db_path)
    import scripts.warm_window_factors as warm_mod

    monkeypatch.setattr(warm_mod, "is_a_share_trading_day", lambda *_a, **_k: None)
    monkeypatch.setattr(warm_mod, "load_listed_a_share_codes", lambda **_kwargs: None)

    def closed(**_kwargs):
        raise WarmWindowError(
            "not_a_trading_day",
            "20261001 不是开市日，无法预热窗口因子",
            {"date": "20261001"},
        )

    monkeypatch.setattr(warm_mod, "warm_window_factors", closed)
    code = warm_mod.main(["--date", "20261001", "--lookback", "2"])
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["reason"] == "not_a_trading_day"
    assert captured.err == ""
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT status, error_message FROM ops_sync_runs"
        ).fetchone()
    finally:
        conn.close()
    assert row["status"] == "skipped"


def test_window_cli_success_records_coverage(tmp_path, monkeypatch, capsys):
    db_path = str(tmp_path / "runs.db")
    monkeypatch.setenv("FIN_DATA_FACTOR_RUN_DB", db_path)
    import scripts.warm_window_factors as warm_mod

    monkeypatch.setattr(warm_mod, "is_a_share_trading_day", lambda *_a, **_k: True)
    monkeypatch.setattr(warm_mod, "load_listed_a_share_codes", lambda **_kwargs: None)
    monkeypatch.setattr(
        warm_mod,
        "warm_window_factors",
        lambda **_kwargs: {
            "ok": True,
            "row_count": 4800,
            "coverage": 0.91,
            "missing_count": 2,
            "trade_date": "20261009",
        },
    )
    code = warm_mod.main(["--date", "20261009", "--lookback", "2"])
    assert code == 0
    assert json.loads(capsys.readouterr().out)["coverage"] == 0.91
    conn = _connect(db_path)
    try:
        sync = conn.execute(
            "SELECT status, gap_count, summary, job_id FROM ops_sync_runs"
        ).fetchone()
        job = conn.execute(
            "SELECT status FROM ops_jobs WHERE id = %s", (sync["job_id"],)
        ).fetchone()
    finally:
        conn.close()
    assert sync["status"] == "success"
    assert sync["gap_count"] == 2
    summary = json.loads(sync["summary"])
    assert summary["row_count"] == 4800
    assert summary["coverage"] == 0.91
    assert job["status"] == "done"


def test_legacy_trade_cal_table_is_used_when_core_calendar_has_no_row(tmp_path):
    db_path = str(tmp_path / "legacy.db")
    _ensure_sqlite(db_path)
    conn = _connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE tushare_trade_cal (cal_date TEXT, is_open INTEGER)"
        )
        conn.execute(
            "INSERT INTO tushare_trade_cal (cal_date, is_open) VALUES (%s, %s)",
            ("20261001", 0),
        )
        conn.commit()
    finally:
        conn.close()
    assert is_a_share_trading_day("20261001", db_path=db_path) is False
