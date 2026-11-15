"""Private Gateway HTTP + real SQL tests. No paid model or business I/O."""
import copy
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import time
import uuid

import httpx
import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/"services/myfund"),str(ROOT/"services/invstbot")]
from app import config,points
from app.db import get_conn
from app.mybot_harness_binding import harness_binding_schema,clear_schema_cache
from app.mybot_turn_schema import turn_schema
from app.mybot_turn_store import ensure_turn,claim_turn,control_turn
from app.mybot_turn_controller import TurnController
from invstbot_api.harness.security import InternalAuthenticator,ServiceTrust,TrustConfig,TLSClientIdentity,SERVICE_TOKEN_TYPE,EXECUTION_TOKEN_TYPE
from invstbot_api.agent_gateway.app import create_gateway_app
from invstbot_api.agent_gateway.contract import canonical,digest,decode,validate,GatewayError,control_tool_schemas
from invstbot_api.agent_gateway.schema import gateway_schema
from invstbot_api.agent_gateway.ledger_schema import sqlite_ledger_schema
from invstbot_api.agent_gateway.store import GatewayStore
from invstbot_api.agent_gateway.ledger import _pricing

PREFIX="/internal/agent-gateway/v1"


def fixture_body(kind):
    return copy.deepcopy(json.loads((ROOT/"contracts/harness/v1/fixtures"/("snapshot."+kind+".json")).read_text())["body"])


class Provider:
    def __init__(self,*,usage=True,fail=False):self.count=0;self.usage=usage;self.fail=fail
    async def stream(self,claims,model,request,timeout):
        self.count+=1
        chunk={"id":"chunk_1","object":"chat.completion.chunk","created":1,"model":"synthetic","choices":[{"index":0,"delta":{"content":"hello"},"finish_reason":None}]}
        yield json.dumps(chunk)
        if self.fail:raise ConnectionError("synthetic stream interruption")
        chunk["choices"][0].update(delta={},finish_reason="stop")
        yield json.dumps(chunk)
        if self.usage:
            chunk["choices"]=[];chunk["usage"]={"prompt_tokens":100,"completion_tokens":5,"total_tokens":105}
            yield json.dumps(chunk)
        yield "[DONE]"


class Tools:
    count=0
    def describe(self,name):
        if name!="echo":raise GatewayError("CAPABILITY_DENIED",403)
        return {"parameters":{"type":"object","properties":{},"additionalProperties":False},"read_only":True}
    async def execute(self,claims,call,capabilities,input_snapshot,context):
        self.count+=1
        return '{"ok":true,"value":42}',{}
    async def close(self):pass


