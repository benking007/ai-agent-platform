"""Real SQLite lifecycle isolation; no model, production DB or external I/O."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app import config
from app.db import get_conn
from app.mybot_harness_binding import (HarnessBindingError, bind_execution, binding_schema_ready,
    clear_schema_cache, get_execution_binding, get_run_binding, harness_binding_schema,
    is_legacy_run, legacy_run_predicate, pin_run)
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import (TurnConflict, TurnOwnershipError, claim_turn, control_turn,
    ensure_turn, fail_unclaimed_turn, get_turn, queue_candidates, requeue_expired, renew_turn)
from app.mybot_turn_worker import _fail_unpinned, adopt_unpinned_runs, execute_work_turn, prepare_new_turn


class HarnessBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="harness-binding-")
        self.addCleanup(self.temp.cleanup)
        settings = patch.multiple(config, DB_ENGINE="sqlite", DB_PATH=str(Path(self.temp.name)/"binding.db"))
        settings.start(); self.addCleanup(settings.stop)
        clear_schema_cache(); self.addCleanup(clear_schema_cache)
        with get_conn() as conn:
            conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,
 user_message TEXT,answer TEXT,error TEXT,execution_owner TEXT,execution_lease_until TEXT,
 origin TEXT,created_at TEXT,finished_at TEXT);
INSERT INTO mybot(id,user_id) VALUES(10,1),(20,2);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,created_at) VALUES
 (100,1,10,'running','first',strftime('%Y-%m-%d %H:%M:%S','now')),
 (200,2,20,'running','second',strftime('%Y-%m-%d %H:%M:%S','now'));
""" + turn_schema() + harness_binding_schema())

    def pin(self, rid=100, **changes):
        args = dict(runtime_backend="agim", runtime_version="agim-763191d8", protocol_version=1,
                    billing_owner="model_proxy_attempt_v1")
        args.update(changes)
        return pin_run(1 if rid == 100 else 2, 10 if rid == 100 else 20, rid, **args)

    def turn(self, rid=100):
        return ensure_turn(1 if rid == 100 else 2, 10 if rid == 100 else 20, rid, text="test request")

    def row(self, rid=100):
        with get_conn() as conn:
            return dict(conn.execute("SELECT * FROM mybot_run WHERE id=?", (rid,)).fetchone())

    def test_schema_additive_idempotent_and_mysql_ddl_matches_migration(self):
        with get_conn() as conn:
            conn.executescript(harness_binding_schema())
            self.assertTrue(binding_schema_ready(conn))
        sql = harness_binding_schema(True)
        migration = Path(__file__).parents[1]/"migrations/20261114_agim_harness_binding.sql"
        uncommented = "\n".join(line for line in migration.read_text().splitlines() if not line.startswith("--"))
        self.assertEqual(sql.split(), uncommented.split())
        self.assertNotIn("DROP", sql); self.assertEqual(sql.count("ENGINE=InnoDB"), 2)

    def test_pin_is_idempotent_and_preserves_executor_version(self):
        self.turn(); first = self.pin()
        self.assertEqual(first, self.pin())
        self.assertEqual(get_turn(1,10,100)["executor_version"], "work-turn-v2")
        self.assertEqual(first["billing_owner"], "model_proxy_attempt_v1")

    def test_engine_model_contract_and_billing_pin_are_immutable(self):
        self.pin()
        for changed in ({"runtime_version":"different"}, {"protocol_version":2},
                        {"runtime_backend":"legacy", "billing_owner":"legacy_turn_v1"}):
            with self.subTest(changed=changed), self.assertRaises(HarnessBindingError):
                self.pin(**changed)

    def test_unknown_backend_billing_and_owner_rejected(self):
        for args in ({"runtime_backend":"other"}, {"billing_owner":"legacy_turn_v1"}, {"protocol_version":True}):
            with self.subTest(args=args), self.assertRaises(HarnessBindingError): self.pin(**args)
        with self.assertRaises(TurnOwnershipError):
            pin_run(2,10,100,runtime_backend="agim",runtime_version="v1",protocol_version=1,billing_owner="model_proxy_attempt_v1")

    def test_active_and_previously_executed_legacy_runs_cannot_change_engine(self):
        self.turn(); claim_turn(1,10,100)
        with self.assertRaises(HarnessBindingError): self.pin()
        control_turn(1,10,100,"pause",expected_plan_version=1,client_request_id="pause")
        control_turn(1,10,100,"resume",expected_plan_version=1,client_request_id="resume")
        with self.assertRaises(HarnessBindingError): self.pin()

    def test_pin_and_legacy_claim_serialize_on_real_run_lock(self):
        self.turn()
        def pin_or_conflict():
            try: return self.pin()
            except HarnessBindingError: return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            pin_future = pool.submit(pin_or_conflict)
            claim_future = pool.submit(claim_turn,1,10,100)
            pinned, claimed = pin_future.result(timeout=10), claim_future.result(timeout=10)
        self.assertEqual(int(pinned is not None) + int(claimed is not None), 1)

    def test_legacy_claim_cannot_take_agim_even_with_expired_lease(self):
        self.turn(); self.pin()
        self.assertIsNone(claim_turn(1,10,100))
        remote = claim_turn(1,10,100,runtime_backend="agim",owner="remote-owner")
        self.assertIsNotNone(remote)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET execution_owner=NULL WHERE id=100")
            conn.execute("UPDATE mybot_turn_state SET lease_until='2020-01-01 00:00:00' WHERE run_id=100")
        self.assertIsNone(claim_turn(1,10,100))

    def test_queue_excludes_remote_before_limit_without_starving_other_bot(self):
        self.turn(); self.pin(); self.turn(200)
        self.assertEqual(queue_candidates(limit=1), [{"user_id":2,"bot_id":20,"run_id":200}])

    def test_unpinned_remote_run_is_not_adopted_or_failed_by_legacy(self):
        self.pin()
        with get_conn() as conn:
            conn.execute("UPDATE mybot_run SET created_at='2020-01-01 00:00:00' WHERE id=100")
        prepare_new_turn(100)
        with get_conn() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM mybot_turn_state WHERE run_id=100").fetchone())
            stale = dict(conn.execute("SELECT * FROM mybot_run WHERE id=100").fetchone())
        with patch("app.mybot_turn_worker.prepare_new_turn") as prepare:
            adopt_unpinned_runs()
            self.assertNotIn(100, [call.args[0] for call in prepare.call_args_list])
        self.assertEqual(_fail_unpinned(stale,"legacy failure","2026-11-14 00:00:00","execution_owner IS NULL",()), 0)
        self.assertEqual(self.row()["status"], "running")

    def test_recovery_skips_remote_lease_and_absolute_expiry(self):
        self.turn(); self.pin(); self.turn(200)
        remote = claim_turn(1,10,100,runtime_backend="agim")
        local = claim_turn(2,20,200)
        with get_conn() as conn:
            conn.execute("UPDATE mybot_turn_state SET lease_until='2020-01-01 00:00:00',expires_at='2020-01-01 00:00:00'")
        self.assertEqual(requeue_expired(), [{"user_id":2,"bot_id":20,"run_id":200}])
        self.assertEqual(get_turn(1,10,100)["phase"], "planning")
        self.assertEqual(self.row()["execution_owner"], remote["owner"])
        self.assertEqual(self.row(200)["status"], "partial")

    def test_candidate_recheck_blocks_a_pin_between_scan_and_recovery(self):
        self.turn()
        with get_conn() as conn:
            conn.execute("UPDATE mybot_turn_state SET expires_at='2020-01-01 00:00:00' WHERE run_id=100")
        real = __import__("app.mybot_turn_store",fromlist=["is_legacy_run"]).is_legacy_run
        def bind_before_locked_recheck(conn,rid,**kwargs):
            # Simulate a pin already committed after candidate SQL completed.
            conn.execute("INSERT INTO invstbot_harness_run VALUES(100,1,10,'agim','v1',1,'model_proxy_attempt_v1','2026-11-14')")
            return real(conn,rid,**kwargs)
        with patch("app.mybot_turn_store.is_legacy_run",side_effect=bind_before_locked_recheck):
            self.assertEqual(requeue_expired(), [])
        self.assertEqual(get_turn(1,10,100)["phase"], "queued")

    def test_enqueue_failure_cannot_close_remote(self):
        self.turn(); self.pin()
        self.assertFalse(fail_unclaimed_turn(1,10,100,error="legacy enqueue"))
        self.assertEqual(get_turn(1,10,100)["phase"], "queued")

    def test_legacy_worker_does_not_execute_remote(self):
        self.turn(); self.pin()
        with patch("app.mybot._execute_mybot_run") as runner:
            self.assertFalse(asyncio.run(execute_work_turn(100)))
            runner.assert_not_called()

    def test_unowned_legacy_finalizer_cannot_publish_remote_without_plan(self):
        from app import mybot
        self.pin()
        with patch.object(mybot,"persist_turn_library_page") as page:
            mybot._finish_run(100,status="succeeded",answer="stale legacy result")
            page.assert_not_called()
        self.assertEqual(self.row()["status"], "running")
        self.assertIsNone(self.row()["answer"])

    def test_remote_execution_bindings_persist_identity_and_reject_stale_fence(self):
        self.turn(); self.pin(); lease = claim_turn(1,10,100,runtime_backend="agim",owner="remote-owner")
        args = dict(execution_id="96636dad-3b39-40c7-9cff-e2b5f9f68ea8",execution_owner=lease["owner"],fencing_token=lease["fencing_token"],session_id="session-1",instance_id="shard-1",capabilities_ref="caps-1",policy_ref="policy-1",limits_ref="limits-1")
        first = bind_execution(1,10,100,**args)
        self.assertEqual(first, bind_execution(1,10,100,**args))
        with get_conn() as conn: self.assertEqual(get_execution_binding(conn,"96636dad-3b39-40c7-9cff-e2b5f9f68ea8"), first)
        with self.assertRaises(HarnessBindingError): bind_execution(1,10,100,**dict(args,session_id="other"))
        control_turn(1,10,100,"pause",expected_plan_version=1,client_request_id="pause")
        with self.assertRaises(TurnConflict): bind_execution(1,10,100,**dict(args,execution_id="96636dad-3b39-40c7-9cff-e2b5f9f68ea9"))

    def test_missing_schema_has_no_implicit_ddl_and_late_migration_is_visible(self):
        with get_conn() as conn:
            conn.execute("DROP TABLE invstbot_harness_binding")
            conn.execute("DROP TABLE invstbot_harness_run")
        clear_schema_cache()
        with get_conn() as conn:
            self.assertIsNone(get_run_binding(conn,100)); self.assertTrue(is_legacy_run(conn,100))
        with self.assertRaises(HarnessBindingError): self.pin()
        with get_conn() as conn:
            self.assertFalse(binding_schema_ready(conn))
            conn.executescript(harness_binding_schema())
        self.pin()
        with get_conn() as conn: self.assertFalse(is_legacy_run(conn,100))

    def test_wire_ids_are_validated_before_execution_is_persisted(self):
        self.turn(); self.pin(runtime_version="agim-cli@1.6.54+build/763191d8")
        lease=claim_turn(1,10,100,runtime_backend="agim",owner="remote-owner")
        args=dict(execution_id="96636dad-3b39-40c7-9cff-e2b5f9f68ea8",execution_owner=lease["owner"],fencing_token=lease["fencing_token"],session_id="session-1",instance_id="shard-1",capabilities_ref="caps-1",policy_ref="policy-1",limits_ref="limits-1")
        for key in ("session_id","instance_id","execution_owner","capabilities_ref","policy_ref","limits_ref"):
            for invalid in ("_leading",".leading","../escape","with space",1):
                with self.subTest(key=key,value=invalid), self.assertRaises(HarnessBindingError):
                    bind_execution(1,10,100,**dict(args,**{key:invalid}))
        for invalid in ("execution-1","96636DAD-3b39-40c7-9cff-e2b5f9f68ea8"):
            with self.subTest(execution=invalid), self.assertRaises(HarnessBindingError):
                bind_execution(1,10,100,**dict(args,execution_id=invalid))
        self.assertEqual(bind_execution(1,10,100,**args)["runtime_version"],"agim-cli@1.6.54+build/763191d8")

    def test_lease_renewal_updates_remote_mirror_and_old_fence_cannot_extend_it(self):
        self.turn(); self.pin()
        lease=claim_turn(1,10,100,runtime_backend="agim",owner="remote-owner",lease_seconds=5)
        args=dict(execution_id="96636dad-3b39-40c7-9cff-e2b5f9f68ea8",execution_owner=lease["owner"],fencing_token=lease["fencing_token"],session_id="session-1",instance_id="shard-1",capabilities_ref="caps-1",policy_ref="policy-1",limits_ref="limits-1")
        first=bind_execution(1,10,100,**args)
        renew_turn(1,10,100,lease["owner"],lease["fencing_token"],lease_seconds=120)
        with get_conn() as conn:
            changed=get_execution_binding(conn,args["execution_id"])
            self.assertGreater(changed["lease_until"],first["lease_until"])
            self.assertEqual(changed["lease_until"],self.row()["execution_lease_until"])
        control_turn(1,10,100,"pause",expected_plan_version=1,client_request_id="pause")
        with self.assertRaises(TurnConflict): renew_turn(1,10,100,lease["owner"],lease["fencing_token"],lease_seconds=300)
        with get_conn() as conn:
            self.assertEqual(get_execution_binding(conn,args["execution_id"])["lease_until"],changed["lease_until"])

    def test_partial_schema_and_database_errors_do_not_fall_back_to_legacy(self):
        with get_conn() as conn: conn.execute("DROP TABLE invstbot_harness_binding")
        clear_schema_cache()
        with get_conn() as conn, self.assertRaises(HarnessBindingError): is_legacy_run(conn,100)
        with get_conn() as conn, patch("app.mybot_harness_binding.table_columns",side_effect=sqlite3.OperationalError("denied")):
            with self.assertRaises(sqlite3.OperationalError): is_legacy_run(conn,100)

    def test_positive_schema_cached_and_unknown_backend_fail_closed(self):
        from app.mybot_harness_binding import table_columns
        with get_conn() as conn, patch("app.mybot_harness_binding.table_columns",wraps=table_columns) as inspect:
            self.assertTrue(binding_schema_ready(conn))
            self.assertTrue(binding_schema_ready(conn))
            self.assertEqual(inspect.call_count,2)
            conn.execute("INSERT INTO invstbot_harness_run VALUES(100,1,10,'unknown','v1',1,'unknown','2026-11-14')")
            self.assertFalse(is_legacy_run(conn,100))
        self.turn()
        self.assertEqual(queue_candidates(), [])
        self.assertIsNone(claim_turn(1,10,100))


if __name__ == "__main__": unittest.main()
