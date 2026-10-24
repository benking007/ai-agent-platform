"""B1：生产 / 非显式 dev 不能重建空的 market_* 壳。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)

from core.db import SCHEMA_SQL  # noqa: E402
from core.db_connection import execute_schema, get_connection as open_connection  # noqa: E402
from core.schema_guard import (  # noqa: E402
    ALLOW_RECREATE_ENV,
    DEV_ENV_NAME,
    MARKET_SHELL_TABLES,
    MarketShellRecreateError,
    guard_market_shell_ddl,
    guard_market_shell_recreate,
    is_explicit_dev,
    is_recreate_allowed,
    market_shell_creates,
    market_shell_drops,
)
from scripts.migrate_phase1 import exec_schema_sql  # noqa: E402


def test_init_db_schema_does_not_create_market_shells() -> None:
    assert "market_daily_kline" not in SCHEMA_SQL
    assert "market_daily_basic" not in SCHEMA_SQL
    assert "market_adj_factor" not in SCHEMA_SQL


def test_phase1_schema_is_the_production_create_entry() -> None:
    root = Path(_ROOT)
    text = (root / "scripts" / "phase1_schema.sql").read_text()
    assert market_shell_creates(text) == [
        "market_daily_kline",
        "market_daily_basic",
        "market_adj_factor",
    ]
    assert market_shell_drops(text) == []


def test_explicit_dev_and_allow_token(monkeypatch) -> None:
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv(DEV_ENV_NAME, raising=False)
    monkeypatch.delenv(ALLOW_RECREATE_ENV, raising=False)
    env = {"PATH": "/bin"}
    assert is_explicit_dev(env) is False
    assert is_recreate_allowed(env) is False
    assert is_explicit_dev({DEV_ENV_NAME: "dev"}) is True
    assert is_recreate_allowed({ALLOW_RECREATE_ENV: "1"}) is True


def test_guard_refuses_drop_outside_dev() -> None:
    with pytest.raises(MarketShellRecreateError, match="DROP TABLE"):
        guard_market_shell_ddl(
            "DROP TABLE IF EXISTS `market_daily_basic`;",
            environ={"PATH": "/bin"},
        )


def test_guard_allows_drop_when_explicitly_allowed() -> None:
    guard_market_shell_ddl(
        "DROP TABLE market_daily_kline;",
        environ={ALLOW_RECREATE_ENV: "1"},
    )
    guard_market_shell_recreate(reason="unit", environ={DEV_ENV_NAME: "test"})


def test_guard_refuses_empty_or_missing_create(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    conn = open_connection(str(path))
    try:
        conn.execute(
            "CREATE TABLE market_daily_kline (id INTEGER PRIMARY KEY, trade_date TEXT)"
        )
        conn.commit()
        with pytest.raises(MarketShellRecreateError, match="空壳"):
            guard_market_shell_ddl(
                "CREATE TABLE IF NOT EXISTS market_daily_kline (id INTEGER);",
                conn=conn,
                environ={"PATH": "/bin"},
            )
        with pytest.raises(MarketShellRecreateError, match="空壳"):
            guard_market_shell_ddl(
                "CREATE TABLE IF NOT EXISTS market_daily_basic (id INTEGER);",
                conn=conn,
                environ={"PATH": "/bin"},
            )
    finally:
        conn.close()


def test_guard_allows_if_not_exists_on_populated_table(tmp_path: Path) -> None:
    path = tmp_path / "live.db"
    conn = open_connection(str(path))
    try:
        conn.execute(
            "CREATE TABLE market_daily_basic (id INTEGER PRIMARY KEY, trade_date TEXT)"
        )
        conn.execute("INSERT INTO market_daily_basic (trade_date) VALUES ('2026-09-30')")
        conn.commit()
        guard_market_shell_ddl(
            "CREATE TABLE IF NOT EXISTS market_daily_basic (id INTEGER);",
            conn=conn,
            environ={"PATH": "/bin"},
        )
    finally:
        conn.close()


def test_migrate_phase1_exec_schema_refuses_empty_shell(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv(DEV_ENV_NAME, raising=False)
    monkeypatch.delenv(ALLOW_RECREATE_ENV, raising=False)
    path = tmp_path / "phase1.db"
    conn = open_connection(str(path))
    schema = tmp_path / "phase1_schema.sql"
    schema.write_text(
        "CREATE TABLE IF NOT EXISTS `market_daily_kline` (id INTEGER);\n"
        "CREATE TABLE IF NOT EXISTS `market_daily_basic` (id INTEGER);\n"
        "CREATE TABLE IF NOT EXISTS `market_adj_factor` (id INTEGER);\n"
    )
    try:
        with pytest.raises(MarketShellRecreateError):
            exec_schema_sql(conn, str(schema))
    finally:
        conn.close()


def test_execute_schema_refuses_drop_when_not_in_pytest(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv(DEV_ENV_NAME, raising=False)
    monkeypatch.delenv(ALLOW_RECREATE_ENV, raising=False)
    path = tmp_path / "drop.db"
    conn = open_connection(str(path))
    try:
        with pytest.raises(MarketShellRecreateError, match="DROP TABLE"):
            execute_schema(conn, "DROP TABLE IF EXISTS market_adj_factor;")
    finally:
        conn.close()


def test_market_shell_table_whitelist() -> None:
    assert MARKET_SHELL_TABLES == {
        "market_daily_kline",
        "market_daily_basic",
        "market_adj_factor",
    }
