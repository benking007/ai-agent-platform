"""Durable, bounded InvstBot HTTP work. No JWT/headers or arbitrary RPC targets.

Only platform-owned route families are replayed inside the single Control
process, using a freshly loaded actor in a task-local ContextVar. Lost running
commands become uncertain, never automatically repeat external side effects.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
import sqlite3
import time
from urllib.parse import parse_qsl
from functools import wraps
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
import httpx

from .auth import get_current_user
from .db import get_conn, transaction_scope, _is_mysql_conn, _TRANSACTION_CONNECTION
from .service_role import _ACTOR, current_role
from .time_semantics import format_utc_storage, utc_now

router = APIRouter()
MAX_BYTES = 1_048_576
COMMAND_GUARD_SECONDS = 14_520  # Native micro/workflow budgets own their shorter deadlines.
_ACTIVE = set()
_CONTROL_ACTIVE = set()
_PREFIXES = ("/api/mybots", "/api/automations", "/api/mybot/micro-apps", "/api/admin/mybot-memos")
_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_DIRECT = re.compile(r"^/api/mybots/\d+/(?:messages|upload|runs/\d+/(?:control|cancel))/?$")
_MICRO_DIRECT = re.compile(r"^/api/mybot/micro-apps/[^/]+/(?:generate|runs/[^/]+/(?:resume|stop))/?$")
_CANCEL = re.compile(r"^/api/(?:v1/)?automations/\d+/cancel/?$")
_ASYNC_RUN = re.compile(r"^/api/automations/\d+/run/?$")
_EXECUTION_ENDPOINT = re.compile(r"^/api/(?:user/llm/models/\d+/test|admin/micro-research/browser-probe)/?$")
_UPLOAD = re.compile(r"^/api/mybots/\d+/skills/upload/?$")


def _sql_retry(function):
    @wraps(function)
    def execute(*args,**kwargs):
        if _TRANSACTION_CONNECTION.get() is not None: return function(*args,**kwargs)
        for attempt in range(5):
            try: return function(*args,**kwargs)
            except sqlite3.OperationalError as exc:
                if not exc.args or exc.args[0] not in {1020,1205,1213} or attempt==4: raise
                time.sleep(.02*(2**attempt))
    return execute


def queued_http_route(method, path):
    if any(part in {".",".."} for part in path.split("/")) or any(c in path for c in ("%","\\","?","#")):
        return False
    return (method in _MUTATING and (any(path == p or path.startswith(p + "/") for p in _PREFIXES) or bool(_EXECUTION_ENDPOINT.fullmatch(path)))
            and not _DIRECT.fullmatch(path) and not _MICRO_DIRECT.fullmatch(path) and not _UPLOAD.fullmatch(path) and not path.endswith("/data"))


def command_schema(mysql=False):
    text = "MEDIUMTEXT" if mysql else "TEXT"
    tail = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci" if mysql else ""
    keys=", KEY idx_service_command_queue(status,created_at,id), KEY idx_service_command_lease(status,lease_until), KEY idx_service_command_owner(user_id,status)" if mysql else ""
    sql=f"""CREATE TABLE IF NOT EXISTS invstbot_service_command (
 id VARCHAR(36) PRIMARY KEY, user_id BIGINT NOT NULL, token_version BIGINT NOT NULL,
 request_key VARCHAR(128) NOT NULL, request_hash VARCHAR(64) NOT NULL,
 kind VARCHAR(32) NOT NULL, payload_json {text} NOT NULL,
 status VARCHAR(16) NOT NULL, owner VARCHAR(64) NULL, lease_until VARCHAR(40) NULL,
 result_json {text} NULL, created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL,
 expires_at VARCHAR(40) NOT NULL, UNIQUE(user_id,request_key){keys}
){tail};"""
    if not mysql:
        sql+="\nCREATE INDEX IF NOT EXISTS idx_service_command_queue ON invstbot_service_command(status,created_at,id);\nCREATE INDEX IF NOT EXISTS idx_service_command_lease ON invstbot_service_command(status,lease_until);\nCREATE INDEX IF NOT EXISTS idx_service_command_owner ON invstbot_service_command(user_id,status);"
    from .mybot_user_event_store import event_schema
    return sql+"\n"+event_schema(mysql)


def validate_schema(conn):
    # A real zero-row SELECT checks privileges as well as presence. Do not use
    # information_schema visibility to decide that an inaccessible table is old.
    conn.execute("SELECT id,user_id,token_version,request_key,request_hash,kind,payload_json,status,owner,lease_until,result_json,created_at,updated_at,expires_at FROM invstbot_service_command LIMIT 0")
    conn.execute("SELECT seq,user_id,run_id,kind,status FROM invstbot_user_event LIMIT 0")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _safe_payload(value, depth=0):
    if depth>32: raise HTTPException(422,"请求内容层级过深")
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() in {"authorization", "password", "api_key", "access_token", "refresh_token", "secret"}:
                raise HTTPException(422, "请通过账户或连接器配置管理凭证")
            _safe_payload(item,depth+1)
    elif isinstance(value, list):
        for item in value: _safe_payload(item,depth+1)


def enqueue_http(actor, method, path, query, body, request_key):
    if not queued_http_route(method, path) or len(query) > 4096:
        raise HTTPException(400, "不支持的请求")
    if any(key.lower() in {"access_token","api_key","authorization","password","secret","refresh_token"} for key,_ in parse_qsl(query)):
        raise HTTPException(400, "请求地址不能包含凭证")
    _safe_payload(body)
    payload = {"method": method, "path": path, "query": query, "body": body}
    return _enqueue(actor,"http_control" if _CANCEL.fullmatch(path) else "http",payload,request_key)


@_sql_retry
def _enqueue(actor,kind,payload,request_key,*,token_bound=True):
    raw = _json(payload)
    if len(raw.encode()) > MAX_BYTES: raise HTTPException(413, "请求内容过大")
    key = request_key or str(uuid.uuid4())
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", key):
        raise HTTPException(400, "请求标识无效")
    uid = int(actor["id"])
    digest = hashlib.sha256((kind+":"+raw).encode()).hexdigest()
    with transaction_scope() as conn:
        suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
        user = conn.execute("SELECT enabled,token_version FROM user WHERE id=?" + suffix,(uid,)).fetchone()
        if user is None or not user["enabled"]: raise HTTPException(401, "登录已失效")
        if token_bound and int(actor.get("token_version", 0)) != int(user["token_version"] or 0):
            raise HTTPException(401, "登录已失效")
        old = conn.execute("SELECT * FROM invstbot_service_command WHERE user_id=? AND request_key=?" + suffix,(uid,key)).fetchone()
        if old:
            if old["request_hash"] != digest: raise HTTPException(409, "请求标识已被使用")
            return _view(dict(old))
        count = conn.execute("SELECT COUNT(*) FROM invstbot_service_command WHERE user_id=? AND status IN ('queued','running')",(uid,)).fetchone()[0]
        if count >= (22 if kind=="http_control" else 20): raise HTTPException(429, "请求较多，请稍后重试")
        now = format_utc_storage()
        command_id = str(uuid.uuid4())
        conn.execute("INSERT INTO invstbot_service_command(id,user_id,token_version,request_key,request_hash,kind,payload_json,status,created_at,updated_at,expires_at) VALUES(?,?,?,?,?,?,?,'queued',?,?,?)",
            (command_id,uid,int(user["token_version"] or 0) if token_bound else -1,key,digest,kind,raw,now,now,format_utc_storage(utc_now()+timedelta(hours=24))))
        return {"id":command_id,"status":"queued","poll_path":f"/api/v1/service-commands/{command_id}"}


def enqueue_webhook(uid,bot_id,task_id,text,*,workflow,delivery_key):
    """Only called after HMAC + delivery validation, in its SQL transaction."""
    with get_conn() as conn:
        task=conn.execute("SELECT id FROM automation_task WHERE id=? AND user_id=? AND bot_id=?",(task_id,uid,bot_id)).fetchone()
        if task is None: raise HTTPException(404,"例行任务不存在")
    payload={"bot_id":int(bot_id),"task_id":int(task_id),"text":str(text)}
    key="webhook:"+hashlib.sha256(delivery_key.encode()).hexdigest()
    return _enqueue({"id":uid},"automation" if workflow else "webhook_wake",payload,key,token_bound=False)


def enqueue_micro(actor,app_id,run_id,request_key=None):
    if not re.fullmatch(r"[a-f0-9]{32}",run_id): raise HTTPException(422,"任务标识无效")
    return _enqueue(actor,"micro_generation",{"app_id":str(app_id),"run_id":run_id},request_key)


def _build_fingerprint(task):
    data=dict(task)
    return hashlib.sha256(_json({key:data.get(key) for key in ("name","description","task_type","definition","prompt","symbols")}).encode()).hexdigest()


def enqueue_build(task_id):
    from .service_role import command_actor
    with get_conn() as conn:
        task=conn.execute("SELECT * FROM automation_task WHERE id=?",(int(task_id),)).fetchone()
    if task is None or task["status"]!="building": return False
    actor=command_actor()
    source=actor.get("_command_id") if actor else uuid.uuid4().hex
    _enqueue({"id":int(task["user_id"])},"automation_build",
             {"task_id":int(task_id),"fingerprint":_build_fingerprint(task)},
             f"build:{int(task_id)}:{source}",token_bound=False)
    return True


def _view(row):
    result = {"id":row["id"],"status":row["status"],"poll_path":f"/api/v1/service-commands/{row['id']}"}
    if row["status"] == "done": result["result"] = json.loads(row["result_json"])
    if row["status"] in {"uncertain","failed"}:
        detail="请先在原记录中确认本次请求的结果" if row["status"]=="uncertain" else "请求暂时无法处理，请稍后重试"
        result["result"] = {"status":409 if row["status"]=="uncertain" else 503,"body":{"detail":detail}}
    return result


def owned_command(uid, command_id):
    with get_conn() as conn:
        row=conn.execute("SELECT * FROM invstbot_service_command WHERE id=? AND user_id=?",(command_id,uid)).fetchone()
    if row is None: raise HTTPException(404,"请求不存在")
    return _view(dict(row))


@router.get("/api/v1/service-commands/{command_id}")
@router.get("/api/service-commands/{command_id}")
def get_command(command_id:str,user=Depends(get_current_user)):
    return {"service_command":owned_command(int(user["id"]),command_id)}


def _response(command):
    result=command.get("result")
    if result is None: return JSONResponse({"service_command":command},status_code=202,headers={"Retry-After":"1"})
    return Response(status_code=204) if result["status"]==204 else JSONResponse(result["body"],status_code=result["status"])


async def api_command_middleware(request, call_next):
    if current_role() != "api" or not queued_http_route(request.method,request.url.path):
        return await call_next(request)
    try:
        actor=await asyncio.to_thread(get_current_user,request)
        chunks=[]; size=0
        async for chunk in request.stream():
            size+=len(chunk)
            if size>MAX_BYTES: raise HTTPException(413,"请求内容过大")
            chunks.append(chunk)
        raw=b"".join(chunks)
        try: body=json.loads(raw) if raw else None
        except (ValueError,UnicodeError,RecursionError): raise HTTPException(422,"请求格式无效") from None
        command=await asyncio.to_thread(enqueue_http,actor,request.method,request.url.path,request.url.query,body,request.headers.get("Idempotency-Key"))
        if _ASYNC_RUN.fullmatch(request.url.path):
            return JSONResponse({"status":"queued","message":"任务已排队","command_id":command["id"]},status_code=202)
        # Preserve ordinary fast response contracts; long work stays durable and
        # is followed through the authenticated product polling endpoint.
        for _ in range(5):
            if command["status"] not in {"queued","running"}: break
            await asyncio.sleep(.1)
            command=await asyncio.to_thread(owned_command,int(actor["id"]),command["id"])
        return _response(command)
    except HTTPException as exc:
        return JSONResponse({"detail":exc.detail},status_code=exc.status_code)


@_sql_retry
def _claim(owner,priority=False):
    with transaction_scope() as conn:
        now=format_utc_storage()
        conn.execute("UPDATE invstbot_service_command SET status='uncertain',updated_at=? WHERE status='running' AND lease_until<=?",(now,now))
        conn.execute("UPDATE invstbot_service_command SET status='failed',updated_at=? WHERE status='queued' AND expires_at<=?",(now,now))
        suffix=" FOR UPDATE" if _is_mysql_conn(conn) else ""
        kind="kind='http_control'" if priority else "kind<>'http_control'"
        row=conn.execute("SELECT * FROM invstbot_service_command WHERE status='queued' AND expires_at>? AND "+kind+" ORDER BY created_at,id LIMIT 1"+suffix,(now,)).fetchone()
        if row is None: return None
        conn.execute("UPDATE invstbot_service_command SET status='running',owner=?,lease_until=?,updated_at=? WHERE id=? AND status='queued'",
            (owner,format_utc_storage(utc_now()+timedelta(seconds=45)),now,row["id"]))
        return dict(row)


def _refresh_actor(row):
    with get_conn() as conn:
        user=conn.execute("SELECT * FROM user WHERE id=?",(row["user_id"],)).fetchone()
    if user is None or not user["enabled"] or (row["token_version"]>=0 and int(user["token_version"] or 0)!=row["token_version"]):
        raise HTTPException(401,"登录已失效")
    result=dict(user); result.pop("password_hash",None)
    return result


@_sql_retry
def _heartbeat(command_id,owner):
    with get_conn() as conn:
        changed=conn.execute("UPDATE invstbot_service_command SET lease_until=?,updated_at=? WHERE id=? AND owner=? AND status='running'",
            (format_utc_storage(utc_now()+timedelta(seconds=45)),format_utc_storage(),command_id,owner)).rowcount
    if changed!=1: raise RuntimeError("service command lease lost")


@_sql_retry
def _finish(command_id,owner,result,status="done"):
    with get_conn() as conn:
        conn.execute("UPDATE invstbot_service_command SET status=?,result_json=?,updated_at=? WHERE id=? AND owner=? AND status='running'",
            (status,_json(result),format_utc_storage(),command_id,owner))


async def execute_command(application,row,owner):
    token=None; pulse=None
    lease={"active":True}
    async def heartbeat():
        try:
            while True:
                await asyncio.sleep(10)
                await asyncio.to_thread(_heartbeat,row["id"],owner)
        except BaseException:
            lease["active"]=False
            raise
    async def owned_work(awaitable):
        execution=asyncio.create_task(awaitable)
        try:
            done,_=await asyncio.wait({execution,pulse},timeout=COMMAND_GUARD_SECONDS,return_when=asyncio.FIRST_COMPLETED)
            if execution not in done:
                lease["active"]=False
                raise RuntimeError("service command interrupted")
            return await execution
        finally:
            if not execution.done():
                execution.cancel(); await asyncio.gather(execution,return_exceptions=True)
    try:
        actor=await asyncio.to_thread(_refresh_actor,row)
        actor["_command_id"]=row["id"]
        actor["_lease"]=lease
        payload=json.loads(row["payload_json"])
        if row["kind"]=="automation_build":
            if set(payload)!={"task_id","fingerprint"}: raise ValueError("invalid build command")
            def run_build():
                from .build_service import _run_build_thread,_stamp_build_started
                with get_conn() as conn:
                    task=conn.execute("SELECT * FROM automation_task WHERE id=? AND user_id=?",(payload["task_id"],row["user_id"])).fetchone()
                if task is None or task["status"]!="building" or _build_fingerprint(task)!=payload["fingerprint"]:
                    raise HTTPException(409,"任务已更新，请查看最新版本")
                _stamp_build_started(payload["task_id"],utc_now())
                _run_build_thread(payload["task_id"])
            token=_ACTOR.set(actor); pulse=asyncio.create_task(heartbeat())
            await owned_work(asyncio.to_thread(run_build))
            await asyncio.to_thread(_finish,row["id"],owner,{"status":200,"body":{"task_id":payload["task_id"]}})
            return
        if row["kind"]=="micro_generation":
            if set(payload)!={"app_id","run_id"}: raise ValueError("invalid generation command")
            from .micro_research_generation import generate_app
            token=_ACTOR.set(actor); pulse=asyncio.create_task(heartbeat())
            await owned_work(generate_app(row["user_id"],payload["app_id"],payload["run_id"]))
            await asyncio.to_thread(_finish,row["id"],owner,{"status":200,"body":{"run_id":payload["run_id"]}})
            return
        if row["kind"] in {"automation","webhook_wake"}:
            if set(payload)!={"bot_id","task_id","text"}: raise ValueError("invalid work command")
            token=_ACTOR.set(actor)
            pulse=asyncio.create_task(heartbeat())
            def verify_task():
                with get_conn() as conn:
                    if conn.execute("SELECT id FROM automation_task WHERE id=? AND user_id=? AND bot_id=?",(payload["task_id"],row["user_id"],payload["bot_id"])).fetchone() is None:
                        raise HTTPException(404,"例行任务不存在")
            await asyncio.to_thread(verify_task)
            if row["kind"]=="automation":
                from .automation_runner import run_automation_task_async
                result=await owned_work(run_automation_task_async(payload["task_id"],"webhook",payload["text"],row["user_id"]))
            else:
                from .mybot_wake import wake_bot,WEBHOOK_ORIGIN
                result=await owned_work(wake_bot(user_id=row["user_id"],bot_id=payload["bot_id"],text=payload["text"],task_id=payload["task_id"],origin=WEBHOOK_ORIGIN))
            await asyncio.to_thread(_finish,row["id"],owner,{"status":200,"body":result})
            return
        if row["kind"] not in {"http","http_control"} or set(payload)!={"method","path","query","body"} or not queued_http_route(payload["method"],payload["path"]):
            raise ValueError("invalid persisted command")
        token=_ACTOR.set(actor)
        pulse=asyncio.create_task(heartbeat())
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application),base_url="http://invstbot-control.internal") as client:
            response=await owned_work(client.request(payload["method"],payload["path"]+("?"+payload["query"] if payload["query"] else ""),json=payload["body"],timeout=COMMAND_GUARD_SECONDS))
        if len(response.content)>MAX_BYTES: raise ValueError("command response too large")
        try: body=response.json() if response.content else None
        except ValueError: body={"detail":"请求暂时无法处理，请稍后重试"}
        if response.status_code>=500: body={"detail":"请求暂时无法处理，请稍后重试"}
        await asyncio.to_thread(_finish,row["id"],owner,{"status":response.status_code,"body":body})
    except HTTPException as exc:
        await asyncio.to_thread(_finish,row["id"],owner,{"status":exc.status_code,"body":{"detail":exc.detail}})
    except BaseException:
        await asyncio.shield(asyncio.to_thread(_finish,row["id"],owner,None,"uncertain"))
        raise
    finally:
        lease["active"]=False
        if pulse:
            pulse.cancel(); await asyncio.gather(pulse,return_exceptions=True)
        if token is not None: _ACTOR.reset(token)


async def consume_commands(application):
    if current_role()!="control": raise RuntimeError("commands require the control role")
    from .background_tasks import spawn_background_task
    owner=uuid.uuid4().hex
    while True:
        _ACTIVE.difference_update(task for task in tuple(_ACTIVE) if task.done())
        _CONTROL_ACTIVE.difference_update(task for task in tuple(_CONTROL_ACTIVE) if task.done())
        if len(_CONTROL_ACTIVE)<2:
            control=await asyncio.to_thread(_claim,owner,True)
            if control:
                task=spawn_background_task(execute_command(application,control,owner),name="service-control-"+control["id"])
                _CONTROL_ACTIVE.add(task)
        if len(_ACTIVE)<4:
            row=await asyncio.to_thread(_claim,owner)
            if row:
                task=spawn_background_task(execute_command(application,row,owner),name="service-command-"+row["id"])
                _ACTIVE.add(task)
        await asyncio.sleep(.2)
