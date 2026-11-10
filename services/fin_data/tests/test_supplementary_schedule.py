"""Supplementary builtin cron: catalog, TTL gaps, token skip, and MySQL seed."""
from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

import pytest

from cron.exit_codes import EXIT_SKIPPED_CONFIG

ROOT = Path(__file__).resolve().parents[1]
MISSING = {
    93, 104, 174, 175, 185, 190, 191, 192, 193, 194, 195, 196, 197, 198, 199,
    200, 201, 205, 209, 210, 211, 212, 213, 214, 215, 216, 218, 219, 220, 221,
    276, 277, 281, 286, 287, 289, 291, 299,
}
TOKEN_PRODUCTS = {190, 191, 196, 200, 210, 221, 277, 281, 286, 287, 291, 299}


def _max_gap_seconds(expr: str) -> int:
    """Largest gap for the cron shapes this catalog uses. APScheduler: 0=Monday."""
    minute, hour, dom, month, dow = expr.split()
    if dom != "*" or month != "*" or not re.fullmatch(r"\d{1,2}", minute):
        raise AssertionError(expr)
    if dow == "*" and re.fullmatch(r"\d{1,2},\d{1,2}", hour):
        first, second = (int(part) for part in hour.split(","))
        forward = (second - first) % 24
        backward = (first + 24 - second) % 24
        if not forward or not backward:
            raise AssertionError(expr)
        return max(forward, backward) * 3600
    if dow == "*" and re.fullmatch(r"\d{1,2}", hour):
        return 24 * 3600
    if dow == "0-4" and re.fullmatch(r"\d{1,2}", hour):
        return 72 * 3600
    if dow == "0,3" and re.fullmatch(r"\d{1,2}", hour):
        return 4 * 24 * 3600
    raise AssertionError(expr)


def test_catalog_covers_the_38_missing_products_and_keeps_rates_task():
    from cron import cron_store
    from open_products.supplementary_catalog import CATALOG

    products = [product for item in CATALOG for product in item["products"]]
    assert set(products) == MISSING
    assert len(products) == len(MISSING) == 38
    assert len({item["source_id"] for item in CATALOG}) == 38
    assert len({item["job"] for item in CATALOG}) == 38
    assert len({item["cron_expr"] for item in CATALOG}) == 38
    rates = cron_store.SOURCE_COMMANDS["gov_margin_targets_esg"]
    assert rates[-3:] == ["-m", "open_products.hk_margin_worker", "rates"]
    assert cron_store.BUILTIN_CRON_TASKS["gov_margin_targets_esg"]["cron_expr"] == "35 19 * * 0-4"
    for item in CATALOG:
        command = cron_store.SOURCE_COMMANDS[item["source_id"]]
        task = cron_store.BUILTIN_CRON_TASKS[item["source_id"]]
        assert command[-2:] == ["open_products.supplementary_schedule", item["job"]]
        assert task["cron_expr"] == item["cron_expr"]
        assert task["label"] == item["label"]
        assert task["enabled"] == 0
        assert task["source_id"] == item["source_id"]


def test_cron_gap_is_shorter_than_batch_ttl_and_not_in_crontab():
    from cron import cron_store
    from open_products.supplementary_catalog import CATALOG, TASK_TIMEOUT_SECONDS
    from open_products.supplementary_schedule import SWEEP_BUDGET_SECONDS

    assert SWEEP_BUDGET_SECONDS < TASK_TIMEOUT_SECONDS < 6 * 3600
    for item in CATALOG:
        assert cron_store._TASK_TIMEOUTS[item["source_id"]] == TASK_TIMEOUT_SECONDS

    for item in CATALOG:
        gap = _max_gap_seconds(item["cron_expr"])
        assert gap < item["ttl_seconds"], item["source_id"]
        if item["ttl_seconds"] == 86400:
            assert gap <= 12 * 3600
    text = (ROOT / "cron" / "fin_data_crontab.txt").read_text(encoding="utf-8")
    jobs = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    assert not any("supplementary_schedule" in line for line in jobs)
    token_products = {product for item in CATALOG if item["needs_token"] for product in item["products"]}
    assert token_products == TOKEN_PRODUCTS


