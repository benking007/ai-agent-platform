"""Reserved identifier regression across native MySQL DDL and store writes.

Real-engine checks are opt-in and accept only a fresh socket-only QA instance
under /private/tmp/micro-mysql-qa.*. Never use application database credentials.
"""
from __future__ import annotations

import os
import json
import re
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

from app import config, micro_research_store as store
from app.db import get_conn
from app.db_engine import MysqlConnection, _split_script
from app.micro_research_schema import schema
from app.schema_mysql import MYSQL_SCHEMA
from tests.micro_p1_fixtures import green_report


def unquoted_usage(sql):
    # SQL literals and quoted identifiers are not keywords. Also check raw DDL:
    # executescript_native/migrate_schema bypass the dialect adapter entirely.
    raw = re.sub(r"'(?:''|[^'])*'|`(?:``|[^`])*`", "", sql)
    return re.search(r"\busage\b", raw, re.I)


class MicroReservedIdentifierTests(unittest.TestCase):
    def test_native_startup_and_migration_ddl_quote_reserved_identifier(self):
        scripts = [schema(mysql=True), MYSQL_SCHEMA]
        for script in scripts:
            statements = [sql for sql in _split_script(script)
                          if re.search(r"CREATE TABLE IF NOT EXISTS micro_research_", sql)]
            self.assertEqual(len(statements), 7)
            run = next(sql for sql in statements if "micro_research_run (" in sql)
            self.assertRegex(run, r"`usage`\s+TEXT\s+NOT NULL")
            self.assertIsNone(unquoted_usage(run))
            raw = MagicMock()
            MysqlConnection(raw).executescript_native(";".join(statements))
            for call in raw.cursor.return_value.execute.call_args_list:
                self.assertIsNone(unquoted_usage(call.args[0]))

    def test_create_and_update_usage_survive_store_and_dialect_translation(self):
        from app.db_engine import adapt_sql

        with tempfile.TemporaryDirectory() as tmp, patch.object(config, "DB_ENGINE", "sqlite"), patch.object(
            config, "DB_PATH", str(Path(tmp) / "db.sqlite")), patch.object(
            config, "MICRO_RESEARCH_DIR", Path(tmp) / "workspace", create=True):
            statements = []

            class RecordingConnection(sqlite3.Connection):
                def execute(self, sql, parameters=(), /):
                    statements.append(sql)
                    return super().execute(sql, parameters)

                def __exit__(self, *exc):
                    try:
                        return super().__exit__(*exc)
                    finally:
                        self.close()

            # Preserve transaction_scope's real connection handling and capture
            # SQL before SQLite accepts otherwise invalid MySQL identifiers.
            original_connect = sqlite3.connect

            def connect(*args, **kwargs):
                kwargs["factory"] = RecordingConnection
                return original_connect(*args, **kwargs)

            with patch("app.db.sqlite3.connect", side_effect=connect):
                with get_conn() as conn:
                    conn.executescript("CREATE TABLE user(id INTEGER PRIMARY KEY);INSERT INTO user VALUES(1)")
                app = store.create_app(1, "标识符回归", "观察公开行情")
                run = store.create_run(1, app["id"])
                self.assertTrue(store.claim_run(1, app["id"], run["id"]))
                store.update_run(1, app["id"], run["id"], usage={"input_tokens": 123}, progress=[])
                self.assertEqual(store.get_run(1, app["id"], run["id"])["usage"], {"input_tokens": 123})
                writes = [sql for sql in statements if sql.startswith((
                    "INSERT INTO micro_research_run", "UPDATE micro_research_run SET"))]
                self.assertGreaterEqual(len(writes), 3)
                self.assertTrue(any("`usage`" in sql for sql in writes if sql.startswith("UPDATE")))
                for sql in writes:
                    self.assertIsNone(unquoted_usage(sql))
                    self.assertIsNone(unquoted_usage(adapt_sql(sql)))


