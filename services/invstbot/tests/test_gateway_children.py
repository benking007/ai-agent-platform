"""Child admission and platform acceptance use real owned SQL state."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.db import get_conn, transaction_scope
from invstbot_api.agent_gateway.child_service import ChildService
from invstbot_api.agent_gateway.contract import canonical, digest, GatewayError, timestamp
from invstbot_api.harness.children import ChildStore, child_schema
from test_harness_engine import engine


@pytest.fixture
def parent(engine):
    e = engine; body = e["prepared"]["body"]; ctrl = e["ctrl"]
    with get_conn() as conn:
        conn.executescript(child_schema())
        conn.execute("UPDATE invstbot_harness_binding SET status='running'")
        conn.execute("INSERT INTO invstbot_model_root_hold(run_id,user_id,bot_id,final_model_key,prices_json,held_points,required_points,status,updated_at) VALUES(?,?,?,'synthetic','{}',0,0,'held',?)", (e["rid"], e["uid"], e["bid"], timestamp()))
    plan = ctrl.snapshot()
    definition = {k: plan[k] for k in ("schema_version", "goal", "must_answer", "input_ids")}
    definition["tasks"] = [{"task_id": "facts", "title": "核查事实", "kind": "evidence", "question_ids": plan["must_answer"],
        "depends_on": [], "required": True, "acceptance": ["真实资料"], "supersedes_task_id": "respond"}]
    ctrl.revise_plan(definition, expected_plan_version=plan["plan_version"], reason="private research slices")
    claims = {k: body[k] for k in ("user_id", "bot_id", "run_id", "execution_id", "session_id", "execution_owner", "fencing_token", "goal_revision", "capabilities_ref", "policy_ref", "limits_ref")}
    claims["plan_version"] = ctrl.snapshot()["plan_version"]
    return {**e, "claims": claims, "service": ChildService(e["gateway"])}


def dispatch(p, command="dispatch_a", refs=None):
    return p["service"].dispatch(p["claims"], {"command_id": command,
        "request": {"task_id": "facts", "objective": "核查分配的资料事实", "evidence_refs": refs or []}})


def source(p, name, text):
    """Persist a platform-owned completed tool receipt, never a native claim."""
    store = p["gateway"]; claims = p["claims"]
    blob = store.publish_blob(p["uid"], p["bid"], p["rid"], "tool_result", text.encode())
    store.grant_ref(claims["execution_id"], blob["object_id"], "blob")
    call = {"tool": name, "arguments": {}}
    receipt = {"action_id": name, "tool_call_id": name, "status": "succeeded", "executed": True,
        "receipt_ref": blob["object_id"], "result": {"text": text}, "approval_id": None, "error_code": None}
    with get_conn() as conn:
        conn.execute("INSERT INTO invstbot_gateway_call(call_key,kind,action_id,user_id,bot_id,run_id,execution_id,fencing_token,request_hash,descriptor_json,status,receipt_json,context_json,worker_owner,lease_epoch,created_at,updated_at) VALUES(?,'tool',?,?,?,?,?,?,?,?,'succeeded',?,'{}','test',0,?,?)",
            (name, name, p["uid"], p["bid"], p["rid"], claims["execution_id"], claims["fencing_token"], digest(call), canonical(call).decode(), canonical(receipt).decode(), timestamp(), timestamp()))
    return blob


def finish(p, receipt, refs, *, text="私有分析结果", outcome="succeeded", answer_ref=None):
    eid = receipt["child_execution_id"]
    row = ChildStore().claim_for_control(eid, "test-child-monitor")
    assert row
    candidate = {"proposed_outcome": outcome, "answer_revision": 1, "answer_text": text,
        "answer_ref": answer_ref, "evidence_refs": refs, "unresolved_task_ids": []}
    with transaction_scope() as conn:
        ChildStore.terminal(conn, eid, "closed", candidate={"outcome": "candidate", "candidate": candidate,
            "engine_outcome": "success", "checkpoint_id": None, "stop_reason": None, "error_code": None})
    return p["service"].read(p["claims"], child_id=receipt["child_id"])


def test_frozen_slice_async_receipt_idempotency_and_parallel_capacity(parent):
    p = parent
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(lambda _: dispatch(p), range(8)))
    first = receipts[0]
    assert all(r == first for r in receipts)
    assert first["result"] is None and first["status"] == "accepted" and first["parallel_limit"] == 2
    assert dispatch(p, "dispatch_b")["child_id"] != first["child_id"]
    with pytest.raises(GatewayError, match="CHILD_LIMIT_EXCEEDED"):
        dispatch(p, "dispatch_c")
    with pytest.raises(GatewayError, match="IDEMPOTENCY_CONFLICT"):
        p["service"].dispatch(p["claims"], {"command_id": "dispatch_a", "request": {"task_id": "facts", "objective": "changed", "evidence_refs": []}})
    with get_conn() as conn:
        row = ChildStore.get(conn, first["child_execution_id"])
        limits = p["gateway"].control_read_snapshot(p["uid"], p["bid"], p["rid"], row["execution_id"], row["limits_ref"])["body"]
        plan = p["gateway"].control_read_snapshot(p["uid"], p["bid"], p["rid"], row["execution_id"], row["plan_ref"])["body"]
        assert limits["max_children"] == limits["max_child_depth"] == 0
        assert limits["output_tokens"] <= 8192 and limits["input_tokens"] <= 64000
        assert len(plan["tasks"]) == 1 and plan["tasks"][0]["status"] == "in_progress"
        assert conn.execute("SELECT COUNT(*) FROM mybot_run").fetchone()[0] == 1
    assert p["ctrl"].snapshot()["tasks"][-1]["status"] == "in_progress"


@pytest.mark.parametrize("name", ["fin_data_catalog", "data_index_search", "agim_now"])
def test_passing_directory_or_clock_receipt_as_attachment_cannot_launder_evidence(parent, name):
    p = parent; blob = source(p, name, '{"ok":true,"items":["metadata only"]}')
    receipt = dispatch(p, refs=[blob["object_id"]])
    closed = finish(p, receipt, [blob["object_id"]])
    assert closed["result"]["acceptance"] == "rejected"
    assert closed["result"]["answer_ref"] is None
    assert "CHILD_INVALID_EVIDENCE" in closed["result"]["validation_codes"]


def test_verified_parent_source_becomes_private_result_but_not_public_answer(parent):
    p = parent; blob = source(p, "quote_a_realtime", '{"ok":true,"data":[{"price":42.5}]}')
    closed = finish(p, dispatch(p, refs=[blob["object_id"]]), [blob["object_id"]])
    assert closed["result"]["acceptance"] == "accepted"
    assert closed["result"]["evidence_refs"] == [blob["object_id"]]
    assert p["gateway"].get_blob(p["claims"], closed["result"]["answer_ref"]) == "私有分析结果".encode()
    assert p["service"].read(p["claims"], command_id="dispatch_a") == closed
    with get_conn() as conn:
        row = conn.execute("SELECT status,answer FROM mybot_run").fetchone()
        assert row["status"] == "running" and not row["answer"]
    with pytest.raises(GatewayError, match="NOT_FOUND"):
        p["service"].read(p["claims"], command_id="absent")


@pytest.mark.parametrize("historical_run", [False, True])
def test_owned_historical_upload_is_new_input_for_independent_session(parent, historical_run):
    p = parent; store = p["gateway"]; claims = p["claims"]
    source_run = p["rid"]
    if historical_run:
        with get_conn() as conn:
            source_run = int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'succeeded','prior document','message')", (p["uid"], p["bid"])).lastrowid)
    blob = store.publish_blob(p["uid"], p["bid"], source_run, "artifact", "完整财报资料".encode())
    store.grant_ref(claims["execution_id"], blob["object_id"], "blob")
    with get_conn() as conn:
        original = json.loads(conn.execute("SELECT payload_json FROM invstbot_engine_delivery WHERE kind='create'").fetchone()[0])
    inputs = store.control_read_snapshot(p["uid"], p["bid"], p["rid"], claims["execution_id"], original["input_ref"])["body"]
    inputs["attachment_refs"] = [{"source_id": "a" * 32, "name": "report.txt", "mime": "text/plain", "kind": "text",
        "original_ref": blob, "content_ref": blob, "truncated": False, "historical": True}]
    saved = store.publish_snapshot(p["uid"], p["bid"], p["rid"], "input", inputs)
    store.grant_ref(claims["execution_id"], saved["ref"])
    with get_conn() as conn:
        conn.execute("DELETE FROM invstbot_gateway_grant WHERE execution_id=? AND object_id=?", (claims["execution_id"], original["input_ref"]))
    original["input_ref"] = saved["ref"]
    with get_conn() as conn:
        conn.execute("UPDATE invstbot_engine_delivery SET payload_json=? WHERE kind='create'", (canonical(original).decode(),))
    receipt = dispatch(p, refs=[blob["object_id"]])
    with get_conn() as conn:
        row = ChildStore.get(conn, receipt["child_execution_id"])
    child_input = store.control_read_snapshot(p["uid"], p["bid"], p["rid"], row["execution_id"], row["input_ref"])["body"]
    assert child_input["attachment_refs"][0]["historical"] is False
    assert finish(p, receipt, [blob["object_id"]])["result"]["acceptance"] == "accepted"


@pytest.mark.asyncio
async def test_join_cancel_revokes_private_child_and_cannot_accept_late_output(parent):
    p = parent; receipt = dispatch(p)
    result = await p["service"].join(p["claims"], {"command_id": "cancel_child", "child_ids": [receipt["child_id"]], "mode": "cancel", "timeout_seconds": 0})
    assert result["all_closed"] and result["children"][0]["result"]["outcome"] == "cancelled"
    with get_conn() as conn:
        row = ChildStore.get(conn, receipt["child_execution_id"])
        assert row["fencing_token"] > row["issued_fencing_token"] and not row["candidate_live"]
    with pytest.raises(GatewayError, match="CAPABILITY_DENIED"):
        p["service"].read({**p["claims"], "child_id": row["child_id"]}, child_id=receipt["child_id"])
    with pytest.raises(GatewayError, match="IDEMPOTENCY_CONFLICT"):
        await p["service"].join(p["claims"], {"command_id": "cancel_child", "child_ids": [receipt["child_id"]], "mode": "wait", "timeout_seconds": 0})


def test_unknown_or_sibling_artifact_is_not_a_source(parent):
    p = parent
    blob = p["gateway"].publish_blob(p["uid"], p["bid"], p["rid"], "artifact", b"unselected private artifact")
    with pytest.raises(GatewayError):
        dispatch(p, refs=[blob["object_id"]])
    receipt = dispatch(p)
    closed = finish(p, receipt, [blob["object_id"]])
    assert closed["result"]["acceptance"] == "rejected"


@pytest.mark.parametrize("text", ["", "[]", '{"ok":false,"error":"unavailable"}', "损坏���正文"])
def test_empty_or_damaged_parent_receipt_does_not_become_accepted_material(parent, text):
    p = parent; blob = source(p, "quote_a_realtime", text)
    closed = finish(p, dispatch(p, refs=[blob["object_id"]]), [blob["object_id"]])
    assert closed["result"]["acceptance"] == "rejected" and not closed["result"]["answer_ref"]


def test_binary_answer_is_persistently_rejected_without_poisoning_parent_join(parent):
    p = parent; receipt = dispatch(p); store = p["gateway"]
    blob = store.publish_blob(p["uid"], p["bid"], p["rid"], "artifact", b"\xff\xfe\x00")
    store.grant_ref(receipt["child_execution_id"], blob["object_id"], "blob")
    closed = finish(p, receipt, [], text="", answer_ref=blob)
    assert closed["result"]["acceptance"] == "rejected"
    assert closed["result"]["validation_codes"] == ["CHILD_INVALID_ANSWER"]
    assert p["service"].read(p["claims"], child_id=receipt["child_id"]) == closed