def test_missing_token_skips_without_opening_the_database(monkeypatch, capsys):
    monkeypatch.delenv("FIN_DATA_TUSHARE_TOKEN_FILE", raising=False)

    def boom(*_args, **_kwargs):
        raise AssertionError("database should stay closed")

    monkeypatch.setattr("core.db_connection.get_connection", boom)
    from open_products.supplementary_schedule import main

    assert main(["sf-stock"]) == EXIT_SKIPPED_CONFIG
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "skipped_config"
    assert payload["reason"] == "FIN_DATA_TUSHARE_TOKEN_FILE is not set"


def test_unusable_token_file_skips(monkeypatch, tmp_path, capsys):
    from open_products.supplementary_schedule import main

    missing = tmp_path / "absent"
    monkeypatch.setenv("FIN_DATA_TUSHARE_TOKEN_FILE", str(missing))
    assert main(["repo"]) == EXIT_SKIPPED_CONFIG
    assert json.loads(capsys.readouterr().out)["reason"].endswith("does not exist")

    empty = tmp_path / "empty"
    empty.write_text("  \n", encoding="utf-8")
    monkeypatch.setenv("FIN_DATA_TUSHARE_TOKEN_FILE", str(empty))
    assert main(["dr"]) == EXIT_SKIPPED_CONFIG
    assert json.loads(capsys.readouterr().out)["reason"].endswith("is empty")

    garbage = tmp_path / "garbage"
    garbage.write_text("not a token", encoding="utf-8")
    monkeypatch.setenv("FIN_DATA_TUSHARE_TOKEN_FILE", str(garbage))
    assert main(["industry"]) == EXIT_SKIPPED_CONFIG
    assert "exactly one token" in json.loads(capsys.readouterr().out)["reason"]


def test_failure_redacts_the_token(monkeypatch, tmp_path, capsys):
    token = "a" * 56
    path = tmp_path / "token"
    path.write_text(token + "\n", encoding="utf-8")
    monkeypatch.setenv("FIN_DATA_TUSHARE_TOKEN_FILE", str(path))

    def boom(_job, got, **_kwargs):
        raise RuntimeError("upstream rejected " + got)

    monkeypatch.setattr("open_products.supplementary_schedule.execute", boom)
    from open_products.supplementary_schedule import main

    assert main(["spot-fx"]) == 1
    captured = capsys.readouterr().out
    assert token not in captured
    assert "[redacted]" in captured


def test_refresh_keeps_expiring_batches_ahead_of_missing_scopes():
    from open_products.supplementary_schedule import refresh_order

    ordered = refresh_order([
        {"code": "c", "valid_until": None},
        {"code": "a", "valid_until": 30},
        {"code": "b", "valid_until": 10},
    ])
    assert [item["code"] for item in ordered] == ["b", "a", "c"]


def test_completed_session_days_skip_the_open_day_and_weekends():
    from open_products.supplementary_schedule import _session_days

    # 2026-11-09 is a Monday. The open Monday is excluded; Sunday is skipped.
    assert _session_days(date(2026, 11, 9), count=2) == ["2026-11-06", "2026-11-05"]


def test_cfets_window_may_contain_the_snapshot_but_not_replace_it():
    from open_products.supplementary_collectors import cfets_snapshot_day

    assert cfets_snapshot_day({}, "2026-11-07") == "2026-11-07"
    assert cfets_snapshot_day(
        {"beginDate": "2026-11-02", "endDate": "2026-11-07"}, "2026-11-07"
    ) == "2026-11-07"
    with pytest.raises(ValueError, match="invented history"):
        cfets_snapshot_day({"beginDate": "2026-11-02", "endDate": "2026-11-06"}, "2026-11-07")


