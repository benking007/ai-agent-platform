"""Split-process admission contracts with real isolated SQL and ASGI dispatch."""
import asyncio
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock,Mock,patch

from fastapi import Depends,FastAPI,HTTPException
import httpx
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"invstbot"))

from app import config,service_role
from app.auth import create_token,get_current_user
from app.db import get_conn,init_db
from app.service_commands import (api_command_middleware,command_schema,enqueue_http,execute_command,
    owned_command,queued_http_route,router,_claim,_finish)


@pytest.fixture
def store(tmp_path,monkeypatch):
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","combined")
    monkeypatch.setattr(config,"DB_ENGINE","sqlite")
    monkeypatch.setattr(config,"DB_PATH",str(tmp_path/"role.db"))
    monkeypatch.setattr(config,"JWT_SECRET","service-role-test-secret-only-1234567890")
    init_db()
    with get_conn() as conn:
        conn.executescript(command_schema())
        uid=int(conn.execute("INSERT INTO user(username,password_hash) VALUES('roles-one','unused')").lastrowid)
        other=int(conn.execute("INSERT INTO user(username,password_hash) VALUES('roles-two','unused')").lastrowid)
        bid=int(conn.execute("INSERT INTO mybot(user_id,name) VALUES(?,'role bot')",(uid,)).lastrowid)
    monkeypatch.setattr(service_role,"_ADMISSION_HOOK",None)
    monkeypatch.setattr(service_role,"_CONTROL_COMPONENTS",{})
    return uid,other,bid


def actor(store): return {"id":store[0],"token_version":0}


def command_app(calls):
    app=FastAPI(); app.include_router(router)
    app.middleware("http")(api_command_middleware)
    @app.post("/api/mybots/{bot_id}/research")
    async def research(bot_id:int,body:dict,user=Depends(get_current_user)):
        with get_conn() as conn:
            if conn.execute("SELECT id FROM mybot WHERE id=? AND user_id=?",(bot_id,user["id"])).fetchone() is None:
                raise HTTPException(404,"机器人不存在")
        service_role.require_execution()
        calls.append((user["id"],body,service_role.current_role()))
        return {"answer":"synthetic result","user_id":user["id"]}
    return app


def test_roles_are_explicit_and_model_tool_and_background_guards_precede_io(store,monkeypatch):
    from app import llm,agent_runtime,background_tasks,jobs,scripts_runner
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","api")
    with patch.object(llm,"_load_model") as load:
        with pytest.raises(RuntimeError,match="API role"):
            asyncio.run(llm.chat_completion("synthetic",[]))
        load.assert_not_called()
    with pytest.raises(RuntimeError): asyncio.run(agent_runtime._run_handler("tool",{},None,{}))
    with pytest.raises(RuntimeError): jobs.spawn_job("job",["should-never-start"])
    with pytest.raises(RuntimeError): scripts_runner.run_script("never",{})
    async def noop(): pass
    coroutine=noop()
    with pytest.raises(background_tasks.BackgroundTaskRejected): background_tasks.spawn_background_task(coroutine,name="rejected")
    assert coroutine.cr_frame is None
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","surprise")
    with pytest.raises(RuntimeError): service_role.current_role()


def test_command_duplicate_hash_conflict_and_wrong_owner_are_persistent(store,monkeypatch):
    uid,other,bid=store; path=f"/api/mybots/{bid}/research"
    first=enqueue_http(actor(store),"POST",path,"",{"question":"q"},"same")
    assert enqueue_http(actor(store),"POST",path,"",{"question":"q"},"same")==first
    with pytest.raises(HTTPException) as conflict: enqueue_http(actor(store),"POST",path,"",{"question":"changed"},"same")
    assert conflict.value.status_code==409
    with pytest.raises(HTTPException) as hidden: owned_command(other,first["id"])
    assert hidden.value.status_code==404
    with get_conn() as conn:
        raw=conn.execute("SELECT payload_json FROM invstbot_service_command").fetchone()[0]
        assert "Authorization" not in raw and "Bearer" not in raw


