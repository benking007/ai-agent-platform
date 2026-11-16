"""Real private child SQL, frozen slices, fences and restart-safe transport."""
import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock

import pytest

from app.db import get_conn,transaction_scope
from app.mybot_turn_store import control_turn
from invstbot_api.harness.builder import plan_projection
from invstbot_api.harness.children import ChildStore,child_schema
from invstbot_api.harness.child_builder import ChildExecutionBuilder
from invstbot_api.harness.child_runtime_store import ChildRuntimeStore,ChildRuntimeConflict,child_runtime_schema
from invstbot_api.harness.child_worker import ChildSupervisor
from invstbot_api.harness.contracts import digest,utc_millis
from invstbot_api.harness.client import HarnessClient
from app.time_semantics import utc_now

from test_harness_engine import engine


@pytest.fixture
def child(engine):
    e=engine;ctrl=e["ctrl"];gateway=e["gateway"]
    with get_conn() as conn:conn.executescript(child_schema()+child_runtime_schema())
    plan=ctrl.snapshot()
    definition={key:copy.deepcopy(plan[key]) for key in ("schema_version","goal","must_answer","input_ids")}
    definition["tasks"]=[{"task_id":"facts","title":"验证资料事实","kind":"research","question_ids":plan["must_answer"],"depends_on":[],"required":True,
        "acceptance":["原文材料可核验"],"supersedes_task_id":"respond"}]
    ctrl.revise_plan(definition,expected_plan_version=plan["plan_version"],reason="test slice")
    task=ctrl.start_task("facts")
    current=ctrl.snapshot();narrow=plan_projection(current)
    narrow["definition"]["tasks"]=[row for row in narrow["definition"]["tasks"] if row["task_id"]=="facts"]
    narrow["tasks"]=[row for row in narrow["tasks"] if row["task_id"]=="facts"]
    parent=e["prepared"]["body"]
    with get_conn() as conn:
        limits=gateway.snapshot(conn.execute("SELECT * FROM invstbot_gateway_object WHERE object_id=?",(parent["limits_ref"],)).fetchone())["body"]
        conn.execute("UPDATE user_point_account SET balance=100000 WHERE user_id=?",(e["uid"],))
        conn.execute("INSERT INTO invstbot_model_root_hold(run_id,user_id,bot_id,final_model_key,prices_json,held_points,required_points,status,updated_at) VALUES(?,?,?,'synthetic','{}',0,0,'held','now')",(e["rid"],e["uid"],e["bid"]))
    local=copy.deepcopy(limits);local.update(max_child_depth=0,max_children=0,max_parallel_children=0,active_seconds=60,expires_seconds=120,parallel_reads=1)
    bodies={"input":{"origin":"child","text":"核验分配的原文事实","attachment_refs":[],"history_seed_ref":None},"plan":narrow,
        "capabilities":{"profile":"subagent_slice","tools":[],"max_parallel_reads":1},"limits":local}
    refs={kind+"_ref":gateway.publish_snapshot(e["uid"],e["bid"],e["rid"],kind,body,revision=current["plan_version"])["ref"] for kind,body in bodies.items()}
    refs.update(policy_ref=parent["policy_ref"],model_binding_ref=parent["model_binding_ref"])
    children=ChildStore()
    row=children.admit(ctrl,parent_execution_id=parent["execution_id"],child_id="child-facts",task_binding=task,
        request_hash=digest({"objective":"核验分配的原文事实"}),instance_id=e["endpoint"].instance_id,**refs)
    runtime=ChildRuntimeStore(children);builder=ChildExecutionBuilder(children,runtime)
    assert children.claim_for_control(row["execution_id"],"test-control")
    descriptor=builder.prepare(row["execution_id"],"test-control")
    return dict(e,children=children,runtime=runtime,builder=builder,child=row,descriptor=descriptor,task=task)


