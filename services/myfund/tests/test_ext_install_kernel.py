# -*- coding: utf-8 -*-
"""安装内核与盯盘投影：不依赖 MariaDB。"""
from __future__ import annotations

import hashlib
import inspect
import os
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_ENGINE"] = "sqlite"
os.environ["MYFUND_DB_NAME"] = "myfund_test"
os.environ["MYFUND_DB_HOST"] = "127.0.0.1"
os.environ.setdefault("MYFUND_AGIM_ENABLED", "0")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")
os.environ.setdefault("MYFUND_EXT_PAY_MODE", "direct")

from app import channel_claim, channel_task_visibility, ext_watch_store  # noqa: E402
from app.ext_install import (  # noqa: E402
    LEGACY_INSTALL_COLUMNS,
    authenticate,
    register_install,
    signature,
)
from app.schema_mysql import (  # noqa: E402
    EXT_WATCH_INSTALL_MYSQL_DDL,
    EXT_WATCH_MYSQL_DDL,
    MYSQL_TABLES,
)


def _create_body(ddl: str, table: str) -> str:
    start = ddl.index(f"CREATE TABLE IF NOT EXISTS {table}")
    body = ddl[start:]
    return body.split("ENGINE=", 1)[0]


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Conn:
    def __init__(self, watch_rows):
        self.sql = []
        self.watch_rows = watch_rows

    def execute(self, sql, params=()):
        self.sql.append(sql)
        if "ext_install_claim" in sql:
            return _Rows([("ins_only",)])
        if "FROM ext_install " in sql:
            return _Rows(
                [
                    {
                        "install_id": "ins_only",
                        "display_name": "只有安装",
                        "status": "active",
                    }
                ]
            )
        if "FROM ext_watch " in sql:
            return _Rows(self.watch_rows)
        raise AssertionError(sql)


def _watch_row():
    return {
        "watch_id": "w_1",
        "install_id": "ins_only",
        "symbol": "600570",
        "market": "A",
        "condition_text": "跌破20",
        "condition_kind": "price_below",
        "notify_type": "dingtalk",
        "status": "enabled",
        "interval_sec": 60,
        "note": None,
        "last_checked_at": None,
        "last_hit_at": None,
        "hit_count": 0,
        "notify_count_today": 0,
        "notify_date": None,
        "created_at": "2026-09-24T13:42:11+08:00",
        "quota_watch": 10,
    }


