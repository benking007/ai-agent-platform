"""Offline present-only reconciliation: SQLite and a synthetic MySQL catalog."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import importlib.util
import io
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import schema_migrations as sm


MODEL = "20261026_mybot_model_stream.sql"
PUSH = "20261027_mybot_web_push.sql"
OAUTH = "20261028_connector_notion_oauth.sql"
COMPACT = "20261103_mybot_transcript_compaction.sql"


def column(name, kind, nullable=False, default=None, extra=""):
    return {"COLUMN_NAME": name, "COLUMN_TYPE": kind, "IS_NULLABLE": "YES" if nullable else "NO",
            "COLUMN_DEFAULT": default, "EXTRA": extra}


def index(name, columns, unique=False):
    return [{"INDEX_NAME": name, "COLUMN_NAME": col, "SEQ_IN_INDEX": i,
             "NON_UNIQUE": 0 if unique else 1, "SUB_PART": None, "INDEX_TYPE": "BTREE"}
            for i, col in enumerate(columns, 1)]


def catalog():
    stamp = lambda name, update=False: column(name, "datetime", default="CURRENT_TIMESTAMP",
        extra="DEFAULT_GENERATED on update CURRENT_TIMESTAMP" if update else "DEFAULT_GENERATED")
    return {
        "model": ([column("catalog", "varchar(16)", default="myfund"),
                   column("enabled", "tinyint(1)", default="1"), column("is_default", "tinyint(1)", default="0")],
                  index("idx_model_catalog", ["catalog", "enabled", "is_default"])),
        "mybot_run": ([column("stream_json", "mediumtext", True), column("id", "bigint")], []),
        "mybot_model_pref": ([column("id", "bigint"), column("selected_key", "varchar(64)"),
                              stamp("updated_at")], index("PRIMARY", ["id"], True)),
        "mybot_push_subscription": ([column("id", "bigint", extra="auto_increment"),
            column("user_id", "bigint"), column("endpoint", "text"), column("endpoint_hash", "char(64)"),
            column("p256dh", "varchar(255)"), column("auth", "varchar(255)"),
            stamp("created_at"), stamp("updated_at", True)],
            index("PRIMARY", ["id"], True) + index("uq_mybot_push_endpoint", ["endpoint_hash"], True)
            + index("idx_mybot_push_sub_user", ["user_id"])),
        "mybot_push_pref": ([column("user_id", "bigint"), column("all_finishes", "tinyint(1)", default="0"),
                             stamp("updated_at", True)], index("PRIMARY", ["user_id"], True)),
        "connector_oauth_client": ([column("slug", "varchar(64)"), column("client_id", "varchar(255)"),
            column("client_secret_enc", "text"), column("redirect_uri", "varchar(512)", default=""),
            column("created_at", "varchar(32)", default="")], index("PRIMARY", ["slug"], True)),
        "mybot_transcript_compaction": ([column("id", "bigint", extra="auto_increment"),
            column("user_id", "bigint"), column("bot_id", "bigint"), column("run_id", "bigint"),
            column("session_id", "bigint", True), column("scope", "varchar(16)"),
            column("source_digest", "varchar(64)"), column("summary", "longtext"),
            column("first_kept_entry_id", "bigint", True), column("cursor_exclusive", "bigint", True),
            column("tokens_before", "bigint"), column("reason", "varchar(128)"),
            column("source_json", "longtext"), stamp("created_at")],
            index("PRIMARY", ["id"], True)
            + index("uq_mybot_transcript_source", ["user_id", "bot_id", "run_id", "scope", "source_digest"], True)
            + index("idx_mybot_transcript_session", ["session_id", "id"])
            + index("idx_mybot_transcript_run", ["run_id", "id"])),
    }


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchall(self):
        return deepcopy(self.rows)


class FakeCatalog:
    def __init__(self, objects=None):
        self.objects = catalog() if objects is None else objects
        self.table_options = {name: {"ENGINE": "InnoDB", "TABLE_COLLATION": "utf8mb4_unicode_ci"}
                              for name in self.objects}
        self.queries = []

    def executescript_native(self, _sql):
        raise AssertionError("no migration execution allowed")

    def execute(self, sql, params=()):
        self.queries.append((sql, params))
        if not sql.startswith("SELECT "):
            raise AssertionError("probe attempted non-SELECT")
        table = params[0]
        if "information_schema.COLUMNS" in sql:
            return Rows(self.objects.get(table, ([], []))[0])
        if "information_schema.STATISTICS" in sql:
            return Rows(self.objects.get(table, ([], []))[1])
        if "information_schema.TABLES" in sql:
            metadata = self.table_options.get(table)
            return Rows([metadata] if metadata is not None else [])
        raise AssertionError("unexpected probe query: " + sql)


class FakeCursor(FakeCatalog):
    """DB-API cursor; only ledger mutations are ever accepted by the fake."""
    def __init__(self, objects=None, *, ledger_exists=False):
        super().__init__(objects)
        self.ledger_exists = ledger_exists
        self.ledger = {}
        self.description = []
        self.result = []
        self.rowcount = 0

    def _result(self, rows, names):
        self.description = [(name,) for name in names]
        self.result = [tuple(row[name] for name in names) if isinstance(row, dict) else row for row in rows]
        self.rowcount = len(rows)

    def execute(self, sql, params=()):
        self.queries.append((sql, params))
        if "information_schema.COLUMNS" in sql:
            self._result(self.objects.get(params[0], ([], []))[0],
                         ["COLUMN_NAME", "COLUMN_TYPE", "IS_NULLABLE", "COLUMN_DEFAULT", "EXTRA"])
        elif "information_schema.STATISTICS" in sql:
            self._result(self.objects.get(params[0], ([], []))[1],
                         ["INDEX_NAME", "COLUMN_NAME", "SEQ_IN_INDEX", "NON_UNIQUE", "SUB_PART", "INDEX_TYPE"])
        elif "SELECT ENGINE,TABLE_COLLATION FROM information_schema.TABLES" in sql:
            metadata = self.table_options.get(params[0])
            self._result([metadata] if metadata is not None else [], ["ENGINE", "TABLE_COLLATION"])
        elif "information_schema.TABLES" in sql:
            if "TABLE_NAME=%s" in sql:
                self._result([("schema_migrations",)] if self.ledger_exists else [], ["TABLE_NAME"])
            else:
                self._result([(name,) for name in self.objects], ["TABLE_NAME"])
        elif sql == "SELECT name, applied_at, applied_by FROM schema_migrations":
            if not self.ledger_exists:
                raise AssertionError("missing ledger must not be read")
            self._result([(name, "synthetic-time", info[0]) for name, info in sorted(self.ledger.items())],
                         ["name", "applied_at", "applied_by"])
        elif sql == sm.MYSQL_LEDGER_DDL:
            self.ledger_exists = True
            self.rowcount = 0
        elif sql.startswith("INSERT IGNORE INTO schema_migrations "):
            if not self.ledger_exists:
                raise AssertionError("ledger not created")
            self.rowcount = params[0] not in self.ledger
            self.ledger.setdefault(params[0], (params[1], params[2]))
        elif sql.startswith("DELETE FROM schema_migrations WHERE name = %s"):
            self.rowcount = params[0] in self.ledger
            self.ledger.pop(params[0], None)
        else:
            raise AssertionError("unexpected business/DDL query: " + sql)

    def fetchall(self):
        return list(self.result)

    def fetchone(self):
        return self.result[0] if self.result else None


class StrictMigrationProbeTests(unittest.TestCase):
    def test_reviewed_dynamic_and_create_only_files_require_complete_contract(self):
        for name in (MODEL, PUSH, OAUTH, COMPACT):
            with self.subTest(name=name):
                conn = FakeCatalog()
                self.assertEqual(sm.probe_migration_details(conn, sm.MIGRATIONS_DIR / name)["state"], "present")
                self.assertEqual(sm.probe_migration(conn, sm.MIGRATIONS_DIR / name), "present")
                self.assertTrue(all(sql.startswith("SELECT ") for sql, _ in conn.queries))

    def test_table_exists_but_missing_column_never_counts_as_applied(self):
        cases = [(MODEL, "model", "catalog"), (MODEL, "mybot_model_pref", "selected_key"),
                 (MODEL, "mybot_run", "stream_json"), (PUSH, "mybot_push_subscription", "auth"),
                 (PUSH, "mybot_push_pref", "all_finishes"), (OAUTH, "connector_oauth_client", "client_secret_enc"),
                 (COMPACT, "mybot_transcript_compaction", "source_json")]
        for name, table, absent in cases:
            with self.subTest(table=table, absent=absent):
                objects = catalog()
                columns, indexes = objects[table]
                objects[table] = ([row for row in columns if row["COLUMN_NAME"] != absent], indexes)
                result = sm.probe_migration_details(FakeCatalog(objects), sm.MIGRATIONS_DIR / name)
                self.assertEqual(result["state"], "missing")
                self.assertIn(f"missing column: {table}.{absent}", result["issues"])

    def test_wrong_types_defaults_nullable_or_update_trigger_are_not_present(self):
        for field, value in [("COLUMN_TYPE", "varchar(4)"), ("IS_NULLABLE", "YES"),
                             ("COLUMN_DEFAULT", "mybot")]:
            with self.subTest(field=field):
                objects = catalog()
                objects["model"][0][0][field] = value
                result = sm.probe_migration_details(FakeCatalog(objects), sm.MIGRATIONS_DIR / MODEL)
                self.assertEqual(result["state"], "missing")
        objects = catalog()
        objects["mybot_push_pref"][0][-1]["EXTRA"] = "DEFAULT_GENERATED"
        self.assertEqual(sm.probe_migration_details(FakeCatalog(objects), sm.MIGRATIONS_DIR / PUSH)["state"], "missing")

    def test_mysql_literal_null_is_not_a_sql_null_default(self):
        objects = catalog()
        objects["mybot_run"][0][0]["COLUMN_DEFAULT"] = "NULL"
        result = sm.probe_migration_details(FakeCatalog(objects), sm.MIGRATIONS_DIR / MODEL)
        self.assertEqual(result["state"], "missing")
        self.assertIn("incompatible column: mybot_run.stream_json", result["issues"])

    def test_mysql_default_text_retains_literal_quotes(self):
        objects = catalog()
        objects["model"][0][0]["COLUMN_DEFAULT"] = "'myfund'"
        result = sm.probe_migration_details(FakeCatalog(objects), sm.MIGRATIONS_DIR / MODEL)
        self.assertEqual(result["state"], "missing")
        self.assertIn("incompatible column: model.catalog", result["issues"])

    def test_named_index_must_have_exact_order_uniqueness_and_no_prefix(self):
        for mutation in ("missing", "order", "unique", "prefix"):
            with self.subTest(mutation=mutation):
                objects = catalog()
                rows = objects["model"][1]
                if mutation == "missing":
                    rows.clear()
                elif mutation == "order":
                    rows[0]["COLUMN_NAME"], rows[1]["COLUMN_NAME"] = rows[1]["COLUMN_NAME"], rows[0]["COLUMN_NAME"]
                elif mutation == "unique":
                    for row in rows:
                        row["NON_UNIQUE"] = 0
                else:
                    rows[0]["SUB_PART"] = 8
                self.assertEqual(sm.probe_migration_details(FakeCatalog(objects), sm.MIGRATIONS_DIR / MODEL)["state"], "missing")

    def test_bad_primary_or_compaction_unique_key_is_not_present(self):
        for name, table, idx in [(MODEL, "mybot_model_pref", "PRIMARY"),
                                 (COMPACT, "mybot_transcript_compaction", "uq_mybot_transcript_source")]:
            with self.subTest(name=name):
                objects = catalog()
                for row in objects[table][1]:
                    if row["INDEX_NAME"] == idx:
                        row["NON_UNIQUE"] = 1
                self.assertEqual(sm.probe_migration_details(FakeCatalog(objects), sm.MIGRATIONS_DIR / name)["state"], "missing")

    def test_created_tables_require_innodb_and_declared_utf8mb4_collation(self):
        for name, table in [(MODEL, "mybot_model_pref"), (PUSH, "mybot_push_subscription"),
                            (PUSH, "mybot_push_pref"), (OAUTH, "connector_oauth_client"),
                            (COMPACT, "mybot_transcript_compaction")]:
            for mutation in ("missing", "engine", "charset", "collation"):
                with self.subTest(table=table, mutation=mutation):
                    conn = FakeCatalog()
                    if mutation == "missing":
                        del conn.table_options[table]
                    elif mutation == "engine":
                        conn.table_options[table]["ENGINE"] = "MyISAM"
                    elif mutation == "charset":
                        conn.table_options[table]["TABLE_COLLATION"] = "utf8_general_ci"
                    else:
                        conn.table_options[table]["TABLE_COLLATION"] = "utf8mb4_0900_ai_ci"
                    self.assertEqual(sm.probe_migration_details(conn, sm.MIGRATIONS_DIR / name)["state"], "missing")

    def test_model_stream_does_not_impose_new_table_storage_on_altered_old_tables(self):
        conn = FakeCatalog()
        for table in ("model", "mybot_run"):
            conn.table_options[table] = {"ENGINE": "MyISAM", "TABLE_COLLATION": "utf8_general_ci"}
        self.assertEqual(sm.probe_migration_details(conn, sm.MIGRATIONS_DIR / MODEL)["state"], "present")
        checked_storage = [params[0] for sql, params in conn.queries if "SELECT ENGINE,TABLE_COLLATION" in sql]
        self.assertEqual(checked_storage, ["mybot_model_pref"])

    def test_changed_sql_including_new_update_cannot_inherit_reviewed_proof(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / MODEL
            path.write_bytes((sm.MIGRATIONS_DIR / MODEL).read_bytes() + b"\nUPDATE model SET catalog='mybot';\n")
            conn = FakeCatalog()
            self.assertEqual(sm.probe_migration_details(conn, path)["state"], "changed")
            self.assertEqual(sm.probe_migration(conn, path), "unknown")
            self.assertEqual(conn.queries, [])

    def test_unreviewed_data_updates_and_dynamic_sql_remain_unknown(self):
        conn = FakeCatalog()
        policy = sm.MIGRATIONS_DIR / "20261030_mybot_model_policy.sql"
        self.assertEqual(sm.probe_migration_details(conn, policy)["state"], "unknown")
        self.assertEqual(sm.probe_migration(conn, policy), "unknown")
        self.assertEqual(conn.queries, [])

    def test_catalog_denial_is_unknown_and_never_repaired(self):
        conn = FakeCatalog()
        with patch.object(conn, "execute", side_effect=RuntimeError("synthetic permission denied")):
            result = sm.probe_migration_details(conn, sm.MIGRATIONS_DIR / MODEL)
        self.assertEqual(result["state"], "unknown")

    def test_sqlite_probe_checks_real_shapes_and_performs_no_write(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.executescript("""