@unittest.skipUnless(os.getenv("MICRO_MYSQL_QA_SOCKET"), "requires disposable socket-only MySQL/MariaDB")
class MicroRealMysqlTests(unittest.TestCase):
    def test_native_ddl_partial_migration_retry_and_usage_roundtrip(self):
        import pymysql

        socket = Path(os.environ["MICRO_MYSQL_QA_SOCKET"]).resolve()
        if not str(socket).startswith("/private/tmp/micro-mysql-qa.") or socket.name != "server.sock":
            raise ValueError("refusing non-disposable database socket")
        raw = pymysql.connect(unix_socket=str(socket), user="root", password="", autocommit=True,
                              charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
                              connect_timeout=3, read_timeout=10, write_timeout=10)
        database = "myfund_test_micro_" + uuid.uuid4().hex[:12]
        try:
            with raw.cursor() as cursor:
                cursor.execute("SELECT @@skip_networking AS disabled_tcp")
                self.assertEqual(int(cursor.fetchone()["disabled_tcp"]), 1)
                cursor.execute(f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
                cursor.execute(f"USE `{database}`")
                cursor.execute("CREATE TABLE user(id BIGINT PRIMARY KEY)")
                cursor.execute("INSERT INTO user VALUES(1)")
            conn = MysqlConnection(raw)
            statements = _split_script(schema(mysql=True))
            # Reproduce the partial deployment: the first table may exist when
            # the run DDL fails. Retrying the corrected migration is idempotent.
            conn.executescript_native(statements[0])
            conn.executescript_native(schema(mysql=True))
            conn.executescript_native(schema(mysql=True))
            raw.autocommit(False)

            @contextmanager
            def borrowed():
                from app.db import _TRANSACTION_CONNECTION
                held = _TRANSACTION_CONNECTION.get()
                if held is not None:
                    yield held
                    return
                try:
                    yield conn
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise

            with tempfile.TemporaryDirectory() as tmp, patch("app.db.get_conn", borrowed), patch(
                "app.micro_research_store.get_conn", borrowed), patch.object(
                config, "MICRO_RESEARCH_DIR", Path(tmp), create=True):
                app = store.create_app(1, "真实 MySQL 回归", "公开行情")
                run = store.create_run(1, app["id"])
                self.assertTrue(store.claim_run(1, app["id"], run["id"]))
                store.update_run(1, app["id"], run["id"], usage={"input_tokens": 456}, billing={"status": "not_charged"})
                store.finish_run(1, app["id"], run["id"], "failed", usage={"input_tokens": 456}, error="test")
                result = store.get_run(1, app["id"], run["id"])
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["usage"], {"input_tokens": 456})

                from fastapi import HTTPException
                from app.micro_research_tools import MicroWorkspace
                run = store.create_run(1, app["id"])
                workspace = MicroWorkspace(Path(run["workspace"]), run_id=run["id"])
                workspace.install_saved_package({
                    "index.html": "<!doctype html><html><head><title>观察</title></head><body><main><h1>公开行情</h1></main></body></html>",
                    "manifest.json": json.dumps({"schema_version": 1, "title": "观察", "summary": "行情",
                                                 "entry": "index.html", "layout": "adaptive", "permissions": ["quote"]}),
                })
                package = workspace.read_package()
                self.assertTrue(store.claim_run(1, app["id"], run["id"]))
                # New runs carry quality_version 2, so completion requires the
                # requirement plan and business acceptance receipts too.
                store.complete_run_with_billing(
                    1, app["id"], run["id"], lambda: {"status": "charged"},
                    self_test=green_report(package["fingerprint"]),
                    package=package,
                )
                store.save_run(1, app["id"], run["id"])
                store.publish_version(1, app["id"], 1)
                with borrowed() as sql:
                    saved = sql.execute("SELECT html,manifest FROM micro_research_version WHERE app_id=?", (app["id"],)).fetchone()
                    self.assertEqual(store._release_bytes_used(sql, app["id"]),
                                     len(saved["html"].encode("utf-8")) + len(saved["manifest"].encode("utf-8")))
                token = store.create_share(1, app["id"])["token"]
                store.admit_owner_data(1, app["id"], "quote")
                with patch.object(store, "PUBLIC_APP_RATE_LIMIT", 1):
                    self.assertEqual(store.public_runtime(token, admit_open=True)["version"], 1)
                    store.admit_public_data(token, "quote")
                    with self.assertRaises(HTTPException) as caught:
                        store.admit_public_data(token, "quote")
                    self.assertEqual(caught.exception.status_code, 429)
        finally:
            raw.rollback()
            raw.autocommit(True)
            with raw.cursor() as cursor:
                cursor.execute(f"DROP DATABASE IF EXISTS `{database}`")
            raw.close()
