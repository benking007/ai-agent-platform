"""Cleanup entrypoints: no upstream requests and no production database writes."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sqlite3

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_cli():
    spec = importlib.util.spec_from_file_location("kaipanla_cleanup_cli_test", ROOT / "scripts/cleanup_kaipanla.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("argv,apply,batch_size,max_batches", [
    ([], False, 500, 200),
    (["--apply", "--batch-size", "23", "--max-batches", "4"], True, 23, 4),
])
def test_cli_defaults_to_preview_and_passes_only_bounded_cleanup_options(monkeypatch, capsys, argv, apply, batch_size, max_batches):
    cli = load_cli()
    store, calls = object(), []
    monkeypatch.setattr(cli, "Store", lambda: store)

    def fake_cleanup(actual_store, **kwargs):
        calls.append((actual_store, kwargs))
        return {"status": "healthy", "apply": kwargs["apply"], "retention_days": kwargs["retention_days"],
                "deleted_rows": 3 if kwargs["apply"] else 0, "tables": [], "space": {"reusable": True}}

    monkeypatch.setattr(cli, "run_cleanup", fake_cleanup)
    assert cli.main(argv) == 0
    assert calls == [(store, {"apply": apply, "retention_days": 7, "batch_size": batch_size, "max_batches": max_batches})]
    assert json.loads(capsys.readouterr().out)["apply"] is apply


@pytest.mark.parametrize("report,exit_code", [
    ({"status": "healthy"}, 0),
    ({"status": "busy"}, 0),
    ({"status": "skipped"}, 0),
    ({"status": "partial", "has_more": True, "errors": []}, 0),
    ({"status": "partial", "has_more": True, "errors": [{"table": "kaipanla_evidence", "reason_code": "invalid_references"}]}, 1),
    ({"status": "failed", "errors": ["store_unavailable"]}, 1),
    ({"status": "unexpected"}, 1),
])
def test_cli_exit_code_distinguishes_budget_from_real_cleanup_errors(monkeypatch, capsys, report, exit_code):
    cli = load_cli()
    monkeypatch.setattr(cli, "Store", lambda: object())
    monkeypatch.setattr(cli, "run_cleanup", lambda *_args, **_kwargs: report)
    assert cli.main([]) == exit_code
    assert json.loads(capsys.readouterr().out) == report


@pytest.mark.parametrize("flag,value", [("--batch-size", "0"), ("--max-batches", "-1"), ("--batch-size", "x")])
def test_cli_invalid_arguments_do_not_open_store(monkeypatch, flag, value):
    cli = load_cli()
    monkeypatch.setattr(cli, "Store", lambda: pytest.fail("Invalid arguments must not construct Store"))
    with pytest.raises(SystemExit) as exc:
        cli.main([flag, value])
    assert exc.value.code == 2


@pytest.mark.parametrize("exception,exit_code,reason", [(ValueError("invalid cap"), 2, "invalid_cleanup_parameters"),
                                                       (RuntimeError("private connection details"), 1, "cleanup_failed")])
def test_cli_errors_are_json_and_do_not_expose_private_exception_details(monkeypatch, capsys, exception, exit_code, reason):
    cli = load_cli()
    monkeypatch.setattr(cli, "Store", lambda: object())

    def fail(*_args, **_kwargs):
        raise exception

    monkeypatch.setattr(cli, "run_cleanup", fail)
    assert cli.main([]) == exit_code
    output = capsys.readouterr().out
    assert json.loads(output)["reason_code"] == reason and str(exception) not in output


def test_cleanup_cron_is_daily_enabled_and_uses_apply_with_existing_python():
    from cron import cron_store
    cfg = cron_store.BUILTIN_CRON_TASKS["kaipanla_cleanup"]
    assert cfg["cron_expr"] == "20 3 * * *" and cfg["enabled"] == 1 and cfg["preserve_enabled"] is True
    assert cron_store.SOURCE_COMMANDS["kaipanla_cleanup"] == [cron_store._PYTHON, "scripts/cleanup_kaipanla.py", "--apply"]
    assert (ROOT / cron_store.SOURCE_COMMANDS["kaipanla_cleanup"][1]).is_file()


def test_cleanup_cron_initialization_preserves_operator_disable_and_schedule(tmp_path):
    from cron import cron_store
    conn = sqlite3.connect(tmp_path / "cron-retention.sqlite")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(cron_store.CRON_SCHEMA)
        cron_store._ensure_builtin_cron_tasks(conn)
        row = conn.execute("SELECT enabled,cron_expr FROM cron_tasks WHERE source_id='kaipanla_cleanup'").fetchone()
        assert row["enabled"] == 1 and row["cron_expr"] == "20 3 * * *"
        conn.execute("UPDATE cron_tasks SET enabled=0,cron_expr='7 4 * * *' WHERE source_id='kaipanla_cleanup'")
        cron_store._ensure_builtin_cron_tasks(conn)
        row = conn.execute("SELECT enabled,cron_expr FROM cron_tasks WHERE source_id='kaipanla_cleanup'").fetchone()
        assert row["enabled"] == 0 and row["cron_expr"] == "7 4 * * *"
        assert conn.execute("SELECT COUNT(*) FROM cron_tasks WHERE source_id='kaipanla_cleanup'").fetchone()[0] == 1
    finally:
        conn.close()