def event(e,seq,kind,data):
    body=e["descriptor"]
    return {"v":1,"execution_id":body["execution_id"],"run_id":body["run_id"],"fencing_token":body["fencing_token"],"plan_version":body["plan_version"],
        "event_seq":seq,"event_id":body["execution_id"]+":"+str(seq),"ts":utc_millis(utc_now()),"type":kind,"data":data}


def closed(e):
    return event(e,1,"execution.closed",{"outcome":"candidate","engine_outcome":"success","stop_reason":None,"checkpoint_id":None,"error_code":None,
        "candidate":{"proposed_outcome":"succeeded","answer_revision":1,"answer_text":"私有候选，仅待平台核验。","answer_ref":None,"evidence_refs":[],"unresolved_task_ids":[]}})


def snapshot(e,*,status="running",outcome=None):
    wire=e["descriptor"]
    value={key:wire[key] for key in ("protocol_version","run_id","execution_id","session_id","execution_owner","fencing_token","goal_revision","plan_version","lease_until","absolute_expires_at")}
    value.update(session_revision=0,checkpoint=None,acked_seq=0,status=status,outcome=outcome,
        engine_outcome="aborted" if outcome=="interrupted" else None,stop_reason="runtime_restart" if outcome else None,terminal_candidate=None,
        snapshot_through_seq=0,last_event_seq=0,replay_floor_seq=1,answer_revision=0,answer_text="")
    value["snapshot_sha256"]=digest(value)
    return value


def supervisor(e,client=None):
    transport=client or Mock(aclose=AsyncMock())
    return ChildSupervisor(e["settings"],e["issuer"],children=e["children"],runtime=e["runtime"],builder=e["builder"],clients={"primary":transport})


def test_child_builder_uses_independent_wire_identity_and_no_product_run(child):
    e=child;wire=e["descriptor"];parent=e["prepared"]["body"]
    assert wire["execution_id"]!=parent["execution_id"] and wire["session_id"]!=parent["session_id"]
    assert wire["execution_owner"]!=parent["execution_owner"] and wire["fencing_token"]==1
    assert wire["run_id"]==wire["parent_run_id"]==parent["run_id"]
    assert wire["model_binding_ref"]==parent["model_binding_ref"] and wire["resume_checkpoint"] is None
    assert wire==e["builder"].prepare(wire["execution_id"],"test-control")
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM mybot_run").fetchone()[0]==1
        assert conn.execute("SELECT COUNT(*) FROM invstbot_child_delivery WHERE kind='create'").fetchone()[0]==1
        stored=conn.execute("SELECT payload_json FROM invstbot_child_delivery").fetchone()[0]
        assert "Bearer " not in stored and "private_key" not in stored


def test_child_private_terminal_and_ack_commit_together_without_root_projection(child):
    e=child;worker=supervisor(e)
    terminal=closed(e);result=worker._apply_event(terminal)
    assert result["acked_seq"]==1 and result["closed"]
    assert worker._apply_event(terminal)["duplicate"]
    with get_conn() as conn:
        row=e["children"].get(conn,e["child"]["execution_id"])
        assert row["status"]=="closed" and row["candidate_live"]==1
        assert json.loads(row["candidate_json"])["candidate"]["answer_text"]=="私有候选，仅待平台核验。"
        assert conn.execute("SELECT COUNT(*) FROM invstbot_child_delivery WHERE kind='ack'").fetchone()[0]==1
        assert conn.execute("SELECT COUNT(*) FROM invstbot_engine_public_event").fetchone()[0]==0
        assert conn.execute("SELECT status FROM mybot_turn_task WHERE run_id=? AND task_id='facts'",(e["rid"],)).fetchone()[0]=="in_progress"
        assert conn.execute("SELECT status FROM mybot_run WHERE id=?",(e["rid"],)).fetchone()[0]=="running"


@pytest.mark.parametrize("source",["event","snapshot"])
def test_running_child_status_is_projected_from_private_native_proof(child,source):
    e=child;worker=supervisor(e)
    if source=="event":worker._apply_event(event(e,1,"execution.started",{"session_revision":0}))
    else:worker._apply_snapshot(snapshot(e))
    with get_conn() as conn:
        assert e["children"].get(conn,e["child"]["execution_id"])["status"]=="running"
        assert conn.execute("SELECT native_status FROM invstbot_child_runtime").fetchone()[0]=="running"


