"""Real platform SQL/admission/inbox/outbox/product finalization, no providers."""
from __future__ import annotations

import asyncio
import copy
import json
import time
from pathlib import Path
from unittest.mock import patch,AsyncMock,Mock

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app import config
from app.db import init_db, get_conn, transaction_scope
from app.mybot_harness_binding import harness_binding_schema, pin_run, clear_schema_cache
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import ensure_turn, claim_turn, control_turn, get_turn
from app.mybot_turn_controller import TurnController
from app.time_semantics import utc_now
from invstbot_api.agent_gateway.ledger_schema import sqlite_ledger_schema
from invstbot_api.agent_gateway.schema import gateway_schema
from invstbot_api.agent_gateway.store import GatewayStore
from invstbot_api.harness.builder import ExecutionBuilder
from invstbot_api.harness.client import HarnessClient, HarnessEndpoint
from invstbot_api.harness.contracts import digest, utc_millis
from invstbot_api.harness.settings import HarnessSettings
from invstbot_api.harness.store import EngineStore, EngineConflict, engine_schema
from invstbot_api.harness.tokens import PlatformTokenIssuer, SigningKey
from invstbot_api.harness.worker import HarnessWorker


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_ENGINE", "sqlite")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "engine.db"))
    monkeypatch.setattr(config, "UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("MYBOT_HISTORY_SUMMARY_LLM", "0")
    clear_schema_cache()
    init_db()
    with get_conn() as conn:
        conn.executescript(turn_schema() + harness_binding_schema() + sqlite_ledger_schema() + gateway_schema() + engine_schema())
        uid = int(conn.execute("INSERT INTO user(username,password_hash) VALUES('engine_test','unused')").lastrowid)
        bid = int(conn.execute("INSERT INTO mybot(user_id,name,enabled,expert_mounted) VALUES(?,'控制集成测试',1,1)", (uid,)).lastrowid)
        rid = int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'queued','你好','message')", (uid, bid)).lastrowid)
    endpoint = HarnessEndpoint(base_url="https://local.test:8443", ca_file="unused", cert_file="unused", key_file="unused",
                               instance_id="local", runtime_version="1.6.54", build_sha="test")
    pin = HarnessSettings.runtime_pin(endpoint)
    ensure_turn(uid, bid, rid, text="你好")
    pin_run(uid, bid, rid, runtime_backend="agim", runtime_version=pin, protocol_version=1, billing_owner="model_proxy_attempt_v1")
    lease = claim_turn(uid, bid, rid, runtime_backend="agim")
    ctrl = TurnController.from_lease(uid, bid, rid, lease)
    store, gateway = EngineStore(), GatewayStore()
    prepared = ExecutionBuilder(gateway, store).prepare(ctrl, endpoint, pin)
    issuer = PlatformTokenIssuer(service_key=SigningKey("service", "s1", Ed25519PrivateKey.generate()),
                                 execution_key=SigningKey("execution", "e1", Ed25519PrivateKey.generate()))
    yield dict(uid=uid, bid=bid, rid=rid, ctrl=ctrl, store=store, gateway=gateway, endpoint=endpoint,
               settings=HarnessSettings({"primary": endpoint}, "primary"), prepared=prepared, issuer=issuer)
    clear_schema_cache()


def event(e, seq, kind, data):
    body = e["prepared"]["body"]
    return {"v": 1, "run_id": body["run_id"], "execution_id": body["execution_id"], "event_seq": seq,
            "event_id": body["execution_id"] + ":" + str(seq), "fencing_token": body["fencing_token"],
            "plan_version": body["plan_version"], "ts": utc_millis(utc_now()), "type": kind, "data": data}


def closed(e, seq=1, text="您好。这是本轮回答。"):
    return event(e, seq, "execution.closed", {"outcome": "candidate", "engine_outcome": "success", "stop_reason": None,
        "checkpoint_id": None, "error_code": None,
        "candidate": {"proposed_outcome": "succeeded", "answer_revision": 1, "answer_text": text,
                      "answer_ref": None, "evidence_refs": [], "unresolved_task_ids": []}})