@pytest.fixture
def gateway(tmp_path,monkeypatch):
    monkeypatch.setattr(config,"DB_ENGINE","sqlite");monkeypatch.setattr(config,"DB_PATH",str(tmp_path/"gateway.db"))
    monkeypatch.setattr(config,"APP_SECRET","isolated-gateway-test");monkeypatch.setattr(points,"_reserved_column_known",True)
    clear_schema_cache()
    with get_conn() as conn:
        conn.executescript('''
CREATE TABLE user(id INTEGER PRIMARY KEY,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,user_message TEXT,answer TEXT,error TEXT,execution_owner TEXT,execution_lease_until TEXT,created_at TEXT,finished_at TEXT);
CREATE TABLE user_point_account(user_id INTEGER PRIMARY KEY,balance INTEGER,reserved INTEGER DEFAULT 0,total_granted INTEGER DEFAULT 0,updated_at TEXT);
CREATE TABLE user_point_transaction(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,delta INTEGER,type TEXT,model_key TEXT,tokens_input INTEGER,tokens_output INTEGER,points INTEGER,ref_id TEXT,note TEXT,created_at TEXT,UNIQUE(user_id,type,ref_id));
CREATE TABLE pending_point_charge(ref_id TEXT PRIMARY KEY,user_id INTEGER,kind TEXT,run_id INTEGER,payload TEXT);
CREATE TABLE model(`key` TEXT PRIMARY KEY,price_per_1k_input REAL,price_per_1k_output REAL);
CREATE TABLE automation_config(id INTEGER PRIMARY KEY,payload TEXT,updated_by INTEGER,updated_at TEXT);
INSERT INTO user(id) VALUES(1),(2);
INSERT INTO mybot(id,user_id) VALUES(10,1),(20,2);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,created_at) VALUES(100,1,10,'running','hello','2026-11-15 00:00:00'),(200,2,20,'running','other user','2026-11-15 00:00:00');
INSERT INTO user_point_account(user_id,balance) VALUES(1,10000),(2,10000);
INSERT INTO model VALUES('synthetic',.57,2.3);
'''+turn_schema()+harness_binding_schema()+sqlite_ledger_schema()+gateway_schema())
    ensure_turn(1,10,100,text="hello");lease=claim_turn(1,10,100,owner="control_1")
    ctrl=TurnController.from_lease(1,10,100,lease);execution_id=str(uuid.uuid4())
    with get_conn() as conn:
        conn.execute("INSERT INTO invstbot_harness_run VALUES(100,1,10,'agim','test',1,'model_proxy_attempt_v1','2026-11-15 00:00:00')")
        conn.execute("INSERT INTO invstbot_harness_binding(execution_id,run_id,user_id,bot_id,runtime_backend,runtime_version,protocol_version,billing_owner,execution_owner,fencing_token,session_id,instance_id,lease_until,capabilities_ref,policy_ref,limits_ref,status,checkpoint_id,event_seq,created_at,updated_at) VALUES(?,100,1,10,'agim','test',1,'model_proxy_attempt_v1','control_1',?,'session_1','runtime_1',?,'caps_1','policy_1','limits_1','running',NULL,0,'2026-11-15 00:00:00','2026-11-15 00:00:00')",(execution_id,ctrl.fencing_token,lease["lease_until"]))
    store=GatewayStore()
    refs=[]
    instruction=store.publish_blob(1,10,100,"artifact",b"Use authorized tools only.");refs.append(instruction["object_id"])
    caps=fixture_body("capabilities");caps["profile"]="chat";caps["tools"]=[{"name":"echo","schema_version":"1","description":"Echo","parameters":{"type":"object","properties":{},"additionalProperties":False},"read_only":True,"parallel_safe":True,"approval_required":False}]
    policy=fixture_body("policy");policy["instruction_ref"]=instruction
    with get_conn() as conn:pricing=_pricing(conn,"synthetic",1)
    model=fixture_body("model_binding");model.update(model="synthetic",billing_mode="platform",price_version=pricing["version"])
    inputs=fixture_body("input");inputs["text"]="hello"
    for kind,ref,value in (("capabilities","caps_1",caps),("policy","policy_1",policy),("limits","limits_1",fixture_body("limits")),("model_binding","model_1",model),("input","input_1",inputs)):
        store.publish_snapshot(1,10,100,kind,value,ref=ref);refs.append(ref)
    store.register_model_pricing("model_1",pricing)
    for ref in refs:store.grant_ref(execution_id,ref,"blob" if ref==instruction["object_id"] else "snapshot")
    claims={"user_id":"1","bot_id":"10","run_id":"100","execution_id":execution_id,"session_id":"session_1","execution_owner":"control_1","fencing_token":ctrl.fencing_token,"goal_revision":1,"plan_version":1,"capabilities_ref":"caps_1","policy_ref":"policy_1","limits_ref":"limits_1"}
    runtime_key,control_key,execution_key=(Ed25519PrivateKey.generate() for _ in range(3))
    def public(key):return key.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo)
    scopes=frozenset({"gateway:read","gateway:write","models:call","tools:call"})
    trust=TrustConfig(audience="gateway",service_issuer="platform-services",execution_issuer="platform-executions",services={
        "agim-harness":ServiceTrust({"runtime":public(runtime_key)},frozenset({"a"*64}),scopes),
        "invstbot-control":ServiceTrust({"control":public(control_key)},frozenset({"b"*64}),frozenset({"gateway:read"}))},execution_keys={"execution":public(execution_key)})
    def headers(*,control=False,changes=None):
        now=int(time.time());common={"iat":now,"nbf":now,"exp":now+60,"aud":"gateway"}
        subject="invstbot-control" if control else "agim-harness"
        service={**common,"iss":"platform-services","sub":subject,"jti":"service_1","scopes":list(scopes) if not control else ["gateway:read"]}
        result={"X-Service-Authorization":"Bearer "+jwt.encode(service,control_key if control else runtime_key,algorithm="EdDSA",headers={"kid":"control" if control else "runtime","typ":SERVICE_TOKEN_TYPE}),"Idempotency-Key":uuid.uuid4().hex}
        if not control:
            payload={**common,"iss":"platform-executions","sub":"agim-harness","jti":"execution_1",**claims,**(changes or {})}
            result["Authorization"]="Bearer "+jwt.encode(payload,execution_key,algorithm="EdDSA",headers={"kid":"execution","typ":EXECUTION_TOKEN_TYPE})
        return result
    provider=Provider();tools=Tools()
    # Explicit test transport injection. The production default refuses missing
    # TLS scope and never obtains this identity from an HTTP client header.
    app=create_gateway_app(InternalAuthenticator(trust),store,provider,tools,peer_resolver=lambda request:TLSClientIdentity("b"*64 if request.url.query.find("control_peer=1")>=0 else "a"*64))
    yield {"app":app,"store":store,"claims":claims,"headers":headers,"ctrl":ctrl,"provider":provider,"tools":tools,"execution_id":execution_id,"trust":trust}
    clear_schema_cache()


@pytest_asyncio.fixture
async def client(gateway):
    async with gateway["app"].router.lifespan_context(gateway["app"]):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway["app"],raise_app_exceptions=False),base_url="https://gateway.test") as value:
            yield value


async def upload(client,gateway,value,kind="model_payload"):
    raw=canonical(value) if not isinstance(value,bytes) else value
    response=await client.post(PREFIX+"/blobs",content=raw,headers={**gateway["headers"](),"Content-Type":"application/octet-stream","X-Blob-Kind":kind,"X-Content-SHA256":hashlib.sha256(raw).hexdigest()})
    assert response.status_code==201,response.text
    return response.json()


async def model_call(client,gateway,*,name="model_call_1",control_tools=False,phase="research",binding=None,text="hello",expected=201):
    value={"session_id":"session_1","session_revision":0,"checkpoint_id":None,"model_binding_ref":"model_1","evidence_refs":[],"request":{"messages":[{"role":"user","content":text}],"max_tokens":100,"stream":True}}
    projection=copy.deepcopy(value)
    if control_tools:
        value["request"]["tools"]=[{"type":"function","function":{"name":name,"description":"Platform plan","parameters":params}} for name,params in control_tool_schemas().items()]
    call={"model_step_id":"step_"+name,"model_call_id":name,"model_binding_ref":"model_1","budget_phase":phase,"stage":"final" if phase=="final" else "main","task_binding":binding,"payload_ref":await upload(client,gateway,value),"final_projection_ref":await upload(client,gateway,projection),"protocol":"openai_chat","stream":True}
    request={"kind":"model","request_sha256":digest(call),"call":call}
    permit=await client.post(PREFIX+"/permits",json=request,headers=gateway["headers"]())
    assert permit.status_code==expected,permit.text
    if expected!=201:return permit
    return {**call,"permit_id":permit.json()["permit_id"],"nonce":permit.json()["nonce"]}