@pytest.mark.asyncio
async def test_api_admits_without_execution_control_replays_with_fresh_actor_and_result(store,monkeypatch):
    calls=[]; app=command_app(calls); uid,other,bid=store
    token=create_token(uid,"roles-one",token_version=0)
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
        accepted=await client.post(f"/api/mybots/{bid}/research",json={"question":"q","user_id":other},headers={"Authorization":"Bearer "+token,"Idempotency-Key":"accepted-one"})
        assert accepted.status_code==202
        command=accepted.json()["service_command"]
        assert calls==[]
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","control")
    row=_claim("worker-1")
    await execute_command(app,row,"worker-1")
    assert calls==[(uid,{"question":"q","user_id":other},"control")]
    assert service_role.command_actor() is None
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
        result=await client.get(command["poll_path"],headers={"Authorization":"Bearer "+token})
    assert result.json()["service_command"]["result"]=={"status":200,"body":{"answer":"synthetic result","user_id":uid}}


@pytest.mark.asyncio
async def test_headers_cannot_supply_control_actor(store,monkeypatch):
    app=command_app([]); monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","api")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
        reply=await client.post(f"/api/mybots/{store[2]}/research",json={},headers={"X-Control-User":str(store[0])})
    assert reply.status_code==401
    with get_conn() as conn: assert conn.execute("SELECT COUNT(*) FROM invstbot_service_command").fetchone()[0]==0


@pytest.mark.asyncio
@pytest.mark.parametrize("change",["token","disabled","ownership"])
async def test_revocation_and_current_bot_owner_rechecked_before_execution(store,monkeypatch,change):
    calls=[]; app=command_app(calls)
    cmd=enqueue_http(actor(store),"POST",f"/api/mybots/{store[2]}/research","",{},"queued")
    with get_conn() as conn:
        if change=="token": conn.execute("UPDATE user SET token_version=1 WHERE id=?",(store[0],))
        elif change=="disabled": conn.execute("UPDATE user SET enabled=0 WHERE id=?",(store[0],))
        else: conn.execute("UPDATE mybot SET user_id=? WHERE id=?",(store[1],store[2]))
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","control")
    await execute_command(app,_claim("worker"),"worker")
    result=owned_command(store[0],cmd["id"])
    assert result["result"]["status"] in {401,404}
    assert calls==[]


def test_lost_running_command_is_uncertain_and_never_replayed(store,monkeypatch):
    command=enqueue_http(actor(store),"POST",f"/api/mybots/{store[2]}/research","",{},"running")
    row=_claim("dead-worker")
    with get_conn() as conn: conn.execute("UPDATE invstbot_service_command SET lease_until='2020-01-01' WHERE id=?",(row["id"],))
    assert _claim("new-worker") is None
    result=owned_command(store[0],command["id"])
    assert result["status"]=="uncertain" and result["result"]["status"]==409
    _finish(row["id"],"dead-worker",{"status":200,"body":{"late":True}})
    assert owned_command(store[0],command["id"])["status"]=="uncertain"


def test_reserved_control_capacity_claims_cancel_before_ordinary_backlog(store):
    for i in range(20): enqueue_http(actor(store),"POST",f"/api/mybots/{store[2]}/research","",{},f"pending-{i}")
    cancel=enqueue_http(actor(store),"POST","/api/automations/1/cancel","",{},"cancel")
    priority=_claim("worker",True)
    assert priority["id"]==cancel["id"] and priority["kind"]=="http_control"
    ordinary=_claim("worker")
    assert ordinary["kind"]=="http"


@pytest.mark.parametrize("path",["/api/mybots/../../admin/users","/api/mybots/%2e%2e/admin","https://elsewhere/api/mybots","/api/mybots/1?admin=1"])
def test_command_paths_cannot_be_normalized_into_other_rpc_targets(store,path):
    assert not queued_http_route("POST",path)
    with pytest.raises(HTTPException): enqueue_http(actor(store),"POST",path,"",{},"unsafe")


def test_credentials_are_not_put_in_the_command_store(store):
    with pytest.raises(HTTPException): enqueue_http(actor(store),"POST",f"/api/mybots/{store[2]}/research","",{"config":{"api_key":"not-a-real-key"}},"secret")
    with get_conn() as conn: assert conn.execute("SELECT COUNT(*) FROM invstbot_service_command").fetchone()[0]==0


