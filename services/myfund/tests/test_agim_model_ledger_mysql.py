"""Real InnoDB QA on the fresh socket-only instance; never application DBs."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import threading
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_mybot_research_mysql as mysql_fixture  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "invstbot"))

from app import config, points
from app.mybot_harness_binding import harness_binding_schema, clear_schema_cache
from app.mybot_turn_budget import TurnBudgetExceeded
from app.mybot_turn_controller import TurnController
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import claim_turn, control_turn, ensure_turn
from invstbot_api.agent_gateway.ledger import ModelAttemptLedger, LedgerConflict, _pricing
from invstbot_api.agent_gateway.ledger_schema import mysql_ledger_schema
from test_agim_model_ledger import reserve, settle


@unittest.skipUnless(os.environ.get("MYBOT_RESEARCH_MYSQL_SOCKET"), "disposable MySQL/MariaDB socket not configured")
class ModelLedgerMysqlTests(unittest.TestCase):
    connect = classmethod(mysql_fixture.ResearchMysqlTests.connect.__func__)
    tearDownClass = classmethod(mysql_fixture.ResearchMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        mysql_fixture.ResearchMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:
            conn.execute("ALTER TABLE mybot ADD enabled INTEGER NOT NULL DEFAULT 1")
            for col, definition in {"user_message": "TEXT", "answer": "MEDIUMTEXT", "error": "TEXT", "execution_owner": "VARCHAR(64)",
                    "execution_lease_until": "VARCHAR(40)", "created_at": "VARCHAR(40)", "finished_at": "VARCHAR(40)"}.items():
                conn.execute(f"ALTER TABLE mybot_run ADD {col} {definition}")
            conn.executescript_native(turn_schema(mysql=True))
            conn.executescript_native(harness_binding_schema(mysql=True))
            conn.executescript_native(mysql_ledger_schema())
            conn.executescript_native("""