def test_child_terminal_error_rolls_back_private_inbox_and_ack(child):
    e=child
    def broken(conn,row,data,active):
        e["children"].terminal(conn,row["execution_id"],"closed",candidate=data)
        raise RuntimeError("crash inside terminal commit")
    with pytest.raises(RuntimeError):e["runtime"].apply_event(closed(e),live=lambda conn,row:row["active"],terminal=broken)
    with get_conn() as conn:
        assert e["children"].get(conn,e["child"]["execution_id"])["status"]=="accepted"
        assert conn.execute("SELECT COUNT(*) FROM invstbot_child_event").fetchone()[0]==0
        assert conn.execute("SELECT COUNT(*) FROM invstbot_child_delivery WHERE kind='ack'").fetchone()[0]==0


def test_child_event_gap_and_conflicting_replay_never_overwrite_candidate(child):
    e=child;worker=supervisor(e)
    bad=closed(e);bad["event_seq"]=2;bad["event_id"]=bad["execution_id"]+":2"
    with pytest.raises(ChildRuntimeConflict,match="EVENT_GAP"):worker._apply_event(bad)
    worker._apply_event(closed(e))
    changed=closed(e);changed["data"]["candidate"]["answer_text"]="伪造第二结果"
    with pytest.raises(ChildRuntimeConflict,match="EVENT_INTEGRITY"):worker._apply_event(changed)
    with get_conn() as conn:assert "伪造" not in e["children"].get(conn,e["child"]["execution_id"])["candidate_json"]


@pytest.mark.parametrize("action",["pause","cancel","steer"])
def test_parent_revocation_invalidates_own_child_fence_without_confusing_parent_fence(child,action):
    e=child;worker=supervisor(e)
    control_turn(e["uid"],e["bid"],e["rid"],action,text="new scope" if action=="steer" else "",expected_plan_version=e["child"]["plan_version"],client_request_id="parent-"+action)
    worker._revoke(e["child"]["execution_id"],"PARENT_REVOKED")
    assert worker._authorization(e["child"]["execution_id"]) is None
    with get_conn() as conn:
        row=e["children"].get(conn,e["child"]["execution_id"])
        control=json.loads(conn.execute("SELECT payload_json FROM invstbot_child_delivery WHERE kind='control'").fetchone()[0])
        assert row["fencing_token"]==2 and row["issued_fencing_token"]==1
        assert control["previous_fencing_token"]==1 and control["committed_fencing_token"]==2
    worker._apply_event(closed(e))  # Late candidate is audit only, not accepted.
    with get_conn() as conn:
        assert e["children"].get(conn,e["child"]["execution_id"])["candidate_live"]==0
        assert conn.execute("SELECT accepted_live FROM invstbot_child_event").fetchone()[0]==0


def test_another_control_cannot_claim_or_cancel_a_live_child_monitor_lease(child):
    e=child
    assert e["children"].claim_for_control(e["child"]["execution_id"],"other-control") is None
    with get_conn() as conn:assert e["children"].get(conn,e["child"]["execution_id"])["status"]=="accepted"


@pytest.mark.asyncio
async def test_other_supervisor_does_not_cancel_the_existing_control_owner(child):
    e=child;client=Mock(snapshot=AsyncMock(),aclose=AsyncMock())
    worker=supervisor(e,client)
    try:
        await worker.monitor(e["child"]["execution_id"])
        client.snapshot.assert_not_awaited()
        with get_conn() as conn:
            row=e["children"].get(conn,e["child"]["execution_id"])
            assert row["status"]=="accepted" and row["control_owner"]=="test-control"
    finally:await worker.aclose()


