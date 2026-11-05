"""Opt-in migrations and real provider fixtures in an explicitly isolated MySQL database."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from core.db_connection import _MySQLCursorWrapper
from open_products import cb_cache, store, tushare_macro_cache, supplementary_cache, supplementary_mappings


def test_cache_migrations_and_provider_samples_on_isolated_mysql(monkeypatch):
    host = os.getenv("COMPAT_TEST_MYSQL_HOST")
    if not host:
        pytest.skip("Set COMPAT_TEST_MYSQL_HOST for isolated database checks")
    database = os.getenv("COMPAT_TEST_MYSQL_DATABASE", "fin_data_open_test")
    if not database.endswith("_test"):
        pytest.fail("Cache migration tests require an isolated database ending in _test")
    import pymysql

    class Connection:
        def __init__(self):
            self.raw = pymysql.connect(
                host=host, port=int(os.getenv("COMPAT_TEST_MYSQL_PORT", "3306")),
                user=os.environ["COMPAT_TEST_MYSQL_USER"],
                password=os.environ["COMPAT_TEST_MYSQL_PASSWORD"], database=database,
                charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor, connect_timeout=3,
            )

        def cursor(self):
            return _MySQLCursorWrapper(self.raw.cursor())

        def execute(self, sql, args=()):
            cursor = self.cursor()
            cursor.execute(sql, args)
            return cursor

        def commit(self):
            self.raw.commit()

        def rollback(self):
            self.raw.rollback()

    connection = Connection()
    try:
        cb_cache.initialize(connection, mysql=True)
        tushare_macro_cache.initialize(connection, mysql=True)
        store.initialize(connection, mysql=True)
        fixtures = Path(__file__).parent / "fixtures"
        cb = json.loads((fixtures / "open-cb-observations-20261105.json").read_text())
        cb_cache.publish(connection, "basic", "110059.SH", None, None, cb["cb_basic"])
        assert cb_cache.read(connection, "basic", ["110059"])["items"][0]["issueSize"] == 50000
        cb_cache.publish(connection, "daily", "110059.SH", "2025-01-02", "2025-01-03", cb["cb_daily"])
        assert cb_cache.read(connection, "daily", ["110059"], "2025-01-02", "2025-01-03")["total"] == 2
        macro = json.loads((fixtures / "open-macro-observations-20261105.json").read_text())
        tushare_macro_cache.publish(connection, "pmi", "202609", "202610", macro["pmi"])
        rows = tushare_macro_cache.read(connection, "pmi", "2026-10-01", "2026-10-31", ["110166523"])
        assert rows[0]["dataValue"] == 49.3
        cursor = connection.cursor()
        cursor.execute("CREATE TABLE IF NOT EXISTS open_cache_date_type_test (`date` DATE NOT NULL)")
        cursor.execute("INSERT INTO open_cache_date_type_test(date) VALUES(%s)", ("2026-11-05",))
        connection.commit()
        cursor.execute("SELECT date FROM open_cache_date_type_test LIMIT 1")
        assert str(cursor.fetchone()["date"]) == "2026-11-05"
        import core.db_config as config
        monkeypatch.setattr(config, "is_mysql", lambda: True)
        supplementary_cache.initialize(connection)
        official = json.loads((fixtures / "supplementary_real_20261105.json").read_text())
        records = [row for row in supplementary_mappings.social_stock(official["sf_month"])
                   if row["data"]["date"] == "2026-09-30"]
        batch = supplementary_cache.publish(
            connection, 190, records, scope_kind="global", scope_key="*", start="2026-09-01",
            end="2026-09-30", source="tushare:sf_month", method="isolated-real-fixture-v1",
            evidence={"fixture": "sf_month"}, units={"totalSocialFinStockBn": "CNY_100_million"},
        )
        result = supplementary_cache.read(connection, 190, {"beginDate": "2026-09-01", "endDate": "2026-09-30"})
        assert result["items"][0]["totalSocialFinStockBn"] == 4681700
        connection.execute("DELETE FROM open_supplementary_fact WHERE batch_id=%s", (batch["batch"],))
        connection.commit()
        with pytest.raises(LookupError):
            supplementary_cache.read(connection, 190, {"beginDate": "2026-09-01", "endDate": "2026-09-30"})
    finally:
        connection.raw.close()
