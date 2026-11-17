# -*- coding: utf-8 -*-
"""连接层 / 方言 / 时区回归（走 myfund_test）。"""
from __future__ import annotations

import os
import re
import tempfile
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

os.environ.setdefault("DB_ENGINE", "mysql")
os.environ.setdefault("MYFUND_DB_NAME", "myfund_test")
os.environ.setdefault("MYFUND_TEST_RESET", "1")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
os.environ["DB_PATH"] = _db.name

from app import config  # noqa: E402
from app.chat_gate_config import ensure_chat_gate_config_tables  # noqa: E402
from app.db import (  # noqa: E402
    _assert_reset_target_is_test_db,
    _mysql_legacy_core_ready,
    get_conn,
    init_db,
    is_mysql,
    table_columns,
)
from app.db_engine import (  # noqa: E402
    MysqlConnection,
    OperationalError,
    _connect_kwargs,
    _raw_connect,
    _resolve_lastrowid,
    adapt_sql,
    get_mysql_conn,
    reset_pool,
    warm_pool,
)


class PoolWarmupTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_pool()
        self.addCleanup(reset_pool)

    @staticmethod
    def _config():
        return SimpleNamespace(
            MYFUND_DB_HOST="127.0.0.1",
            MYFUND_DB_PORT=3306,
            MYFUND_DB_USER="test",
            MYFUND_DB_PASSWORD="test",
            MYFUND_DB_NAME="myfund_test",
        )

    def test_warm_pool_is_idempotent_and_connection_remains_acquirable(self):
        cfg = self._config()
        raw = MagicMock()

        with patch("app.db_engine._raw_connect", return_value=raw) as connect:
            self.assertTrue(warm_pool(cfg))
            self.assertTrue(warm_pool(cfg))
            conn = get_mysql_conn(cfg)
            self.assertIs(conn._raw, raw)
            conn.close()

        connect.assert_called_once_with(cfg)

    def test_warm_pool_failure_is_logged_and_does_not_escape(self):
        cfg = self._config()
        with (
            patch("app.db_engine._raw_connect", side_effect=RuntimeError("offline")),
            self.assertLogs("app.db_engine", level="WARNING") as captured,
        ):
            self.assertFalse(warm_pool(cfg))

        self.assertTrue(any("warmup failed" in line for line in captured.output))


class SessionSqlModeGuardTests(unittest.TestCase):
    @staticmethod
    def _raw_with_mode(mode: str) -> MagicMock:
        raw = MagicMock()
        raw.cursor.return_value.fetchone.return_value = (mode,)
        return raw

    def test_connection_with_required_modes_is_returned(self):
        raw = self._raw_with_mode(
            "STRICT_TRANS_TABLES,PIPES_AS_CONCAT,ANSI_QUOTES,NO_ENGINE_SUBSTITUTION"
        )
        with patch("app.db_engine.pymysql.connect", return_value=raw):
            self.assertIs(_raw_connect(PoolWarmupTests._config()), raw)
        raw.close.assert_not_called()

    def test_connection_missing_modes_is_closed_and_rejected(self):
        for mode in ("STRICT_TRANS_TABLES,ANSI_QUOTES", "PIPES_AS_CONCAT", ""):
            raw = self._raw_with_mode(mode)
            with self.subTest(mode=mode), patch(
                "app.db_engine.pymysql.connect", return_value=raw
            ):
                with self.assertRaisesRegex(OperationalError, "sql_mode"):
                    _raw_connect(PoolWarmupTests._config())
                raw.close.assert_called_once()


class ResetTargetGuardTests(unittest.TestCase):
    """P0 事故回归：MYFUND_TEST_RESET 触发 TRUNCATE 前必须确认目标是测试库。

    2026-08-31 事故：cursor 裸跑全量 pytest（非 run_tests.sh），环境变量串扰导致
    init_db 对生产库 myfund 执行 TRUNCATE，user/chat_session/automation_run 等 24 表被清。
    """

    def _set_db_name(self, name: str):
        prev = config.MYFUND_DB_NAME
        config.MYFUND_DB_NAME = name
        self.addCleanup(lambda: setattr(config, "MYFUND_DB_NAME", prev))

    def test_production_db_name_rejected(self):
        self._set_db_name("myfund")
        with self.assertRaises(RuntimeError):
            _assert_reset_target_is_test_db()

    def test_remote_test_db_allowed(self):
        self._set_db_name("myfund_test")
        _assert_reset_target_is_test_db()  # 不应抛

    def test_local_test_db_allowed(self):
        self._set_db_name("myfund_test_local")
        _assert_reset_target_is_test_db()  # 不应抛

    def test_other_production_like_name_rejected(self):
        self._set_db_name("fin-data")
        with self.assertRaises(RuntimeError):
            _assert_reset_target_is_test_db()

    def test_empty_name_rejected(self):
        self._set_db_name("")
        with self.assertRaises(RuntimeError):
            _assert_reset_target_is_test_db()