CREATE TABLE user_point_account(user_id BIGINT PRIMARY KEY,balance BIGINT NOT NULL,reserved BIGINT NOT NULL DEFAULT 0,total_granted BIGINT NOT NULL DEFAULT 0,updated_at VARCHAR(40)) ENGINE=InnoDB;
CREATE TABLE user(id BIGINT PRIMARY KEY,enabled INTEGER NOT NULL DEFAULT 1) ENGINE=InnoDB;
INSERT INTO user(id) VALUES(1);
CREATE TABLE user_point_transaction(id BIGINT PRIMARY KEY AUTO_INCREMENT,user_id BIGINT,delta BIGINT,type VARCHAR(32),model_key VARCHAR(64),tokens_input BIGINT,tokens_output BIGINT,points BIGINT,ref_id VARCHAR(191),note TEXT,created_at VARCHAR(40),UNIQUE KEY idx_user_point_tx_unique(user_id,type,ref_id),CONSTRAINT fk_ledger_qa_user FOREIGN KEY(user_id) REFERENCES user(id)) ENGINE=InnoDB;
ALTER TABLE user_point_account ADD CONSTRAINT fk_account_qa_user FOREIGN KEY(user_id) REFERENCES user(id);
CREATE TABLE pending_point_charge(ref_id VARCHAR(191) PRIMARY KEY,user_id BIGINT,kind VARCHAR(32),run_id BIGINT,payload TEXT) ENGINE=InnoDB;
CREATE TABLE model(`key` VARCHAR(128) PRIMARY KEY,price_per_1k_input DOUBLE,price_per_1k_output DOUBLE) ENGINE=InnoDB;
INSERT INTO model VALUES('synthetic',2000,0);
""")

    def setUp(self):
        clear_schema_cache()
        with self.connect() as conn:
            for table in ("invstbot_model_settlement", "invstbot_model_attempt", "invstbot_harness_binding", "invstbot_harness_run",
                    "mybot_turn_checkpoint", "mybot_turn_action", "mybot_turn_item", "mybot_turn_task", "mybot_turn_plan_revision", "mybot_turn_state",
                    "mybot_run", "mybot", "invstbot_model_root_hold", "user_point_transaction", "user_point_account", "pending_point_charge"):
                conn.execute("DELETE FROM " + table)
            conn.execute("INSERT INTO mybot(id,user_id) VALUES(10,1),(11,1)")
            conn.execute("INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,created_at) VALUES(100,1,10,'running','test','2026-11-14 00:00:00'),(101,1,11,'running','test','2026-11-14 00:00:00')")
            conn.execute("INSERT INTO user_point_account(user_id,balance) VALUES(1,1000)")
        for target in ("app.db.get_conn", "app.mybot_turn_store.get_conn", "app.points.get_conn", "invstbot_api.agent_gateway.ledger.get_conn"):
            p = patch(target, side_effect=self.connect); p.start(); self.addCleanup(p.stop)
        for target, value in (("app.points._reserved_column_known", True), ("app.points._configured_cache_discount_percent", lambda: 0),
                              ("app.points.balance_floor", lambda: -500), ("app.points._overdraft_slack", lambda _: 500)):
            p = patch(target, value); p.start(); self.addCleanup(p.stop)
        self.controllers = []
        for bid, rid in ((10, 100), (11, 101)):
            ensure_turn(1, bid, rid, text="test")
            lease = claim_turn(1, bid, rid, owner="worker-" + str(rid))
            ctrl = TurnController.from_lease(1, bid, rid, lease)
            with self.connect() as conn:
                conn.execute("INSERT INTO invstbot_harness_run VALUES(?,?,?,'agim','test',1,'model_proxy_attempt_v1','2026-11-14 00:00:00')", (rid, 1, bid))
                conn.execute("INSERT INTO invstbot_harness_binding(execution_id,run_id,user_id,bot_id,runtime_backend,runtime_version,protocol_version,billing_owner,execution_owner,fencing_token,session_id,instance_id,lease_until,capabilities_ref,policy_ref,limits_ref,status,checkpoint_id,event_seq,created_at,updated_at) VALUES(?,?,?,?,'agim','test',1,'model_proxy_attempt_v1',?,?,?,'shard-1',?,'caps-test','policy-test','limits-test','running',NULL,0,'2026-11-14 00:00:00','2026-11-14 00:00:00')",
                             ("exec-" + str(rid), rid, 1, bid, ctrl.owner, ctrl.fencing_token, "session-" + str(rid), lease["lease_until"]))
            self.controllers.append(ctrl)
        self.ctrl = self.controllers[0]

    def account(self):
        with self.connect() as conn:
            row = conn.execute("SELECT balance,reserved FROM user_point_account WHERE user_id=1").fetchone()
            return row["balance"], row["reserved"]

    @contextmanager
    def restricted_connection(self, ledger_tables=()):
        """Fresh local user: can update existing account, not hidden ledgers."""
        username, password = "qa_hold_" + uuid.uuid4().hex[:12], uuid.uuid4().hex
        with self.root.cursor() as cursor:
            cursor.execute(f"CREATE USER '{username}'@'localhost' IDENTIFIED BY %s", (password,))
            cursor.execute(f"GRANT SELECT,UPDATE ON `{self.database}`.user_point_account TO '{username}'@'localhost'")
            for table in ledger_tables:
                cursor.execute(f"GRANT SELECT ON `{self.database}`.`{table}` TO '{username}'@'localhost'")
        def connection():
            raw = mysql_fixture.pymysql.connect(unix_socket=self.socket, user=username, password=password,
                database=self.database, autocommit=False, charset="utf8mb4", cursorclass=mysql_fixture.pymysql.cursors.DictCursor,
                connect_timeout=3, read_timeout=10, write_timeout=10)
            return mysql_fixture.MysqlConnection(raw)
        try:
            yield connection
        finally:
            with self.root.cursor() as cursor: cursor.execute(f"DROP USER '{username}'@'localhost'")

    def test_migration_engine_unique_and_idempotent_rerun(self):
        with self.connect() as conn:
            conn.executescript_native(mysql_ledger_schema())
            ddl = conn.execute("SHOW CREATE TABLE invstbot_model_attempt").fetchone()["Create Table"]
            self.assertIn("ENGINE=InnoDB", ddl)
            self.assertIn("mediumtext", ddl.lower())
            self.assertIn("utf8mb4_bin", ddl)

    def test_concurrent_runs_cannot_spend_same_account_reserve(self):
        def admission(i):
            try:
                return reserve(self.controllers[i % 2], "parallel-" + str(i))["status"]
            except points.InsufficientPointsError:
                return "denied"
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(admission, range(16)))
        self.assertEqual(results.count("reserved"), 8)
        self.assertEqual(results.count("denied"), 8)
        self.assertEqual(self.account(), (1000, 1000))

    def test_same_attempt_send_and_settle_are_unique_under_parallel_calls(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda _: reserve(self.ctrl), range(12)))
            sent = list(pool.map(lambda _: ModelAttemptLedger().begin_send(self.ctrl, "http-1"), range(12)))
            self.assertEqual(sum(sent), 1)
            list(pool.map(lambda _: settle(), range(12)))
        self.assertEqual(self.account(), (920, 100))
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM user_point_transaction").fetchone()["n"], 1)

    def test_denied_research_commits_raised_final_reserve(self):
        with self.connect() as conn:
            conn.execute("UPDATE user_point_account SET balance=100000 WHERE user_id=1")
        reserve(self.ctrl, input_tokens=3000)
        ModelAttemptLedger().begin_send(self.ctrl, "http-1"); settle(input_tokens=3000)
        with self.assertRaises(TurnBudgetExceeded):
            reserve(self.ctrl, "denied", input_tokens=1000, final_input_tokens=8000)
        with self.connect() as conn:
            root = json.loads(conn.execute("SELECT budget_json FROM mybot_turn_state WHERE run_id=100").fetchone()["budget_json"])
            self.assertEqual(root["final_input_reservation"], 8000)
            self.assertEqual(len(root["attempts"]), 1)

    def test_cancel_unknown_reconcile_late_usage_does_not_change_terminal(self):
        reserve(self.ctrl); ModelAttemptLedger().begin_send(self.ctrl, "http-1")
        ModelAttemptLedger().mark_unknown("http-1")
        control_turn(1, 10, 100, "cancel", expected_plan_version=1, client_request_id="cancel")
        points.reconcile_point_reservations()
        self.assertEqual(self.account(), (1000, 200))
        settle(); self.assertEqual(self.account(), (920, 0))
        with self.connect() as conn:
            self.assertEqual(conn.execute("SELECT status FROM mybot_run WHERE id=100").fetchone()["status"], "cancelled")

    def test_transaction_failure_leaves_both_budget_and_account_unchanged(self):
        with self.connect() as conn:
            conn.execute("RENAME TABLE invstbot_model_settlement TO receipt_temporarily_missing")
        try:
            reserve(self.ctrl); ModelAttemptLedger().begin_send(self.ctrl, "http-1")
            with self.assertRaises(Exception): settle()
            self.assertEqual(self.account(), (1000, 200))
            with self.connect() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM user_point_transaction").fetchone()["n"], 0)
        finally:
            with self.connect() as conn:
                conn.execute("RENAME TABLE receipt_temporarily_missing TO invstbot_model_settlement")

    def test_receipt_correction_is_delta_and_conflicting_revisions_reject(self):
        reserve(self.ctrl); ModelAttemptLedger().begin_send(self.ctrl, "http-1"); settle()
        settle(input_tokens=90, receipt_revision=2, receipt_sha256="b" * 64)
        self.assertEqual(self.account(), (910, 100))
        with self.assertRaises(LedgerConflict): settle(input_tokens=91, receipt_revision=2, receipt_sha256="b" * 64)

    def test_final_points_transfer_and_unknown_survives_terminal_release(self):
        reserve(self.ctrl); ModelAttemptLedger().begin_send(self.ctrl, "http-1"); settle()
        self.ctrl.set_phase("finalizing")
        reserve(self.ctrl, "final", model_step_id="final-step", stage="final", budget_phase="final")
        self.assertEqual(self.account(), (920, 100))
        ModelAttemptLedger().begin_send(self.ctrl, "final")
        ModelAttemptLedger().mark_unknown("final")
        control_turn(1, 10, 100, "cancel", expected_plan_version=1, client_request_id="cancel")
        self.assertEqual(ModelAttemptLedger().release_final_hold(1, 10, 100), 0)
        points.reconcile_point_reservations()
        self.assertEqual(self.account(), (920, 100))

    def test_old_reserved_research_cannot_send_after_finalizing(self):
        reserve(self.ctrl)
        self.ctrl.set_phase("finalizing")
        with self.assertRaises(LedgerConflict): ModelAttemptLedger().begin_send(self.ctrl, "http-1")
        with self.connect() as conn:
            conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE run_id=101")
        with self.assertRaises(LedgerConflict): reserve(self.controllers[1], "closed")

    def test_same_run_new_attempt_uses_frozen_model_price(self):
        reserve(self.ctrl)
        with self.connect() as conn:
            conn.execute("UPDATE model SET price_per_1k_input=4000")
        try:
            self.assertEqual(reserve(self.ctrl, "after-catalog-change")["held_points"], 100)
            self.assertEqual(reserve(self.controllers[1], "new-policy-run")["held_points"], 200)
        finally:
            with self.connect() as conn: conn.execute("UPDATE model SET price_per_1k_input=2000")

    def test_split_out_of_order_receipts_preserve_cumulative_rounding(self):
        with self.connect() as conn: conn.execute("UPDATE model SET price_per_1k_input=.57")
        try:
            for i in range(4):
                reserve(self.ctrl, "small-" + str(i), input_tokens=1000, final_input_tokens=1000)
                ModelAttemptLedger().begin_send(self.ctrl, "small-" + str(i))
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda i: settle("small-" + str(i), input_tokens=1000, output_tokens=0), [3, 1, 2, 0]))
            reserve(self.controllers[1], "aggregate", input_tokens=4000, final_input_tokens=4000)
            ModelAttemptLedger().begin_send(self.controllers[1], "aggregate"); settle("aggregate", input_tokens=4000, output_tokens=0)
            self.assertEqual(ModelAttemptLedger().run_summary(1, 10, 100)["settled_points"], 1)
            self.assertEqual(ModelAttemptLedger().run_summary(1, 11, 101)["settled_points"], 1)
            self.assertEqual(self.account()[0], 998)
            settle("small-0", input_tokens=2500, output_tokens=0, receipt_revision=2, receipt_sha256="b" * 64)
            settle("small-1", input_tokens=0, output_tokens=0, receipt_revision=2, receipt_sha256="c" * 64)
            self.assertEqual(ModelAttemptLedger().run_summary(1, 10, 100)["settled_points"], 1)
        finally:
            with self.connect() as conn: conn.execute("UPDATE model SET price_per_1k_input=2000")

    def test_legacy_consume_account_x_and_gateway_user_read_do_not_fk_deadlock(self):
        account_locked, user_read = threading.Event(), threading.Event()
        results, errors, lock_retries = {}, [], []
        def connection():
            conn = self.connect()
            execute = conn._run_once
            def instrument(sql, params=None):
                try:
                    value = execute(sql, params)
                except Exception as exc:
                    if exc.args and exc.args[0] in {1020, 1205, 1213}:
                        lock_retries.append(exc.args[0])
                    raise
                if threading.current_thread().name == "legacy-consume" and sql.startswith("UPDATE user_point_account SET balance = balance"):
                    account_locked.set()
                    if not user_read.wait(4): raise AssertionError("gateway never reached the locked user read")
                if threading.current_thread().name == "gateway-admission" and sql.startswith("SELECT enabled FROM user WHERE id="):
                    user_read.set()
                return value
            conn._run_once = instrument
            return conn
        def consume():
            try:
                results["legacy"] = points.consume_points(1, "synthetic", 10, 0, "legacy-fk-race")
            except Exception as exc: errors.append(exc)
        def admit():
            try:
                if not account_locked.wait(4): raise AssertionError("legacy did not hold account X")
                results["gateway"] = reserve(self.ctrl)
            except Exception as exc: errors.append(exc)
        with patch("app.db.get_conn", side_effect=connection), patch("app.points.get_conn", side_effect=connection):
            threads = [threading.Thread(target=consume, name="legacy-consume"), threading.Thread(target=admit, name="gateway-admission")]
            for thread in threads: thread.start()
            for thread in threads: thread.join(12)
            self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        # The regression must pass from compatible locks, not because the new
        # Gateway retries a deadlock that the old consume path cannot retry.
        self.assertEqual(lock_retries, [])
        self.assertEqual(results["legacy"], 990)
        self.assertEqual(results["gateway"]["status"], "reserved")
        self.assertEqual(self.account(), (990, 200))

    def test_reconcile_without_ledger_permissions_cannot_release_exposure(self):
        reserve(self.ctrl)
        for tables in ((), ("invstbot_model_attempt",), ("invstbot_model_root_hold",)):
            with self.subTest(tables=tables), self.restricted_connection(tables) as connect:
                with patch("app.points.get_conn", side_effect=connect), patch("app.db.get_conn", side_effect=connect):
                    self.assertEqual(points.reconcile_point_reservations(), 0)
            self.assertEqual(self.account(), (1000, 200))

    def test_reconcile_partial_or_missing_column_migration_keeps_all_holds(self):
        reserve(self.ctrl)
        with self.connect() as conn: conn.execute("RENAME TABLE invstbot_model_root_hold TO hold_migration_pending")
        try:
            self.assertEqual(points.reconcile_point_reservations(), 0)
            self.assertEqual(self.account(), (1000, 200))
        finally:
            with self.connect() as conn: conn.execute("RENAME TABLE hold_migration_pending TO invstbot_model_root_hold")
        with self.connect() as conn: conn.execute("ALTER TABLE invstbot_model_root_hold RENAME COLUMN prices_json TO incomplete_prices")
        try:
            self.assertEqual(points.reconcile_point_reservations(), 0)
            self.assertEqual(self.account(), (1000, 200))
        finally:
            with self.connect() as conn: conn.execute("ALTER TABLE invstbot_model_root_hold RENAME COLUMN incomplete_prices TO prices_json")

    def test_catalog_permission_and_storage_failures_do_not_freeze_fallback_price(self):
        with self.restricted_connection() as connect:
            with connect() as conn:
                with self.assertRaises(Exception) as caught: _pricing(conn, "synthetic", 1)
                self.assertEqual(caught.exception.args[0], 1142)
        with self.connect() as conn: conn.execute("RENAME TABLE model TO unavailable_catalog")
        try:
            with self.assertRaises(Exception): reserve(self.ctrl)
            self.assertEqual(self.account(), (1000, 0))
            with self.connect() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) AS n FROM invstbot_model_attempt").fetchone()["n"], 0)
        finally:
            with self.connect() as conn: conn.execute("RENAME TABLE unavailable_catalog TO model")

    def test_receipt_refund_and_duplicate_have_net_account_center_consumption(self):
        reserve(self.ctrl); ModelAttemptLedger().begin_send(self.ctrl, "http-1"); settle()
        settle(input_tokens=60, receipt_revision=2, receipt_sha256="b" * 64)
        settle(input_tokens=60, receipt_revision=2, receipt_sha256="b" * 64)
        with self.connect() as conn:
            summary = points.get_user_point_summary(conn, 1)
        self.assertEqual(summary["balance"], 940)
        self.assertEqual(summary["total_consumed"], 60)
        self.assertEqual(ModelAttemptLedger().run_summary(1, 10, 100)["settled_points"], 60)