def test_cfets_range_returns_the_snapshot_day_inside_it(tmp_path):
    from core.db_connection import get_connection
    from open_products import supplementary_cache as cache

    conn = get_connection(db_path=str(tmp_path / "cfets.db"))
    cache.initialize(conn)
    cache.publish(
        conn, 193,
        [{"key": "USD:2026-11-07", "data": {
            "currencyCode": "USD", "date": "2026-11-07", "exchangeRate": 7.1, "source": "CFETS",
        }}],
        scope_kind="global", scope_key="*", start="2026-11-07", end="2026-11-07",
        source="CFETS", method="test-cfets", evidence={"day": "2026-11-07"},
        units={"exchangeRate": "CNY"},
    )
    inside = cache.read(conn, 193, {
        "currencyCode": ["USD"], "beginDate": "2026-11-02", "endDate": "2026-11-07",
    })
    assert inside["total"] == 1
    assert inside["items"][0]["exchangeRate"] == 7.1
    with pytest.raises(LookupError, match="Unverified product window"):
        cache.read(conn, 193, {
            "currencyCode": ["USD"], "beginDate": "2026-11-02", "endDate": "2026-11-06",
        })
    conn.close()


def test_mysql_seed_inserts_new_tasks_and_keeps_operator_cron(monkeypatch):
    host = os.getenv("COMPAT_TEST_MYSQL_HOST")
    if not host:
        pytest.skip("Set COMPAT_TEST_MYSQL_HOST for isolated database checks")
    database = os.getenv("COMPAT_TEST_MYSQL_DATABASE", "fin_data_open_test")
    if not database.endswith("_test"):
        pytest.fail("supplementary cron seed requires an isolated database ending in _test")
    import pymysql

    import core.db_connection as db_connection
    from cron import cron_store

    class _Pool:
        def return_connection(self, raw, _profile):
            try:
                raw.rollback()
            finally:
                raw.close()

    def connect(db_path=None, **_kwargs):
        assert db_path is None
        raw = pymysql.connect(
            host=host,
            port=int(os.getenv("COMPAT_TEST_MYSQL_PORT", "3306")),
            user=os.environ["COMPAT_TEST_MYSQL_USER"],
            password=os.environ["COMPAT_TEST_MYSQL_PASSWORD"],
            database=database,
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=False,
            connect_timeout=3,
        )
        return db_connection._MySQLConnectionWrapper(raw, _Pool(), (3, 30, 30))

    def query(sql, args=()):
        conn = connect()
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    conn = connect()
    try:
        conn.execute("DROP TABLE IF EXISTS cron_logs")
        conn.execute("DROP TABLE IF EXISTS cron_tasks")
        conn.commit()
    finally:
        conn.close()
    db_connection._SCHEMA_EXECUTED.clear()
    cron_store._MIGRATED.clear()
    monkeypatch.setattr(db_connection, "is_mysql", lambda: True)
    monkeypatch.setattr(cron_store, "get_connection", connect)

    cron_store.init_cron_tables()
    stats = cron_store.seed_builtin_cron_tasks()
    assert stats["inserted"] == len(cron_store.BUILTIN_CRON_TASKS)
    stored = {
        row["source_id"]: row
        for row in query("SELECT source_id, label, cron_expr, builtin_key FROM cron_tasks")
    }
    assert stored["gov_margin_targets_esg"]["cron_expr"] == "35 19 * * 0-4"
    from open_products.supplementary_catalog import CATALOG
    sample = CATALOG[0]
    assert stored[sample["source_id"]]["cron_expr"] == sample["cron_expr"]
    assert stored[sample["source_id"]]["builtin_key"] == sample["source_id"]

    task_id = query(
        "SELECT id FROM cron_tasks WHERE source_id = ?", (sample["source_id"],)
    )[0]["id"]
    cron_store.update_task(task_id, cron_expr="15 1 * * *")
    spec = dict(cron_store.BUILTIN_CRON_TASKS[sample["source_id"]], cron_expr="45 1 * * *")
    monkeypatch.setitem(cron_store.BUILTIN_CRON_TASKS, sample["source_id"], spec)
    again = cron_store.seed_builtin_cron_tasks()
    assert again["kept_operator_edit"] >= 1
    assert again["inserted"] == 0
    kept = query("SELECT cron_expr FROM cron_tasks WHERE id = ?", (task_id,))[0]["cron_expr"]
    assert kept == "15 1 * * *"
