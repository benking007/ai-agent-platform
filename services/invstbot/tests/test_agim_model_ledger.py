"""Isolated real SQLite transactions; no providers, secrets or production DB."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
import hashlib
import json
import multiprocessing
import sqlite3
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "invstbot"))

from app import config, points, mybot_billing
from app.db import get_conn
from app.mybot_harness_binding import harness_binding_schema, clear_schema_cache
from app.mybot_turn_budget import TurnBudgetLimits, TurnBudgetExceeded
from app.mybot_turn_controller import TurnController
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import claim_turn, control_turn, ensure_turn
from invstbot_api.agent_gateway.ledger import ModelAttemptLedger, LedgerConflict
from invstbot_api.agent_gateway.ledger_schema import sqlite_ledger_schema, mysql_ledger_schema


LIMITS = TurnBudgetLimits(input_tokens=10000, output_tokens=5000, final_input_tokens=100,
    final_output_tokens=500, model_steps=64, api_attempts=96, active_seconds=900, final_seconds=90)


def reserve(ctrl, attempt="http-1", **extra):
    request = dict(http_attempt_id=attempt, model_step_id="step-1", model_call_id="call-" + attempt,
        execution_id="exec-" + str(ctrl.run_id), request_sha256=hashlib.sha256(attempt.encode()).hexdigest(),
        model_key="synthetic", input_tokens=100, max_output_tokens=50, final_input_tokens=100,
        limits=LIMITS)
    request.update(extra)
    return ModelAttemptLedger().reserve(ctrl, **request)


def settle(attempt="http-1", **extra):
    receipt = dict(input_tokens=80, output_tokens=10, cached_input_tokens=0,
        receipt_sha256="a" * 64, provider_request_id="provider-" + attempt)
    receipt.update(extra)
    return ModelAttemptLedger().settle(attempt, **receipt)


def _process_reserve(arguments):
    dbpath, fence, attempt = arguments
    config.DB_ENGINE, config.DB_PATH = "sqlite", dbpath
    points._reserved_column_known = True
    try:
        reserve(TurnController(1, 10, 100, "worker-100", fence), attempt)
        return "reserved"
    except points.InsufficientPointsError:
        return "denied"


def _process_reconcile_paused(arguments):
    path, exposure_read, proceed = arguments
    config.DB_ENGINE, config.DB_PATH = "sqlite", path
    points._reserved_column_known = True
    import app.db as database
    original = database.get_conn
    class Connection:
        def __init__(self, conn): self.conn, self.begun = conn, False
        def __enter__(self): return self
        def __exit__(self, *args): return self.conn.__exit__(*args)
        def __getattr__(self, name): return getattr(self.conn, name)
        def execute(self, sql, params=()):
            result = self.conn.execute(sql, params)
            if sql == "BEGIN IMMEDIATE": self.begun = True
            if sql.startswith("SELECT held_points FROM invstbot_model_attempt"):
                assert self.begun, "reconciliation must own the complete SQLite write transaction"
                exposure_read.set()
                if not proceed.wait(8): raise AssertionError("test reconciliation was not released")
            return result
    with patch.object(database, "get_conn", side_effect=lambda: Connection(original())):
        points.reconcile_point_reservations()


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_ENGINE", "sqlite")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "attempts.db"))
    monkeypatch.setattr(points, "_reserved_column_known", True)
    monkeypatch.setattr(config, "APP_SECRET", "isolated-byok-signature-test")
    clear_schema_cache()
    with get_conn() as conn:
        conn.executescript("""
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE user(id INTEGER PRIMARY KEY,enabled INTEGER NOT NULL DEFAULT 1);
INSERT INTO user(id) VALUES(1),(2);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,user_message TEXT,answer TEXT,error TEXT,execution_owner TEXT,execution_lease_until TEXT,created_at TEXT,finished_at TEXT);
CREATE TABLE user_point_account(user_id INTEGER PRIMARY KEY,balance INTEGER NOT NULL,reserved INTEGER NOT NULL DEFAULT 0,total_granted INTEGER NOT NULL DEFAULT 0,updated_at TEXT);
CREATE TABLE user_point_transaction(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,delta INTEGER,type TEXT,model_key TEXT,tokens_input INTEGER,tokens_output INTEGER,points INTEGER,ref_id TEXT,note TEXT,created_at TEXT);
CREATE UNIQUE INDEX idx_user_point_tx_unique ON user_point_transaction(user_id,type,ref_id);
CREATE TABLE pending_point_charge(ref_id TEXT PRIMARY KEY,user_id INTEGER,kind TEXT,run_id INTEGER,payload TEXT,created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE model(key TEXT PRIMARY KEY,price_per_1k_input REAL,price_per_1k_output REAL);
CREATE TABLE automation_config(id INTEGER PRIMARY KEY,payload TEXT,updated_by INTEGER,updated_at TEXT);
CREATE TABLE user_llm_provider(id INTEGER PRIMARY KEY,user_id INTEGER);
CREATE TABLE user_llm_model(id INTEGER PRIMARY KEY,user_id INTEGER,provider_id INTEGER,enabled INTEGER);
INSERT INTO user_llm_provider VALUES(7,1);
INSERT INTO user_llm_model VALUES(9,1,7,1);
INSERT INTO model VALUES('synthetic',2000,0);
INSERT INTO mybot(id,user_id) VALUES(10,1),(11,1),(20,2);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,created_at) VALUES
(100,1,10,'running','test','2026-11-14 00:00:00'),
(101,1,11,'running','test','2026-11-14 00:00:00'),
(200,2,20,'running','test','2026-11-14 00:00:00');
INSERT INTO user_point_account(user_id,balance) VALUES(1,1000),(2,1000);
""" + turn_schema() + harness_binding_schema() + sqlite_ledger_schema())
    ctrls = []
    for uid, bid, rid in [(1, 10, 100), (1, 11, 101), (2, 20, 200)]:
        ensure_turn(uid, bid, rid, text="test")
        lease = claim_turn(uid, bid, rid, owner="worker-" + str(rid))
        ctrl = TurnController.from_lease(uid, bid, rid, lease)
        with get_conn() as conn:
            # Simulate ControlWorker's committed Agim lease. The legacy claim
            # above is only fixture setup, never an Agim dispatch path.
            conn.execute("INSERT INTO invstbot_harness_run VALUES(?,?,?,'agim','test',1,'model_proxy_attempt_v1','2026-11-14 00:00:00')", (rid, uid, bid))
            conn.execute("INSERT INTO invstbot_harness_binding(execution_id,run_id,user_id,bot_id,runtime_backend,runtime_version,protocol_version,billing_owner,execution_owner,fencing_token,session_id,instance_id,lease_until,capabilities_ref,policy_ref,limits_ref,status,checkpoint_id,event_seq,created_at,updated_at) VALUES(?,?,?,?,'agim','test',1,'model_proxy_attempt_v1',?,?,?,'shard-1',?,'caps-test','policy-test','limits-test','running',NULL,0,'2026-11-14 00:00:00','2026-11-14 00:00:00')",
                ("exec-" + str(rid), rid, uid, bid, ctrl.owner, ctrl.fencing_token, "session-" + str(rid), lease["lease_until"]))
        ctrls.append(ctrl)
    yield ctrls
    clear_schema_cache()


def account(uid=1):
    with get_conn() as conn:
        return tuple(conn.execute("SELECT balance,reserved FROM user_point_account WHERE user_id=?", (uid,)).fetchone())


def test_reservation_is_durable_idempotent_and_in_existing_account(db):
    first = reserve(db[0])
    assert first["status"] == "reserved" and first["actual_input"] is None
    assert account() == (1000, 200)
    assert reserve(db[0]) == first
    assert account() == (1000, 200)
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM invstbot_model_attempt").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM user_point_transaction").fetchone()[0] == 0
    with pytest.raises(LedgerConflict, match="identity/request"):
        reserve(db[0], input_tokens=101)


def test_only_one_provider_send_even_after_process_reentry(db):
    reserve(db[0])
    assert ModelAttemptLedger().begin_send(db[0], "http-1") is True
    assert ModelAttemptLedger().begin_send(db[0], "http-1") is False
    assert reserve(db[0])["status"] == "sending"
    with pytest.raises(LedgerConflict, match="not proof"):
        ModelAttemptLedger().release_unsent("http-1")


def test_unknown_keeps_root_and_account_exposure_across_reconcile(db):
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1")
    unknown = ModelAttemptLedger().mark_unknown("http-1")
    assert unknown["actual_input"] is None and unknown["held_points"] == 100
    points.reconcile_point_reservations()
    assert account() == (1000, 200)
    with get_conn() as conn:
        state = json.loads(conn.execute("SELECT budget_json FROM mybot_turn_state WHERE run_id=100").fetchone()[0])
    assert sum(a["charged_input"] for a in state["attempts"].values()) == 100
    assert ModelAttemptLedger().begin_send(db[0], "http-1") is False


def test_cancel_blocks_new_spend_but_late_receipt_settles_without_reviving_run(db):
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1")
    control_turn(1, 10, 100, "cancel", expected_plan_version=1, client_request_id="cancel")
    with pytest.raises(Exception, match="租约"):
        ModelAttemptLedger().begin_send(db[0], "http-1")
    settled = settle()
    assert settled["status"] == "settled" and settled["total_points"] == 80
    assert account() == (920, 0)
    assert settle() == settled
    with get_conn() as conn:
        assert conn.execute("SELECT status FROM mybot_run WHERE id=100").fetchone()[0] == "cancelled"
        assert conn.execute("SELECT COUNT(*) FROM user_point_transaction").fetchone()[0] == 1


def test_different_receipt_same_revision_conflicts_and_trusted_correction_is_delta(db):
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1"); settle()
    with pytest.raises(LedgerConflict, match="different facts"):
        settle(input_tokens=81)
    settle(input_tokens=90, receipt_revision=2, receipt_sha256="b" * 64)
    assert account() == (910, 100)
    settle(input_tokens=70, receipt_revision=3, receipt_sha256="c" * 64)
    assert account() == (930, 100)
    with get_conn() as conn:
        assert [row[0] for row in conn.execute("SELECT delta FROM user_point_transaction ORDER BY id")] == [-80, -10, 20]
    with pytest.raises(LedgerConflict):
        settle(input_tokens=70, receipt_revision=5, receipt_sha256="e" * 64)


def test_unsent_cancellation_releases_once_without_fabricated_bill(db):
    reserve(db[0]); released = ModelAttemptLedger().release_unsent("http-1")
    assert account() == (1000, 100) and released["status"] == "released"
    assert ModelAttemptLedger().release_unsent("http-1") == released
    assert ModelAttemptLedger().begin_send(db[0], "http-1") is False
    with pytest.raises(LedgerConflict):
        settle()


def test_account_reservation_is_shared_across_runs_and_processes(db):
    with get_conn() as conn:
        conn.execute("UPDATE user_point_account SET balance=250 WHERE user_id=1")
    reserve(db[0])
    with pytest.raises(points.InsufficientPointsError): reserve(db[1], "other-run")
    assert account() == (250, 250)


def test_real_multi_process_admission_cannot_reuse_one_balance(db):
    ctx = multiprocessing.get_context("fork")
    with ProcessPoolExecutor(max_workers=4, mp_context=ctx) as pool:
        outcomes = list(pool.map(_process_reserve, [(config.DB_PATH, db[0].fencing_token, "p-" + str(i)) for i in range(16)]))
    assert outcomes.count("reserved") == 9 and outcomes.count("denied") == 7
    assert account() == (1000, 1000)


def test_reconcile_and_new_admission_in_different_processes_preserve_both_holds(db):
    reserve(db[0])
    ctx = multiprocessing.get_context("fork")
    exposure_read, proceed = ctx.Event(), ctx.Event()
    process = ctx.Process(target=_process_reconcile_paused, args=((config.DB_PATH, exposure_read, proceed),))
    process.start()
    try:
        assert exposure_read.wait(5)
        with ProcessPoolExecutor(max_workers=1, mp_context=ctx) as pool:
            next_call = pool.submit(_process_reserve, (config.DB_PATH, db[0].fencing_token, "after-reconcile"))
            proceed.set()
            assert next_call.result(timeout=10) == "reserved"
    finally:
        proceed.set(); process.join(10)
        if process.is_alive(): process.terminate(); process.join(3)
    assert process.exitcode == 0
    assert account() == (1000, 300)


def test_concurrent_receipt_delivery_posts_once(db):
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1")
    with ThreadPoolExecutor(max_workers=6) as pool:
        receipts = list(pool.map(lambda _: settle(), range(12)))
    assert all(r["settlement_revision"] == 1 for r in receipts)
    assert account() == (920, 100)


def test_rejected_root_budget_preserves_final_high_water_without_phantom_attempt(db):
    with get_conn() as conn:
        conn.execute("UPDATE user_point_account SET balance=100000 WHERE user_id=1")
    reserve(db[0], input_tokens=3000)
    ModelAttemptLedger().begin_send(db[0], "http-1")
    settle(input_tokens=3000)
    with pytest.raises(TurnBudgetExceeded):
        reserve(db[0], "denied", input_tokens=1000, final_input_tokens=8000)
    with get_conn() as conn:
        state = json.loads(conn.execute("SELECT budget_json FROM mybot_turn_state WHERE run_id=100").fetchone()[0])
        assert state["final_input_reservation"] == 8000
        assert conn.execute("SELECT COUNT(*) FROM invstbot_model_attempt").fetchone()[0] == 1


def test_model_prices_and_cache_discount_are_frozen_at_admission(db, monkeypatch):
    monkeypatch.setattr(points, "_configured_cache_discount_percent", lambda: 50)
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1")
    with get_conn() as conn:
        conn.execute("UPDATE model SET price_per_1k_input=4000")
    monkeypatch.setattr(points, "_configured_cache_discount_percent", lambda: 0)
    settled = settle(input_tokens=100, cached_input_tokens=50)
    assert settled["total_points"] == 75 and account() == (925, 100)


def test_failed_provider_with_usage_is_metered_and_byok_has_no_platform_model_charge(db, monkeypatch):
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1")
    assert settle(provider_outcome="failed")["provider_outcome"] == "failed"
    from app.user_llm_keys import make_byok_key
    byok = reserve(db[1], "byok", model_key=make_byok_key(1, 9))
    assert byok["held_points"] == 0
    ModelAttemptLedger().begin_send(db[1], "byok")
    result = settle("byok")
    assert result["actual_input"] == 80 and result["total_points"] == 0
    assert account() == (920, 100)


def test_legacy_gate_and_finalizer_cannot_charge_proxy_owned_run(db):
    with patch.object(mybot_billing, "ensure_points_for_run") as gate, patch.object(mybot_billing, "consume_points") as charge:
        mybot_billing.gate_local_turn(1, "synthetic", 100)
        assert mybot_billing.charge_local_turn(1, "synthetic", object(), 100) is False
        gate.assert_not_called(); charge.assert_not_called()


def test_legacy_reservation_release_preserves_durable_holds(db):
    reserve(db[0])
    with get_conn() as conn:
        conn.execute("UPDATE user_point_account SET reserved=reserved+50 WHERE user_id=1")
    with patch.dict(points._RESERVATIONS, {"legacy": (1, 50)}, clear=True):
        assert points.release_run_reservation("legacy") == 50
    assert account() == (1000, 200)
    points.reconcile_point_reservations()
    assert account() == (1000, 200)


def test_usage_over_estimate_uses_existing_floor_and_persists_remainder(db):
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1")
    with patch.object(points, "balance_floor", return_value=-500), patch.object(points, "_overdraft_slack", return_value=500):
        settle(input_tokens=2000)
    assert account() == (-500, 0)
    with get_conn() as conn:
        pending = json.loads(conn.execute("SELECT payload FROM pending_point_charge").fetchone()[0])
        assert pending["remaining_points"] == 500
    with pytest.raises(LedgerConflict, match="finance review"):
        settle(input_tokens=1900, receipt_revision=2, receipt_sha256="b" * 64)


def test_phase_and_execution_identity_cannot_be_self_granted(db):
    with pytest.raises(LedgerConflict, match="phase"):
        reserve(db[0], budget_phase="final", stage="final")
    with pytest.raises(LedgerConflict, match="bound"):
        reserve(db[0], execution_id="exec-101")
    db[0].set_phase("finalizing")
    with pytest.raises(LedgerConflict, match="phase"):
        reserve(db[0])
    reserve(db[0], budget_phase="final", stage="final")


def test_invalid_usage_or_unknown_attempt_cannot_create_credit(db):
    with pytest.raises(LedgerConflict): settle("missing")
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1")
    for value in (-1, True, "2"):
        with pytest.raises(ValueError): settle(input_tokens=value)
    assert account() == (1000, 200)


def test_migrations_are_additive_and_never_run_inside_ledger(db):
    sql = mysql_ledger_schema()
    assert sql.count("CREATE TABLE IF NOT EXISTS") == 3
    assert "InnoDB" in sql and "MEDIUMTEXT" in sql
    assert "DROP " not in sql and "user_point_account" not in sql
    with get_conn() as conn:
        conn.executescript(sqlite_ledger_schema())


def test_run_summary_aggregates_without_a_second_charge(db):
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1"); settle()
    reserve(db[0], "http-2")
    report = ModelAttemptLedger().run_summary(1, 10, 100)
    assert report["settled_points"] == 80 and report["held_points"] == 200
    assert report["final_reserved_points"] == 100
    assert account() == (920, 200)
    with pytest.raises(Exception): ModelAttemptLedger().run_summary(2, 10, 100)


def test_final_points_are_durable_and_final_call_converts_hold_without_double_reserve(db):
    reserve(db[0])
    ModelAttemptLedger().begin_send(db[0], "http-1"); settle()
    assert account() == (920, 100)
    db[0].set_phase("finalizing")
    final = reserve(db[0], "final", model_step_id="final-step", budget_phase="final", stage="final")
    assert final["held_points"] == 100 and account() == (920, 100)
    with get_conn() as conn:
        hold = conn.execute("SELECT held_points,status FROM invstbot_model_root_hold WHERE run_id=100").fetchone()
        assert tuple(hold) == (0, "consumed")


def test_auxiliary_final_compaction_cannot_consume_final_points_hold(db):
    reserve(db[0]); ModelAttemptLedger().release_unsent("http-1")
    db[0].set_phase("finalizing")
    reserve(db[0], "compact", model_step_id="compact-step", budget_phase="final", stage="context_compaction", input_tokens=50)
    assert account() == (1000, 150)
    assert ModelAttemptLedger().run_summary(1, 10, 100)["final_reserved_points"] == 100


def test_raised_final_hold_survives_account_rejection_and_stops_research(db):
    with get_conn() as conn:
        conn.execute("UPDATE user_point_account SET balance=250 WHERE user_id=1")
    reserve(db[0])
    with pytest.raises(points.InsufficientPointsError):
        reserve(db[0], "denied", input_tokens=150, final_input_tokens=150)
    assert account() == (250, 250)
    report = ModelAttemptLedger().run_summary(1, 10, 100)
    assert report["final_reserved_points"] == 150 and len(report["attempts"]) == 1


def test_terminal_final_hold_release_never_releases_unknown_attempt_cost(db):
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1")
    ModelAttemptLedger().mark_unknown("http-1")
    with pytest.raises(LedgerConflict): ModelAttemptLedger().release_final_hold(1, 10, 100)
    control_turn(1, 10, 100, "cancel", expected_plan_version=1, client_request_id="cancel")
    assert ModelAttemptLedger().release_final_hold(1, 10, 100) == 100
    assert ModelAttemptLedger().release_final_hold(1, 10, 100) == 0
    points.reconcile_point_reservations()
    assert account() == (1000, 100)
    settle(); assert account() == (920, 0)


def test_closed_binding_and_phase_transition_block_previously_reserved_send(db):
    reserve(db[0])
    db[0].set_phase("finalizing")
    with pytest.raises(LedgerConflict, match="phase"):
        ModelAttemptLedger().begin_send(db[0], "http-1")
    with get_conn() as conn:
        conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE run_id=101")
    with pytest.raises(LedgerConflict, match="active execution"):
        reserve(db[1], "closed")


def test_each_run_model_price_is_frozen_for_later_attempts(db):
    reserve(db[0])
    with get_conn() as conn: conn.execute("UPDATE model SET price_per_1k_input=4000")
    assert reserve(db[0], "second")["held_points"] == 100
    assert reserve(db[1], "new-run")["held_points"] == 200


def test_forged_cross_user_or_disabled_byok_never_gets_zero_price(db):
    from app.user_llm_keys import make_byok_key
    for key in ("byok:fake", make_byok_key(2, 9)):
        with pytest.raises(LedgerConflict, match="BYOK"):
            reserve(db[0], "forged", model_key=key)
    key = make_byok_key(1, 9)
    reserve(db[0], "signed", model_key=key)
    with get_conn() as conn: conn.execute("UPDATE user_llm_model SET enabled=0 WHERE id=9")
    with pytest.raises(LedgerConflict, match="BYOK"):
        ModelAttemptLedger().begin_send(db[0], "signed")


def test_oversize_model_key_fails_before_any_paid_attempt(db):
    with pytest.raises(ValueError, match="billing key"):
        reserve(db[0], model_key="m" * 65)
    assert account() == (1000, 0)


@pytest.mark.parametrize("bad", [" bad", "bad ", "_bad", "bad/path", "非ID", "bad\n", "x" * 129])
def test_non_wire_identifiers_fail_before_admission(db, bad):
    with pytest.raises(ValueError, match="identifier"):
        reserve(db[0], http_attempt_id=bad)
    assert account() == (1000, 0)


def test_catalog_model_alias_is_a_bounded_string_not_wire_id(db):
    with get_conn() as conn: conn.execute("INSERT INTO model VALUES('provider/model:name',2000,0)")
    value = reserve(db[0], model_key="provider/model:name")
    assert value["status"] == "reserved" and account() == (1000, 200)


def test_account_revocation_between_reserve_and_send_blocks_provider_io(db):
    reserve(db[0])
    with get_conn() as conn: conn.execute("UPDATE user SET enabled=0 WHERE id=1")
    with pytest.raises(LedgerConflict, match="disabled"):
        ModelAttemptLedger().begin_send(db[0], "http-1")
    assert account() == (1000, 200)


def test_receipt_refund_is_net_consumption_in_account_center(db):
    reserve(db[0]); ModelAttemptLedger().begin_send(db[0], "http-1"); settle()
    settle(input_tokens=60, receipt_revision=2, receipt_sha256="b" * 64)
    with get_conn() as conn:
        summary = points.get_user_point_summary(conn, 1)
    assert summary["balance"] == 940 and summary["total_consumed"] == 60
    settle(input_tokens=60, receipt_revision=2, receipt_sha256="b" * 64)
    with get_conn() as conn: assert points.get_user_point_summary(conn, 1)["total_consumed"] == 60


@pytest.mark.parametrize("fault", ["missing_root", "missing_column"])
def test_partial_durable_migration_cannot_clear_reserved_balance(db, fault):
    reserve(db[0])
    with get_conn() as conn:
        if fault == "missing_root": conn.execute("ALTER TABLE invstbot_model_root_hold RENAME TO root_hold_migration_pending")
        else: conn.execute("ALTER TABLE invstbot_model_root_hold RENAME COLUMN held_points TO pending_held_points")
    assert points.reconcile_point_reservations() == 0
    assert account() == (1000, 200)


def test_catalog_storage_failure_is_not_a_fallback_price(db):
    with get_conn() as conn: conn.execute("ALTER TABLE model RENAME TO unavailable_catalog")
    with pytest.raises(sqlite3.OperationalError): reserve(db[0])
    assert account() == (1000, 0)
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM invstbot_model_attempt").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM invstbot_model_root_hold").fetchone()[0] == 0


@pytest.mark.parametrize("order", [(0, 1, 2, 3), (3, 1, 0, 2)])
def test_split_attempts_and_out_of_order_receipts_keep_legacy_cumulative_rounding(db, order):
    with get_conn() as conn: conn.execute("UPDATE model SET price_per_1k_input=.57")
    for i in range(4):
        reserve(db[0], "small-" + str(i), input_tokens=1000, final_input_tokens=1000)
        ModelAttemptLedger().begin_send(db[0], "small-" + str(i))
    for i in order: settle("small-" + str(i), input_tokens=1000, output_tokens=0)
    reserve(db[1], "aggregate", input_tokens=4000, final_input_tokens=4000)
    ModelAttemptLedger().begin_send(db[1], "aggregate"); settle("aggregate", input_tokens=4000, output_tokens=0)
    first = ModelAttemptLedger().run_summary(1, 10, 100)
    second = ModelAttemptLedger().run_summary(1, 11, 101)
    assert first["settled_points"] == second["settled_points"] == 1
    assert account()[0] == 998


@pytest.mark.parametrize("correction_order", [(0, 1), (1, 0)])
def test_corrections_in_different_order_leave_same_cumulative_points(db, correction_order):
    with get_conn() as conn: conn.execute("UPDATE model SET price_per_1k_input=.57")
    for i in range(4):
        attempt = "part-" + str(i)
        reserve(db[0], attempt, input_tokens=1000, final_input_tokens=1000)
        ModelAttemptLedger().begin_send(db[0], attempt); settle(attempt, input_tokens=1000, output_tokens=0)
    for i in correction_order:
        settle("part-" + str(i), input_tokens=2500 if i == 0 else 0, output_tokens=0,
               receipt_revision=2, receipt_sha256=str(i + 1) * 64)
    assert ModelAttemptLedger().run_summary(1, 10, 100)["settled_points"] == 1
    assert account()[0] == 999


def test_half_even_marginal_boundary_is_covered_by_conservative_reserve(db):
    with get_conn() as conn: conn.execute("UPDATE model SET price_per_1k_input=1")
    reserve(db[0], "half", input_tokens=1000, final_input_tokens=1000)
    ModelAttemptLedger().begin_send(db[0], "half"); settle("half", input_tokens=1000, output_tokens=0)
    second = reserve(db[0], "odd-increment", input_tokens=2000, final_input_tokens=2000)
    assert second["held_points"] == 2  # round(1.5)-round(.5) = 2.
    ModelAttemptLedger().begin_send(db[0], "odd-increment"); settle("odd-increment", input_tokens=2000, output_tokens=0)
    assert ModelAttemptLedger().run_summary(1, 10, 100)["settled_points"] == 2


@pytest.mark.parametrize("stage", ["main", "planner", "humanizer", "vision", "child", "history_summary"])
def test_auxiliary_stages_cannot_claim_final_answer_reserve(db, stage):
    db[0].set_phase("finalizing")
    with pytest.raises(LedgerConflict, match="final phase"):
        reserve(db[0], budget_phase="final", stage=stage)
    assert account() == (1000, 0)