class InstallKernelTests(unittest.TestCase):
    def test_install_table_omits_quota_and_connect_columns(self):
        install = _create_body(EXT_WATCH_MYSQL_DDL, "ext_install")
        profile = _create_body(EXT_WATCH_INSTALL_MYSQL_DDL, "ext_watch_install")
        for column in ("quota_watch", "qq_app_id", "fs_app_id", "qq_secret_enc"):
            self.assertNotIn(column, install)
        for column in ("secret_hash", "display_name", "status"):
            self.assertIn(column, install)
        for column in LEGACY_INSTALL_COLUMNS:
            self.assertIn(column, profile)
        self.assertIn("ext_watch_install", MYSQL_TABLES)
        self.assertEqual(MYSQL_TABLES.count("ext_watch_install"), 1)

    def test_migration_moves_legacy_columns_off_install(self):
        sql = (ROOT / "migrations/20260927_ext_watch_install.sql").read_text()
        historical = (ROOT / "migrations/20260924_ext_watch.sql").read_text()
        self.assertIn("CREATE TABLE IF NOT EXISTS ext_watch_install", sql)
        self.assertIn("INSERT INTO ext_watch_install", sql)
        for column in LEGACY_INSTALL_COLUMNS:
            self.assertIn(f"DROP COLUMN {column}", sql)
        install_ddl = historical.split("CREATE TABLE IF NOT EXISTS ext_watch", 1)[0]
        self.assertIn("quota_watch", install_ddl)

    def test_register_install_does_not_write_watch_quota(self):
        source = inspect.getsource(register_install)
        self.assertNotIn("quota_watch", source)
        self.assertNotIn("qq_app_id", source)
        self.assertNotIn("ext_watch_install", source)
        public = inspect.getsource(ext_watch_store.register)
        self.assertIn("register_install", public)
        self.assertIn("_ensure_watch_profile", public)
        self.assertIn('"quota_watch": quota', public)
        create = inspect.getsource(ext_watch_store.create_watch)
        self.assertLess(create.index("ext_watch_install"), create.index("INSERT INTO ext_watch"))
        self.assertIn("profile is None", create)

    def test_signature_wrapper_matches_install_kernel(self):
        body = b'{"symbol":"600570"}'
        signed = signature("hashed-key", "1700000000", "post", "/ext/v1/watch?x=1", body)
        self.assertEqual(
            signed,
            ext_watch_store.signature(
                "hashed-key", "1700000000", "POST", "/ext/v1/watch", body
            ),
        )
        self.assertTrue(signed)

    def test_authenticate_checks_install_hmac_only(self):
        secret_hash = hashlib.sha256(b"secret").hexdigest()
        seen = []

        class Conn:
            def execute(self, sql, params=()):
                seen.append(sql)
                if sql.lstrip().upper().startswith("SELECT"):
                    return _Rows([{"secret_hash": secret_hash, "status": "active"}])
                return _Rows([])

        @contextmanager
        def connect():
            yield Conn()

        ts = str(int(time.time()))
        body = b"{}"
        path = "/ext/v1/watch"
        headers = {
            "x-install-id": "ins_kernel",
            "x-install-ts": ts,
            "x-install-sign": signature(secret_hash, ts, "POST", path, body),
        }
        with patch("app.ext_install.get_conn", connect):
            self.assertEqual(authenticate(headers, "POST", path, body), "ins_kernel")
        headers["x-install-sign"] = "not-the-signature"
        with (
            patch("app.ext_install.get_conn", connect),
            self.assertRaises(ext_watch_store.WatchError) as caught,
        ):
            authenticate(headers, "POST", path, body)
        self.assertEqual(caught.exception.code, "INVALID_SIGN")
        self.assertTrue(seen)
        for sql in seen:
            self.assertNotIn("quota_watch", sql)
            self.assertNotIn("ext_watch_install", sql)

    def test_claim_only_binds_install(self):
        source = inspect.getsource(channel_claim.claim)
        self.assertNotIn("quota_watch", source)
        self.assertNotIn("ext_watch_install", source)
        self.assertNotIn("DELETE FROM ext_install_claim", source)
        self.assertIn("INSERT INTO ext_install_claim", source)

    def test_projectors_are_watch_only(self):
        self.assertEqual(
            [name for name, _fn in channel_task_visibility.RESOURCE_PROJECTORS],
            ["watch"],
        )

    def test_install_without_watch_resource_lists_nothing(self):
        conn = _Conn([])
        items, claimed = channel_task_visibility._items(conn, 7)
        self.assertEqual(items, [])
        self.assertEqual(claimed, 1)
        self.assertNotIn("由盯盘宝创建", repr(items))
        install_sql = next(sql for sql in conn.sql if "FROM ext_install " in sql)
        self.assertNotIn("quota_watch", install_sql)
        watch_sql = next(sql for sql in conn.sql if "FROM ext_watch " in sql)
        self.assertIn("ext_watch_install", watch_sql)

    def test_real_watch_row_still_projects_watch_task(self):
        conn = _Conn([_watch_row()])
        items, claimed = channel_task_visibility._items(conn, 7)
        self.assertEqual(claimed, 1)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["description"], "由盯盘宝创建")
        self.assertEqual(items[0]["id"], "ext:w_1")
        self.assertEqual(items[0]["channel"]["quota"], {"used": 1, "limit": 10})


if __name__ == "__main__":
    unittest.main()