def frames(response):return [decode(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


@pytest.mark.asyncio
async def test_model_transport_charges_one_real_attempt_and_replays_without_resending(client,gateway):
    call=await model_call(client,gateway,control_tools=True)
    response=await client.post(PREFIX+"/model-calls",json=call,headers=gateway["headers"]())
    assert response.status_code==200,response.text
    events=frames(response)
    assert events[-1]["type"]=="model.finished"
    for event in events:validate("ModelStreamEvent",event)
    assert events[-1]["data"]["receipt"]["attempts"][0]["usage_source"]=="provider"
    replay=await client.post(PREFIX+"/model-calls",json=call,headers=gateway["headers"]())
    assert frames(replay)==events and gateway["provider"].count==1
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM invstbot_model_attempt").fetchone()[0]==1
        assert conn.execute("SELECT COUNT(*) FROM user_point_transaction").fetchone()[0]==1


@pytest.mark.asyncio
async def test_missing_usage_stays_held_while_complete_reply_is_recoverable(client,gateway):
    gateway["provider"].usage=False
    call=await model_call(client,gateway)
    response=await client.post(PREFIX+"/model-calls",json=call,headers=gateway["headers"]())
    receipt=frames(response)[-1]["data"]["receipt"]
    assert receipt["status"]=="succeeded" and receipt["attempts"][0]["settlement"]=="held"
    assert receipt["attempts"][0]["input_tokens"] is None
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_point_transaction").fetchone()[0]==0
        assert conn.execute("SELECT reserved FROM user_point_account WHERE user_id=1").fetchone()[0]>0


@pytest.mark.asyncio
async def test_stream_failure_never_joins_fallback_and_unknown_is_not_refunded(client,gateway):
    gateway["provider"].fail=True
    call=await model_call(client,gateway)
    response=await client.post(PREFIX+"/model-calls",json=call,headers=gateway["headers"]())
    event=frames(response)[-1]
    assert event["type"]=="model.failed" and event["data"]["receipt"]["status"]=="uncertain"
    assert gateway["provider"].count==1
    with get_conn() as conn:assert conn.execute("SELECT status FROM invstbot_model_attempt").fetchone()[0]=="unknown"


@pytest.mark.asyncio
async def test_objects_are_explicitly_granted_and_hash_checked_and_tokens_revoke(client,gateway):
    blob=await upload(client,gateway,b"private report","artifact")
    response=await client.get(PREFIX+"/blobs/"+blob["object_id"],headers=gateway["headers"]())
    assert response.content==b"private report"
    alien=gateway["store"].publish_blob(1,10,100,"artifact",b"not granted")
    assert (await client.get(PREFIX+"/blobs/"+alien["object_id"],headers=gateway["headers"]())).status_code==404
    with get_conn() as conn:conn.execute("UPDATE user SET enabled=0 WHERE id=1")
    assert (await client.get(PREFIX+"/blobs/"+blob["object_id"],headers=gateway["headers"]())).status_code==409


@pytest.mark.asyncio
async def test_closed_execution_control_read_uses_original_owner_and_grant(client,gateway):
    blob=await upload(client,gateway,b"long result","artifact")
    with get_conn() as conn:conn.execute("UPDATE invstbot_harness_binding SET status='closed'")
    denied=await client.get(PREFIX+"/blobs/"+blob["object_id"],headers=gateway["headers"]())
    assert denied.status_code==409
    query="?execution_id="+gateway["execution_id"]+"&control_peer=1"
    allowed=await client.get(PREFIX+"/blobs/"+blob["object_id"]+query,headers=gateway["headers"](control=True))
    assert allowed.status_code==200 and allowed.content==b"long result"


@pytest.mark.asyncio
async def test_peer_header_does_not_replace_verified_tls_identity(client,gateway):
    app=create_gateway_app(InternalAuthenticator(gateway["trust"]),gateway["store"],gateway["provider"],gateway["tools"])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="https://gateway.test") as plain:
        response=await plain.get(PREFIX+"/snapshots/caps_1",headers={**gateway["headers"](),"X-Client-Cert-Sha256":"a"*64})
    assert response.status_code==401


@pytest.mark.asyncio
async def test_model_payload_identity_and_protocol_pairs_are_enforced(client,gateway):
    call=await model_call(client,gateway)
    bad=copy.deepcopy(call);bad["payload_ref"]["sha256"]="f"*64
    response=await client.post(PREFIX+"/model-calls",json=bad,headers=gateway["headers"]())
    assert response.status_code==409 and gateway["provider"].count==0


@pytest.mark.asyncio
async def test_plan_start_and_tool_call_are_idempotent_and_share_owner(client,gateway):
    initial=gateway["ctrl"].snapshot()
    request={"command_id":"start_1","operation":"start_task","expected_plan_version":1,"payload":{"task_id":"respond","expected_task_state_version":initial["tasks"][0]["task_state_version"]}}
    response=await client.post(PREFIX+"/plan-commands",json=request,headers=gateway["headers"]())
    assert response.status_code==200,response.text
    binding=response.json()["task_binding"]
    again=await client.post(PREFIX+"/plan-commands",json=request,headers=gateway["headers"]())
    assert again.json()==response.json()
    call={"action_id":"act_1","tool_call_id":"tool_1","model_step_id":None,"tool":"echo","schema_version":"1","task_binding":binding,"arguments":{},"budget_phase":"research","stage":"main"}
    permit=await client.post(PREFIX+"/permits",json={"kind":"tool","request_sha256":digest(call),"call":call},headers=gateway["headers"]())
    assert permit.status_code==201,permit.text
    call.update(permit_id=permit.json()["permit_id"],nonce=permit.json()["nonce"])
    response=await client.post(PREFIX+"/tool-calls",json=call,headers=gateway["headers"]())
    assert response.status_code in {200,202},response.text
    import asyncio
    for _ in range(100):
        receipt=await client.get(PREFIX+"/tool-calls/act_1",headers=gateway["headers"]())
        if receipt.json()["status"]!="running":break
        await asyncio.sleep(.02)
    assert receipt.json()["status"]=="succeeded",receipt.text
    duplicate=await client.post(PREFIX+"/tool-calls",json=call,headers=gateway["headers"]())
    assert duplicate.json()==receipt.json() and gateway["tools"].count==1
    assert gateway["store"].read_tool_receipt_by_ref(1,10,100,receipt.json()["receipt_ref"])==receipt.json()


def test_rfc8785_numeric_and_unicode_order_is_shared_contract():
    assert canonical({"z":1.0,"a":1e-7})==b'{"a":1e-7,"z":1}'
    with pytest.raises(GatewayError):canonical({"bad":float("nan")})


async def start_respond(client,gateway):
    task=gateway["ctrl"].snapshot()["tasks"][0]
    response=await client.post(PREFIX+"/plan-commands",json={"command_id":"start_respond","operation":"start_task","expected_plan_version":1,"payload":{"task_id":"respond","expected_task_state_version":task["task_state_version"]}},headers=gateway["headers"]())
    assert response.status_code==200,response.text
    return response.json()["task_binding"]


@pytest.mark.asyncio
async def test_final_permit_hash_failure_is_atomic_and_final_blocks_research(client,gateway):
    binding=await start_respond(client,gateway)
    call=await model_call(client,gateway)
    descriptor={k:v for k,v in call.items() if k not in {"permit_id","nonce"}}
    descriptor.update(budget_phase="final",stage="final",task_binding=binding)
    response=await client.post(PREFIX+"/permits",json={"kind":"model","request_sha256":"f"*64,"call":descriptor},headers=gateway["headers"]())
    assert response.status_code==409
    assert gateway["ctrl"].snapshot()["phase"]=="running"
    final=await model_call(client,gateway,name="final_call",phase="final",binding=binding)
    assert gateway["ctrl"].snapshot()["phase"]=="finalizing"
    assert (await client.post(PREFIX+"/model-calls",json=call,headers=gateway["headers"]())).status_code==409
    done=await client.post(PREFIX+"/model-calls",json=final,headers=gateway["headers"]())
    assert frames(done)[-1]["type"]=="model.finished"


@pytest.mark.asyncio
async def test_window_rejection_preserves_dynamic_final_hold_without_attempt(client,gateway):
    response=await model_call(client,gateway,text="研究"*160000,expected=429)
    assert response.json()["error"]["code"]=="MODEL_WINDOW_EXCEEDED"
    with get_conn() as conn:
        state=decode(conn.execute("SELECT budget_json FROM mybot_turn_state").fetchone()[0])
        assert state["final_input_reservation"]>131072
        assert conn.execute("SELECT held_points FROM invstbot_model_root_hold").fetchone()[0]>0
        assert conn.execute("SELECT COUNT(*) FROM invstbot_model_attempt").fetchone()[0]==0
    assert gateway["provider"].count==0


@pytest.mark.asyncio
async def test_pricebook_is_frozen_at_platform_snapshot_before_first_permit(client,gateway):
    with get_conn() as conn:conn.execute("UPDATE model SET price_per_1k_input=9000,price_per_1k_output=9000")
    call=await model_call(client,gateway)
    response=await client.post(PREFIX+"/model-calls",json=call,headers=gateway["headers"]())
    assert frames(response)[-1]["type"]=="model.finished"
    with get_conn() as conn:
        price=decode(conn.execute("SELECT pricing_json FROM invstbot_model_attempt").fetchone()[0])
        assert price["input_price"]==.57 and price["output_price"]==2.3
    with pytest.raises(GatewayError):
        with get_conn() as conn:gateway["store"].register_model_pricing("model_1",_pricing(conn,"synthetic",1))


@pytest.mark.asyncio
async def test_late_provider_usage_refreshes_receipt_without_repeating_vendor(client,gateway):
    gateway["provider"].usage=False
    call=await model_call(client,gateway)
    response=await client.post(PREFIX+"/model-calls",json=call,headers=gateway["headers"]())
    original=frames(response)[-1]["data"]["receipt"]
    attempt=original["attempts"][0]["http_attempt_id"]
    gateway["app"].state.gateway.models.ledger.settle(attempt,input_tokens=100,output_tokens=5,cached_input_tokens=0,receipt_sha256="e"*64)
    current=await client.get(PREFIX+"/model-calls/"+call["model_call_id"],headers=gateway["headers"]())
    assert current.json()["attempts"][0]["settlement"]=="settled"
    assert current.json()["response_ref"]==original["response_ref"] and gateway["provider"].count==1


@pytest.mark.asyncio
async def test_cursor_after_first_batch_replays_remaining_frames_only(client,gateway):
    provider=gateway["provider"]
    async def many(claims,model,request,timeout):
        provider.count+=1
        for index in range(140):
            yield json.dumps({"id":"long","object":"chat.completion.chunk","created":1,"model":"synthetic","choices":[{"index":0,"delta":{"content":"x"},"finish_reason":None}]})
        yield "[DONE]"
    provider.stream=many
    call=await model_call(client,gateway)
    all_events=frames(await client.post(PREFIX+"/model-calls",json=call,headers=gateway["headers"]()))
    replay=await client.post(PREFIX+"/model-calls",json=call,headers={**gateway["headers"](),"Last-Event-ID":call["model_call_id"]+":130"})
    assert replay.status_code==200,replay.text
    assert frames(replay)==all_events[130:] and provider.count==1
    invalid=await client.post(PREFIX+"/model-calls",json=call,headers={**gateway["headers"](),"Last-Event-ID":call["model_call_id"]+":9999"})
    assert invalid.status_code==409 and provider.count==1


@pytest.mark.asyncio
async def test_revocation_cancels_inflight_transport_and_keeps_unknown_hold(client,gateway):
    started=asyncio.Event();cancelled=asyncio.Event()
    async def slow(claims,model,request,timeout):
        started.set()
        try:
            await asyncio.sleep(60)
            yield "[DONE]"
        finally:cancelled.set()
    gateway["provider"].stream=slow
    call=await model_call(client,gateway)
    pending=asyncio.create_task(client.post(PREFIX+"/model-calls",json=call,headers=gateway["headers"]()))
    await asyncio.wait_for(started.wait(),2)
    control_turn(1,10,100,"cancel",expected_plan_version=1,client_request_id="cancel_gateway")
    response=await asyncio.wait_for(pending,3)
    assert cancelled.is_set() and frames(response)[-1]["type"]=="model.failed"
    with get_conn() as conn:
        assert conn.execute("SELECT status FROM invstbot_model_attempt").fetchone()[0]=="unknown"
        assert conn.execute("SELECT reserved FROM user_point_account WHERE user_id=1").fetchone()[0]>0


def test_approval_projection_reads_platform_result_and_never_reexecutes(gateway):
    from app.invstbot_approval_schema import schema as approval_schema
    from app.invstbot_approvals import canonical_arguments
    claims=gateway["claims"];store=gateway["store"]
    _,arguments,argument_hash=canonical_arguments({})
    with get_conn() as conn:
        conn.executescript(approval_schema())
        conn.execute("INSERT INTO invstbot_tool_approval(id,user_id,bot_id,run_id,tool,category,origin,reason,arguments_json,arguments_hash,turn_json,status,created_at) VALUES(7,1,10,100,'echo','read','web','test',?,?,'{}','pending','2026-11-15')",(arguments,argument_hash))
    call={"action_id":"approval_action","tool_call_id":"approval_tool","model_step_id":None,"tool":"echo","schema_version":"1","task_binding":{"task_id":"respond","task_revision":1,"task_state_version":1},"arguments":{},"budget_phase":"research","stage":"main"}
    permit=store.issue_permit(claims,{"kind":"tool","request_sha256":digest(call),"call":call},"approval_permit")
    row,_=store.accept_call(claims,"tool",{**call,"permit_id":permit["permit_id"],"nonce":permit["nonce"]},"worker_1")
    receipt={"action_id":call["action_id"],"tool_call_id":call["tool_call_id"],"status":"approval_required","executed":False,"receipt_ref":None,"result":None,"approval_id":"7","error_code":None}
    store.update_call(row["call_key"],"approval_required",receipt)
    assert store.call(call["action_id"],"tool",claims=claims)["status"]=="approval_required"
    with get_conn() as conn:conn.execute("UPDATE invstbot_tool_approval SET status='executed',result_text='{\"ok\":true}' WHERE id=7")
    first=store.call(call["action_id"],"tool",claims=claims)
    second=store.call(call["action_id"],"tool",claims=claims)
    assert first["receipt_json"]==second["receipt_json"]
    assert decode(first["receipt_json"])["executed"] is True
    assert decode(first["receipt_json"])["status"]=="succeeded" and gateway["tools"].count==0


@pytest.mark.asyncio
async def test_vendor_transport_freezes_model_parameters_and_never_follows_redirect():
    from invstbot_api.agent_gateway.model_proxy import HTTPModelProvider
    calls=[]
    async def handler(request):
        calls.append(request)
        return httpx.Response(200,content=b'data: [DONE]\n\n',headers={'content-type':'text/event-stream'})
    model=fixture_body('model_binding');model['parameters'].update(reasoning_effort='max',temperature=.8,top_p=.7)
    provider=HTTPModelProvider(lambda claims,binding:{'backend':'actual-deepseek','provider':'deepseek','base_url':'https://vendor.test/v1','api_key':'synthetic-not-real'},transport=httpx.MockTransport(handler))
    request={'messages':[{'role':'user','content':'hello'}],'model':'caller-override','temperature':9,'top_p':.9,'reasoning_effort':'low','max_tokens':100}
    assert [wire async for wire in provider.stream({},model,request,5)]==['[DONE]']
    sent=decode(calls[0].content)
    assert sent['model']=='actual-deepseek' and sent['thinking']=={'type':'enabled'}
    assert sent['reasoning_effort']=='max' and 'temperature' not in sent and 'top_p' not in sent
    assert calls[0].url==httpx.URL('https://vendor.test/v1/chat/completions')
    async def redirect(request):
        calls.append(request);return httpx.Response(307,headers={'location':'https://elsewhere.test/v1'})
    provider.transport=httpx.MockTransport(redirect)
    with pytest.raises(GatewayError):
        async for _ in provider.stream({},model,request,5):pass
    assert len(calls)==2


@pytest.mark.asyncio
async def test_gateway_owns_mcp_lifecycle_on_its_tool_loop_and_checks_role(gateway,monkeypatch):
    import threading
    from app import agent_tools,agent_runtime,skill_service,invstbot_approvals
    from app.agent_tool_registry import ToolSpec
    from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter
    from app.proxy import close_http_client
    calls=[]
    async def register():calls.append(('start',threading.get_ident(),id(asyncio.get_running_loop())));return True
    async def stop():calls.append(('stop',threading.get_ident(),id(asyncio.get_running_loop())))
    for name in ('register_ifund_mcp','register_user_data_mcp'):monkeypatch.setattr(agent_tools,name,register)
    for name in ('shutdown_ifund_mcp','shutdown_user_data_mcp'):monkeypatch.setattr(agent_tools,name,stop)
    monkeypatch.setenv('INVSTBOT_SERVICE_ROLE','gateway')
    monkeypatch.setattr(skill_service,'authorize_tool',lambda name,context:name=='qa_echo')
    async def gate(*args):return None
    monkeypatch.setattr(invstbot_approvals,'gate_tool_call',gate)
    received=[]
    async def handler(args):received.append(args);return '{"ok":true}'
    spec=ToolSpec('qa_echo','QA Echo',{'type':'object','properties':{},'additionalProperties':False},handler,access='read')
    monkeypatch.setitem(agent_tools.TOOL_REGISTRY,'qa_echo',spec)
    adapter=PlatformToolAdapter()
    try:
        assert await adapter.startup()=={'ifund_mcp':'ready','user_data_mcp':'ready'}
        main_thread=threading.get_ident()
        assert all(item[1]!=main_thread for item in calls)
        caps={'profile':'chat','tools':[{'name':'qa_echo'}]}
        call={'tool':'qa_echo','arguments':{},'action_id':'qa_action'}
        text,_=await adapter.execute(gateway['claims'],call,caps,{'origin':'message','text':'hello'}, {})
        assert decode(text)['ok'] and received[0]['_user_id']==1
        with pytest.raises(GatewayError):adapter.describe('dispatch_subagent')
        monkeypatch.setenv('INVSTBOT_SERVICE_ROLE','api')
        with pytest.raises(RuntimeError):await adapter.execute(gateway['claims'],call,caps,{'origin':'message','text':'hello'}, {})
        assert len(received)==1
    finally:await adapter.close()
    starts={item[1:] for item in calls if item[0]=='start'}
    stops={item[1:] for item in calls if item[0]=='stop'}
    assert len(starts)==1 and starts==stops


@pytest.mark.asyncio
async def test_clarification_plan_command_persists_question_before_fence_release(client,gateway):
    binding=await start_respond(client,gateway)
    ref=await upload(client,gateway,'Which market should I analyze?'.encode(),'artifact')
    request={'command_id':'clarify_1','operation':'complete_task','expected_plan_version':1,'payload':{'task_binding':binding,'proposed_status':'waiting_user','evidence_refs':[],'answer_ref':ref}}
    response=await client.post(PREFIX+'/plan-commands',json=request,headers=gateway['headers']())
    assert response.status_code==200,response.text
    assert gateway['ctrl'].snapshot()['phase']=='waiting_user'
    with get_conn() as conn:
        assert conn.execute('SELECT answer FROM mybot_run WHERE id=100').fetchone()[0]=='Which market should I analyze?'
        assert conn.execute('SELECT kind FROM mybot_turn_item ORDER BY seq DESC LIMIT 1').fetchone()[0]=='turn.waiting_delivered'
    assert (await client.get(PREFIX+'/snapshots/caps_1',headers=gateway['headers']())).status_code==409


@pytest.mark.asyncio
async def test_bad_resume_cursor_never_starts_an_unseen_provider_call(client,gateway):
    call=await model_call(client,gateway)
    response=await client.post(PREFIX+'/model-calls',json=call,headers={**gateway['headers'](),'Last-Event-ID':call['model_call_id']+':1'})
    assert response.status_code==409 and gateway['provider'].count==0
    with get_conn() as conn:assert conn.execute('SELECT COUNT(*) FROM invstbot_gateway_call').fetchone()[0]==0


@pytest.mark.asyncio
async def test_expired_accepted_call_is_reconciled_without_provider_replay(client,gateway):
    call=await model_call(client,gateway)
    row,_=gateway['store'].accept_call(gateway['claims'],'model',call,'crashed_replica')
    with get_conn() as conn:conn.execute('UPDATE invstbot_gateway_call SET lease_epoch=0')
    await gateway['app'].state.gateway.recover_expired()
    response=await client.get(PREFIX+'/model-calls/'+call['model_call_id'],headers=gateway['headers']())
    assert response.status_code==200,response.text
    assert response.json()['status']=='failed' and response.json()['attempts']==[]
    assert gateway['provider'].count==0
    with get_conn() as conn:assert conn.execute('SELECT COUNT(*) FROM invstbot_model_attempt').fetchone()[0]==0


@pytest.mark.asyncio
async def test_recovery_preserves_http_attempt_context_for_late_settlement(client,gateway):
    call=await model_call(client,gateway)
    store=gateway['store'];service=gateway['app'].state.gateway;claims=gateway['claims']
    row,_=store.accept_call(claims,'model',call,'crashed_replica')
    data=service.models.preflight(claims,call)
    _,model,limits,_,amount,final_amount,output,pricing=data
    from app.mybot_turn_budget import TurnBudgetLimits
    budget=TurnBudgetLimits(**{k:v for k,v in limits.items() if k in TurnBudgetLimits.__dataclass_fields__})
    service.models.ledger.reserve(gateway['ctrl'],http_attempt_id='crash_http',model_step_id=call['model_step_id'],model_call_id=call['model_call_id'],execution_id=claims['execution_id'],request_sha256=digest({k:v for k,v in call.items() if k not in {'permit_id','nonce'}}),model_key=model['model'],input_tokens=amount,max_output_tokens=output,final_input_tokens=final_amount,limits=budget,frozen_pricing=pricing)
    service.models.ledger.begin_send(gateway['ctrl'],'crash_http')
    store.update_call(row['call_key'],'running',context={'http_attempt_id':'crash_http'})
    with get_conn() as conn:conn.execute('UPDATE invstbot_gateway_call SET lease_epoch=0')
    await service.recover_expired()
    receipt=await client.get(PREFIX+'/model-calls/'+call['model_call_id'],headers=gateway['headers']())
    assert receipt.status_code==200,receipt.text
    assert receipt.json()['status']=='uncertain'
    assert receipt.json()['attempts'][0]['settlement']=='held'
    service.models.ledger.settle('crash_http',input_tokens=100,output_tokens=5,cached_input_tokens=0,receipt_sha256='a'*64,provider_outcome='failed')
    late=await client.get(PREFIX+'/model-calls/'+call['model_call_id'],headers=gateway['headers']())
    assert late.json()['attempts'][0]['settlement']=='settled' and late.json()['status']=='failed'
    assert gateway['provider'].count==0


def test_context_facts_store_delta_instead_of_quadratic_snapshots():
    original={'_mybot_research_evidence_state':{'schema_version':1,'owner':{'user_id':1,'bot_id':10,'run_id':100},'records':[{'id':'ev1','result':'x'*10000,'arguments':'{}'}],'stored_bytes':10002,'partial':False,'issues':[],'dropped_observations':0}}
    newer=copy.deepcopy(original)
    newer['_mybot_research_evidence_state']['records'].append({'id':'ev2','result':'new','arguments':'{}'})
    delta=GatewayStore.context_delta(original,newer)
    assert [r['id'] for r in delta['_mybot_research_evidence_state']['records']]==['ev2']
    assert len(canonical(delta))<1000
    assert GatewayStore.context_delta(newer,newer)=={}


@pytest.mark.parametrize('case',['orphan_tool','missing_tool_result','session_mismatch','unapproved_schema','remote_image'])
def test_model_preflight_rejects_incomplete_or_unauthorized_inputs(gateway,case):
    payload={'session_id':'session_1','session_revision':0,'checkpoint_id':None,'model_binding_ref':'model_1','evidence_refs':[],'request':{'messages':[{'role':'user','content':'hello'}]}}
    projection=copy.deepcopy(payload)
    if case=='orphan_tool':payload['request']['messages'].append({'role':'tool','tool_call_id':'unknown','content':'pretend result'})
    elif case=='missing_tool_result':payload['request']['messages'].append({'role':'assistant','content':None,'tool_calls':[{'id':'call_1','type':'function','function':{'name':'echo','arguments':'{}'}}]})
    elif case=='session_mismatch':payload['session_id']='alien_session'
    elif case=='unapproved_schema':payload['request']['tools']=[{'type':'function','function':{'name':'echo','parameters':{'type':'object','properties':{'_user_id':{'type':'integer'}}}}}]
    elif case=='remote_image':payload['request']['messages'][0]['content']=[{'type':'image_url','image_url':{'url':'https://unapproved.test/image'}}]
    def put(value):
        ref=gateway['store'].publish_blob(1,10,100,'model_payload',canonical(value))
        gateway['store'].grant_ref(gateway['execution_id'],ref['object_id'],'blob');return ref
    call={'model_step_id':'step_invalid','model_call_id':'call_invalid','model_binding_ref':'model_1','budget_phase':'research','stage':'main','task_binding':None,'payload_ref':put(payload),'final_projection_ref':put(projection),'protocol':'openai_chat','stream':True}
    with pytest.raises(GatewayError):gateway['app'].state.gateway.models.preflight(gateway['claims'],call)
    assert gateway['provider'].count==0
    with get_conn() as conn:assert conn.execute('SELECT COUNT(*) FROM invstbot_model_attempt').fetchone()[0]==0


@pytest.mark.asyncio
async def test_permit_expiry_and_changed_body_cannot_authorize_a_call(client,gateway):
    call=await model_call(client,gateway)
    with get_conn() as conn:conn.execute('UPDATE invstbot_gateway_permit SET expires_epoch=0')
    denied=await client.post(PREFIX+'/model-calls',json=call,headers=gateway['headers']())
    assert denied.status_code==403 and gateway['provider'].count==0
    with get_conn() as conn:assert conn.execute('SELECT COUNT(*) FROM invstbot_gateway_call').fetchone()[0]==0


@pytest.mark.asyncio
async def test_duplicate_json_keys_and_oversized_json_are_rejected_before_execution(client,gateway):
    headers={**gateway['headers'](),'Content-Type':'application/json'}
    duplicate=await client.post(PREFIX+'/permits',content=b'{"kind":"tool","kind":"model"}',headers=headers)
    assert duplicate.status_code==422
    oversized=await client.post(PREFIX+'/permits',content=b' '*1048577,headers=headers)
    assert oversized.status_code==413 and gateway['provider'].count==0


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['normal','stream','delta','post','iterator','thread'])
async def test_gateway_role_rejects_all_legacy_model_entrypoints_before_key_or_http(monkeypatch,mode):
    from app import llm
    from unittest.mock import AsyncMock,Mock
    monkeypatch.setenv('INVSTBOT_SERVICE_ROLE','gateway')
    load=Mock(side_effect=AssertionError('must not resolve keys'));client=Mock(side_effect=AssertionError('must not send vendor HTTP'))
    monkeypatch.setattr(llm,'_load_model',load);monkeypatch.setattr(llm,'_client',client)
    with pytest.raises(llm.LLMError,match='legacy_model_transport_denied'):
        if mode=='post':await llm._post_json('https://synthetic.test',{}, {},5)
        elif mode=='iterator':
            async for _ in llm._iter_stream('https://synthetic.test',{}, {},5):pass
        elif mode=='thread':await asyncio.to_thread(lambda:asyncio.run(llm.chat_completion('synthetic',[{'role':'user','content':'hello'}])))
        else:await llm.chat_completion('synthetic',[{'role':'user','content':'hello'}],stream=mode=='stream',on_delta=(lambda text:None) if mode=='delta' else None)
    load.assert_not_called();client.assert_not_called()


