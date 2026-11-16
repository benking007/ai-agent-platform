"""scripts/apply_task_decisions.py: dry-run by default, D4 order enforced, migrated rows guarded."""
from __future__ import annotations

import json
import os
from datetime import datetime

import pytest

from cron import cron_store
from jobs.sync_definitions import _SQLITE_OPS_DDL
from scripts import apply_task_decisions as decisions

NOW = datetime(2026, 11, 10, 12, tzinfo=cron_store.BEIJING_TZ)


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv(cron_store.CRON_LOCK_DIR_ENV, str(tmp_path / "locks"))
    monkeypatch.setenv(decisions.RECORD_DIR_ENV, str(tmp_path / "records"))
    path = str(tmp_path / "ops.db")
    cron_store.init_cron_tables(path)
    conn = cron_store.get_connection(path)
    conn.executescript(_SQLITE_OPS_DDL)
    rows = [
        ("rt_a_stock_feed", "*/2 9-11,13-15 * * 0-4", 1),
        ("rt_cls_concept_feed", "*/3 9-11,13-15 * * 0-4", 1),
        ("supp_esg_093", "0 17 * * 0-4", 1),
        ("a_stock_basic", "10 16 * * 0-4", 1),
        ("hsgt_daily", "20 8 * * 0-4", 0),
        ("tushare_announcements_daily", "30 17 * * *", 1),
        ("ths_flash", "3,13 * * * *", 1),
        ("xtick_news", "8 9-15 * * 0-4", 0),
        ("reversal_pick_v2", "0 21 * * 1-5", 1),
        ("paper_trade_daily_sell", "40 15 * * 0-4", 1),
        ("mystery_job", "0 1 * * *", 1),
    ]
    for source_id, expr, enabled in rows:
        conn.execute(
            "INSERT INTO cron_tasks (source_id, label, cron_expr, enabled, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (source_id, source_id, expr, enabled, "t", "t"),
        )
    for key, version, state, enabled in [
        ("event_a_stock_basic", 1, "registered", 0),
        ("event_hsgt", 2, "registered", 0),
        ("a_eod_bundle", 1, "active", 0),
        ("event_us_basic", 1, "active", 1),
    ]:
        conn.execute(
            "INSERT INTO ops_sync_definitions (definition_key, version, dataset, market, handler, concurrency_key,"
            " source_policy, watermark_spec, retry_policy, rate_limit, sla, params, activation_state, enabled)"
            " VALUES (?,?,'d','m','h','k','{}','{}','{}','{}','{}','{}',?,?)",
            (key, version, state, enabled),
        )
    conn.commit()
    conn.close()
    return path


def _state(path):
    conn = cron_store.get_connection(path)
    try:
        tasks = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT source_id, enabled, id FROM cron_tasks").fetchall()}
        defs = {r[0]: (r[1], r[2]) for r in conn.execute(
            "SELECT definition_key, activation_state, enabled FROM ops_sync_definitions").fetchall()}
        return tasks, defs
    finally:
        conn.close()


def _plan(path):
    conn = cron_store.get_connection(path)
    try:
        return decisions.build_plan(conn, now=NOW)
    finally:
        conn.close()


def test_default_run_prints_the_plan_and_writes_nothing(db, capsys):
    before = _state(db)
    assert decisions.main(["--db-path", db]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert _state(db) == before
    assert {t["source_id"] for t in plan["disable"]["cron_tasks"]} == {
        "rt_a_stock_feed", "rt_cls_concept_feed", "supp_esg_093", "a_stock_basic", "tushare_announcements_daily",
    }
    assert [d["definition_key"] for d in plan["disable"]["retire_definitions"]] == ["a_eod_bundle"]
    assert [t["source_id"] for t in plan["unknown_source_rows"]] == ["mystery_job"]


def test_definition_is_not_activated_while_its_builtin_is_enabled(db):
    blockers = {d["definition_key"]: d["blocker"] for d in _plan(db)["activate"]}
    assert "still enabled" in blockers["event_a_stock_basic"]
    assert blockers["event_hsgt"] is None
    assert "event_us_basic" not in blockers


def test_disable_then_activate_follows_the_d4_order(db):
    assert decisions.main(["--db-path", db, "--apply", "--phase", "disable"]) == 0
    tasks, defs = _state(db)
    assert tasks["a_stock_basic"][0] == 0 and tasks["rt_a_stock_feed"][0] == 0
    assert tasks["rt_cls_concept_feed"][0] == 0
    assert tasks["ths_flash"][0] == 1
    assert defs["a_eod_bundle"] == ("registered", 0)
    assert decisions.main(["--db-path", db, "--apply", "--phase", "activate"]) == 0
    _, defs = _state(db)
    assert defs["event_a_stock_basic"] == ("active", 1)
    assert defs["event_hsgt"] == ("active", 1)


def test_activation_waits_for_a_running_builtin(db):
    decisions.main(["--db-path", db, "--apply", "--phase", "disable"])
    fd = cron_store._acquire_source_lock("hsgt_daily")
    try:
        assert decisions.main(["--db-path", db, "--apply", "--phase", "activate"]) == 3
    finally:
        os.close(fd)
    _, defs = _state(db)
    assert defs["event_hsgt"] == ("registered", 0)
    assert defs["event_a_stock_basic"] == ("active", 1)


def test_cleanup_deletes_removed_rows_and_migrated_rows_only_when_installed(db):
    assert decisions.main(["--db-path", db, "--apply", "--phase", "cleanup"]) == 0
    tasks, _ = _state(db)
    assert "xtick_news" not in tasks and "reversal_pick_v2" in tasks
    assert decisions.main(["--db-path", db, "--apply", "--phase", "cleanup", "--include-migrated"]) == 3
    tasks, _ = _state(db)
    assert "reversal_pick_v2" not in tasks
    # paper_trade lines ship commented out, so an enabled production row is kept.
    assert "paper_trade_daily_sell" in tasks


def test_migrated_plan_converts_the_weekday_field():
    assert decisions.aps_to_vixie("0 21 * * 0-4") == "0 21 * * 1-5"
    assert decisions.aps_to_vixie("0 21 * * 1-5") == "0 21 * * 2-6"
    assert decisions.aps_to_vixie("0 9 * * 0") == "0 9 * * 1"
    assert decisions.aps_to_vixie("0 9 * * 6") == "0 9 * * 7"
    assert decisions.aps_to_vixie("*/5 * * * *") == "*/5 * * * *"
    schedule = decisions.strategy_crontab_schedule()
    assert schedule["reversal_pick_v2"] == "0 21 * * 1-5"
    assert "paper_trade_daily_sell" not in schedule


def test_rollback_restores_the_recorded_prior_values(db, capsys):
    before = _state(db)
    assert decisions.main(["--db-path", db, "--apply", "--phase", "disable"]) == 0
    disable_record = json.loads(capsys.readouterr().out)["record"]
    assert decisions.main(["--db-path", db, "--apply", "--phase", "activate"]) == 0
    activate_record = json.loads(capsys.readouterr().out)["record"]
    tasks, defs = _state(db)
    assert tasks["a_stock_basic"][0] == 0 and defs["event_a_stock_basic"] == ("active", 1)

    assert decisions.main(["--db-path", db, "--apply", "--phase", "rollback", "--record", activate_record]) == 0
    assert decisions.main(["--db-path", db, "--apply", "--phase", "rollback", "--record", disable_record]) == 0
    assert _state(db) == before


def test_rollback_needs_a_record(db):
    with pytest.raises(SystemExit):
        decisions.main(["--db-path", db, "--apply", "--phase", "rollback"])