def worker(e, **kwargs):
    return HarnessWorker(e["settings"], e["issuer"], store=e["store"], gateway=e["gateway"],
        client_factory=lambda endpoint, issuer: HarnessClient(endpoint, issuer, transport=httpx.MockTransport(lambda request: httpx.Response(503))), **kwargs)


def test_real_builder_freezes_authority_pricing_and_durable_create_without_tokens(engine):
    e = engine; body = e["prepared"]["body"]
    assert body["run_id"] == str(e["rid"])
    assert len(e["store"].deliveries()) == 1
    with get_conn() as conn:
        row = conn.execute("SELECT payload_json FROM invstbot_engine_delivery").fetchone()
        assert "Bearer " not in row["payload_json"] and "private_key" not in row["payload_json"]
        assert conn.execute("SELECT COUNT(*) FROM invstbot_gateway_model_price").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM invstbot_gateway_grant").fetchone()[0] >= 7


def test_default_builder_supports_financial_research_plan(engine):
    e = engine
    with get_conn() as conn:
        rid = int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'queued','分析股票600519','message')", (e["uid"], e["bid"])).lastrowid)
    # A separate Bot avoids violating the one-active-turn invariant.
    control_turn(e["uid"], e["bid"], e["rid"], "cancel", expected_plan_version=1, client_request_id="cancel-first")
    ensure_turn(e["uid"], e["bid"], rid, text="分析股票600519")
    pin_run(e["uid"], e["bid"], rid, runtime_backend="agim", runtime_version="1.6.54:test", protocol_version=1, billing_owner="model_proxy_attempt_v1")
    ctrl = TurnController.from_lease(e["uid"], e["bid"], rid, claim_turn(e["uid"], e["bid"], rid, runtime_backend="agim"))
    result = ExecutionBuilder(e["gateway"], e["store"]).prepare(ctrl, e["endpoint"], "1.6.54:test")
    assert result["body"]["plan_version"] == 2
    assert [t["kind"] for t in ctrl.snapshot()["tasks"] if t["status"] != "cancelled"] == ["research", "report"]


def test_outbox_exact_idempotency_and_lease_claim(engine):
    e = engine; body = e["prepared"]["body"]; key = "create:" + body["execution_id"]
    with transaction_scope() as conn:
        e["store"].enqueue(conn, user_id=e["uid"], bot_id=e["bid"], run_id=e["rid"], execution_id=body["execution_id"], kind="create", payload=body, message_id=key)
    assert e["store"].claim_delivery(key, "owner_a")
    assert e["store"].claim_delivery(key, "owner_b") is None
    changed = dict(body, expected_session_revision=99)
    with transaction_scope() as conn, pytest.raises(EngineConflict, match="IDEMPOTENCY_CONFLICT"):
        e["store"].enqueue(conn, user_id=e["uid"], bot_id=e["bid"], run_id=e["rid"], execution_id=body["execution_id"], kind="create", payload=changed, message_id=key)


def test_candidates_wait_for_same_bot_writer_without_starving_other_bots(engine):
    e=engine;eid=e["prepared"]["body"]["execution_id"]
    control_turn(e["uid"],e["bid"],e["rid"],"steer",text="updated goal",expected_plan_version=1,client_request_id="steer-candidates")
    with get_conn() as conn:
        before=dict(conn.execute("SELECT execution_attempt,fencing_token FROM mybot_turn_state WHERE run_id=?",(e["rid"],)).fetchone())
        other_bot=int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'other bot',1)",(e["uid"],)).lastrowid)
        other_run=int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'queued','other question','message')",(e["uid"],other_bot)).lastrowid)
    ensure_turn(e["uid"],other_bot,other_run,text="other question")
    pin_run(e["uid"],other_bot,other_run,runtime_backend="agim",runtime_version=HarnessSettings.runtime_pin(e["endpoint"]),protocol_version=1,billing_owner="model_proxy_attempt_v1")
    for _ in range(3):
        assert [row["run_id"] for row in e["store"].agim_candidates(1)]==[other_run]
        e["store"].control_for_state(eid)
    with get_conn() as conn:
        assert dict(conn.execute("SELECT execution_attempt,fencing_token FROM mybot_turn_state WHERE run_id=?",(e["rid"],)).fetchone())==before
        assert conn.execute("SELECT COUNT(*) FROM invstbot_engine_delivery WHERE kind='control'").fetchone()[0]==1
        conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE execution_id=?",(eid,))
        conn.execute("UPDATE invstbot_engine_session SET writer_execution_id=NULL WHERE writer_execution_id=?",(eid,))
    assert e["store"].agim_candidates(1)[0]["run_id"]==e["rid"]