@pytest.mark.asyncio
async def test_api_lifespan_performs_no_cleanup_initialization_or_worker_bootstrap(store,monkeypatch):
    from app import main
    from app.mybot_harness_binding import harness_binding_schema
    with get_conn() as conn: conn.executescript(harness_binding_schema())
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","api")
    app=main.build_app()
    engine=Mock()
    monkeypatch.setattr(service_role,"_CONTROL_COMPONENTS",{"extra":engine})
    with patch.object(config,"validate_runtime_config"),patch.object(main,"init_db") as ddl,patch.object(main,"cleanup_orphaned_automation_runs") as auto,patch.object(main,"cleanup_orphaned_chat_jobs") as chat,patch.object(main,"cleanup_orphaned_mybot_runs") as bot:
        async with main._service_lifespan(app,on_shutdown=Mock()): pass
    for forbidden in (ddl,auto,chat,bot,engine): forbidden.assert_not_called()
    from fastapi import APIRouter
    with pytest.raises(RuntimeError,match="only the InvstBot routes"): main.build_app(extra_routes=((APIRouter(),""),))


def test_single_control_lock_excludes_another_control_and_is_releasable(store):
    from app.control_process import ControlProcessLock
    first=ControlProcessLock().acquire()
    try:
        with pytest.raises(RuntimeError,match="Another"): ControlProcessLock().acquire()
    finally: first.close()
    again=ControlProcessLock().acquire(); again.close()


@pytest.mark.asyncio
async def test_new_background_job_does_not_inherit_ephemeral_replay_actor(store,monkeypatch):
    from app.background_tasks import spawn_background_task,set_background_tasks_accepting
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","control")
    set_background_tasks_accepting(True)
    token=service_role._ACTOR.set({"id":store[0],"_lease":{"active":False}})
    try:
        with pytest.raises(RuntimeError): service_role.require_execution()
        async def load_actor(): return service_role.command_actor()
        assert await spawn_background_task(load_actor(),name="owned-job") is None
    finally: service_role._ACTOR.reset(token)


@pytest.mark.asyncio
async def test_micro_generation_api_commits_domain_run_and_work_command_atomically(store,monkeypatch,tmp_path):
    from app import micro_research_store as micro,micro_research
    monkeypatch.setattr(config,"MICRO_RESEARCH_DIR",tmp_path/"workspaces",raising=False)
    app=micro.create_app(store[0],"app","show a chart",store[2])
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","api")
    with patch("app.micro_research_generation.generate_app",new_callable=AsyncMock) as execution:
        run=await micro_research.start_generation(store[0],app["id"],actor=actor(store))
        execution.assert_not_awaited()
    with get_conn() as conn:
        pending=conn.execute("SELECT kind,payload_json,status FROM invstbot_service_command").fetchone()
    assert run["status"]=="queued" and pending["kind"]=="micro_generation" and pending["status"]=="queued"
    assert json.loads(pending["payload_json"])["run_id"]==run["id"]


@pytest.mark.asyncio
async def test_micro_generation_queue_failure_rolls_back_admission(store,monkeypatch,tmp_path):
    from app import micro_research_store as micro,micro_research
    monkeypatch.setattr(config,"MICRO_RESEARCH_DIR",tmp_path/"workspaces",raising=False)
    app=micro.create_app(store[0],"app","show a chart",store[2])
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","api")
    with patch("app.service_commands.enqueue_micro",side_effect=RuntimeError("offline queue")):
        with pytest.raises(RuntimeError): await micro_research.start_generation(store[0],app["id"],actor=actor(store))
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM micro_research_run").fetchone()[0]==0
    assert not list((tmp_path/"workspaces").rglob("*/requirements.json"))