@pytest.mark.asyncio
async def test_legacy_control_model_entrypoint_keeps_its_existing_behavior(monkeypatch):
    from app import llm
    from unittest.mock import AsyncMock
    monkeypatch.setenv('INVSTBOT_SERVICE_ROLE','control')
    monkeypatch.setattr(llm,'_load_model',lambda key:{'key':'synthetic','backend':'synthetic','provider':'openai','thinking_protocol':'none','base_url':'https://synthetic.test','api_key':'synthetic-not-real','timeout_sec':5})
    post=AsyncMock(return_value={'choices':[{'message':{'content':'ok'},'finish_reason':'stop'}],'usage':{'prompt_tokens':10,'completion_tokens':2}})
    monkeypatch.setattr(llm,'_post_json',post)
    result=await llm.chat_completion('synthetic',[{'role':'user','content':'hello'}])
    assert result['content']=='ok' and post.await_count==1


@pytest.mark.asyncio
@pytest.mark.parametrize('intent',['create','edit'])
async def test_microapp_generation_is_denied_before_handler_even_with_old_capability(gateway,monkeypatch,intent):
    from app import agent_tools,agent_runtime
    from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter,validate_tool
    from unittest.mock import AsyncMock
    adapter=PlatformToolAdapter()
    old=agent_tools.TOOL_REGISTRY['micro_app_card'].schema['parameters']
    capability={'name':'micro_app_card','schema_version':'1','parameters':old,'read_only':False,'parallel_safe':False,'approval_required':True}
    caps={'profile':'chat','tools':[capability]}
    call={'tool':'micro_app_card','schema_version':'1','arguments':{'intent':intent,'prompt':'Make a dashboard','app_id':'synthetic'},'action_id':'blocked_micro'}
    run=AsyncMock(side_effect=AssertionError('must not dispatch a handler'))
    monkeypatch.setattr(agent_runtime,'_run_handler',run)
    for _ in range(2):
        with pytest.raises(GatewayError,match='MICROAPP_NATIVE_BUILD_UNAVAILABLE'):validate_tool(adapter,call,caps)
        with pytest.raises(GatewayError,match='MICROAPP_NATIVE_BUILD_UNAVAILABLE'):
            await adapter.execute(gateway['claims'],call,caps,{'origin':'message','text':'hello'},{})
    assert adapter.describe('micro_app_card')['parameters']['properties']['intent']['enum']==['show']
    run.assert_not_called()


