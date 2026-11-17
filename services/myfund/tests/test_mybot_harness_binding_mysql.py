"""Opt-in socket-only disposable MySQL/MariaDB ownership regression tests."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import sys
import threading
import unittest
from app import mybot_wake  # Import before any fixture temporarily patches DB factories.
import uuid
from unittest.mock import patch
import pymysql

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_mybot_turn_mysql as fixture  # noqa: E402

from app.mybot_harness_binding import (HarnessBindingError, bind_execution, clear_schema_cache,
    binding_schema_ready, get_execution_binding, get_run_binding, harness_binding_schema, pin_run)
from app.db_engine import MysqlConnection, OperationalError
from app.db import transaction_scope
from app.mybot_turn_store import (TurnConflict, claim_turn, control_turn, ensure_turn,
    get_turn, queue_candidates, requeue_expired, renew_turn)


@unittest.skipUnless(os.environ.get("MYBOT_RESEARCH_MYSQL_SOCKET"), "disposable socket-only MySQL/MariaDB not configured")
class HarnessBindingMysqlTests(unittest.TestCase):
    connect = classmethod(fixture.WorkTurnMysqlTests.connect.__func__)
    _factory = fixture.WorkTurnMysqlTests._factory
    tearDownClass = classmethod(fixture.WorkTurnMysqlTests.tearDownClass.__func__)

    @classmethod
    def setUpClass(cls):
        fixture.WorkTurnMysqlTests.setUpClass.__func__(cls)
        with cls.connect() as conn:
            conn.executescript_native(harness_binding_schema(True))

    def setUp(self):
        clear_schema_cache(); self.addCleanup(clear_schema_cache)
        with self.connect() as conn:
            conn.execute("DELETE FROM invstbot_harness_binding")
            conn.execute("DELETE FROM invstbot_harness_run")
        fixture.WorkTurnMysqlTests.setUp(self)
        worker_patch = patch("app.mybot_turn_worker.get_conn",side_effect=self._factory)
        worker_patch.start(); self.addCleanup(worker_patch.stop)

    def pin(self, rid=100):
        return pin_run(1 if rid == 100 else 2,10 if rid == 100 else 20,rid,
            runtime_backend="agim",runtime_version="763191d8",protocol_version=1,billing_owner="model_proxy_attempt_v1")

    def test_real_mysql_schema_and_execution_fence_unique_key(self):
        with self.connect() as conn:
            conn.executescript_native(harness_binding_schema(True))
            ddl = conn.execute("SHOW CREATE TABLE invstbot_harness_binding").fetchone()["Create Table"]
            self.assertIn("ENGINE=InnoDB",ddl)
            indexes = conn.execute("SHOW INDEX FROM invstbot_harness_binding").fetchall()
            unique_columns = {row["Column_name"] for row in indexes if not row["Non_unique"]}
            self.assertTrue({"execution_id","run_id","fencing_token"} <= unique_columns)

    def test_real_repeatable_read_pin_and_legacy_claim_cannot_both_win(self):
        self.barrier = threading.Barrier(2)
        def pin_or_conflict():
            try: return self.pin()
            except HarnessBindingError: return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            pinned = pool.submit(pin_or_conflict)
            claimed = pool.submit(claim_turn,1,10,100)
            results = pinned.result(timeout=15), claimed.result(timeout=15)
        self.barrier = None
        self.assertEqual(sum(result is not None for result in results),1)

    def test_real_mysql_legacy_queue_and_recovery_protect_remote(self):
        self.pin(); ensure_turn(2,20,200,text="other bot")
        self.assertEqual(queue_candidates(limit=1),[{"user_id":2,"bot_id":20,"run_id":200}])
        self.assertIsNone(claim_turn(1,10,100))
        self.assertIsNotNone(claim_turn(1,10,100,runtime_backend="agim"))
        self.assertIsNotNone(claim_turn(2,20,200))
        with self.connect() as conn:
            conn.execute("UPDATE mybot_turn_state SET lease_until='2020-01-01 00:00:00',expires_at='2020-01-01 00:00:00'")
        self.assertEqual(requeue_expired(),[{"user_id":2,"bot_id":20,"run_id":200}])
        self.assertEqual(get_turn(1,10,100)["phase"],"planning")

    def test_real_mysql_unpinned_remote_is_not_adopted(self):
        from app.mybot_turn_worker import adopt_unpinned_runs
        self.pin(200)
        with self.connect() as conn:
            conn.execute("UPDATE mybot_run SET created_at='2020-01-01 00:00:00',execution_owner='remote',execution_lease_until='2020-01-01 00:00:00' WHERE id=200")
        with patch.object(mybot_wake,"finalize_schedule_wake"):
            adopt_unpinned_runs()
        with self.connect() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM mybot_turn_state WHERE run_id=200").fetchone())
            self.assertEqual(conn.execute("SELECT status FROM mybot_run WHERE id=200").fetchone()["status"],"running")

    def test_real_mysql_execution_refs_are_immutable_and_stale_fence_rejected(self):
        self.pin(); lease = claim_turn(1,10,100,runtime_backend="agim",owner="remote-owner")
        args = dict(execution_id="96636dad-3b39-40c7-9cff-e2b5f9f68ea8",execution_owner="remote-owner",fencing_token=lease["fencing_token"],session_id="session-1",instance_id="shard-1",capabilities_ref="caps-1",policy_ref="policy-1",limits_ref="limits-1")
        first = bind_execution(1,10,100,**args)
        self.assertEqual(first,bind_execution(1,10,100,**args))
        with self.connect() as conn:
            self.assertEqual(get_execution_binding(conn,"96636dad-3b39-40c7-9cff-e2b5f9f68ea8")["limits_ref"],"limits-1")
        with self.assertRaises(HarnessBindingError): bind_execution(1,10,100,**dict(args,policy_ref="other-policy"))
        control_turn(1,10,100,"pause",expected_plan_version=1,client_request_id="pause")
        with self.assertRaises(TurnConflict): bind_execution(1,10,100,**dict(args,execution_id="96636dad-3b39-40c7-9cff-e2b5f9f68ea9"))
        self.assertEqual(get_turn(1,10,100)["executor_version"],"work-turn-v2")

    def test_real_mysql_unknown_backend_bytes_do_not_match_legacy_collation(self):
        self.pin(); ensure_turn(2,20,200,text="other bot")
        for invalid in ("unknown", "Legacy", "legacy "):
            with self.subTest(backend=invalid):
                with self.connect() as conn:
                    conn.execute("UPDATE invstbot_harness_run SET runtime_backend=? WHERE run_id=100",(invalid,))
                self.assertEqual(queue_candidates(limit=1),[{"user_id":2,"bot_id":20,"run_id":200}])
                self.assertIsNone(claim_turn(1,10,100))

    def test_real_mysql_table_permission_denied_never_looks_like_legacy_database(self):
        name = "qa_binding_" + uuid.uuid4().hex[:10]
        password = uuid.uuid4().hex
        with self.root.cursor() as cur:
            cur.execute(f"CREATE USER '{name}'@'localhost' IDENTIFIED BY %s",(password,))
            cur.execute(f"GRANT SELECT ON `{self.database}`.mybot_run TO '{name}'@'localhost'")
        def cleanup_user():
            with self.root.cursor() as cur: cur.execute(f"DROP USER '{name}'@'localhost'")
        self.addCleanup(cleanup_user)
        clear_schema_cache()
        raw = pymysql.connect(unix_socket=self.socket,user=name,password=password,database=self.database,
                              autocommit=False,charset="utf8mb4",cursorclass=pymysql.cursors.DictCursor)
        with MysqlConnection(raw) as conn:
            hidden = conn.execute("SELECT COLUMN_NAME FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name='invstbot_harness_run'").fetchall()
            self.assertEqual(hidden, [])
            with self.assertRaises(OperationalError) as denied: binding_schema_ready(conn)
            self.assertEqual(denied.exception.args[0],1142)

    def test_real_mysql_existing_rr_snapshot_cannot_hide_a_new_engine_pin(self):
        reader_ready=threading.Event(); committed=threading.Event()
        def claim_with_old_read_view():
            try:
                with transaction_scope() as conn:
                    conn.execute("SELECT COUNT(*) FROM invstbot_harness_run").fetchone()
                    reader_ready.set()
                    if not committed.wait(8): raise TimeoutError("pin did not commit")
                    return claim_turn(1,10,100)
            except OperationalError as exc:
                # MariaDB 13 may reject upgrading an old read view to a lock
                # with 1020; MySQL 8 performs a current read. Both must prevent
                # the stale legacy claim; no statement-only retry is allowed.
                if exc.args[0] == 1020: return "transaction_conflict"
                raise
        with ThreadPoolExecutor(max_workers=2) as pool:
            reader=pool.submit(claim_with_old_read_view)
            self.assertTrue(reader_ready.wait(5))
            try: self.pin()
            finally: committed.set()
            self.assertIn(reader.result(timeout=12),(None,"transaction_conflict"))
        self.assertIsNone(claim_turn(1,10,100))
        with self.connect() as conn:
            self.assertIsNone(conn.execute("SELECT execution_owner FROM mybot_run WHERE id=100").fetchone()["execution_owner"])

    def test_real_mysql_renewal_updates_binding_and_cannot_use_old_fence(self):
        self.pin(); lease=claim_turn(1,10,100,runtime_backend="agim",owner="remote-owner",lease_seconds=5)
        args=dict(execution_id="96636dad-3b39-40c7-9cff-e2b5f9f68ea8",execution_owner=lease["owner"],fencing_token=lease["fencing_token"],session_id="session-1",instance_id="shard-1",capabilities_ref="caps-1",policy_ref="policy-1",limits_ref="limits-1")
        first=bind_execution(1,10,100,**args)
        renew_turn(1,10,100,lease["owner"],lease["fencing_token"],lease_seconds=120)
        with self.connect() as conn:
            mirrored=get_execution_binding(conn,args["execution_id"])["lease_until"]
            self.assertGreater(mirrored,first["lease_until"])
            self.assertEqual(mirrored,conn.execute("SELECT lease_until FROM mybot_turn_state WHERE run_id=100").fetchone()["lease_until"])
        control_turn(1,10,100,"pause",expected_plan_version=1,client_request_id="pause")
        with self.assertRaises(TurnConflict): renew_turn(1,10,100,lease["owner"],lease["fencing_token"],lease_seconds=300)
        with self.connect() as conn: self.assertEqual(get_execution_binding(conn,args["execution_id"])["lease_until"],mirrored)


if __name__ == "__main__": unittest.main()
