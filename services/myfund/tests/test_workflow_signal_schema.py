"""Run status migrations: legacy checks, both dialects, and schema parity."""

import re
import sqlite3
import unittest
from unittest.mock import MagicMock, patch

from app import config
from app.db import _rebuild_automation_run_if_status_stale, get_conn
from app.db_engine import IntegrityError, OperationalError
from app.schema_mysql import AUTOMATION_RUN_STATUS_VALUES_SQL, MYSQL_SCHEMA
from app.schema_sqlite import SCHEMA
from app.workflow_signal_schema import migrate_mysql

LEGACY_VALUES = (
    "'success','partial','failed','running','waiting_user',"
    "'waiting_proposal','confirmed'"
)
STATUSES = {
    "success",
    "partial",
    "failed",
    "running",
    "waiting_user",
    "waiting_proposal",
    "confirmed",
    "silent",
    "no_hit",
    "insufficient_points",
}
OUTCOMES = {"success", "partial", "emergency"}


def check_values(sql, column):
    match = re.search(rf'\b{column}[`"]?\s+IN\s*\(([^)]+)\)', sql, re.IGNORECASE)
    if match is None:
        raise AssertionError(f"missing {column} check: {sql}")
    return set(re.findall(r"'([^']+)'", match[1]))


def run_ddl(schema):
    return schema.split("CREATE TABLE IF NOT EXISTS automation_run (", 1)[1].split(
        ";", 1
    )[0]


class SchemaContractTests(unittest.TestCase):
    def test_fresh_schemas_have_identical_status_and_outcome_values(self):
        for schema in (MYSQL_SCHEMA, SCHEMA):
            with self.subTest(mysql=schema is MYSQL_SCHEMA):
                self.assertEqual(check_values(run_ddl(schema), "status"), STATUSES)
                self.assertEqual(
                    check_values(run_ddl(schema), "outcome_status"), OUTCOMES
                )


class MysqlMigrationDialectTests(unittest.TestCase):
    def test_legacy_checks_use_full_schema_enum_and_are_idempotent(self):
        for mariadb, name in (
            (False, "automation_run_status_chk"),
            (True, "status"),
            (True, "automation_run_status_chk"),
        ):
            for silent in (False, True):
                with self.subTest(mariadb=mariadb, name=name, silent=silent):
                    conn = MagicMock()
                    values = LEGACY_VALUES + (",'silent'" if silent else "")
                    rows = [
                        {"name": name, "clause": f"(`status` in ({values}))"},
                        {
                            "name": "outcome_status",
                            "clause": "outcome_status IN ('success','partial','emergency')",
                        },
                        {"name": "unrelated", "clause": "warning <> 'silent'"},
                    ]

                    def execute(sql, mariadb=mariadb, rows=rows):
                        result = MagicMock()
                        if sql.startswith("SELECT VERSION"):
                            result.fetchone.return_value = {
                                "v": "10.11-MariaDB" if mariadb else "8.0.36"
                            }
                        elif sql.startswith("SELECT"):
                            result.fetchall.return_value = rows
                        else:
                            rows[0]["clause"] = (
                                f"status IN ({AUTOMATION_RUN_STATUS_VALUES_SQL})"
                            )
                        return result

                    conn.execute.side_effect = execute
                    with patch(
                        "app.db.table_columns", return_value={"sentinel_results"}
                    ):
                        migrate_mysql(conn)
                        migrate_mysql(conn)
                    alters = [
                        call.args[0]
                        for call in conn.execute.call_args_list
                        if call.args[0].startswith("ALTER")
                    ]
                    self.assertEqual(len(alters), 1, alters)
                    self.assertEqual(check_values(alters[0], "status"), STATUSES)
                    if mariadb and name == "status":
                        self.assertIn(
                            "MODIFY COLUMN status VARCHAR(32) NOT NULL", alters[0]
                        )
                    else:
                        drop = "DROP CONSTRAINT" if mariadb else "DROP CHECK"
                        self.assertIn(
                            f"{drop} `{name}`, ADD CONSTRAINT `{name}`", alters[0]
                        )

    def test_check_that_already_has_no_hit_still_adds_insufficient_points(self):
        conn = MagicMock()
        values = LEGACY_VALUES + ",'silent','no_hit'"
        rows = [
            {
                "name": "automation_run_status_chk",
                "clause": f"(`status` in ({values}))",
            }
        ]

        def execute(sql, rows=rows):
            result = MagicMock()
            if sql.startswith("SELECT VERSION"):
                result.fetchone.return_value = {"v": "8.0.36"}
            elif sql.startswith("SELECT"):
                result.fetchall.return_value = rows
            else:
                rows[0]["clause"] = f"status IN ({AUTOMATION_RUN_STATUS_VALUES_SQL})"
            return result

        conn.execute.side_effect = execute
        with patch("app.db.table_columns", return_value={"sentinel_results"}):
            migrate_mysql(conn)
            migrate_mysql(conn)
        alters = [
            call.args[0]
            for call in conn.execute.call_args_list
            if call.args[0].startswith("ALTER")
        ]
        self.assertEqual(len(alters), 1, alters)
        self.assertEqual(check_values(alters[0], "status"), STATUSES)
        self.assertIn("insufficient_points", alters[0])