CREATE TABLE model (catalog VARCHAR(16) NOT NULL DEFAULT 'myfund', enabled INTEGER, is_default INTEGER);
CREATE INDEX idx_model_catalog ON model(catalog,enabled,is_default);
CREATE TABLE mybot_model_pref(id BIGINT NOT NULL PRIMARY KEY,selected_key VARCHAR(64) NOT NULL,updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE mybot_run(stream_json TEXT NULL);
""")
        statements = []
        conn.set_trace_callback(statements.append)
        verified = sm.probe_migration_details(conn, sm.MIGRATIONS_DIR / MODEL)
        self.assertEqual(verified["state"], "unknown")
        self.assertIn("InnoDB", verified["issues"][0])
        self.assertTrue(all(sql.startswith("PRAGMA ") for sql in statements))
        conn.set_trace_callback(None)
        conn.execute("DROP INDEX idx_model_catalog")
        conn.execute("CREATE INDEX idx_model_catalog ON model(enabled,catalog,is_default)")
        self.assertEqual(sm.probe_migration_details(conn, sm.MIGRATIONS_DIR / MODEL)["state"], "missing")

    def test_sqlite_does_not_claim_mysql_only_update_semantics_are_verified(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript("""
CREATE TABLE mybot_push_subscription (
 id INTEGER PRIMARY KEY, user_id BIGINT NOT NULL, endpoint TEXT NOT NULL,
 endpoint_hash CHAR(64) NOT NULL, p256dh VARCHAR(255) NOT NULL, auth VARCHAR(255) NOT NULL,
 created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP);
""")
        result = sm.probe_migration_details(conn, sm.MIGRATIONS_DIR / PUSH)
        self.assertEqual(result["state"], "unknown")
        self.assertIn("ON UPDATE", result["issues"][0])


class LedgerReconciliationCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parents[1] / "scripts" / "migrate_schema.py"
        spec = importlib.util.spec_from_file_location("myfund_migration_cli_offline", path)
        cls.cli = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, {"MYFUND_ALLOW_PROD_DB_NAME": "0"}):
            spec.loader.exec_module(cls.cli)

    def args(self, **changes):
        values = dict(list_migrations=False, mark_applied=None, unmark_applied=None,
                      mark_present=None, reconcile_ledger=False, note=None)
        return SimpleNamespace(**{**values, **changes})

    def run_command(self, cursor, args):
        stream = io.StringIO()
        with redirect_stdout(stream):
            result = self.cli._ledger_command(cursor, args, "synthetic-dba")
        return result, stream.getvalue()

    def test_list_is_read_only_even_when_ledger_does_not_exist(self):
        cursor = FakeCursor(ledger_exists=False)
        rc, output = self.run_command(cursor, self.args(list_migrations=True))
        self.assertEqual(rc, 0)
        self.assertIn("PENDING", output)
        self.assertFalse(cursor.ledger_exists)
        self.assertTrue(all(sql.startswith("SELECT ") for sql, _ in cursor.queries))

    def test_reconcile_only_reviewed_four_and_is_idempotent(self):
        cursor = FakeCursor()
        rc, output = self.run_command(cursor, self.args(reconcile_ledger=True))
        self.assertEqual(rc, 0)
        self.assertEqual(set(cursor.ledger), {MODEL, PUSH, OAUTH, COMPACT})
        self.assertIn("[present] " + MODEL, output)
        cursor.queries.clear()
        rc, _ = self.run_command(cursor, self.args(reconcile_ledger=True))
        self.assertEqual(rc, 0)
        self.assertTrue(all(sql.startswith("SELECT ") for sql, _ in cursor.queries))

    def test_mixed_present_missing_unknown_changed_only_marks_verified_present(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            for name in (MODEL, PUSH, OAUTH, COMPACT):
                (directory / name).write_bytes((sm.MIGRATIONS_DIR / name).read_bytes())
            (directory / OAUTH).write_text("CREATE TABLE IF NOT EXISTS connector_oauth_client(id INT);", encoding="utf-8")
            unknown = "20269999_unreviewed.sql"
            (directory / unknown).write_text("UPDATE model SET catalog='mybot';", encoding="utf-8")
            objects = catalog()
            objects["model"][1].clear()
            cursor = FakeCursor(objects)
            names = [MODEL, PUSH, OAUTH, unknown]
            with patch.object(sm, "MIGRATIONS_DIR", directory), patch.object(self.cli, "MIGRATIONS_DIR", directory):
                rc, output = self.run_command(cursor, self.args(mark_present=names))
        self.assertEqual(rc, 1)
        self.assertEqual(set(cursor.ledger), {PUSH})
        for state in ("present", "missing", "unknown", "changed"):
            self.assertIn("[" + state + "]", output)
        self.assertTrue(all(sql.startswith(("SELECT ", "INSERT IGNORE INTO schema_migrations "))
                            or sql == sm.MYSQL_LEDGER_DDL for sql, _ in cursor.queries))

    def test_no_verified_present_does_not_create_ledger(self):
        cursor = FakeCursor(objects={})
        rc, _ = self.run_command(cursor, self.args(reconcile_ledger=True))
        self.assertEqual(rc, 1)
        self.assertFalse(cursor.ledger_exists)
        self.assertEqual(cursor.ledger, {})
        self.assertTrue(all(sql.startswith("SELECT ") for sql, _ in cursor.queries))

    def test_wrong_created_table_engine_or_charset_does_not_mark_present(self):
        for field, value in (("ENGINE", "MyISAM"), ("TABLE_COLLATION", "utf8_general_ci")):
            with self.subTest(field=field):
                cursor = FakeCursor()
                cursor.table_options["mybot_transcript_compaction"][field] = value
                rc, output = self.run_command(cursor, self.args(mark_present=[COMPACT]))
                self.assertEqual(rc, 1)
                self.assertEqual(cursor.ledger, {})
                self.assertFalse(cursor.ledger_exists)
                self.assertIn("incompatible table engine/collation", output)

    def test_unknown_filename_is_rejected_before_any_ddl(self):
        cursor = FakeCursor()
        rc, _ = self.run_command(cursor, self.args(mark_present=["not_a_file.sql'; DROP TABLE model;"]))
        self.assertEqual(rc, 2)
        self.assertFalse(cursor.ledger_exists)

    def test_notes_and_names_remain_bound_parameters(self):
        cursor = FakeCursor()
        note = "ticket ' ; UPDATE model SET catalog='evil'; --"
        rc, _ = self.run_command(cursor, self.args(mark_present=[MODEL], note=note))
        self.assertEqual(rc, 0)
        self.assertEqual(cursor.ledger[MODEL][1], note)
        inserts = [(sql, params) for sql, params in cursor.queries if sql.startswith("INSERT ")]
        self.assertEqual(len(inserts), 1)
        self.assertNotIn(note, inserts[0][0])
        self.assertEqual(inserts[0][1], (MODEL, "synthetic-dba", note))

    def test_modes_cannot_fall_through_to_full_migration_or_connect(self):
        cases = [["--reconcile-ledger", "--table", "model"], ["--mark-present", MODEL, "--dry-run"],
                 ["--list-migrations", "--mark-applied", MODEL], ["--verify-only", "--reconcile-ledger"]]
        for arguments in cases:
            with self.subTest(arguments=arguments), patch("pymysql.connect") as connect, \
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    self.cli.main(arguments)
                self.assertEqual(error.exception.code, 2)
                connect.assert_not_called()

    def test_real_cli_list_and_verify_execute_only_catalog_selects(self):
        for arguments in (["--list-migrations"], ["--verify-only"]):
            with self.subTest(arguments=arguments):
                cursor = FakeCursor()
                connection = SimpleNamespace(cursor=lambda: cursor, close=lambda: None)
                with patch.dict(os.environ, {"MYFUND_DBA_HOST": "offline.invalid", "MYFUND_DBA_USER": "fake",
                        "MYFUND_DBA_PASSWORD": "synthetic-only", "MYFUND_DBA_NAME": "myfund_test_offline"}), \
                        patch("pymysql.connect", return_value=connection), redirect_stdout(io.StringIO()):
                    self.cli.main(arguments)
                self.assertTrue(all(sql.startswith("SELECT ") for sql, _ in cursor.queries))
                self.assertFalse(cursor.ledger_exists)


if __name__ == "__main__":
    unittest.main()