class DialectAdaptTests(unittest.TestCase):
    def test_connection_and_datetime_parameters_use_utc(self):
        kwargs = _connect_kwargs(config)
        self.assertIn("time_zone='+00:00'", kwargs["init_command"])
        conn = MysqlConnection(MagicMock())
        tokyo = datetime(2026, 9, 1, 18, 30, tzinfo=ZoneInfo("Asia/Tokyo"))

        self.assertEqual(
            conn._bind_args((tokyo,)),
            (datetime(2026, 9, 1, 9, 30),),
        )

    def test_mysql_rolling_mode_requires_legacy_core_tables(self):
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [
            (name,)
            for name in (
                "user",
                "model",
                "task_template",
                "automation_task",
                "automation_run",
            )
        ]
        self.assertTrue(_mysql_legacy_core_ready(conn))
        conn.execute.return_value.fetchall.return_value = [("user",)]
        self.assertFalse(_mysql_legacy_core_ready(conn))

    def test_deadlock_is_not_retried_as_an_isolated_statement(self):
        raw = MagicMock()
        conn = MysqlConnection(raw)
        error = OperationalError(1213, "deadlock")
        with patch.object(conn, "_run_once", side_effect=error) as run_once:
            with self.assertRaises(OperationalError):
                conn._run("UPDATE account SET balance = balance - 1")
        run_once.assert_called_once()
        raw.rollback.assert_not_called()

    def test_qmark_and_insert_ignore(self):
        sql = adapt_sql("INSERT OR IGNORE INTO t (a) VALUES (?, ?)")
        self.assertIn("INSERT IGNORE", sql)
        self.assertIn("%s", sql)
        self.assertNotIn("?", sql)

    def test_on_conflict_update(self):
        sql = adapt_sql(
            "INSERT INTO quote_cache (symbol, name) VALUES (?, ?) "
            "ON CONFLICT(symbol) DO UPDATE SET name = excluded.name"
        )
        self.assertIn("ON DUPLICATE KEY UPDATE", sql)
        self.assertIn("VALUES(name)", sql)

    def test_on_conflict_nothing(self):
        sql = adapt_sql(
            "INSERT INTO fund_estimate_error(code, date) VALUES (?, ?) "
            "ON CONFLICT(code, date) DO NOTHING"
        )
        self.assertIn("INSERT IGNORE", sql)
        self.assertNotIn("ON CONFLICT", sql)

    def test_datetime_now(self):
        sql = adapt_sql("UPDATE chat_session SET updated_at = datetime('now') WHERE id = ?")
        self.assertIn("NOW()", sql)
        self.assertIn("%s", sql)

    def test_where_key_in_not_confused_with_index(self):
        sql = adapt_sql("SELECT `key` FROM task_template WHERE key IN ('W1', 'W2') GROUP BY key")
        self.assertIn("WHERE `key` IN", sql)
        self.assertNotIn("WHERE key IN", sql)

    def test_like_literal_percent_is_escaped(self):
        sql = adapt_sql("SELECT COUNT(*) FROM user WHERE username LIKE '%stats%'")
        self.assertIn("%%stats%%", sql)

    def test_pipe_concat_placeholder_survives(self):
        sql = adapt_sql(
            "UPDATE automation_task SET prompt = COALESCE(prompt, '') || ? WHERE id = ?"
        )
        self.assertIn("%s", sql)
        self.assertNotIn("?", sql)

    def test_pipe_concat_becomes_concat(self):
        cases = {
            "INSERT INTO t (k, a) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET a = excluded.a || 'x'": (
                "INSERT INTO t (k, a) VALUES (%s, %s) "
                "ON DUPLICATE KEY UPDATE a = CONCAT(VALUES(a), 'x')"
            ),
            "INSERT INTO t (k, a) VALUES (?, ?) ON CONFLICT(k) DO UPDATE "
            "SET a = COALESCE(t.a, '') || char(10) || excluded.a": (
                "INSERT INTO t (k, a) VALUES (%s, %s) ON DUPLICATE KEY UPDATE "
                "a = CONCAT(COALESCE(t.a, ''), char(10), VALUES(a))"
            ),
            "UPDATE automation_task SET prompt = COALESCE(prompt, '') || ? WHERE id = ?": (
                "UPDATE automation_task SET prompt = CONCAT(COALESCE(prompt, ''), %s) "
                "WHERE id = %s"
            ),
            "UPDATE notification_outbox SET idempotency_key = 'legacy-' || id WHERE note = 'a||b'": (
                "UPDATE notification_outbox SET idempotency_key = CONCAT('legacy-', id) "
                "WHERE note = 'a||b'"
            ),
            "SELECT name FROM t WHERE name LIKE '%' || ? || '%'": (
                "SELECT name FROM t WHERE name LIKE CONCAT('%%', %s, '%%')"
            ),
            "SELECT (a || b) || `c`, f(g(h), 1) || 2 FROM t": (
                "SELECT CONCAT((CONCAT(a, b)), `c`), CONCAT(f(g(h), 1), 2) FROM t"
            ),
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(adapt_sql(source), expected)

    def test_pipe_with_unrecognised_operand_is_left_for_sql_mode(self):
        sql = adapt_sql("SELECT CASE WHEN a THEN 'x' ELSE 'y' END || 'z' FROM t")
        self.assertEqual(sql, "SELECT CASE WHEN a THEN 'x' ELSE 'y' END || 'z' FROM t")

    def test_double_quoted_identifier_is_untouched(self):
        sql = adapt_sql('SELECT template_body FROM agent_prompt_templates WHERE "key" = ?')
        self.assertEqual(
            sql, 'SELECT template_body FROM agent_prompt_templates WHERE "key" = %s'
        )

    def test_adapt_sql_wraps_text_literal_default(self):
        """SQLite ``TEXT DEFAULT ''`` 在 MySQL 8.0 必须变成表达式 DEFAULT ('')，否则 1101。"""
        sql = adapt_sql(
            "CREATE TABLE t (id INTEGER PRIMARY KEY, detail TEXT NOT NULL DEFAULT '')"
        )
        self.assertIn("DEFAULT ('')", sql)
        self.assertNotRegex(sql, r"TEXT\s+NOT\s+NULL\s+DEFAULT\s+''")

    def test_mysql_schema_text_columns_have_no_default(self):
        from app.schema_mysql import MYSQL_SCHEMA

        self.assertNotRegex(
            MYSQL_SCHEMA,
            r"\bTEXT\b[^,;]*\bDEFAULT\b",
        )

    def test_strategy_platform_mysql_schema_contract(self):
        from app.schema_mysql import MYSQL_SCHEMA, MYSQL_TABLES

        def table_ddl(table: str) -> str:
            match = re.search(
                rf"CREATE TABLE IF NOT EXISTS {table}\s*\((.*?)\)\s*ENGINE=",
                MYSQL_SCHEMA,
                re.DOTALL,
            )
            self.assertIsNotNone(match, table)
            return match.group(1) if match else ""

        required_tables = {
            "agent_prompt_templates",
            "portfolio",
            "portfolio_snapshot",
            "strategy",
            "strategy_revision",
            "strategy_binding",
            "strategy_evaluation",
        }
        self.assertEqual(len(MYSQL_TABLES), len(set(MYSQL_TABLES)))
        created_tables = set(
            re.findall(
                r"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+`?([A-Za-z0-9_]+)`?",
                MYSQL_SCHEMA,
                re.IGNORECASE,
            )
        )
        self.assertEqual(set(MYSQL_TABLES), created_tables)
        self.assertTrue(required_tables.issubset(MYSQL_TABLES))
        for table in required_tables:
            self.assertTrue(table_ddl(table))
        prompt_ddl = table_ddl("agent_prompt_templates")
        for column in (
            "key",
            "name",
            "applicable_types",
            "template_body",
            "enabled",
            "version",
            "updated_at",
        ):
            self.assertRegex(prompt_ddl, rf"\b{column}\b")
        task_ddl = table_ddl("automation_task")
        for column in ("strategy_id", "strategy_revision_id", "portfolio_id"):
            self.assertRegex(task_ddl, rf"\b{column}\b")
        run_ddl = table_ddl("automation_run")
        for column in (
            "strategy_id",
            "strategy_revision_id",
            "portfolio_snapshot_id",
            "strategy_hash",
        ):
            self.assertRegex(run_ddl, rf"\b{column}\b")

    def test_strategy_evaluation_insert_ignore_is_mysql_compatible(self):
        sql = adapt_sql(
            "INSERT OR IGNORE INTO strategy_evaluation "
            "(user_id, run_id, strategy_revision_id, horizon) VALUES (?, ?, ?, ?)"
        )
        self.assertIn("INSERT IGNORE", sql)
        self.assertEqual(sql.count("%s"), 4)
        self.assertNotIn("?", sql)


@unittest.skipUnless(
    (os.getenv("DB_ENGINE") or "mysql") == "mysql",
    "需要 MySQL",
)
class MysqlConnTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        config.DB_ENGINE = "mysql"
        init_db()

    def test_engine(self):
        self.assertTrue(is_mysql())

    def test_timezone_utc(self):
        with get_conn() as conn:
            row = conn.execute("SELECT @@session.time_zone AS tz").fetchone()
            self.assertEqual(row["tz"], "+00:00")

    def test_autocommit_with_block(self):
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("tz_user", "x"),
            )
            uid = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("tz_user",)
            ).fetchone()["id"]
        with get_conn() as conn:
            row = conn.execute("SELECT id FROM user WHERE id = ?", (uid,)).fetchone()
            self.assertIsNotNone(row)

    def test_rollback_on_error(self):
        try:
            with get_conn() as conn:
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    ("rb_user", "x"),
                )
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        with get_conn() as conn:
            row = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("rb_user",)
            ).fetchone()
            self.assertIsNone(row)

    def test_lastrowid_and_ignore(self):
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("lr_user", "x"),
            )
            self.assertTrue(int(cur.lastrowid) > 0)
            cur2 = conn.execute(
                "INSERT OR IGNORE INTO user (username, password_hash) VALUES (?, ?)",
                ("lr_user", "y"),
            )
            self.assertEqual(int(cur2.rowcount or 0), 0)

    def test_pragma_table_info(self):
        with get_conn() as conn:
            cols = table_columns(conn, "user")
        self.assertIn("username", cols)
        self.assertIn("created_at", cols)

    def test_like_literal_percent_executes(self):
        with get_conn() as conn:
            n = conn.execute(
                "SELECT COUNT(*) FROM user WHERE username LIKE '%lr_%'"
            ).fetchone()[0]
        self.assertGreaterEqual(int(n), 0)

    def test_information_schema_via_sqlite_master(self):
        with get_conn() as conn:
            names = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
        self.assertIn("user", names)
        self.assertIn("watchlist_item", names)

    def test_chat_gate_tables_mysql_migration_is_idempotent(self):
        with get_conn() as conn:
            ensure_chat_gate_config_tables(conn)
            ensure_chat_gate_config_tables(conn)
            config_columns = table_columns(conn, "chat_gate_config")
            audit_columns = table_columns(conn, "chat_gate_config_audit")
        self.assertTrue(
            {"id", "payload", "updated_by", "updated_at"}.issubset(config_columns)
        )
        self.assertTrue(
            {
                "id",
                "config_key",
                "old_value",
                "new_value",
                "changed_by",
                "changed_at",
            }.issubset(audit_columns)
        )

    def test_reset_clears_rows_keeps_tables(self):
        import app.db as dbmod

        with get_conn() as conn:
            conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("reset_user", "x"),
            )
        dbmod._TEST_RESET_DONE = False
        dbmod._MYSQL_POST_DONE = False
        init_db()
        with get_conn() as conn:
            n = conn.execute(
                "SELECT COUNT(*) FROM user WHERE username = ?", ("reset_user",)
            ).fetchone()[0]
            names = [
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            ]
        self.assertEqual(int(n), 0)
        self.assertIn("user", names)
        self.assertIn("task_template", names)

    def test_insert_lastrowid_matches_row(self):
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("lid_user", "x"),
            )
            lid = int(cur.lastrowid)
            row = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("lid_user",)
            ).fetchone()
        self.assertGreater(lid, 0)
        self.assertEqual(int(row["id"]), lid)

    def test_lastrowid_not_stale_after_executemany(self):
        with get_conn() as conn:
            conn.executemany(
                "INSERT INTO model (key, name, backend, provider, base_url, api_key, "
                "timeout_sec, extra_config, price_per_1k_input, price_per_1k_output, "
                "thinking_level, step_reflect, enabled, sort_order, is_default) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        "stale_a",
                        "A",
                        "a",
                        "p",
                        "http://x",
                        "",
                        60,
                        "{}",
                        1,
                        2,
                        "high",
                        1,
                        1,
                        9,
                        0,
                    ),
                    (
                        "stale_b",
                        "B",
                        "b",
                        "p",
                        "http://x",
                        "",
                        60,
                        "{}",
                        1,
                        2,
                        "high",
                        1,
                        1,
                        10,
                        0,
                    ),
                ],
            )
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("lid_after_many", "x"),
            )
            lid = int(cur.lastrowid)
            row = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("lid_after_many",)
            ).fetchone()
        self.assertEqual(int(row["id"]), lid)

    def test_consecutive_users_lastrowid_increments(self):
        """连续建两个用户：lastrowid 对齐真实 id，且 AUTO_INCREMENT 递增。"""
        with get_conn() as conn:
            c1 = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("lid_seq_a", "x"),
            )
            id1 = int(c1.lastrowid)
            row1 = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("lid_seq_a",)
            ).fetchone()
            c2 = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("lid_seq_b", "x"),
            )
            id2 = int(c2.lastrowid)
            row2 = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("lid_seq_b",)
            ).fetchone()
        self.assertGreater(id1, 0)
        self.assertEqual(int(row1["id"]), id1)
        self.assertEqual(int(row2["id"]), id2)
        self.assertEqual(id2, id1 + 1)

    def test_lastrowid_after_select_on_same_conn(self):
        with get_conn() as conn:
            conn.execute("SELECT id FROM user LIMIT 1")
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("lid_after_sel", "x"),
            )
            lid = int(cur.lastrowid)
            row = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("lid_after_sel",)
            ).fetchone()
        self.assertEqual(int(row["id"]), lid)

    def test_sqlite_pipe_concat_appends_text(self):
        """SQLite || 在 MySQL 需 PIPES_AS_CONCAT，否则会按 OR 把文本转 DOUBLE（1292）。"""
        with get_conn() as conn:
            uid = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash, display_name) "
                    "VALUES (?, ?, ?)",
                    ("lid_pipe", "x", "前"),
                ).lastrowid
            )
            conn.execute(
                "UPDATE user SET display_name = COALESCE(display_name, '') || ? "
                "WHERE id = ?",
                ("后", uid),
            )
            row = conn.execute(
                "SELECT display_name FROM user WHERE id = ?", (uid,)
            ).fetchone()
        self.assertEqual(row["display_name"], "前后")

    def test_session_has_required_sql_modes(self):
        with get_conn() as conn:
            mode = conn.execute("SELECT @@SESSION.sql_mode AS m").fetchone()["m"]
        self.assertIn("PIPES_AS_CONCAT", mode)
        self.assertIn("ANSI_QUOTES", mode)

    def test_upsert_pipe_concat_does_not_need_pipes_as_concat(self):
        """excluded.x || ... 必须被改写成 CONCAT，关掉 PIPES_AS_CONCAT 后结果仍是拼接。"""
        upsert = (
            "INSERT INTO pipe_upsert (k, a) VALUES (?, ?) "
            "ON CONFLICT(k) DO UPDATE SET a = COALESCE(pipe_upsert.a, '') || '|' || excluded.a"
        )
        for label, mode_sql in (
            ("session_mode", None),
            ("no_pipes_as_concat", "SET SESSION sql_mode = REPLACE(@@SESSION.sql_mode, 'PIPES_AS_CONCAT', '')"),
        ):
            with self.subTest(mode=label), get_conn() as conn:
                saved = conn.execute("SELECT @@SESSION.sql_mode AS m").fetchone()["m"]
                conn.execute(
                    "CREATE TEMPORARY TABLE pipe_upsert (k VARCHAR(16) PRIMARY KEY, a TEXT)"
                )
                try:
                    if mode_sql:
                        conn.execute(mode_sql)
                    conn.execute(upsert, ("k1", "前"))
                    conn.execute(upsert, ("k1", "后"))
                    row = conn.execute(
                        "SELECT a FROM pipe_upsert WHERE k = ?", ("k1",)
                    ).fetchone()
                finally:
                    conn.execute("SET SESSION sql_mode = ?", (saved,))
                    conn.execute("DROP TEMPORARY TABLE pipe_upsert")
                self.assertEqual(row["a"], "前|后")

    def test_insert_user_without_preferences_uses_column_default(self):
        with get_conn() as conn:
            uid = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    ("pref_omit", "x"),
                ).lastrowid
            )
            row = conn.execute(
                "SELECT preferences FROM user WHERE id = ?", (uid,)
            ).fetchone()
        self.assertEqual(row["preferences"], "{}")

    def test_user_memory_empty_detail_is_written_by_app(self):
        from app.memory import upsert_user_memory

        with get_conn() as conn:
            uid = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    ("mem_empty", "x"),
                ).lastrowid
            )
        row = upsert_user_memory(uid, "关注-测试", "", source="t")
        self.assertEqual(row["detail"], "")
        again = upsert_user_memory(uid, "关注-测试", "补一句", source="t")
        self.assertEqual(again["detail"], "补一句")
        self.assertTrue(again["updated"])

    def test_double_empty_string_and_nan_store_null(self):
        """严格模式空串/NaN 写入 DOUBLE 会 1265/1292/1366；写入端必须收成 NULL。"""
        from app.fund_estimate import read_nav_cache, upsert_nav_cache
        from app.quotes import upsert_quote_row

        with get_conn() as conn:
            upsert_quote_row(
                conn,
                {
                    "symbol": "1292.TEST",
                    "item_id": None,
                    "name": "probe",
                    "price": "",
                    "change": "nan",
                    "change_pct": "inf",
                    "market_cap": None,
                    "day_high": "1.5",
                    "day_low": "",
                    "high_52w": float("nan"),
                    "low_52w": float("inf"),
                    "updated_at": None,
                },
            )
            q = conn.execute(
                "SELECT price, `change`, change_pct, day_high, day_low, "
                "high_52w, low_52w FROM quote_cache WHERE symbol = ?",
                ("1292.TEST",),
            ).fetchone()
        self.assertIsNone(q["price"])
        self.assertIsNone(q["change"])
        self.assertIsNone(q["change_pct"])
        self.assertEqual(float(q["day_high"]), 1.5)
        self.assertIsNone(q["day_low"])
        self.assertIsNone(q["high_52w"])
        self.assertIsNone(q["low_52w"])
        upsert_nav_cache(
            {
                "code": "000000",
                "name": "",
                "nav": "",
                "nav_date": "2026-08-31",
                "unit_nav": "nan",
                "accum_nav": None,
                "change": "",
                "change_pct": "1.25",
                "ret_3m": None,
                "ret_6m": "",
                "ret_12m": float("nan"),
            }
        )
        nav = read_nav_cache("000000")
        self.assertIsNotNone(nav)
        self.assertIsNone(nav["nav"])
        self.assertIsNone(nav["unit_nav"])
        self.assertEqual(float(nav["change_pct"]), 1.25)
        self.assertIsNone(nav["ret_6m"])
        self.assertIsNone(nav["ret_12m"])

    def test_lastrowid_not_from_other_table_insert(self):
        with get_conn() as conn:
            owner = int(
                conn.execute(
                    "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                    ("lid_owner", "x"),
                ).lastrowid
            )
            gid = int(
                conn.execute(
                    "INSERT INTO watchlist_group (user_id, name, is_default, sort) "
                    "VALUES (?, ?, ?, ?)",
                    (owner, "g_lid", 0, 0),
                ).lastrowid
            )
            cur = conn.execute(
                "INSERT INTO user (username, password_hash) VALUES (?, ?)",
                ("lid_not_gid", "x"),
            )
            lid = int(cur.lastrowid)
            row = conn.execute(
                "SELECT id FROM user WHERE username = ?", ("lid_not_gid",)
            ).fetchone()
        self.assertEqual(int(row["id"]), lid)
        self.assertNotEqual(lid, gid)


class LastrowidResolveTests(unittest.TestCase):
    def test_prefers_cursor_over_stale_connection(self):
        class Cur:
            lastrowid = 3

        class Raw:
            def insert_id(self):
                return 99

        self.assertEqual(_resolve_lastrowid(Cur(), Raw()), 3)

    def test_zero_when_cursor_empty_ignores_stale_insert_id(self):
        class Cur:
            lastrowid = 0

        class Raw:
            def insert_id(self):
                return 99

        self.assertEqual(_resolve_lastrowid(Cur(), Raw()), 0)


if __name__ == "__main__":
    unittest.main()