@pytest.mark.asyncio
async def test_durable_micro_waiting_does_not_spend_active_generation_deadline(store,monkeypatch,tmp_path):
    from datetime import timedelta
    from app import micro_research_store as micro,micro_research
    from app.time_semantics import format_utc_storage,utc_now
    monkeypatch.setattr(config,"MICRO_RESEARCH_DIR",tmp_path/"workspaces",raising=False)
    app=micro.create_app(store[0],"app","show a chart",store[2])
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","api")
    run=await micro_research.start_generation(store[0],app["id"],actor=actor(store))
    now=utc_now()
    with get_conn() as conn:
        conn.execute("UPDATE micro_research_run SET created_at=? WHERE id=?",(format_utc_storage(now-timedelta(minutes=10)),run["id"]))
    assert micro.expired_run_contexts(now)==[]
    called=Mock(return_value={"status":"not_charged"})
    kept=micro.fail_run_with_billing(store[0],app["id"],run["id"],called,error="timeout",only_if_expired=True)
    assert kept["status"]=="queued"; called.assert_not_called()
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","control")
    assert micro.claim_run(store[0],app["id"],run["id"])
    with get_conn() as conn: claimed=dict(conn.execute("SELECT * FROM micro_research_run WHERE id=?",(run["id"],)).fetchone())
    limits=micro.run_limits(claimed)
    assert claimed["lease_expires_at"] <= format_utc_storage(now+timedelta(seconds=limits.max_seconds+micro.RUN_LEASE_GRACE_SECONDS+5))
    # A queued durable run eventually expires independently of active budget.
    with get_conn() as conn:
        conn.execute("UPDATE micro_research_run SET status='queued',lease_expires_at=? WHERE id=?",(format_utc_storage(now-timedelta(seconds=1)),run["id"]))
    assert micro.expired_run_contexts(now)[0]["run_id"]==run["id"]


def test_gateway_role_allows_authorized_execution_but_cannot_mount_the_public_app(store,monkeypatch):
    from app import main
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","gateway")
    service_role.require_execution()
    with pytest.raises(RuntimeError,match="private gateway"): main.build_app()


def _gateway_admission_settings(target,enabled=True):
    from invstbot_api.harness.client import HarnessEndpoint
    from invstbot_api.harness.settings import HarnessSettings
    endpoint=HarnessEndpoint("https://private.test:8443","unread-ca","unread-cert","unread-client-key","pool","agim@1","test")
    return HarnessSettings({"primary":endpoint},"primary",frozenset({target}) if enabled else frozenset())


@pytest.mark.asyncio
@pytest.mark.parametrize("selected",[True,False])
async def test_gateway_real_send_to_bot_handler_atomically_queues_target_without_local_worker(store,monkeypatch,selected):
    from app import agent_tools,mybot,mybot_stream
    from app.mybot_harness_binding import harness_binding_schema,get_run_binding
    from app.mybot_turn_store import claim_turn
    from invstbot_api.harness.bootstrap import install_admission
    with get_conn() as conn:
        conn.executescript(harness_binding_schema())
        target=int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'target',1)",(store[0],)).lastrowid)
        source=int(conn.execute("INSERT INTO mybot_run(user_id,bot_id,status,user_message,origin) VALUES(?,?,'succeeded','source request','message')",(store[0],store[2])).lastrowid)
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","gateway")
    monkeypatch.setattr(mybot_stream,"_REMOTE_STREAM_READER",None)
    with patch("invstbot_api.harness.worker.load_issuer") as keys:
        install_admission(settings=_gateway_admission_settings(target,selected))
        keys.assert_not_called()
    assert service_role.control_components()=={} and mybot_stream._REMOTE_STREAM_READER is None
    with patch("app.background_tasks.spawn_background_task") as spawn,patch.object(mybot,"execute_mybot_run") as execute:
        result=json.loads(await agent_tools._h_send_to_bot({"_surface":"mybot_local","_user_id":store[0],"_bot_id":store[2],"_run_id":source,"target":str(target),"message":"Please research this topic"}))
        assert result["ok"] is True
        spawn.assert_not_called();execute.assert_not_called()
    with get_conn() as conn:
        row=conn.execute("SELECT id,status FROM mybot_run WHERE bot_id=?",(target,)).fetchone()
        assert row["status"]=="queued"
        binding=get_run_binding(conn,row["id"])
        assert (binding or {}).get("runtime_backend")==("agim" if selected else None)
        assert conn.execute("SELECT phase FROM mybot_turn_state WHERE run_id=?",(row["id"],)).fetchone()[0]=="queued"
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","control")
    assert claim_turn(store[0],target,row["id"],runtime_backend="agim" if selected else "legacy") is not None