def test_new_user_run_after_quarantine_uses_one_stable_isolated_lineage(engine):
    e=engine;old=e["prepared"]["body"];old_session=old["session_id"]
    e["store"].quarantine(old["execution_id"],"EVENT_INTEGRITY")
    with get_conn() as conn:
        # Even if the remote execution disappears later, its quarantined
        # session checkpoint must never silently become current again.
        conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE execution_id=?",(old["execution_id"],))
        conn.execute("UPDATE invstbot_engine_session SET writer_execution_id=NULL WHERE session_id=?",(old_session,))
        new_run=int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'queued','new user request','message')",(e["uid"],e["bid"])).lastrowid)
    ensure_turn(e["uid"],e["bid"],new_run,text="new user request")
    pin_run(e["uid"],e["bid"],new_run,runtime_backend="agim",runtime_version=HarnessSettings.runtime_pin(e["endpoint"]),protocol_version=1,billing_owner="model_proxy_attempt_v1")
    assert e["store"].agim_candidates(1)[0]["run_id"]==new_run
    ctrl=TurnController.from_lease(e["uid"],e["bid"],new_run,claim_turn(e["uid"],e["bid"],new_run,runtime_backend="agim"))
    prepared=ExecutionBuilder(e["gateway"],e["store"]).prepare(ctrl,e["endpoint"],HarnessSettings.runtime_pin(e["endpoint"]))
    assert prepared["body"]["session_id"]!=old_session and prepared["body"]["resume_checkpoint"] is None
    with transaction_scope() as conn:
        base=conn.execute("SELECT generation_key,successor_generation_key FROM invstbot_engine_session WHERE session_id=?",(old_session,)).fetchone()
        assert base["successor_generation_key"]
        same=e["store"].session(conn,user_id=e["uid"],bot_id=e["bid"],generation_key=base["generation_key"],runtime_pin=HarnessSettings.runtime_pin(e["endpoint"]),instance_id=e["endpoint"].instance_id,new_user_run_id=new_run+100)
        assert same["session_id"]==prepared["body"]["session_id"]


def test_quarantined_current_run_cannot_reset_its_native_state(engine):
    e=engine;old=e["prepared"]["body"]
    e["store"].quarantine(old["execution_id"],"EVENT_INTEGRITY")
    with transaction_scope() as conn:
        base=conn.execute("SELECT generation_key FROM invstbot_engine_session WHERE session_id=?",(old["session_id"],)).fetchone()["generation_key"]
        with pytest.raises(EngineConflict,match="SESSION_UNAVAILABLE"):
            e["store"].session(conn,user_id=e["uid"],bot_id=e["bid"],generation_key=base,runtime_pin=HarnessSettings.runtime_pin(e["endpoint"]),instance_id=e["endpoint"].instance_id,new_user_run_id=e["rid"])


