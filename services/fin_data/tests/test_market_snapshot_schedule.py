"""Market-snapshot builtin cron: coverage, 48h prune gap, token skip, missing mirror."""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest

from cron.exit_codes import EXIT_SKIPPED_CONFIG

ROOT = Path(__file__).resolve().parents[1]
PRODUCTS = {
    19, 25, 26, 27, 28, 89, 94, 101, 102, 105, 106, 107, 110, 111, 113, 116, 118,
    119, 122, 128, 131, 132, 133, 134, 141, 149, 152, 158, 171, 172, 173, 178, 179,
    180, 184,
}


def _gap_seconds(expr):
    minute, hour, dom, month, dow = expr.split()
    assert dom == "*" and month == "*" and dow == "*"
    assert re.fullmatch(r"\d{1,2}", minute) and re.fullmatch(r"\d{1,2}", hour)
    return 24 * 3600


def test_catalog_covers_35_products_and_keeps_existing_tasks():
    from cron import cron_store
    from open_products.market_snapshot_catalog import CATALOG, EMPTY_WEEK_PRODUCTS

    covered = {product for item in CATALOG for product in item["products"]}
    assert covered == PRODUCTS
    assert set(EMPTY_WEEK_PRODUCTS) <= covered
    assert len({item["source_id"] for item in CATALOG}) == len(CATALOG)
    rates = cron_store.SOURCE_COMMANDS["gov_margin_targets_esg"]
    assert rates[-1] == "rates"
    for item in CATALOG:
        command = cron_store.SOURCE_COMMANDS[item["source_id"]]
        task = cron_store.BUILTIN_CRON_TASKS[item["source_id"]]
        assert command[-2:] == ["open_products.market_snapshot_schedule", item["dataset"]]
        assert task["cron_expr"] == item["cron_expr"]
        assert task["enabled"] == 0


def test_daily_gap_is_inside_prune_window_and_off_the_close_peak():
    from open_products.market_snapshot_catalog import CATALOG, PRUNE_SECONDS
    text = (ROOT / "cron" / "fin_data_crontab.txt").read_text(encoding="utf-8")
    jobs = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    for item in CATALOG:
        assert _gap_seconds(item["cron_expr"]) < PRUNE_SECONDS
        assert item["cron_expr"] not in {"50 16 * * 0-4", "10 17 * * 0-4"}
        hour = int(item["cron_expr"].split()[1])
        assert hour not in {16, 17}
        assert not any("market_snapshot_schedule" in line for line in jobs)


def test_indicator_windows_are_longer_than_the_plan_week():
    from open_products.market_snapshot_schedule import JOBS, collection_window
    today = date(2026, 11, 10)
    assert (collection_window(JOBS["a_daily"], today)[1] - collection_window(JOBS["a_daily"], today)[0]).days >= 366
    assert (collection_window(JOBS["industry_daily"], today)[1] - collection_window(JOBS["industry_daily"], today)[0]).days >= 1800
    assert (collection_window(JOBS["index_daily"], today)[1] - collection_window(JOBS["index_daily"], today)[0]).days >= 1600
    assert (collection_window(JOBS["hk_daily"], today)[1] - collection_window(JOBS["hk_daily"], today)[0]).days >= 366
    assert (collection_window(JOBS["hk_metrics"], today)[1] - collection_window(JOBS["hk_metrics"], today)[0]).days >= 220
    market = collection_window(JOBS["market_daily"], today)
    assert (market[1] - market[0]).days == 31
    assert collection_window(JOBS["stock_disclosure"], today)[0].isoformat() == "1900-01-01"


def test_missing_token_skips_without_collecting(monkeypatch, capsys):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    monkeypatch.delenv("FIN_DATA_TUSHARE_TOKEN_FILE", raising=False)
    monkeypatch.delenv("TUSHARE_TOKEN_FILE", raising=False)
    monkeypatch.setattr("clients.tushare_client_pool._read_env_token", lambda: "")

    def boom(*_args, **_kwargs):
        raise AssertionError("collection should not start")

    monkeypatch.setattr("scripts.open_market_runtime.collect_market", boom)
    from open_products.market_snapshot_schedule import main
    assert main(["stock_top"]) == EXIT_SKIPPED_CONFIG
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "skipped_config"
    assert "token" in payload["reason"]