@pytest.mark.asyncio
async def test_restart_collects_interrupted_private_snapshot_without_redispatching_a_model(child):
    e=child
    with get_conn() as conn:conn.execute("UPDATE invstbot_harness_child SET control_lease_until='2020-01-01T00:00:00.000Z' WHERE execution_id=?",(e["child"]["execution_id"],))
    client=Mock(capabilities=AsyncMock(return_value={"features":["child-executions"]}),snapshot=AsyncMock(return_value=snapshot(e,status="closed",outcome="interrupted")),
        create_child=AsyncMock(),events=Mock(),aclose=AsyncMock())
    worker=supervisor(e,client)
    try:
        await worker.monitor(e["child"]["execution_id"])
        client.create_child.assert_not_awaited();client.events.assert_not_called()
        with get_conn() as conn:
            row=e["children"].get(conn,e["child"]["execution_id"])
            assert row["status"]=="closed" and json.loads(row["candidate_json"])["outcome"]=="interrupted"
            assert conn.execute("SELECT COUNT(*) FROM invstbot_harness_child").fetchone()[0]==1
            assert conn.execute("SELECT COUNT(*) FROM mybot_run").fetchone()[0]==1
            assert conn.execute("SELECT COUNT(*) FROM invstbot_child_delivery WHERE kind='create'").fetchone()[0]==1
    finally:await worker.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("delivered",[False,True])
async def test_initial_snapshot_not_found_is_normal_only_before_durable_create_ack(child,delivered):
    from invstbot_api.harness.client import HarnessTransportError
    e=child
    client=Mock(capabilities=AsyncMock(return_value={"features":["child-executions"]}),
        snapshot=AsyncMock(side_effect=HarnessTransportError("NOT_FOUND",status=404)),aclose=AsyncMock())
    worker=supervisor(e,client);worker.owner="test-control"
    if delivered:
        with get_conn() as conn:conn.execute("UPDATE invstbot_child_delivery SET status='acked' WHERE kind='create'")
    try:
        if delivered:
            with pytest.raises(HarnessTransportError,match="NOT_FOUND"):await worker.monitor(e["child"]["execution_id"])
        else:await worker.monitor(e["child"]["execution_id"])
        with get_conn() as conn:assert e["children"].get(conn,e["child"]["execution_id"])["status"]=="accepted"
    finally:await worker.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("recovery",["closed","already_collected","running","unreachable","identity_mismatch","expired","parent_finalizing"])
async def test_renew_rejection_collects_closed_child_before_revocation_and_rechecks_authority(child,recovery):
    from invstbot_api.harness.client import HarnessTransportError
    e=child
    proof=snapshot(e,status="closed",outcome="candidate")
    proof.update(engine_outcome="success",stop_reason=None,terminal_candidate=closed(e)["data"]["candidate"],
        snapshot_through_seq=1,last_event_seq=1,answer_revision=1,answer_text="私有候选，仅待平台核验。")
    if recovery=="running":proof=snapshot(e)
    elif recovery=="identity_mismatch":proof["session_id"]="wrong-private-session"
    proof["snapshot_sha256"]=digest({key:value for key,value in proof.items() if key!="snapshot_sha256"})
    client=Mock(renew=AsyncMock(side_effect=HarnessTransportError("LEASE_EXPIRED",status=409)),snapshot=AsyncMock(return_value=proof),aclose=AsyncMock())
    if recovery=="unreachable":client.snapshot.side_effect=HarnessTransportError("UPSTREAM_UNAVAILABLE",status=503)
    worker=supervisor(e,client);worker.owner="test-control";worker.settings=SimpleNamespace(heartbeat_seconds=0)
    if recovery=="already_collected":worker._apply_event(closed(e))
    if recovery in {"expired","parent_finalizing"}:
        with get_conn() as conn:
            if recovery=="expired":conn.execute("UPDATE invstbot_harness_child SET active_deadline='2020-01-01T00:00:00.000Z' WHERE execution_id=?",(e["child"]["execution_id"],))
            else:conn.execute("UPDATE mybot_turn_state SET phase='finalizing' WHERE run_id=?",(e["rid"],))
    monitor=Mock(cancel=Mock())
    try:
        await worker._heartbeat(e["child"]["execution_id"],client,e["descriptor"],monitor)
        monitor.cancel.assert_called_once()
        with get_conn() as conn:
            row=e["children"].get(conn,e["child"]["execution_id"])
            if recovery in {"closed","already_collected"}:
                assert row["status"]=="closed" and row["candidate_live"]==1 and row["fencing_token"]==1
                assert json.loads(row["candidate_json"])["candidate"]["answer_text"]=="私有候选，仅待平台核验。"
                assert conn.execute("SELECT COUNT(*) FROM invstbot_child_delivery WHERE kind='control'").fetchone()[0]==0
                assert conn.execute("SELECT COUNT(*) FROM invstbot_child_delivery WHERE kind='ack'").fetchone()[0]==1
            else:
                assert row["candidate_live"]==0 and row["candidate_json"] is None
                assert row["status"] in {"cancelled","closed"}
                assert row["fencing_token"]==2
            assert conn.execute("SELECT status FROM mybot_turn_task WHERE task_id='facts'").fetchone()[0]=="in_progress"
    finally:await worker.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("action",["pause","cancel","steer"])
