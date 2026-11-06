#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused tests for runtime SQL dialect adaptation and its bounded cache."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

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


def test_read_only_transaction_grammar_is_not_quoted_as_a_column():
    for statement in ('START TRANSACTION READ ONLY','SET SESSION TRANSACTION READ ONLY',
                      'SET TRANSACTION READ ONLY','START TRANSACTION READ WRITE'):
        assert db_connection._adapt_sql(statement,True)==statement
    assert db_connection._adapt_sql('SELECT read FROM inbox',True)=='SELECT `read` FROM inbox'