def test_cancel_commits_control_and_revokes_still_valid_capability(engine):
    e = engine; eid = e["prepared"]["body"]["execution_id"]
    assert HarnessWorker._authorization(eid)
    control_turn(e["uid"], e["bid"], e["rid"], "cancel", expected_plan_version=1, client_request_id="cancel")
    assert HarnessWorker._authorization(eid) is None
    command = e["store"].control_for_state(eid)
    assert command["operation"] == "cancel"
    assert command == e["store"].control_for_state(eid)
    with get_conn() as conn:
        assert conn.execute("SELECT kind FROM invstbot_engine_delivery ORDER BY CASE WHEN kind='control' THEN 0 ELSE 1 END LIMIT 1").fetchone()[0] == "control"


def test_event_replay_dedup_and_conflicting_replay_quarantines(engine):
    e = engine; ev = event(e, 1, "execution.started", {"session_revision": 0})
    assert e["store"].apply_event(ev)["acked_seq"] == 1
    assert e["store"].apply_event(ev)["duplicate"] is True
    ev["data"]["session_revision"] = 1
    with pytest.raises(EngineConflict, match="EVENT_INTEGRITY"):
        e["store"].apply_event(ev)
    assert e["store"].execution_context(ev["execution_id"])["binding"]["status"] == "quarantined"
    assert get_turn(e["uid"],e["bid"],e["rid"])["phase"]=="failed"
    with get_conn() as conn:
        assert e["store"].public_stream(conn,e["rid"])[0][-1]["status"]=="failed"
        assert conn.execute("SELECT COUNT(*) FROM invstbot_engine_delivery WHERE kind='control'").fetchone()[0]==1


def test_quarantining_an_old_binding_does_not_release_current_successor(engine):
    e=engine;old=e["prepared"]["body"]["execution_id"]
    control_turn(e["uid"],e["bid"],e["rid"],"steer",text="new goal",expected_plan_version=1,client_request_id="steer")
    lease=claim_turn(e["uid"],e["bid"],e["rid"],runtime_backend="agim")
    before=get_turn(e["uid"],e["bid"],e["rid"])
    e["store"].quarantine(old,"EVENT_INTEGRITY")
    after=get_turn(e["uid"],e["bid"],e["rid"])
    assert after["phase"]==before["phase"]=="planning"
    assert e["store"].execution_context(old)["state"]["fencing_token"]==lease["fencing_token"]


def test_absolute_expiry_publishes_safe_terminal_in_same_recovery_transaction(engine):
    e=engine
    with get_conn() as conn:conn.execute("UPDATE mybot_turn_state SET expires_at='2020-01-01' WHERE run_id=?",(e["rid"],))
    assert e["store"].recover_expired()==[e["rid"]]
    with get_conn() as conn:
        row=conn.execute("SELECT status,error,answer FROM mybot_run WHERE id=?",(e["rid"],)).fetchone()
        assert row["status"]=="failed" and row["error"]=="harness_absolute_expiry"
        stream,closed=e["store"].public_stream(conn,e["rid"])
        assert closed and stream[-1]["kind"]=="done" and stream[-1]["status"]=="failed"
        assert "harness_" not in stream[-1]["answer"]


def test_unbound_queued_expiry_does_not_occupy_candidate_limit(engine):
    e=engine
    with get_conn() as conn:
        bid=int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'expired queued',1)",(e["uid"],)).lastrowid)
        rid=int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'queued','expired','message')",(e["uid"],bid)).lastrowid)
    ensure_turn(e["uid"],bid,rid,text="expired")
    pin_run(e["uid"],bid,rid,runtime_backend="agim",runtime_version=HarnessSettings.runtime_pin(e["endpoint"]),protocol_version=1,billing_owner="model_proxy_attempt_v1")
    with get_conn() as conn:conn.execute("UPDATE mybot_turn_state SET expires_at='2020-01-01' WHERE run_id=?",(rid,))
    assert e["store"].agim_candidates(1)==[]
    assert e["store"].recover_expired()==[rid]
    with get_conn() as conn:
        assert conn.execute("SELECT status FROM mybot_run WHERE id=?",(rid,)).fetchone()[0]=="failed"
        assert e["store"].public_stream(conn,rid)[0][-1]["status"]=="failed"


