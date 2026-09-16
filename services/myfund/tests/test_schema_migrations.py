# -*- coding: utf-8 -*-
"""schema_migrations 台账：登记 / 撤销 / 未登记探测 / 启动期告警（双引擎同断言）。"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_db.close()
os.environ["DB_PATH"] = _db.name
os.environ["MYFUND_AGIM_ENABLED"] = "0"
os.environ["MYFUND_SCHEDULER_ENABLED"] = "0"

from app import schema_migrations as sm  # noqa: E402
from app.db import (  # noqa: E402
    _check_schema_migrations_ledger,
    _is_mysql_conn,
    get_conn,
    init_db,
    table_columns,
)
from app.db_engine import OperationalError  # noqa: E402


def setUpModule() -> None:
    init_db()


def tearDownModule() -> None:
    try:
        os.unlink(_db.name)
    except OSError:
        pass


def _clear_ledger() -> None:
    with get_conn() as conn:
        sm.ensure_schema_migrations_table(conn)
        conn.execute("DELETE FROM schema_migrations")


class _MigrationDir:
    """临时 migrations/ 目录，按名字写入若干 .sql（.md 不计入）。"""

    def __init__(self, files: dict[str, str]):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name)
        for name, body in files.items():
            (self.path / name).write_text(body, encoding="utf-8")

    def cleanup(self) -> None:
        self._tmp.cleanup()


class LedgerTableTests(unittest.TestCase):
    def setUp(self) -> None:
        _clear_ledger()

    def test_ensure_is_idempotent_and_has_expected_columns(self):
        with get_conn() as conn:
            sm.ensure_schema_migrations_table(conn)
            sm.ensure_schema_migrations_table(conn)
            cols = {c.lower() for c in table_columns(conn, "schema_migrations")}
        self.assertTrue({"name", "applied_at", "applied_by", "note"}.issubset(cols))

    def test_record_is_idempotent_and_unrecord_removes(self):
        with get_conn() as conn:
            self.assertTrue(
                sm.record_migration(
                    conn, "20260101_a.sql", applied_by="dba", note="T-1"
                )
            )
            self.assertFalse(sm.record_migration(conn, "20260101_a.sql"))
            self.assertEqual(sm.applied_migrations(conn), {"20260101_a.sql"})
            row = conn.execute(
                "SELECT applied_by, note, applied_at FROM schema_migrations "
                "WHERE name = ?",
                ("20260101_a.sql",),
            ).fetchone()
            self.assertEqual(row["applied_by"], "dba")
            self.assertEqual(row["note"], "T-1")
            self.assertTrue(row["applied_at"])
            self.assertTrue(sm.unrecord_migration(conn, "20260101_a.sql"))
            self.assertFalse(sm.unrecord_migration(conn, "20260101_a.sql"))
            self.assertEqual(sm.applied_migrations(conn), set())

    def test_record_rejects_blank_name(self):
        with get_conn() as conn, self.assertRaises(ValueError):
            sm.record_migration(conn, "   ")

    def test_pending_is_disk_minus_ledger_and_ignores_md(self):
        mig = _MigrationDir(
            {
                "20260101_a.sql": "ALTER TABLE user ADD COLUMN x INT;",
                "20260102_b.sql": "ALTER TABLE user ADD COLUMN y INT;",
                "20260102_notes.md": "人工流程说明，不计入",
            }
        )
        self.addCleanup(mig.cleanup)
        self.assertEqual(
            sm.list_migration_files(mig.path), ["20260101_a.sql", "20260102_b.sql"]
        )
        with get_conn() as conn:
            self.assertEqual(
                sm.pending_migrations(conn, mig.path),
                ["20260101_a.sql", "20260102_b.sql"],
            )
            sm.record_migration(conn, "20260101_a.sql")
            self.assertEqual(sm.pending_migrations(conn, mig.path), ["20260102_b.sql"])

    def test_list_migration_files_missing_dir_is_empty(self):
        self.assertEqual(sm.list_migration_files(Path("/nonexistent/migrations")), [])

    def test_mark_applied_only_accepts_real_files(self):
        mig = _MigrationDir({"20260101_a.sql": "ALTER TABLE user ADD COLUMN x INT;"})
        self.addCleanup(mig.cleanup)
        with (
            patch.object(sm, "MIGRATIONS_DIR", mig.path),
            get_conn() as conn,
        ):
            added = sm.mark_applied(
                conn, ["migrations/20260101_a.sql"], applied_by="dba", note="ticket-9"
            )
            self.assertEqual(added, ["20260101_a.sql"])
            self.assertEqual(sm.mark_applied(conn, ["20260101_a.sql"]), [])
            with self.assertRaises(ValueError):
                sm.mark_applied(conn, ["20260101_ghost.sql"])
            self.assertEqual(sm.applied_migrations(conn), {"20260101_a.sql"})


class ProbeTests(unittest.TestCase):
    """只读探测：对象是否已存在 → present / missing / unknown。"""

    def _probe(self, body: str) -> str:
        mig = _MigrationDir({"20260101_x.sql": body})
        self.addCleanup(mig.cleanup)
        with get_conn() as conn:
            return sm.probe_migration(conn, mig.path / "20260101_x.sql")

    def test_add_column_present(self):
        # user.username 是建表就有的列。
        self.assertEqual(
            self._probe(
                "ALTER TABLE `user` ADD COLUMN username VARCHAR(191) NOT NULL;"
            ),
            "present",
        )

    def test_add_column_multi_statement_and_if_not_exists(self):
        body = (
            "-- UPDATE 出现在注释里不影响探测\n"
            "ALTER TABLE user\n"
            "    ADD COLUMN IF NOT EXISTS `username` VARCHAR(191),\n"
            "    ADD COLUMN email VARCHAR(191) NULL;\n"
            "ALTER TABLE chat_job ADD COLUMN heartbeat_at DATETIME NULL;\n"
        )
        self.assertEqual(self._probe(body), "present")

    def test_add_column_missing(self):
        self.assertEqual(
            self._probe("ALTER TABLE user ADD COLUMN zz_not_a_real_column INT;"),
            "missing",
        )

    def test_partial_presence_is_missing(self):
        body = (
            "ALTER TABLE user ADD COLUMN username VARCHAR(191);\n"
            "ALTER TABLE user ADD COLUMN zz_not_a_real_column INT;\n"
        )
        self.assertEqual(self._probe(body), "missing")

    def test_create_table_if_not_exists(self):
        self.assertEqual(
            self._probe("CREATE TABLE IF NOT EXISTS `user` (id BIGINT PRIMARY KEY);"),
            "present",
        )
        self.assertEqual(
            self._probe("CREATE TABLE IF NOT EXISTS zz_no_such_table (id BIGINT);"),
            "missing",
        )

    def test_foreign_key_actions_are_not_data_statements(self):
        body = (
            "CREATE TABLE IF NOT EXISTS automation_task_feedback (\n"
            "    id BIGINT NOT NULL AUTO_INCREMENT,\n"
            "    task_id BIGINT NOT NULL,\n"
            "    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP"
            " ON UPDATE CURRENT_TIMESTAMP,\n"
            "    PRIMARY KEY (id),\n"
            "    FOREIGN KEY (task_id) REFERENCES automation_task(id)"
            " ON DELETE CASCADE\n"
            ") ENGINE=InnoDB;\n"
        )
        self.assertEqual(self._probe(body), "present")

    def test_unverifiable_statements_are_unknown(self):
        for body in (
            "UPDATE chat_gate_config SET payload = '{}' WHERE id = 1;",
            "ALTER TABLE user ADD COLUMN username VARCHAR(191);\n"
            "INSERT INTO user (username) VALUES ('x');",
            "SET @s := 'ALTER TABLE t ADD COLUMN c INT'; PREPARE p FROM @s; EXECUTE p;",
            "ALTER TABLE user DROP CHECK ck_x;",
            "ALTER TABLE user ADD CONSTRAINT ck_x CHECK (enabled IN (0, 1));",
            "ALTER TABLE user MODIFY COLUMN username VARCHAR(255);",
            "ALTER TABLE user ADD INDEX idx_user_email (email);",
            "-- 只有注释\n",
        ):
            with self.subTest(body=body[:40]):
                self.assertEqual(self._probe(body), "unknown")

    def test_unreadable_file_is_unknown(self):
        with get_conn() as conn:
            self.assertEqual(
                sm.probe_migration(conn, Path("/nonexistent/20260101_x.sql")), "unknown"
            )

    def test_describe_pending_groups_and_skips_applied(self):
        _clear_ledger()
        mig = _MigrationDir(
            {
                "20260101_present.sql": "ALTER TABLE user ADD COLUMN username TEXT;",
                "20260102_missing.sql": "ALTER TABLE user ADD COLUMN zz_nope INT;",
                "20260103_unknown.sql": "UPDATE user SET enabled = 1;",
                "20260104_applied.sql": "ALTER TABLE user ADD COLUMN zz_nope2 INT;",
            }
        )
        self.addCleanup(mig.cleanup)
        with get_conn() as conn:
            sm.record_migration(conn, "20260104_applied.sql")
            groups = sm.describe_pending(conn, mig.path)
        self.assertEqual(
            groups,
            {
                "present": ["20260101_present.sql"],
                "missing": ["20260102_missing.sql"],
                "unknown": ["20260103_unknown.sql"],
            },
        )

    def test_repo_migrations_probe_without_error(self):
        """仓库里真实的 migrations/*.sql 都能被探测且不抛异常。"""
        files = sm.list_migration_files()
        self.assertTrue(files)
        with get_conn() as conn:
            for name in files:
                with self.subTest(name=name):
                    self.assertIn(
                        sm.probe_migration(conn, sm.MIGRATIONS_DIR / name),
                        {"present", "missing", "unknown"},
                    )


class StartupWarningTests(unittest.TestCase):
    def setUp(self) -> None:
        _clear_ledger()
        self.mig = _MigrationDir(
            {
                "20260101_present.sql": "ALTER TABLE user ADD COLUMN username TEXT;",
                "20260102_missing.sql": "ALTER TABLE user ADD COLUMN zz_nope INT;",
                "20260103_unknown.sql": "UPDATE user SET enabled = 1;",
            }
        )
        self.addCleanup(self.mig.cleanup)

    def test_sqlite_never_warns(self):
        with get_conn() as conn:
            if _is_mysql_conn(conn):
                self.skipTest("MySQL 模式另有断言")
            with self.assertNoLogs("app.schema_migrations", level="WARNING"):
                self.assertEqual(sm.warn_pending_migrations(conn, self.mig.path), [])

    def test_mysql_warns_grouped_and_names_ledger_command(self):
        with get_conn() as conn:
            if not _is_mysql_conn(conn):
                self.skipTest("需要 MySQL")
            with self.assertLogs("app.schema_migrations", level="WARNING") as captured:
                pending = sm.warn_pending_migrations(conn, self.mig.path)
        self.assertEqual(
            sorted(pending),
            ["20260101_present.sql", "20260102_missing.sql", "20260103_unknown.sql"],
        )
        text = "\n".join(captured.output)
        self.assertIn("3 个", text)
        self.assertIn("疑似未执行: 20260102_missing.sql", text)
        self.assertIn("疑似已执行未登记: 20260101_present.sql", text)
        self.assertIn("无法探测", text)
        self.assertIn("--mark-applied", text)

    def test_mysql_all_recorded_is_silent(self):
        with get_conn() as conn:
            if not _is_mysql_conn(conn):
                self.skipTest("需要 MySQL")
            for name in sm.list_migration_files(self.mig.path):
                sm.record_migration(conn, name)
            with self.assertNoLogs("app.schema_migrations", level="WARNING"):
                self.assertEqual(sm.warn_pending_migrations(conn, self.mig.path), [])

    def test_mysql_skip_switch(self):
        with get_conn() as conn:
            if not _is_mysql_conn(conn):
                self.skipTest("需要 MySQL")
            with (
                patch.dict(os.environ, {"MYFUND_SKIP_MIGRATION_CHECK": "1"}),
                self.assertNoLogs("app.schema_migrations", level="WARNING"),
            ):
                self.assertEqual(sm.warn_pending_migrations(conn, self.mig.path), [])


class StartupHookTests(unittest.TestCase):
    """db._check_schema_migrations_ledger：任何失败都只告警，不阻断 init_db。"""

    def test_permission_denied_is_a_single_line_hint(self):
        denied = OperationalError(
            1142,
            "CREATE command denied to user 'myfund'@'%' for table 'schema_migrations'",
        )
        with (
            patch.object(sm, "ensure_schema_migrations_table", side_effect=denied),
            patch.object(sm, "warn_pending_migrations") as warn,
            self.assertLogs("app.db", level="WARNING") as captured,
            get_conn() as conn,
        ):
            _check_schema_migrations_ledger(conn, warn=True)
        warn.assert_not_called()
        text = "\n".join(captured.output)
        self.assertIn("无 CREATE 权限", text)
        self.assertIn("scripts/migrate_schema.py", text)
        self.assertNotIn("Traceback", text)

    def test_other_ddl_failure_logs_traceback_and_continues(self):
        with (
            patch.object(
                sm, "ensure_schema_migrations_table", side_effect=RuntimeError("boom")
            ),
            patch.object(sm, "warn_pending_migrations") as warn,
            self.assertLogs("app.db", level="WARNING") as captured,
            get_conn() as conn,
        ):
            _check_schema_migrations_ledger(conn, warn=True)
        warn.assert_not_called()
        self.assertIn("Traceback", "\n".join(captured.output))

    def test_warn_false_skips_pending_scan(self):
        with (
            patch.object(sm, "warn_pending_migrations") as warn,
            get_conn() as conn,
        ):
            _check_schema_migrations_ledger(conn, warn=False)
            self.assertTrue(table_columns(conn, "schema_migrations"))
        warn.assert_not_called()

    def test_pending_scan_failure_does_not_escape(self):
        with (
            patch.object(sm, "warn_pending_migrations", side_effect=RuntimeError("x")),
            self.assertLogs("app.db", level="WARNING"),
            get_conn() as conn,
        ):
            _check_schema_migrations_ledger(conn, warn=True)

    def test_is_permission_error(self):
        self.assertTrue(sm.is_permission_error(OperationalError(1142, "denied")))
        self.assertTrue(sm.is_permission_error(RuntimeError("(1044, 'Access denied')")))
        self.assertFalse(sm.is_permission_error(RuntimeError("connection reset")))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    unittest.main()