async def test_native_closed_before_control_tick_still_revokes_child_own_fence(child,action):
    e=child;worker=supervisor(e,Mock(ack=AsyncMock(return_value={}),aclose=AsyncMock()))
    control_turn(e["uid"],e["bid"],e["rid"],action,text="new slice" if action=="steer" else "",
        expected_plan_version=e["child"]["plan_version"],client_request_id="native-first-"+action)
    with get_conn() as conn:conn.execute("UPDATE invstbot_child_delivery SET status='acked' WHERE kind='create'")
    try:
        worker._apply_event(closed(e))
        await worker.tick()
        with get_conn() as conn:
            row=e["children"].get(conn,e["child"]["execution_id"])
            assert row["status"]=="cancelled" and row["fencing_token"]==2 and row["issued_fencing_token"]==1
            assert row["candidate_live"]==0 and row["candidate_json"] is None and row["error_code"]=="PARENT_REVOKED"
            assert conn.execute("SELECT native_status FROM invstbot_child_runtime").fetchone()[0]=="closed"
            assert conn.execute("SELECT COUNT(*) FROM invstbot_child_delivery WHERE kind='control'").fetchone()[0]==0
            assert worker._authorization(e["child"]["execution_id"]) is None
    finally:await worker.aclose()


@pytest.mark.asyncio
async def test_child_create_transport_sends_child_caps_to_child_route_only(child):
    import httpx,jwt
    e=child;requests=[]
    def receive(request):
        requests.append(request)
        return httpx.Response(200,json=snapshot(e))
    client=HarnessClient(e["endpoint"],e["issuer"],transport=httpx.MockTransport(receive))
    worker=supervisor(e,client)
    try:
        auth=worker._authorization(e["child"]["execution_id"])
        await client.create_child(e["descriptor"],key="child-stable-key",**auth)
        assert len(requests)==1 and requests[0].url.path=="/internal/harness/v1/child-executions"
        harness=jwt.decode(requests[0].headers["Authorization"].removeprefix("Bearer "),options={"verify_signature":False})
        gateway=jwt.decode(requests[0].headers["X-Gateway-Capability"].removeprefix("Bearer "),options={"verify_signature":False})
        assert harness["aud"]=="harness" and gateway["aud"]=="gateway"
        assert harness["fencing_token"]==1 and harness["parent_fencing_token"]==e["child"]["parent_fencing_token"]
        assert harness["execution_id"]==e["child"]["execution_id"] and harness["parent_execution_id"]!=harness["execution_id"]
        assert harness["run_id"]==str(e["rid"]) and harness["child_id"]=="child-facts"
    finally:await client.aclose()


