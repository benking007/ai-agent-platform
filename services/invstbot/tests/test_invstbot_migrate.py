import sqlite3

import pytest

from invstbot_api.migrate import apply_migrations,check_schema,expected_columns,migration_bundle


def test_check_is_readonly_and_apply_is_idempotent_with_explicit_ledger():
    conn=sqlite3.connect(":memory:");conn.row_factory=sqlite3.Row
    with pytest.raises(sqlite3.OperationalError):check_schema(conn)
    assert conn.execute("SELECT name FROM sqlite_master").fetchall()==[]
    assert len(apply_migrations(conn))==5
    check_schema(conn)
    assert len(apply_migrations(conn))==5
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]==5
    assert len(expected_columns())==19


def test_check_fails_closed_for_incomplete_migration():
    conn=sqlite3.connect(":memory:")
    for _,sql in migration_bundle():conn.executescript(sql)
    conn.execute("ALTER TABLE invstbot_harness_binding DROP COLUMN limits_ref")
    with pytest.raises(sqlite3.OperationalError):check_schema(conn)


def test_check_verifies_scanning_indexes_without_creating_them():
    conn=sqlite3.connect(":memory:")
    for _,sql in migration_bundle():conn.executescript(sql)
    conn.execute("DROP INDEX idx_engine_delivery_queue")
    with pytest.raises(RuntimeError,match="required index missing"):check_schema(conn)


def test_altered_registered_migration_is_not_silently_accepted():
    conn=sqlite3.connect(":memory:");conn.row_factory=sqlite3.Row
    apply_migrations(conn)
    conn.execute("UPDATE schema_migrations SET note='agim-sha256:altered' WHERE name='20261115_agim_engine.sql'")
    with pytest.raises(RuntimeError,match="differs"):apply_migrations(conn)
