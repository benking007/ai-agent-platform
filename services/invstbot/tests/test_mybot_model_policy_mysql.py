"""Opt-in migration test against a disposable Unix-socket-only MariaDB.

Set MYBOT_POLICY_MYSQL_SOCKET to the socket of a freshly initialized
/private/tmp/mybot-model-qa.*/ instance. Never uses application DB credentials.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import unittest
import uuid

import pymysql

from app import mybot_models
from app.schema_mysql import MYSQL_SCHEMA


_SOCKET = os.environ.get("MYBOT_POLICY_MYSQL_SOCKET", "")


@unittest.skipUnless(_SOCKET, "opt-in disposable MariaDB socket not configured")
class MybotModelPolicyMysqlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(_SOCKET).resolve()
        if path.name != "mysqld.sock" or not path.parent.name.startswith("mybot-model-qa.") or path.parent.parent != Path("/private/tmp"):
            raise ValueError("refusing a socket outside the disposable MyBot QA directory")
        cls.conn = pymysql.connect(
            unix_socket=str(path), user="root", password="", charset="utf8mb4",
            connect_timeout=3, read_timeout=5, write_timeout=5,
            cursorclass=pymysql.cursors.DictCursor, autocommit=True,
        )
        cls.db_name = "myfund_test_mybot_policy_" + uuid.uuid4().hex[:12]
        with cls.conn.cursor() as cur:
            cur.execute(f"CREATE DATABASE `{cls.db_name}`")
            cur.execute(f"USE `{cls.db_name}`")
            model_ddl = re.search(r"CREATE TABLE IF NOT EXISTS model \([\s\S]*?ENGINE=InnoDB[^;]*;", MYSQL_SCHEMA)
            if not model_ddl:
                raise AssertionError("model DDL missing")
            cur.execute(model_ddl.group(0))
            cur.execute(mybot_models._PREF_MYSQL)

    @classmethod
    def tearDownClass(cls):
        try:
            with cls.conn.cursor() as cur:
                cur.execute(f"DROP DATABASE `{cls.db_name}`")
        finally:
            cls.conn.close()

    def setUp(self):
        with self.conn.cursor() as cur:
            cur.execute("DELETE FROM model")
            cur.execute("DELETE FROM mybot_model_pref")
            cur.execute("DROP TABLE IF EXISTS schema_migrations")
            for key, backend, temp, catalog in (
                ("mybot_flash", "deepseek-v4-flash", 0.2, "mybot"),
                ("mybot_pro", "deepseek-v4-pro", 0.3, "mybot"),
                ("flash", "deepseek-v4-flash", 0.2, "myfund"),
            ):
                cur.execute(
                    "INSERT INTO model (`key`,name,backend,provider,base_url,api_key,extra_config,max_tokens,temperature,top_p,seed,catalog) "
                    "VALUES (%s,%s,%s,'deepseek','https://api.deepseek.com/v1','synthetic-key','{}',393216,%s,0.9,42,%s)",
                    (key, key, backend, temp, catalog),
                )
            cur.execute("INSERT INTO mybot_model_pref (id,selected_key) VALUES (1,'mybot_pro')")

    def _migration(self):
        source = Path(__file__).parents[1] / "migrations" / mybot_models.MODEL_POLICY_MIGRATION
        sql = re.sub(r"--[^\n]*", "", source.read_text(encoding="utf-8"))
        with self.conn.cursor() as cur:
            for statement in sql.split(";"):
                if statement.strip():
                    cur.execute(statement)

    def _row(self, key):
        with self.conn.cursor() as cur:
            cur.execute("SELECT * FROM model WHERE `key`=%s", (key,))
            return cur.fetchone()

    def test_real_sql_updates_only_builtin_official_defaults(self):
        before_myfund = self._row("flash")
        self._migration()
        for key in ("mybot_flash", "mybot_pro"):
            row = self._row(key)
            self.assertEqual(row["max_tokens"], 65536)
            self.assertEqual(row["api_key"], "synthetic-key")
            self.assertEqual(row["base_url"], "https://api.deepseek.com/v1")
            for field in ("temperature", "top_p", "seed"):
                self.assertIsNone(row[field])
        self.assertEqual(self._row("mybot_flash")["backend"], "deepseek-flash")
        self.assertEqual(self._row("flash"), before_myfund)
        with self.conn.cursor() as cur:
            cur.execute("SELECT selected_key FROM mybot_model_pref WHERE id=1")
            self.assertEqual(cur.fetchone()["selected_key"], "mybot_pro")

    def test_rerun_does_not_rewrite_later_admin_choices(self):
        self._migration()
        with self.conn.cursor() as cur:
            cur.execute("UPDATE model SET backend='deepseek-v4-flash', max_tokens=393216,temperature=0.2,top_p=0.9,seed=42 WHERE `key`='mybot_flash'")
        before = self._row("mybot_flash")
        self._migration()
        self.assertEqual(self._row("mybot_flash"), before)

    def test_proxy_model_id_and_custom_budget_are_preserved(self):
        with self.conn.cursor() as cur:
            cur.execute("UPDATE model SET base_url='https://private.example/v1' WHERE `key`='mybot_flash'")
            cur.execute("UPDATE model SET max_tokens=8192 WHERE `key`='mybot_pro'")
        before_flash, before_pro = self._row("mybot_flash"), self._row("mybot_pro")
        self._migration()
        self.assertEqual(self._row("mybot_flash"), before_flash)
        self.assertEqual(self._row("mybot_pro"), before_pro)


if __name__ == "__main__":
    unittest.main()
