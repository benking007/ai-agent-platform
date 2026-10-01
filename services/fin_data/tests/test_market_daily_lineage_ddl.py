"""仓库 DDL 与 canonical sink 列清单对齐。不连库。"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINEAGE = (
    "source",
    "fetched_at",
    "ingest_run_id",
    "raw_hash",
    "quality_status",
)
BASIC_EXTRA = (
    "close",
    "ps_ttm",
    "dv_ttm",
    "total_share",
    "float_share",
    "free_share",
    "turnover_rate_f",
)
TABLES = ("market_daily_kline", "market_daily_basic", "market_adj_factor")


def _create_body(sql: str, table: str) -> str:
    match = re.search(
        rf"CREATE TABLE IF NOT EXISTS `{table}` \((.*?)\) ENGINE",
        sql,
        re.S,
    )
    assert match, table
    return match.group(1)


def _column_names(body: str) -> set[str]:
    return set(re.findall(r"^\s*`([a-z0-9_]+)`", body, re.M))


def test_phase1_copies_share_market_daily_columns():
    migration = (ROOT / "migrations" / "phase1_schema.sql").read_text()
    script = (ROOT / "scripts" / "phase1_schema.sql").read_text()
    for table in TABLES:
        assert _column_names(_create_body(migration, table)) == _column_names(
            _create_body(script, table)
        )


def test_phase1_has_lineage_and_basic_business_columns():
    sql = (ROOT / "migrations" / "phase1_schema.sql").read_text()
    for table in TABLES:
        names = _column_names(_create_body(sql, table))
        assert set(LINEAGE) <= names
    basic = _column_names(_create_body(sql, "market_daily_basic"))
    assert set(BASIC_EXTRA) <= basic


def test_additive_migration_covers_the_same_columns():
    sql = (ROOT / "migrations" / "20261001_market_daily_lineage.sql").read_text()
    for table in TABLES:
        for column in LINEAGE:
            assert f"TABLE_NAME = '{table}' AND COLUMN_NAME = '{column}'" in sql
    for column in BASIC_EXTRA:
        assert (
            "TABLE_NAME = 'market_daily_basic' AND COLUMN_NAME = "
            f"'{column}'"
        ) in sql
    assert "DROP COLUMN" not in sql.upper()
    assert "DELETE FROM" not in sql.upper()