def test_event_gap_does_not_ack_or_mutate(engine):
    e = engine
    with pytest.raises(EngineConflict, match="EVENT_GAP"):
        e["store"].apply_event(event(e, 2, "execution.started", {"session_revision": 0}))
    assert e["store"].execution_context(e["prepared"]["body"]["execution_id"])["binding"]["event_seq"] == 0


def test_unicode_delta_and_diagnostic_sentence_not_published_mid_chunk(engine):
    e = engine
    e["store"].apply_event(event(e, 1, "answer.delta", {"answer_revision": 1, "offset": 0, "text": "您好😀。数据"}))
    e["store"].apply_event(event(e, 2, "answer.delta", {"answer_revision": 1, "offset": len("您好😀。数据"), "text": "缺口尚未解决。"}))
    with get_conn() as conn:
        rows, _ = e["store"].public_stream(conn, e["rid"])
    text = "".join(r.get("text", "") for r in rows if r["kind"] == "answer_delta")
    assert "您好😀。" in text and "缺口" not in text


def test_old_fence_private_event_audited_but_never_projected(engine):
    e = engine
    control_turn(e["uid"], e["bid"], e["rid"], "pause", expected_plan_version=1, client_request_id="pause")
    result = e["store"].apply_event(event(e, 1, "answer.delta", {"answer_revision": 1, "offset": 0, "text": "旧执行器。"}))
    assert result["live"] is False
    with get_conn() as conn:
        assert conn.execute("SELECT projected FROM invstbot_engine_event").fetchone()[0] == 0
        assert e["store"].public_stream(conn, e["rid"])[0] == []


@pytest.mark.parametrize("revocation",["expired","disabled_user","disabled_bot","quarantined"])
def test_revoked_live_authority_never_publishes_remote_answer(engine,revocation):
    e=engine
    with get_conn() as conn:
        if revocation=="expired":conn.execute("UPDATE mybot_turn_state SET lease_until='2020-01-01' WHERE run_id=?",(e["rid"],))
        elif revocation=="disabled_user":conn.execute("UPDATE user SET enabled=0 WHERE id=?",(e["uid"],))
        elif revocation=="disabled_bot":conn.execute("UPDATE mybot SET enabled=0 WHERE id=?",(e["bid"],))
        else:conn.execute("UPDATE invstbot_harness_binding SET status='quarantined'")
    result=e["store"].apply_event(event(e,1,"answer.delta",{"answer_revision":1,"offset":0,"text":"late content。"}))
    assert result["live"] is False
    with get_conn() as conn:assert e["store"].public_stream(conn,e["rid"])[0]==[]


def test_inbox_terminal_and_business_state_are_one_transaction(engine):
    e = engine
    def broken(conn, binding, data):
        conn.execute("UPDATE mybot_run SET answer='must rollback' WHERE id=?", (e["rid"],))
        raise RuntimeError("simulated crash before commit")
    with pytest.raises(RuntimeError):
        e["store"].apply_event(closed(e), accept_terminal=broken)
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM invstbot_engine_event").fetchone()[0] == 0
        assert not conn.execute("SELECT answer FROM mybot_run WHERE id=?", (e["rid"],)).fetchone()[0]
    assert e["store"].execution_context(e["prepared"]["body"]["execution_id"])["binding"]["status"] == "accepted"
    with get_conn() as conn:assert conn.execute("SELECT COUNT(*) FROM invstbot_engine_delivery WHERE kind='ack'").fetchone()[0]==0


