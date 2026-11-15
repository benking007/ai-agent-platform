"""Independent private Gateway app. Never mounted on the public product app."""
import asyncio
from contextlib import asynccontextmanager,suppress
import hashlib
import logging
import re
import uuid

from fastapi import FastAPI,Request
from fastapi.responses import JSONResponse,Response,StreamingResponse

from app.db import get_conn
from app.mybot_turn_store import TurnError
from app.mybot_turn_budget import TurnBudgetExceeded
from app.points import InsufficientPointsError
from .ledger import LedgerConflict
from invstbot_api.harness.authority import resolve_execution
from invstbot_api.harness.security import InternalAuthError,TLSClientIdentity
from .contract import canonical,decode,GatewayError,validate
from .service import GatewayService
from .child_service import ChildService
from .store import GatewayStore


logger=logging.getLogger(__name__)

def _bearer(value):
    if not isinstance(value,str) or not value.startswith("Bearer ") or len(value)>16400:raise InternalAuthError("AUTH_INVALID")
    return value[7:]


def create_gateway_app(authenticator,store=None,provider=None,tool_adapter=None,*,peer_resolver=None,authority_resolver=None,instance_id=None):
    store=store or GatewayStore()
    service=GatewayService(store,provider=provider,tool_adapter=tool_adapter,instance_id=instance_id)
    children=ChildService(store)
    def default_authority(execution_id):
        with get_conn() as conn:return resolve_execution(conn,execution_id)
    authority=authority_resolver or default_authority
    def peer(request):
        identity=peer_resolver(request) if peer_resolver else request.scope.get("invstbot.tls_peer")
        if not isinstance(identity,TLSClientIdentity):raise InternalAuthError("AUTH_INVALID")
        return identity
    def auth(request,scope,*,control=False):
        service_token=_bearer(request.headers.get("x-service-authorization"))
        if control:
            return authenticator.authenticate_service(service_token,tls_peer=peer(request),required_scope=scope,allowed_services=frozenset({"invstbot-control"}))
        return authenticator.authorize_execution(service_token,_bearer(request.headers.get("authorization")),tls_peer=peer(request),required_scope=scope,allowed_services=frozenset({"agim-harness"}),resolve=authority).claims
    async def authorize(request,scope,*,allow_control=False):
        if allow_control and not request.headers.get("authorization"):
            await asyncio.to_thread(auth,request,scope,control=True)
            execution_id=request.query_params.get("execution_id","");validate("UUID",execution_id)
            binding=await asyncio.to_thread(store.historical_execution,execution_id)
            return {"user_id":str(binding["user_id"]),"bot_id":str(binding["bot_id"]),"run_id":str(binding["run_id"]),"execution_id":execution_id,"_control":True}
        return await asyncio.to_thread(auth,request,scope)
    def request_id(request):
        current=getattr(request.state,"gateway_request_id",None)
        if current:return current
        supplied=request.headers.get("x-request-id","")
        current=supplied if re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}",supplied) else uuid.uuid4().hex
        request.state.gateway_request_id=current
        return current
    def key(request):
        value=request.headers.get("idempotency-key","")
        if not re.fullmatch(r"[\x21-\x7e]{1,128}",value):raise GatewayError("SCHEMA_INVALID",422)
        return value
    async def body(request,limit=1024*1024):
        parts=[];length=0
        async for part in request.stream():
            length+=len(part)
            if length>limit:raise GatewayError("REQUEST_TOO_LARGE",413)
            parts.append(part)
        return b"".join(parts)
    async def json_body(request,name):
        if request.headers.get("content-type","").split(";")[0].strip()!="application/json":raise GatewayError("SCHEMA_INVALID",422)
        return validate(name,decode(await body(request)))
    @asynccontextmanager
    async def lifespan(app):
        if hasattr(service.tools,"startup"):await service.tools.startup()
        async def recover():
            while True:
                with suppress(Exception):await service.recover_expired()
                await asyncio.sleep(5)
        recovery=asyncio.create_task(recover())
        try:yield
        finally:
            recovery.cancel()
            with suppress(asyncio.CancelledError):await recovery
            await service.close()
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)
    app.state.gateway=service;app.state.gateway_store=store
    @app.exception_handler(InternalAuthError)
    async def auth_error(request,exc):
        return JSONResponse({"error":{"code":exc.code,"message":exc.code,"retryable":exc.status==503,"request_id":request_id(request),"details":{}}},status_code=exc.status)
    @app.exception_handler(GatewayError)
    async def gateway_error(request,exc):
        return JSONResponse({"error":{"code":exc.code,"message":exc.code,"retryable":exc.status==503,"request_id":request_id(request),"details":exc.details}},status_code=exc.status)
    @app.exception_handler(TurnError)
    @app.exception_handler(LedgerConflict)
    async def stale_operation(request,exc):
        return await gateway_error(request,GatewayError("STALE_FENCE"))
    @app.exception_handler(TurnBudgetExceeded)
    @app.exception_handler(InsufficientPointsError)
    async def budget_error(request,exc):
        return await gateway_error(request,GatewayError("BUDGET_EXHAUSTED",429))
    @app.exception_handler(Exception)
    async def unexpected(request,exc):
        logger.error("gateway_request_failed request_id=%s error_type=%s",request_id(request),type(exc).__name__)
        return JSONResponse({"error":{"code":"GATEWAY_UNAVAILABLE","message":"GATEWAY_UNAVAILABLE","retryable":True,"request_id":request_id(request),"details":{}}},status_code=503)
    @app.middleware("http")
    async def response_headers(request,call_next):
        response=await call_next(request);response.headers["X-Request-ID"]=request_id(request);response.headers["Cache-Control"]="no-store";return response
    @app.get("/health/live")
    async def live():return {"status":"ok","service":"agent-gateway","protocol_version":1}
    @app.get("/health/ready")
    async def ready():
        try:await asyncio.to_thread(store.ready)
        except Exception:raise GatewayError("STORAGE_UNAVAILABLE",503)
        return {"status":"ready","protocol_version":1,"components":getattr(service.tools,"component_status",{})}
    prefix="/internal/agent-gateway/v1"
    @app.post(prefix+"/children",status_code=201)
    async def dispatch_child(request:Request):
        claims=await authorize(request,"gateway:write")
        value=await json_body(request,"ChildDispatchRequest")
        if key(request)!=value["command_id"]:raise GatewayError("IDEMPOTENCY_CONFLICT")
        return await asyncio.to_thread(children.dispatch,claims,value)
    @app.post(prefix+"/children/join")
    async def join_children(request:Request):
        claims=await authorize(request,"gateway:write")
        value=await json_body(request,"ChildJoinRequest")
        if key(request)!=value["command_id"]:raise GatewayError("IDEMPOTENCY_CONFLICT")
        return await children.join(claims,value)
    @app.get(prefix+"/children/by-command/{command_id}")
    async def lookup_child(command_id:str,request:Request):
        validate("Id",command_id)
        claims=await authorize(request,"gateway:read")
        return await asyncio.to_thread(children.read,claims,command_id=command_id)
    @app.get(prefix+"/children/{child_id}")
    async def read_child(child_id:str,request:Request):
        validate("Id",child_id)
        claims=await authorize(request,"gateway:read")
        return await asyncio.to_thread(children.read,claims,child_id=child_id)
    @app.get(prefix+"/snapshots/{ref}")
    async def get_snapshot(ref:str,request:Request):
        claims=await authorize(request,"gateway:read",allow_control=True)
        if claims.get("_control"):
            return await asyncio.to_thread(store.control_read_snapshot,claims["user_id"],claims["bot_id"],claims["run_id"],claims["execution_id"],ref)
        return await asyncio.to_thread(store.get_snapshot,claims,ref)
    @app.post(prefix+"/blobs")
    async def upload(request:Request):
        claims=await authorize(request,"gateway:write");idem=key(request)
        if request.headers.get("content-type","").split(";")[0].strip()!="application/octet-stream":raise GatewayError("SCHEMA_INVALID",422)
        raw=await body(request,store.max_blob_bytes)
        return JSONResponse(await asyncio.to_thread(store.put_blob,claims,request.headers.get("x-blob-kind"),raw,request.headers.get("x-content-sha256"),idem),status_code=201)
    @app.get(prefix+"/blobs/{ref}")
    async def download(ref:str,request:Request):
        claims=await authorize(request,"gateway:read",allow_control=True)
        raw=await asyncio.to_thread(store.read_owned_blob,claims["user_id"],claims["bot_id"],claims["run_id"],claims["execution_id"],ref) if claims.get("_control") else await asyncio.to_thread(store.get_blob,claims,ref)
        return Response(raw,media_type="application/octet-stream",headers={"X-Content-SHA256":hashlib.sha256(raw).hexdigest()})
    @app.post(prefix+"/permits")
    async def permit(request:Request):
        claims=await authorize(request,"gateway:write")
        value=await json_body(request,"PermitRequest")
        return JSONResponse(await asyncio.to_thread(service.permit,claims,value,key(request)),status_code=201)
    @app.post(prefix+"/plan-commands")
    async def plan(request:Request):
        claims=await authorize(request,"gateway:write");key(request)
        value=await json_body(request,"PlanCommand")
        return await asyncio.to_thread(service.plan_command,claims,value)
    @app.post(prefix+"/tool-calls")
    async def tool(request:Request):
        claims=await authorize(request,"tools:call");key(request)
        receipt=await service.start_tool(claims,await json_body(request,"ToolCall"))
        return JSONResponse(receipt,status_code=202 if receipt["status"]=="running" else 200)
    @app.get(prefix+"/tool-calls/{action_id}")
    async def get_tool(action_id:str,request:Request):
        claims=await authorize(request,"gateway:read",allow_control=True)
        row=await asyncio.to_thread(store.call,action_id,"tool",claims=claims)
        return service.tool_receipt(row)
    @app.post(prefix+"/model-calls")
    async def model(request:Request):
        claims=await authorize(request,"models:call");key(request)
        call=await json_body(request,"ModelCall")
        after=0
        if request.headers.get("last-event-id"):
            name,sep,number=request.headers["last-event-id"].rpartition(":")
            if name!=call["model_call_id"] or not sep or not number.isdecimal():raise GatewayError("CURSOR_AHEAD")
            after=int(number)
        if after:
            try:previous=await asyncio.to_thread(store.call,call["model_call_id"],"model",claims=claims)
            except GatewayError as exc:
                if exc.code=="CALL_NOT_FOUND":raise GatewayError("CURSOR_AHEAD") from exc
                raise
            last=await asyncio.to_thread(store.last_stream_seq,previous["call_key"])
            if after>last:raise GatewayError("CURSOR_AHEAD")
        row=await service.models.start(claims,call)
        notification=service.models.notifications.get(row["call_key"]) or asyncio.Event()
        async def stream():
            cursor=after;last_ping=asyncio.get_running_loop().time()
            while True:
                batch,status=await asyncio.to_thread(store.stream_events,row["call_key"],cursor)
                for event in batch:
                    cursor=event["stream_seq"]
                    yield "id: "+call["model_call_id"]+":"+str(cursor)+"\nevent: model.event\ndata: "+canonical(event).decode()+"\n\n"
                if status in {"succeeded","failed","uncertain"} and not batch:return
                if batch:continue
                notification.clear()
                try:await asyncio.wait_for(notification.wait(),1)
                except TimeoutError:pass
                if asyncio.get_running_loop().time()-last_ping>=15:
                    yield ": heartbeat\n\n";last_ping=asyncio.get_running_loop().time()
        return StreamingResponse(stream(),media_type="text/event-stream",headers={"X-Accel-Buffering":"no"})
    @app.get(prefix+"/model-calls/{model_call_id}")
    async def get_model(model_call_id:str,request:Request):
        claims=await authorize(request,"gateway:read",allow_control=True)
        row=await asyncio.to_thread(store.call,model_call_id,"model",claims=claims)
        if row["receipt_json"]:
            stored=decode(row["receipt_json"])
            return await asyncio.to_thread(service.models.receipt,decode(row["descriptor_json"]),decode(row["context_json"]),stored["response_ref"],stored["error_code"])
        call=decode(row["descriptor_json"])
        return validate("ModelReceipt",{"model_step_id":call["model_step_id"],"model_call_id":model_call_id,"status":"running","attempts":[],"response_ref":None,"error_code":None})
    return app