class LocalMysqlMigrationTests(unittest.TestCase):
    """Real DDL/DML on a dedicated fixture table in myfund_test_local only."""

    def setUp(self):
        self.assertEqual(config.DB_ENGINE, "mysql")
        self.assertEqual(config.MYFUND_DB_NAME, "myfund_test_local")
        self.conn = self.enterContext(get_conn())
        self.assertEqual(
            self.conn.execute("SELECT DATABASE() AS db").fetchone()["db"],
            "myfund_test_local",
        )
        self.table = "workflow_signal_schema_test_run"
        self.addCleanup(self.conn.execute, f"DROP TABLE IF EXISTS {self.table}")

    def migrate(self):
        # Redirect the production migration (including metadata queries) to the
        # fixture table; every statement still executes on the real DB engine.
        class FixtureConnection:
            def execute(inner, sql):
                return self.conn.execute(sql.replace("automation_run", self.table))

        migrate_mysql(FixtureConnection())

    def ddl(self):
        return self.conn.execute(f"SHOW CREATE TABLE {self.table}").fetchone()["sql"]

    def assert_writable(self):
        for status in STATUSES:
            self.conn.execute(
                f"UPDATE {self.table} SET status = ?, outcome_status = NULL WHERE id = 1",
                (status,),
            )
        for outcome in OUTCOMES:
            self.conn.execute(
                f"UPDATE {self.table} SET status = 'no_hit', outcome_status = ? WHERE id = 1",
                (outcome,),
            )
        self.conn.execute(
            f"UPDATE {self.table} SET status = 'no_hit', outcome_status = NULL WHERE id = 1"
        )
        row = self.conn.execute(f"SELECT * FROM {self.table} WHERE id = 1").fetchone()
        self.assertEqual(row["status"], "no_hit")
        self.assertIsNone(row["outcome_status"])
        self.assertEqual(row["task_name"], "preserved")
        with self.assertRaises((IntegrityError, OperationalError)) as caught:
            self.conn.execute(
                f"UPDATE {self.table} SET status = 'invalid' WHERE id = 1"
            )
        self.assertIn(caught.exception.args[0], (3819, 4025))
        with self.assertRaises((IntegrityError, OperationalError)) as caught:
            self.conn.execute(
                f"UPDATE {self.table} SET outcome_status = 'no_hit' WHERE id = 1"
            )
        self.assertIn(caught.exception.args[0], (3819, 4025))

    def exercise_legacy(self, inline, silent=False):
        values = LEGACY_VALUES + (",'silent'" if silent else "")
        check = f"CHECK (status IN ({values}))"
        self.conn.execute(
            f"CREATE TABLE {self.table} (id BIGINT PRIMARY KEY, task_name TEXT, "
            f"status VARCHAR(32) NOT NULL {check if inline else ''}, "
            "outcome_status VARCHAR(16) NULL "
            "CHECK (outcome_status IN ('success','partial','emergency'))"
            + ("" if inline else f", CONSTRAINT {self.table}_status_chk {check}")
            + ")"
        )
        self.conn.execute(
            f"INSERT INTO {self.table} (id, task_name, status) VALUES (1, 'preserved', 'running')"
        )
        with self.assertRaises((IntegrityError, OperationalError)) as caught:
            self.conn.execute(f"UPDATE {self.table} SET status = 'no_hit' WHERE id = 1")
        self.assertIn(caught.exception.args[0], (3819, 4025))
        self.migrate()
        self.assert_writable()
        first_ddl = self.ddl()
        self.assertEqual(check_values(first_ddl, "status"), STATUSES)
        self.assertEqual(check_values(first_ddl, "outcome_status"), OUTCOMES)
        self.migrate()
        self.assertEqual(self.ddl(), first_ddl)
        self.assert_writable()

    def test_old_inline_constraint_without_silent(self):
        self.exercise_legacy(inline=True)

    def test_old_named_constraint_without_silent(self):
        self.exercise_legacy(inline=False)

    def test_old_inline_constraint_with_silent(self):
        self.exercise_legacy(inline=True, silent=True)

    def test_fresh_schema_accepts_no_hit_and_migration_is_noop(self):
        self.conn.execute("CREATE TABLE " + self.table + " (" + run_ddl(MYSQL_SCHEMA))
        self.conn.execute(
            f"INSERT INTO {self.table} (id, task_name, status) VALUES (1, 'preserved', 'no_hit')"
        )
        first_ddl = self.ddl()
        self.migrate()
        self.migrate()
        self.assertEqual(self.ddl(), first_ddl)
        self.assert_writable()