@pytest.mark.asyncio
async def test_microapp_show_uses_only_existing_card_path(gateway,monkeypatch):
    from app import skill_service,invstbot_approvals,micro_research_chat
    from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter,validate_tool
    from unittest.mock import AsyncMock,Mock
    monkeypatch.setenv('INVSTBOT_SERVICE_ROLE','gateway')
    monkeypatch.setattr(skill_service,'authorize_tool',lambda name,context:True)
    async def approved(*args):return None
    monkeypatch.setattr(invstbot_approvals,'gate_tool_call',approved)
    attach=Mock(return_value={'card_id':'synthetic_card'});start=AsyncMock(side_effect=AssertionError('show must not create a job'))
    monkeypatch.setattr(micro_research_chat,'attach_card',attach);monkeypatch.setattr(micro_research_chat,'start_from_chat',start)
    adapter=PlatformToolAdapter();spec=adapter.describe('micro_app_card');caps={'profile':'chat','tools':[spec]}
    call={'tool':'micro_app_card','schema_version':'1','arguments':{'intent':'show','app_id':'existing_app'},'action_id':'show_micro'}
    validate_tool(adapter,call,caps)
    try:text,_=await adapter.execute(gateway['claims'],call,caps,{'origin':'message','text':'show my app'},{})
    finally:await adapter.close()
    assert decode(text)['ok'] is True and attach.call_count==1
    start.assert_not_called()


@pytest.mark.parametrize('name',['dispatch_subagent','ifund_ai_analyze','fund_ai_analyze'])
def test_legacy_agent_tools_cannot_be_described_or_called_with_old_schemas(name):
    from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter,validate_tool
    adapter=PlatformToolAdapter()
    with pytest.raises(GatewayError,match='LEGACY_AGENT_UNAVAILABLE'):adapter.describe(name)
    with pytest.raises(GatewayError,match='LEGACY_AGENT_UNAVAILABLE'):
        validate_tool(adapter,{'tool':name,'arguments':{},'schema_version':'1'},{'profile':'chat','tools':[{'name':name,'schema_version':'1','parameters':{},'read_only':True,'parallel_safe':True}]})
