#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused tests for runtime SQL dialect adaptation and its bounded cache."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from core import db_connection


def setup_function():
    db_connection._adapt_sql.cache_clear()


def test_mysql_adaptation_preserves_existing_rewrites():
    sql = (
        "INSERT OR IGNORE INTO demo(date, status, value) VALUES (?, ?, ?) "
        "ON CONFLICT(date) DO UPDATE SET value=excluded.value"
    )
    adapted = db_connection._adapt_sql(sql, True)

    assert "INSERT IGNORE INTO" in adapted
    assert "ON DUPLICATE KEY UPDATE" in adapted
    assert "VALUES(value)" in adapted
    assert adapted.count("%s") == 3
    assert "`date`" in adapted
    assert "`status`" in adapted


def test_sqlite_adaptation_only_changes_placeholders():
    sql = "SELECT * FROM demo WHERE symbol = %s AND trade_date >= %s"
    assert db_connection._adapt_sql(sql, False) == (
        "SELECT * FROM demo WHERE symbol = ? AND trade_date >= ?"
    )


def test_consistent_snapshot_transaction_grammar_preserves_level_keyword():
    sql = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
    assert db_connection._adapt_sql(sql, True) == sql
    assert "`level`" in db_connection._adapt_sql("SELECT level FROM demo WHERE id=?", True)


def test_date_ddl_type_is_not_quoted_like_an_identifier():
    sql='CREATE TABLE sample (`date` DATE NOT NULL, period_end DATE, value DOUBLE, PRIMARY KEY (`date`))'
    adapted=db_connection._adapt_sql(sql,True)
    assert '`date` DATE NOT NULL' in adapted
    assert 'period_end DATE,' in adapted
    assert '`DATE` NOT NULL' not in adapted
    assert db_connection._adapt_sql('ALTER TABLE sample ADD COLUMN extra DATE',True).endswith('extra DATE')


def test_repeated_sql_uses_lru_cache_and_dialect_is_part_of_key():
    sql = "SELECT date FROM demo WHERE id = ?"
    mysql_first = db_connection._adapt_sql(sql, True)
    mysql_second = db_connection._adapt_sql(sql, True)
    sqlite_result = db_connection._adapt_sql(sql, False)
    info = db_connection._adapt_sql.cache_info()

    assert mysql_first == mysql_second
    assert sqlite_result != mysql_first
    assert info.hits == 1
    assert info.misses == 2
    assert info.currsize == 2
    assert info.maxsize == db_connection._ADAPT_SQL_CACHE_MAXSIZE
    assert 128 <= info.maxsize <= 8192


def test_cache_is_thread_safe_for_hot_queries():
    sql = "SELECT status, date FROM demo WHERE id = ?"
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _i: db_connection._adapt_sql(sql, True), range(64)))

    assert len(set(results)) == 1
    info = db_connection._adapt_sql.cache_info()
    # functools.lru_cache keeps its state thread-safe but intentionally does
    # not provide single-flight computation for simultaneous cold misses.
    assert info.misses >= 1
    assert info.hits + info.misses == 64
    assert info.currsize == 1


def test_reserved_words_inside_string_literals_are_not_quoted():
    adapt = db_connection._adapt_sql
    assert adapt("SELECT * FROM t WHERE status='open'", True) == (
        "SELECT * FROM t WHERE `status`='open'"
    )
    assert adapt("SELECT * FROM paper_positions WHERE status IN ('open','pending_sell')", True) == (
        "SELECT * FROM paper_positions WHERE `status` IN ('open','pending_sell')"
    )
    assert adapt("INSERT INTO t (date, action) VALUES ('date','open')", True) == (
        "INSERT INTO t (`date`, `action`) VALUES ('date','open')"
    )
    assert adapt("SELECT 1 FROM t WHERE note = 'it''s open' AND type = \"close\"", True) == (
        "SELECT 1 FROM t WHERE note = 'it''s open' AND `type` = \"close\""
    )
    assert adapt(r"SELECT 1 FROM t WHERE note = 'a\'open' AND status = ?", True) == (
        r"SELECT 1 FROM t WHERE note = 'a\'open' AND `status` = %s"
    )