def test_empty_provider_window_is_not_a_failure(monkeypatch, capsys):
    monkeypatch.setattr("open_products.market_snapshot_schedule.token_ready", lambda: True)

    def collect_market(dataset, subject, start, end):
        return {"quality": {"row_count": 0}}

    def universe(kind):
        return {"members": [{"symbol": "000001.SZ"}]}

    monkeypatch.setattr("scripts.open_market_runtime.collect_market", collect_market)
    monkeypatch.setattr("scripts.open_market_runtime.universe", universe)
    from open_products.market_snapshot_schedule import main
    assert main(["stock_top"]) == 0
    assert json.loads(capsys.readouterr().out)["empty"] == 1


def test_missing_mirror_table_still_publishes_snapshot(tmp_path, monkeypatch):
    from core.db_connection import get_connection
    from core import open_market_products as store
    from crawl.crawl_open_market_products import collect

    path = tmp_path / "market.db"

    def connect(db_path=None, **_kwargs):
        return get_connection(db_path=str(path))

    monkeypatch.setattr("core.db_connection.get_connection", connect)
    monkeypatch.setattr(store, "get_connection", connect)
    monkeypatch.setattr("core.db_config.is_mysql", lambda: False)
    conn = connect()
    store.initialize(conn)
    conn.close()

    def fake(api, **_kwargs):
        return [{"ts_code": "000001.SZ", "trade_date": "20260106", "close": 10}]

    snapshot_id = collect(
        "a_daily", "000001.SZ", "2026-01-05", "2026-01-09", call=fake, sync_mirrors=True,
    )
    rows = store.snapshot("a_daily", "000001.SZ", "2026-01-05", "2026-01-09")
    assert snapshot_id
    assert len(rows) == 1
    assert rows[0]["ts_code"] == "000001.SZ"


def test_mysql_seed_inserts_market_tasks_and_keeps_operator_cron(monkeypatch):
    import os
    host = os.getenv("COMPAT_TEST_MYSQL_HOST")
    if not host:
        pytest.skip("Set COMPAT_TEST_MYSQL_HOST for isolated database checks")
    database = os.getenv("COMPAT_TEST_MYSQL_DATABASE", "fin_data_open_test")
    if not database.endswith("_test"):
        pytest.fail("market cron seed requires an isolated database ending in _test")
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
            host=host, port=int(os.getenv("COMPAT_TEST_MYSQL_PORT", "3306")),
            user=os.environ["COMPAT_TEST_MYSQL_USER"],
            password=os.environ["COMPAT_TEST_MYSQL_PASSWORD"],
            database=database, charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor, autocommit=False, connect_timeout=3,
        )
        return db_connection._MySQLConnectionWrapper(raw, _Pool(), (3, 30, 30))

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

    def query(sql, args=()):
        current = connect()
        try:
            return current.execute(sql, args).fetchall()
        finally:
            current.close()

    assert query("SELECT cron_expr FROM cron_tasks WHERE source_id=?", ("gov_margin_targets_esg",))[0]["cron_expr"] == "35 19 * * 0-4"
    sample = "mkt_market_daily"
    task_id = query("SELECT id FROM cron_tasks WHERE source_id=?", (sample,))[0]["id"]
    cron_store.update_task(task_id, cron_expr="15 1 * * *")
    spec = dict(cron_store.BUILTIN_CRON_TASKS[sample], cron_expr="45 1 * * *")
    monkeypatch.setitem(cron_store.BUILTIN_CRON_TASKS, sample, spec)
    again = cron_store.seed_builtin_cron_tasks()
    assert again["inserted"] == 0
    assert again["kept_operator_edit"] >= 1
    assert query("SELECT cron_expr FROM cron_tasks WHERE id=?", (task_id,))[0]["cron_expr"] == "15 1 * * *"