@pytest.mark.asyncio
async def test_gateway_peer_admission_failure_rolls_back_the_target_run(store,monkeypatch):
    from app import agent_tools
    from app.mybot_harness_binding import harness_binding_schema
    from invstbot_api.harness.bootstrap import install_admission
    with get_conn() as conn:
        conn.executescript(harness_binding_schema())
        target=int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'target',1)",(store[0],)).lastrowid)
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","gateway")
    with patch("app.mybot_harness_binding.pin_run",side_effect=RuntimeError("synthetic admission failure")):
        install_admission(settings=_gateway_admission_settings(target))
        result=json.loads(await agent_tools._h_send_to_bot({"_surface":"mybot_local","_user_id":store[0],"_bot_id":store[2],"target":str(target),"message":"new request"}))
    assert not result.get("ok")
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM mybot_run WHERE bot_id=?",(target,)).fetchone()[0]==0
        assert conn.execute("SELECT COUNT(*) FROM mybot_turn_state WHERE bot_id=?",(target,)).fetchone()[0]==0


@pytest.mark.asyncio
async def test_gateway_wake_persists_policy_pin_and_never_spawns_a_bot(store,monkeypatch):
    from app import mybot_wake,mybot
    from app.mybot_harness_binding import harness_binding_schema,get_run_binding
    from invstbot_api.harness.bootstrap import install_admission
    with get_conn() as conn:conn.executescript(harness_binding_schema())
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","gateway")
    install_admission(settings=_gateway_admission_settings(store[2]))
    with patch("app.background_tasks.spawn_background_task") as spawn,patch.object(mybot,"execute_mybot_run") as execute:
        result=await mybot_wake.wake_bot(user_id=store[0],bot_id=store[2],text="wake request")
        spawn.assert_not_called();execute.assert_not_called()
    with get_conn() as conn:
        assert get_run_binding(conn,result["run_id"])["runtime_backend"]=="agim"
        assert conn.execute("SELECT status FROM mybot_run WHERE id=?",(result["run_id"],)).fetchone()[0]=="queued"


@pytest.mark.asyncio
async def test_unconfigured_gateway_can_execute_owned_tools_but_cannot_create_product_work(store,monkeypatch):
    from app import agent_tools
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","gateway")
    service_role.require_execution()  # Gateway ModelProxy/tool loop is allowed.
    with get_conn() as conn:target=int(conn.execute("INSERT INTO mybot(user_id,name,enabled) VALUES(?,'target',1)",(store[0],)).lastrowid)
    reply=json.loads(await agent_tools._h_send_to_bot({"_surface":"mybot_local","_user_id":store[0],"_bot_id":store[2],"target":str(target),"message":"new request"}))
    assert not reply.get("ok")
    with get_conn() as conn:assert conn.execute("SELECT COUNT(*) FROM mybot_run WHERE bot_id=?",(target,)).fetchone()[0]==0


@pytest.mark.asyncio
async def test_gateway_cannot_start_or_recover_legacy_consumers_even_directly(store,monkeypatch):
    from app import mybot_turn_worker
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","gateway")
    with patch.object(mybot_turn_worker,"_queue_heads") as scan,patch.object(mybot_turn_worker,"_load_work_turn") as load:
        await mybot_turn_worker.drain_queue()
        scan.assert_not_called()
        with pytest.raises(RuntimeError,match="combined/control"):await mybot_turn_worker.execute_work_turn(1)
        with pytest.raises(RuntimeError,match="combined/control"):await mybot_turn_worker.recover_and_drain()
        load.assert_not_called()


def test_gateway_build_submission_is_persistent_and_does_not_start_thread(store,monkeypatch):
    from app import build_service
    from invstbot_api.harness.bootstrap import install_admission
    monkeypatch.setenv("INVSTBOT_SERVICE_ROLE","gateway")
    install_admission(settings=_gateway_admission_settings(store[2]))
    with patch("app.service_commands.enqueue_build",return_value=True) as enqueue,patch.object(build_service.threading,"Thread") as thread:
        assert build_service.submit_build(42)
        enqueue.assert_called_once_with(42);thread.assert_not_called()