@pytest.mark.asyncio
async def test_terminal_ack_is_delivered_after_control_restart_without_reopening_child(child):
    e=child;first=supervisor(e)
    first._apply_event(closed(e))
    with get_conn() as conn:conn.execute("UPDATE invstbot_child_delivery SET status='acked' WHERE kind='create'")
    client=Mock(ack=AsyncMock(return_value={}),create_child=AsyncMock(),aclose=AsyncMock())
    restarted=supervisor(e,client)
    try:
        await restarted.deliver_once()
        client.ack.assert_awaited_once_with(e["child"]["execution_id"],1)
        client.create_child.assert_not_awaited()
        with get_conn() as conn:
            assert conn.execute("SELECT status FROM invstbot_child_delivery WHERE kind='ack'").fetchone()[0]=="acked"
            assert e["children"].get(conn,e["child"]["execution_id"])["status"]=="closed"
    finally:await restarted.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation",["finalizing","lease_lost"])
async def test_control_tick_propagates_parent_invalidation_without_waiting_for_child_sse(child,revocation):
    e=child
    with get_conn() as conn:
        if revocation=="finalizing":conn.execute("UPDATE mybot_turn_state SET phase='finalizing' WHERE run_id=?",(e["rid"],))
        else:conn.execute("UPDATE mybot_turn_state SET lease_until='2020-01-01T00:00:00.000Z' WHERE run_id=?",(e["rid"],))
    client=Mock(capabilities=AsyncMock(return_value={"features":["child-executions"]}),control=AsyncMock(return_value={}),create_child=AsyncMock(),aclose=AsyncMock())
    worker=supervisor(e,client)
    try:
        await worker.tick()
        client.control.assert_awaited_once();client.create_child.assert_not_awaited()
        with get_conn() as conn:
            assert e["children"].get(conn,e["child"]["execution_id"])["status"]=="cancelled"
            assert conn.execute("SELECT status FROM invstbot_child_delivery WHERE kind='control'").fetchone()[0]=="acked"
    finally:await worker.aclose()


@pytest.mark.asyncio
async def test_child_feature_handshake_failure_never_submits_as_a_root_execution(child):
    e=child
    client=Mock(capabilities=AsyncMock(return_value={"features":["replay"]}),create_child=AsyncMock(),create=AsyncMock(),aclose=AsyncMock())
    worker=supervisor(e,client)
    try:
        await worker.deliver_once()
        client.create_child.assert_not_awaited();client.create.assert_not_awaited()
        with get_conn() as conn:
            assert e["children"].get(conn,e["child"]["execution_id"])["status"]=="quarantined"
            assert conn.execute("SELECT status FROM invstbot_child_delivery WHERE kind='create'").fetchone()[0]=="dead"
    finally:await worker.aclose()


@pytest.mark.asyncio
async def test_database_outage_during_child_heartbeat_cannot_orphan_quiet_monitor(child,monkeypatch):
    import sqlite3
    e=child
    client=Mock(snapshot=AsyncMock(side_effect=sqlite3.OperationalError('synthetic outage')),aclose=AsyncMock())
    worker=supervisor(e,client);worker.settings=SimpleNamespace(heartbeat_seconds=0)
    monkeypatch.setattr(worker.children,'renew_control',Mock(side_effect=sqlite3.OperationalError('synthetic outage')))
    monkeypatch.setattr(worker,'_revoke',Mock(side_effect=sqlite3.OperationalError('synthetic outage')))
    monitor=asyncio.create_task(asyncio.Event().wait())
    try:
        with pytest.raises(sqlite3.OperationalError):await worker._heartbeat(e['child']['execution_id'],client,e['descriptor'],monitor)
        with pytest.raises(asyncio.CancelledError):await monitor
        assert monitor.cancelled()
        # No successful SQL transition or refund is fabricated during outage.
        with get_conn() as conn:
            assert e['children'].get(conn,e['child']['execution_id'])['status']=='accepted'
            assert conn.execute("SELECT COUNT(*) FROM invstbot_child_delivery WHERE kind='control'").fetchone()[0]==0
    finally:
        monitor.cancel();await asyncio.gather(monitor,return_exceptions=True)
        await worker.aclose()
