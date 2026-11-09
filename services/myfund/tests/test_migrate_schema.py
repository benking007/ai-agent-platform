# -*- coding: utf-8 -*-
"""scripts/migrate_schema.py 在空库上建齐全部表；语句切分识别注释与字面量。

MySQL 用例在 MYFUND_DB_* 指向的服务器上新建一次性库 myfund_test_migrate_<随机>，
跑完即删，不碰 MYFUND_DB_NAME。测试账号没有该库的 CREATE 权限时 skip。
"""
from __future__ import annotations

import importlib.util
import io
import os
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from app import config
from app.db_engine import _split_script
from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES
from app.schema_sqlite import SCHEMA

ROOT = Path(__file__).resolve().parents[1]


def _load_cli():
    spec = importlib.util.spec_from_file_location("myfund_migrate_schema_cli", ROOT / "scripts" / "migrate_schema.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, {"MYFUND_ALLOW_PROD_DB_NAME": "0"}):
        spec.loader.exec_module(module)
    return module


cli = _load_cli()


class SplitScriptTests(unittest.TestCase):
    def test_leading_comments_are_stripped(self):
        script = (
            "-- 列名 price_per_1k_* 为历史名称；不改列\n"
            "-- 第二行注释 it's\n"
            "CREATE TABLE IF NOT EXISTS model (id INT);\n"
            "# hash 注释; 也不切分\n"
            "/* 块注释; 'x */ CREATE TABLE IF NOT EXISTS b (id INT)"
        )
        self.assertEqual(
            _split_script(script),
            ["CREATE TABLE IF NOT EXISTS model (id INT)", "CREATE TABLE IF NOT EXISTS b (id INT)"],
        )

    def test_literals_and_identifiers_keep_separators(self):
        script = (
            "CREATE TABLE IF NOT EXISTS t (a VARCHAR(8) DEFAULT 'x;y', "
            "b VARCHAR(8) DEFAULT '--z', c VARCHAR(8) DEFAULT 'it''s;', "
            "d VARCHAR(8) DEFAULT 'q\\';r', `e;f` INT COMMENT '/* no */ # no');"
            "SELECT 1"
        )
        statements = _split_script(script)
        self.assertEqual(len(statements), 2)
        for fragment in ("'x;y'", "'--z'", "'it''s;'", "'q\\';r'", "`e;f`", "'/* no */ # no'"):
            self.assertIn(fragment, statements[0])
        self.assertEqual(statements[1], "SELECT 1")

    def test_mysql_executable_comments_are_kept(self):
        self.assertEqual(_split_script("SELECT /*+ MAX_EXECUTION_TIME(1) */ 1"),
                         ["SELECT /*+ MAX_EXECUTION_TIME(1) */ 1"])

    def test_every_mysql_table_has_a_create_statement(self):
        ddl = cli.create_table_statements(MYSQL_SCHEMA)
        self.assertEqual(set(ddl), set(MYSQL_TABLES))
        # model 的 DDL 前有 -- 注释；旧实现按 ";" 切分后跳过了它。
        self.assertTrue(ddl["model"].startswith("CREATE TABLE IF NOT EXISTS model"))


class SqliteEmptyDatabaseTests(unittest.TestCase):
    def test_init_db_creates_every_schema_table_on_empty_file(self):
        from app.db import init_db

        expected = set(cli.create_table_statements(SCHEMA))
        self.assertIn("model", expected)
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "empty.db")
            with patch.object(config, "DB_ENGINE", "sqlite"), patch.object(config, "DB_PATH", path):
                init_db()
                init_db()
            with sqlite3.connect(path) as conn:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(expected - tables, set())


def _mysql_server():
    host = os.getenv("MYFUND_DB_HOST")
    if not host:
        return None
    return {
        "host": host,
        "port": int(os.getenv("MYFUND_DB_PORT") or "3306"),
        "user": os.getenv("MYFUND_DB_USER") or "",
        "password": os.getenv("MYFUND_DB_PASSWORD") or "",
    }


@unittest.skipUnless(_mysql_server(), "MYFUND_DB_HOST not configured")
class MysqlEmptyDatabaseTests(unittest.TestCase):
    def setUp(self):
        import pymysql

        self.server = _mysql_server()
        self.database = "myfund_test_migrate_" + uuid.uuid4().hex[:12]
        self.admin = pymysql.connect(charset="utf8mb4", autocommit=True, connect_timeout=5, **self.server)
        self.addCleanup(self.admin.close)
        try:
            with self.admin.cursor() as cursor:
                cursor.execute(f"CREATE DATABASE `{self.database}` CHARACTER SET utf8mb4")
        except pymysql.err.OperationalError as exc:
            if exc.args and exc.args[0] in {1044, 1045}:
                self.skipTest(f"no CREATE privilege for {self.database}: {exc}")
            raise
        self.addCleanup(self._drop)

    def _drop(self):
        with self.admin.cursor() as cursor:
            cursor.execute(f"DROP DATABASE IF EXISTS `{self.database}`")

    def _migrate(self, *argv):
        env = {
            "MYFUND_DBA_HOST": self.server["host"],
            "MYFUND_DBA_PORT": str(self.server["port"]),
            "MYFUND_DBA_USER": self.server["user"],
            "MYFUND_DBA_PASSWORD": self.server["password"],
            "MYFUND_DBA_NAME": self.database,
        }
        out = io.StringIO()
        with patch.dict(os.environ, env), redirect_stdout(out):
            rc = cli.main(list(argv))
        return rc, out.getvalue()

    def _tables(self):
        with self.admin.cursor() as cursor:
            cursor.execute("SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s", (self.database,))
            return {r[0] for r in cursor.fetchall()}

    def test_migrate_creates_all_tables_then_is_idempotent(self):
        rc, output = self._migrate()
        self.assertEqual(rc, 0, output)
        self.assertEqual((set(MYSQL_TABLES) | {"schema_migrations"}) - self._tables(), set(), output)

        rc, output = self._migrate()
        self.assertEqual(rc, 0, output)
        self.assertIn("无缺失表", output)
        self.assertNotIn("ADD ", output)

        rc, output = self._migrate("--verify-only")
        self.assertEqual(rc, 0, output)
        self.assertIn("strategy schema READY", output)


if __name__ == "__main__":
    unittest.main()