@pytest.mark.asyncio
async def test_crash_after_terminal_commit_before_direct_ack_is_recovered_from_outbox(engine):
    e=engine
    task=e["ctrl"].start_task("respond");e["ctrl"].finish_task(task,{"status":"completed"},answer="final answer")
    old=worker(e);terminal=closed(e)
    with patch("app.mybot._persist_run_proposal"),patch("app.mybot.persist_history_focus"),patch("app.mybot_wake.finalize_schedule_wake"):
        old._apply_event(terminal)  # Process disappears before callbacks/direct ACK.
    await old.aclose()
    assert e["store"].active_bindings()==[]
    client=Mock(capabilities=AsyncMock(return_value={}),ack=AsyncMock(return_value={}),aclose=AsyncMock())
    restarted=HarnessWorker(e["settings"],e["issuer"],store=e["store"],gateway=e["gateway"],client_factory=lambda *_:client)
    try:
        await restarted.deliver_once()
        client.ack.assert_awaited_once_with(terminal["execution_id"],1)
        with get_conn() as conn:
            assert conn.execute("SELECT status FROM invstbot_engine_delivery WHERE kind='ack'").fetchone()[0]=="acked"
        assert e["store"].apply_event(terminal)["duplicate"]
        with get_conn() as conn:assert conn.execute("SELECT COUNT(*) FROM invstbot_engine_delivery WHERE kind='ack'").fetchone()[0]==1
    finally:await restarted.aclose()


@pytest.mark.asyncio
async def test_waiting_execution_closed_then_cancel_releases_final_hold_without_active_binding(engine):
    e=engine;eid=e["prepared"]["body"]["execution_id"]
    with get_conn() as conn:
        conn.execute("UPDATE user_point_account SET balance=10000,reserved=27 WHERE user_id=?",(e["uid"],))
        conn.execute("INSERT INTO invstbot_model_root_hold(run_id,user_id,bot_id,final_model_key,prices_json,held_points,required_points,status,updated_at) VALUES(?,?,?,'synthetic','{}',20,20,'held','now')",(e["rid"],e["uid"],e["bid"]))
    task=e["ctrl"].start_task("respond");e["ctrl"].finish_task(task,{"status":"waiting_user","reason":"clarification"})
    with get_conn() as conn:conn.execute("UPDATE invstbot_harness_binding SET status='closed' WHERE execution_id=?",(eid,))
    control_turn(e["uid"],e["bid"],e["rid"],"cancel",expected_plan_version=1,client_request_id="cancel-waiting")
    assert e["store"].active_bindings()==[]
    w=worker(e)
    try:
        await w.reconcile_once()
        with get_conn() as conn:
            assert conn.execute("SELECT held_points FROM invstbot_model_root_hold WHERE run_id=?",(e["rid"],)).fetchone()[0]==0
            # Only the final projection's 20 points are released. Other
            # unresolved external exposure is not cleared by this recovery.
            assert conn.execute("SELECT reserved FROM user_point_account WHERE user_id=?",(e["uid"],)).fetchone()[0]==7
    finally:await w.aclose()


@pytest.mark.parametrize("complete,expected", [(True, "succeeded"), (False, "partial")])
def test_product_finalizer_accepts_authoritative_tasks_not_engine_success(engine, complete, expected):
    e = engine
    if complete:
        binding = e["ctrl"].start_task("respond")
        e["ctrl"].finish_task(binding, {"status": "completed"}, answer="您好。这是本轮回答。")
    w = worker(e)
    terminal = closed(e)
    with patch("app.mybot._persist_run_proposal"), patch("app.mybot.persist_history_focus"), patch("app.mybot_wake.finalize_schedule_wake"):
        result, callbacks, controllers = w._apply_event(terminal)
    assert result["acked_seq"] == 1
    with get_conn() as conn:
        assert conn.execute("SELECT status FROM mybot_run WHERE id=?", (e["rid"],)).fetchone()[0] == expected
        assert e["store"].public_stream(conn, e["rid"])[0][-1]["status"] == expected
    assert e["store"].apply_event(terminal)["duplicate"]
    assert all(c[0].__name__ not in {"schedule_history_summary_refresh", "enqueue_session_compact"} for c in callbacks)
    asyncio.run(w.aclose())