def test_alert_status_width_information_schema_probe_keeps_column_name():
    sql = (
        "SELECT CHARACTER_MAXIMUM_LENGTH AS n FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ops_quality_alerts' "
        "AND COLUMN_NAME = 'status'"
    )
    assert db_connection._adapt_sql(sql, True) == sql


def test_placeholders_and_reserved_words_inside_literals_and_comments_are_untouched():
    sql = (
        "SELECT 'why?', x FROM t WHERE y = ? -- status? open\n"
        "AND z = ? /* type ? date */"
    )
    assert db_connection._adapt_sql(sql, True) == (
        "SELECT 'why?', x FROM t WHERE y = %s -- status? open\n"
        "AND z = %s /* type ? date */"
    )
    assert db_connection._adapt_sql("SELECT * FROM t WHERE x LIKE '%sh%' AND y = %s", False) == (
        "SELECT * FROM t WHERE x LIKE '%sh%' AND y = ?"
    )
    assert db_connection._adapt_sql("SELECT 'a%sb' -- %s\nFROM t WHERE y = %s", False) == (
        "SELECT 'a%sb' -- %s\nFROM t WHERE y = ?"
    )


def test_literal_percent_is_escaped_only_for_bound_params():
    sql = db_connection._adapt_sql(
        "SELECT * FROM t WHERE title LIKE '%open%' AND title NOT LIKE '%摘要%' AND d >= ?", True,
    )
    escaped = db_connection._escape_mysql_percent(sql)
    assert escaped == (
        "SELECT * FROM t WHERE title LIKE '%%open%%' AND title NOT LIKE '%%摘要%%' AND d >= %s"
    )
    assert escaped % ("'2026-01-01'",) == (
        "SELECT * FROM t WHERE title LIKE '%open%' AND title NOT LIKE '%摘要%' AND d >= '2026-01-01'"
    )
    escape = db_connection._escape_mysql_percent
    assert escape("SELECT DATE_FORMAT(d, '%%Y-%m') FROM t WHERE a = %s") == (
        "SELECT DATE_FORMAT(d, '%%Y-%%m') FROM t WHERE a = %s"
    )
    assert escape("SELECT a % 2, b %% 3 FROM t WHERE c = %(c)s AND d = %s") == (
        "SELECT a %% 2, b %% 3 FROM t WHERE c = %(c)s AND d = %s"
    )
    assert escape("SELECT 1 FROM t WHERE x LIKE '%sh%' -- 100% sure\n AND y = %s") == (
        "SELECT 1 FROM t WHERE x LIKE '%%sh%%' -- 100%% sure\n AND y = %s"
    )


class _RecordingCursor:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append(("execute", sql, params))

    def executemany(self, sql, params_list):
        self.calls.append(("executemany", sql, params_list))


def test_mysql_cursor_wrapper_escapes_percent_only_when_params_are_bound():
    raw = _RecordingCursor()
    cursor = db_connection._MySQLCursorWrapper(raw)
    cursor.execute("SELECT * FROM t WHERE title LIKE '%open%'")
    cursor.execute("SELECT * FROM t WHERE title LIKE '%open%' AND d >= ?", ("2026-01-01",))
    cursor.execute("SELECT * FROM t WHERE title LIKE '%open%'", ())
    assert [call[1] for call in raw.calls] == [
        "SELECT * FROM t WHERE title LIKE '%open%'",
        "SELECT * FROM t WHERE title LIKE '%%open%%' AND d >= %s",
        "SELECT * FROM t WHERE title LIKE '%%open%%'",
    ]


def test_mysql_cursor_wrapper_executemany_matches_pymysql_bulk_formatting():
    pytest.importorskip("pymysql")
    raw = _RecordingCursor()
    cursor = db_connection._MySQLCursorWrapper(raw)
    cursor.executemany("UPDATE t SET a = ? WHERE b LIKE '%x%'", [(1,), (2,)])
    cursor.executemany(
        "INSERT INTO t (a, note) VALUES (?, ?) ON DUPLICATE KEY UPDATE note = '100%'",
        [(1, "x")],
    )
    assert [call[1] for call in raw.calls] == [
        "UPDATE t SET a = %s WHERE b LIKE '%%x%%'",
        # PyMySQL 批量路径原样发送 ON DUPLICATE 后缀
        "INSERT INTO t (a, note) VALUES (%s, %s) ON DUPLICATE KEY UPDATE note = '100%'",
    ]


