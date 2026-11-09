"""Opt-in: quote-aware SQL rewriting against an isolated MySQL/MariaDB database."""
from __future__ import annotations

import os

import pytest

from core import db_connection


@pytest.fixture
def mysql_connection():
    host = os.getenv("COMPAT_TEST_MYSQL_HOST")
    if not host:
        pytest.skip("Set COMPAT_TEST_MYSQL_HOST for isolated database checks")
    database = os.getenv("COMPAT_TEST_MYSQL_DATABASE", "fin_data_open_test")
    if not database.endswith("_test"):
        pytest.fail("SQL literal tests require an isolated database ending in _test")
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
            return db_connection._MySQLCursorWrapper(self.raw.cursor())

        def execute(self, sql, args=None):
            cursor = self.cursor()
            cursor.execute(sql, args)
            return cursor

        def commit(self):
            self.raw.commit()

        def rollback(self):
            self.raw.rollback()

        def close(self):
            self.raw.close()

    connections = []

    def connect():
        connection = Connection()
        connections.append(connection)
        return connection

    yield connect
    for connection in connections:
        try:
            connection.close()
        except Exception:  # noqa: BLE001, S110 - already closed by the code under test
            pass


SCHEMA = """
CREATE TABLE IF NOT EXISTS sql_literal_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    status TEXT NOT NULL DEFAULT 'open',
    kind TEXT DEFAULT 'a,open,b', -- type TEXT; legacy note
    label TEXT DEFAULT 'TEXT',
    title TEXT
);
"""


def test_literals_survive_schema_and_runtime_rewrites(mysql_connection, monkeypatch):
    conn = mysql_connection()
    conn.execute("DROP TABLE IF EXISTS sql_literal_positions")
    monkeypatch.setattr(db_connection, "is_mysql", lambda: True)
    db_connection._SCHEMA_EXECUTED.clear()
    try:
        db_connection.execute_schema(conn, SCHEMA)
        conn.execute("INSERT INTO sql_literal_positions (title) VALUES (?)", ("2025年年度报告",))
        conn.execute(
            "INSERT INTO sql_literal_positions (status, title) VALUES ('close', ?)",
            ("2025年年度报告摘要",),
        )
        conn.execute(
            "INSERT INTO sql_literal_positions (status, title) VALUES ('pending_sell', 'why? 100%')",
        )
        conn.commit()

        row = conn.execute(
            "SELECT status, kind, label FROM sql_literal_positions WHERE id = ?", (1,),
        ).fetchone()
        assert row == {"status": "open", "kind": "a,open,b", "label": "TEXT"}

        rows = conn.execute(
            "SELECT title FROM sql_literal_positions WHERE status='open'",
        ).fetchall()
        assert [r["title"] for r in rows] == ["2025年年度报告"]

        rows = conn.execute(
            "SELECT title FROM sql_literal_positions WHERE status IN ('open','close') "
            "AND title LIKE '%年度报告%' AND title NOT LIKE '%摘要%' AND id >= ?",
            (1,),
        ).fetchall()
        assert [r["title"] for r in rows] == ["2025年年度报告"]

        rows = conn.execute(
            "SELECT status FROM sql_literal_positions WHERE title = 'why? 100%' AND id > ?",
            (0,),
        ).fetchall()
        assert [r["status"] for r in rows] == ["pending_sell"]

        cursor = conn.cursor()
        cursor.executemany(
            "UPDATE sql_literal_positions SET label = ? WHERE title LIKE '%摘要%' AND id = ?",
            [("summary", 2), ("summary", 3)],
        )
        conn.commit()
        assert conn.execute(
            "SELECT label FROM sql_literal_positions WHERE id = ?", (2,),
        ).fetchone()["label"] == "summary"
    finally:
        conn.execute("DROP TABLE IF EXISTS sql_literal_positions")
        conn.commit()
        db_connection._SCHEMA_EXECUTED.clear()


def test_announcement_review_universe_runs_on_mysql(mysql_connection):
    from open_products import remaining_worker

    tables = {
        "core_instruments": "id INT PRIMARY KEY, code VARCHAR(16), currency VARCHAR(8), "
                            "instrument_type VARCHAR(16), governance_flag VARCHAR(16)",
        "text_announcement": "id INT PRIMARY KEY, ann_id VARCHAR(32), instrument_id INT, "
                             "title VARCHAR(255), url VARCHAR(255), publish_date VARCHAR(10)",
        "open_announcement_catalog_batch": "batch_id VARCHAR(32) PRIMARY KEY, day VARCHAR(10), "
                                           "captured_at DOUBLE, complete INT",
        "open_announcement_catalog_fact": "batch_id VARCHAR(32), ann_id VARCHAR(32), instrument_id INT",
    }
    conn = mysql_connection()
    existing = conn.execute(
        "SELECT TABLE_NAME AS t FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE() "
        "AND TABLE_NAME IN (" + ",".join("?" for _ in tables) + ")", tuple(tables),
    ).fetchall()
    if existing:
        pytest.skip(f"isolated database already holds {[row['t'] for row in existing]}")
    try:
        for name, columns in tables.items():
            conn.execute(f"CREATE TABLE {name} ({columns})")
        conn.execute("INSERT INTO core_instruments VALUES (1, '600000', 'CNY', 'equity', 'active')")
        conn.execute("INSERT INTO open_announcement_catalog_batch VALUES ('b1', '2026-04-01', 1, 1)")
        for row in (
            (1, "a1", 1, "2025年年度报告", "https://example.invalid/1", "2026-04-01"),
            (2, "a2", 1, "2025年年度报告摘要", "https://example.invalid/2", "2026-04-01"),
            (3, "a3", 1, "董事会决议公告", "https://example.invalid/3", "2026-04-01"),
        ):
            conn.execute("INSERT INTO text_announcement VALUES (?, ?, ?, ?, ?, ?)", row)
            conn.execute("INSERT INTO open_announcement_catalog_fact VALUES ('b1', ?, 1)", (row[1],))
        conn.commit()

        result = remaining_worker.universe(conn, None, "2026-01-01", "2026-12-31", reviews=True)
        assert result == {
            "complete": True,
            "members": [{"scope_id": "announcement-1", "announcement_id": "1"}],
        }
    finally:
        for name in tables:
            conn.execute(f"DROP TABLE IF EXISTS {name}")
        conn.commit()


def test_alert_status_width_reads_column_width_on_mysql(mysql_connection, monkeypatch):
    from quality import quality_store

    conn = mysql_connection()
    conn.execute("DROP TABLE IF EXISTS ops_quality_alerts")
    conn.execute("CREATE TABLE ops_quality_alerts (id INT PRIMARY KEY, `status` VARCHAR(64))")
    conn.commit()
    monkeypatch.setattr(quality_store, "get_connection", mysql_connection)
    monkeypatch.setattr(quality_store, "_alert_status_width", None)
    try:
        # A probe that misses the column falls back to 16 and shrinks it to VARCHAR(32).
        assert quality_store.alert_status_width() == 64
        width = conn.execute(
            "SELECT CHARACTER_MAXIMUM_LENGTH AS n FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ops_quality_alerts' "
            "AND COLUMN_NAME = 'status'",
        ).fetchone()["n"]
        assert width == 64
    finally:
        conn.execute("DROP TABLE IF EXISTS ops_quality_alerts")
        conn.commit()