def test_large_answer_ref_is_verified_and_used_for_product_finalization(engine):
    e = engine; text = "这是完整研究正文。\n" * 9000
    ref = e["gateway"].publish_blob(e["uid"], e["bid"], e["rid"], "artifact", text.encode())
    e["gateway"].grant_ref(e["prepared"]["body"]["execution_id"], ref["object_id"], "blob")
    ev = closed(e, text="")
    ev["data"]["candidate"]["answer_ref"] = ref
    w = worker(e)
    with patch("app.mybot._persist_run_proposal"), patch("app.mybot.persist_history_focus"), patch("app.mybot_wake.finalize_schedule_wake"):
        w._apply_event(ev)
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM library_item WHERE user_id=?", (e["uid"],)).fetchone()[0] >= 1
    asyncio.run(w.aclose())


def test_session_checkpoint_cannot_rewind(engine):
    e = engine
    e["store"].apply_event(event(e, 1, "checkpoint.committed", {"checkpoint_id": "cp1", "session_revision": 3, "sha256": "a" * 64}))
    with pytest.raises(EngineConflict, match="EVENT_INTEGRITY"):
        e["store"].apply_event(event(e, 2, "checkpoint.committed", {"checkpoint_id": "cp2", "session_revision": 2, "sha256": "b" * 64}))
    assert e["store"].execution_context(e["prepared"]["body"]["execution_id"])["session"]["session_revision"] == 3


def test_native_snapshot_hash_and_owner_required(engine):
    e = engine
    snapshot = {"protocol_version": 1, "session_revision": 0, "checkpoint": None, "acked_seq": 0}
    body = e["prepared"]["body"]
    for k in ("run_id", "execution_id", "session_id", "execution_owner", "fencing_token", "goal_revision", "plan_version", "lease_until", "absolute_expires_at"):
        snapshot[k] = body[k]
    snapshot.update(status="running", outcome=None, engine_outcome=None, stop_reason=None, terminal_candidate=None,
                    snapshot_through_seq=10, last_event_seq=10, replay_floor_seq=10, answer_revision=1, answer_text="恢复后的正文。")
    snapshot["snapshot_sha256"] = digest({k:v for k,v in snapshot.items() if k != "snapshot_sha256"})
    assert e["store"].apply_snapshot(snapshot)["acked_seq"] == 10
    snapshot["answer_text"] = "篡改"
    with pytest.raises(EngineConflict, match="EVENT_INTEGRITY"):
        e["store"].apply_snapshot(snapshot)


def test_completion_sql_callbacks_are_off_loop_and_failures_do_not_undo_commit():
    import threading
    seen = []
    def callback():
        seen.append(threading.get_ident())
        raise RuntimeError("notification transport unavailable")
    async def check():
        thread = threading.get_ident()
        await HarnessWorker._after_commit([(callback, (), {})], [])
        assert seen and seen[0] != thread
    asyncio.run(check())


def test_remote_stream_reader_falls_back_only_for_legacy_and_is_database_scoped(engine,tmp_path):
    import sqlite3
    e=engine;cache={}
    e["store"].apply_event(event(e,1,"answer.delta",{"answer_revision":1,"offset":0,"text":"database A。"}))
    with get_conn() as conn:
        assert e["store"].public_stream(conn,e["rid"],cache=cache)[0]
    # Same run id and reused caller cache in a legacy database must not disclose
    # a prior database's cached answer or even query the absent engine tables.
    legacy=sqlite3.connect(tmp_path/"legacy.db");legacy.row_factory=sqlite3.Row
    assert e["store"].public_stream(legacy,e["rid"],cache=cache) is None
    # An Agim pin with incomplete migrations must fail closed, never silently
    # serve legacy stream_json after a permission or missing-table error.
    legacy.executescript(harness_binding_schema())
    legacy.execute("INSERT INTO invstbot_harness_run VALUES(?,1,1,'agim','v1',1,'model_proxy_attempt_v1','now')",(e["rid"],))
    with pytest.raises(sqlite3.OperationalError):e["store"].public_stream(legacy,e["rid"],cache=cache)
    legacy.close()