def test_financial_statement_title_filter_formats_with_bound_dates():
    from crawl import crawl_financial_statement as crawl

    sql = (
        "SELECT i.symbol AS ts_code FROM text_announcement a "
        "WHERE REPLACE(COALESCE(a.publish_date, ''), '-', '') >= %s "
        f"AND ({crawl._title_like_sql()})"
    )
    raw = _RecordingCursor()
    db_connection._MySQLCursorWrapper(raw).execute(sql, ("20260101",))
    sent = raw.calls[0][1]
    formatted = sent % ("'20260101'",)
    for keyword in crawl.FINANCIAL_ANN_KEYWORDS:
        assert f"a.title LIKE '%{keyword}%'" in formatted


def test_sqlite_cursor_keeps_percent_s_inside_literals(tmp_path):
    import sqlite3

    raw = sqlite3.connect(tmp_path / "t.db")
    raw.execute("CREATE TABLE t (title TEXT, d TEXT)")
    raw.execute("INSERT INTO t VALUES ('%share%', '2026-01-02'), ('other', '2026-01-02')")
    cursor = db_connection._SQLiteCursorWrapper(raw.cursor())
    rows = cursor.execute(
        "SELECT title FROM t WHERE title LIKE '%sha%' AND d >= %s", ("2026-01-01",),
    ).fetchall()
    assert rows == [("%share%",)]
    raw.close()


def test_adapt_schema_leaves_default_and_check_literals_alone():
    schema = (
        "CREATE TABLE IF NOT EXISTS literal_demo (\n"
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,\n"
        "  status TEXT NOT NULL DEFAULT 'open',\n"
        "  kind TEXT DEFAULT 'a,open,b', -- type TEXT; legacy\n"
        "  label TEXT DEFAULT 'TEXT',\n"
        "  /* date TEXT;\n"
        "     open REAL */\n"
        "  side TEXT CHECK (side IN ('open', 'close'))\n"
        ");"
    )
    adapted = db_connection.adapt_schema(schema, mysql=True)
    assert "`status` VARCHAR(512) NOT NULL DEFAULT 'open'," in adapted
    assert "kind VARCHAR(512) DEFAULT 'a,open,b', -- type TEXT; legacy" in adapted
    assert "label VARCHAR(512) DEFAULT 'TEXT'," in adapted
    assert "  /* date TEXT;\n     open REAL */\n" in adapted
    assert "CHECK (side IN ('open', 'close'))" in adapted

    statements = [
        s.strip() for s in db_connection._split_sql_statements(adapted, mysql=True) if s.strip()
    ]
    assert len(statements) == 1
    runtime = db_connection._adapt_sql(statements[0], True)
    assert "DEFAULT 'open'," in runtime
    assert "DEFAULT 'a,open,b'" in runtime
    assert "('open', 'close')" in runtime


def test_split_sql_statements_ignores_semicolons_in_literals_and_comments():
    script = "INSERT INTO t VALUES ('a;b'); -- c;d\nINSERT INTO t VALUES (\"e;f\") /* g; */;"
    assert [s.strip() for s in db_connection._split_sql_statements(script, mysql=True)] == [
        "INSERT INTO t VALUES ('a;b')",
        "-- c;d\nINSERT INTO t VALUES (\"e;f\") /* g; */",
        "",
    ]


def test_read_only_transaction_grammar_is_not_quoted_as_a_column():
    for statement in ('START TRANSACTION READ ONLY','SET SESSION TRANSACTION READ ONLY',
                      'SET TRANSACTION READ ONLY','START TRANSACTION READ WRITE'):
        assert db_connection._adapt_sql(statement,True)==statement
    assert db_connection._adapt_sql('SELECT read FROM inbox',True)=='SELECT `read` FROM inbox'