class SqliteMigrationTests(unittest.TestCase):
    def test_legacy_constraint_without_silent_is_rebuilt_idempotently(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute(
            "CREATE TABLE automation_run (id INTEGER PRIMARY KEY, "
            f"status TEXT NOT NULL CHECK (status IN ({LEGACY_VALUES})), "
            "outcome_status TEXT CHECK (outcome_status IN ('success','partial','emergency')))"
        )
        conn.execute("INSERT INTO automation_run (id, status) VALUES (1, 'running')")
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("UPDATE automation_run SET status = 'no_hit' WHERE id = 1")
        for _ in range(2):
            _rebuild_automation_run_if_status_stale(conn)
            conn.execute(
                "UPDATE automation_run SET status = 'no_hit', outcome_status = NULL WHERE id = 1"
            )
            self.assertEqual(
                conn.execute(
                    "SELECT status, outcome_status FROM automation_run"
                ).fetchone(),
                ("no_hit", None),
            )
            ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'automation_run'"
            ).fetchone()[0]
            self.assertEqual(check_values(ddl, "status"), STATUSES)
            self.assertEqual(check_values(ddl, "outcome_status"), OUTCOMES)

    def test_no_hit_without_insufficient_points_is_rebuilt(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        values = LEGACY_VALUES + ",'silent','no_hit'"
        conn.execute(
            "CREATE TABLE automation_run (id INTEGER PRIMARY KEY, "
            "task_id INTEGER, user_id INTEGER, task_name TEXT, "
            f"status TEXT NOT NULL CHECK (status IN ({values})), "
            "trigger TEXT NOT NULL DEFAULT 'schedule', "
            "sentinel_results TEXT, "
            "outcome_status TEXT CHECK (outcome_status IN ('success','partial','emergency')))"
        )
        conn.execute(
            "INSERT INTO automation_run (id, task_name, status, sentinel_results) "
            "VALUES (1, 'preserved', 'no_hit', '[{\"kind\":\"gate\"}]')"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "UPDATE automation_run SET status = 'insufficient_points' WHERE id = 1"
            )
        _rebuild_automation_run_if_status_stale(conn)
        _rebuild_automation_run_if_status_stale(conn)
        conn.execute(
            "UPDATE automation_run SET status = 'insufficient_points' WHERE id = 1"
        )
        row = conn.execute(
            "SELECT status, task_name, sentinel_results FROM automation_run"
        ).fetchone()
        self.assertEqual(row[0], "insufficient_points")
        self.assertEqual(row[1], "preserved")
        self.assertIn("gate", row[2])
        ddl = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'automation_run'"
        ).fetchone()[0]
        self.assertEqual(check_values(ddl, "status"), STATUSES)
