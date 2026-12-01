"""Single-attempt OpenAI transport and durable private streams; no hidden retry."""
from __future__ import annotations
import asyncio
import base64
from contextlib import suppress
import copy
import hashlib
import json
import logging
import uuid

import httpx

from app.db import get_conn,transaction_scope
from app.agent_runtime_context import estimate_mybot_request_tokens
from app.mybot_turn_budget import TurnBudget,TurnBudgetLimits,TurnBudgetExceeded
from app.points import InsufficientPointsError
from .contract import canonical,control_tool_schemas,controller,decode,digest,GatewayError,model_policy_version,timestamp,validate
from .ledger import ModelAttemptLedger,LedgerConflict


logger=logging.getLogger(__name__)

def default_secret_resolver(claims, model):
    from app.service_role import current_role
    if current_role()!="gateway":raise GatewayError("EXECUTION_ROLE_REQUIRED",503)
    from app.llm import _load_model
    row=_load_model(model["model"])
    if row.get("owner_user_id") is not None and int(row["owner_user_id"])!=int(claims["user_id"]):
        raise GatewayError("CAPABILITY_DENIED",403)
    if model_policy_version(row["key"],row["backend"],row["provider"],row["base_url"])!=model["policy_version"]:
        raise GatewayError("MODEL_POLICY_CHANGED")
    return row


class HTTPModelProvider:
    """Only a server resolver can select URL, headers, backend and real key."""
    def __init__(self,secret_resolver=default_secret_resolver,*,transport=None):
        self.secret_resolver,self.transport=secret_resolver,transport

    async def prepare(self,claims,model,request):
        row=await asyncio.to_thread(self.secret_resolver,claims,model)
        body=copy.deepcopy(request)
        policy=model["parameters"]
        body.update(model=row["backend"],stream=True,stream_options={"include_usage":True})
        for name in ("temperature","top_p","reasoning_effort"):
            body.pop(name,None)
            if policy.get(name) is not None: body[name]=policy[name]
        if str(row["provider"]).strip().lower()=="deepseek":
            body["thinking"]={"type":policy["thinking_mode"]}
            if policy["thinking_mode"]=="enabled":
                body.pop("temperature",None);body.pop("top_p",None)
        return row,body

    async def stream(self,claims,model,request,timeout,*,prepared=None):
        row,body=prepared or await self.prepare(claims,model,request)
        transport=self.transport or httpx.AsyncHTTPTransport(retries=0)
        async with httpx.AsyncClient(transport=transport,trust_env=False,follow_redirects=False,timeout=timeout) as client:
            async with client.stream("POST",row["base_url"].rstrip("/")+"/chat/completions",json=body,
                    headers={"Authorization":"Bearer "+row["api_key"],"Content-Type":"application/json"}) as response:
                if response.status_code>=300: raise GatewayError("UPSTREAM_UNAVAILABLE",503)
                data=[];data_bytes=0
                async for line in response.aiter_lines():
                    if len(line.encode())>65536: raise GatewayError("EVENT_TOO_LARGE",413)
                    if line=="":
                        if data:
                            yield "\n".join(data);data=[];data_bytes=0
                    elif line.startswith("data:"):
                        part=line[5:].lstrip(" ");data_bytes+=len(part.encode())+1
                        if data_bytes>65536:raise GatewayError("EVENT_TOO_LARGE",413)
                        data.append(part)
                if data: yield "\n".join(data)


def complete_protocol(messages):
    pending=set()
    for message in messages:
        if message["role"]=="tool":
            ident=message.get("tool_call_id")
            if ident not in pending: raise GatewayError("MODEL_PROTOCOL_INVALID",422)
            pending.remove(ident)
        else:
            if pending: raise GatewayError("MODEL_PROTOCOL_INVALID",422)
            for call in message.get("tool_calls",[]):
                if call["id"] in pending: raise GatewayError("MODEL_PROTOCOL_INVALID",422)
                pending.add(call["id"])
    if pending: raise GatewayError("MODEL_PROTOCOL_INVALID",422)


class ModelProxy:
    def __init__(self,store,provider=None,*,instance_id=None,ledger=None):
        self.store,self.provider,self.ledger=store,provider or HTTPModelProvider(),ledger or ModelAttemptLedger()
        self.instance_id=instance_id or "gateway_"+uuid.uuid4().hex
        self.tasks={}
        self.notifications={}
        self._admission=asyncio.Lock()

    def preflight(self,claims,call):
        validate("ModelDescriptor",{k:v for k,v in call.items() if k not in {"permit_id","nonce"}})
        payload=validate("ModelPayload",decode(self.store.get_blob(claims,call["payload_ref"])))
        projection=validate("FinalProjection",decode(self.store.get_blob(claims,call["final_projection_ref"])))
        model=self.store.get_snapshot(claims,call["model_binding_ref"],expected_kind="model_binding")["body"]
        pricing=self.store.model_pricing(claims,call["model_binding_ref"])
        capabilities=self.store.get_snapshot(claims,claims["capabilities_ref"],expected_kind="capabilities")["body"]
        limits=self.store.get_snapshot(claims,claims["limits_ref"],expected_kind="limits")["body"]
        if payload["session_id"]!=claims["session_id"] or any(payload[k]!=projection[k] for k in ("session_id","session_revision","checkpoint_id","model_binding_ref")) or payload["model_binding_ref"]!=call["model_binding_ref"]:
            raise GatewayError("MODEL_PROTOCOL_INVALID",422)
        for ref in set(payload["evidence_refs"]+projection["evidence_refs"]):
            self.store.get_blob(claims,ref)
        for blob in (payload,projection): complete_protocol(blob["request"]["messages"])
        allowed={t["name"]:t for t in capabilities["tools"]}
        controls=control_tool_schemas()
        if capabilities["profile"]=="microapp_build":
            if call["budget_phase"]!="research" or call["stage"] not in {"main","context_compaction","vision"}:raise GatewayError("CAPABILITY_DENIED",403)
            controls={k:v for k,v in controls.items() if k in {"discover_tools","load_tools","read_attachment","read_observation"}}
        if claims.get("child_id"):
            from invstbot_api.harness.children import ChildStore
            with transaction_scope() as conn:child=ChildStore.guard(conn,claims["execution_id"],expected_claims=claims)
            if call["model_binding_ref"]!=child["model_binding_ref"]:raise GatewayError("CAPABILITY_DENIED",403)
            controls={k:v for k,v in controls.items() if k in {"discover_tools","load_tools","read_attachment","read_observation"}}
            if call["budget_phase"]!="research" or call["stage"]!="child" or not call["task_binding"]:
                raise GatewayError("CAPABILITY_DENIED",403)
        model_tools=payload["request"].get("tools",[])
        if len([t for t in model_tools if t["function"]["name"] not in controls])>8 or len(canonical(model_tools))>32768:
            raise GatewayError("TOOL_SCHEMA_BUDGET",429)
        if len({t["function"]["name"] for t in model_tools})!=len(model_tools):raise GatewayError("MODEL_PROTOCOL_INVALID",422)
        for tool in payload["request"].get("tools",[]):
            fn=tool["function"];spec=allowed.get(fn["name"])
            parameters=controls.get(fn["name"]) if fn["name"] in controls else spec["parameters"] if spec else None
            if parameters is None or digest(fn["parameters"])!=digest(parameters): raise GatewayError("CAPABILITY_DENIED",403)
        choice=payload["request"].get("tool_choice")
        names={t["function"]["name"] for t in model_tools}
        if isinstance(choice,dict) and choice["function"]["name"] not in names:raise GatewayError("CAPABILITY_DENIED",403)
        if choice=="required" and not names:raise GatewayError("CAPABILITY_DENIED",403)
        if call["budget_phase"]=="final" and (model_tools or choice not in (None,"none")):raise GatewayError("CAPABILITY_DENIED",403)
        if not model["supports_images"] and any(isinstance(m.get("content"),list) and any(p.get("type")=="image_blob" for p in m["content"]) for packet in (payload,projection) for m in packet["request"]["messages"]):
            raise GatewayError("MODEL_IMAGE_UNSUPPORTED",422)
        request=self._render_images(claims,payload["request"])
        final=self._render_images(claims,projection["request"])
        amount=estimate_mybot_request_tokens(request["messages"],request.get("tools"))
        final_amount=estimate_mybot_request_tokens(final["messages"],None)
        output=min(request.get("max_tokens") or request.get("max_completion_tokens") or model["parameters"]["max_output_tokens"],model["parameters"]["max_output_tokens"])
        if call["budget_phase"]=="final":output=min(output,limits["final_output_tokens"])
        if call["task_binding"]:
            ctrl=controller(claims)
            ctrl.authorize_tool_binding(self.binding(claims,call["task_binding"]))
        micro_vision=False
        if capabilities["profile"]=="microapp_build":
            from .microapp_tools import MicroappTools
            if call["stage"]!="vision":
                from invstbot_api.harness.microapp_store import guard_micro_domain
                from app.micro_research_store import run_limits
                with transaction_scope() as conn:domain=guard_micro_domain(conn,int(claims["run_id"]))
                if len(json.dumps(payload["request"]["messages"],ensure_ascii=False))>run_limits(domain["micro"]).max_context_chars:raise GatewayError("MODEL_WINDOW_EXCEEDED",429)
                # Coding may carry only this execution's granted reference images.
                # Screenshots and any other blob stay on the vision stage.
                image_ids=self._image_blob_ids(payload["request"])+self._image_blob_ids(projection["request"])
                if image_ids:
                    allowed=self._granted_reference_images(claims)
                    if any(object_id not in allowed for object_id in image_ids):raise GatewayError("CAPABILITY_DENIED",403)
            if call["stage"]=="vision":
                micro_vision=MicroappTools.validate_visual_request(claims,call,payload)
                # Fixed, platform-captured PNGs retain the existing micro-app
                # 6400-token/image risk envelope. Base64 is transport, not text.
                text=[];images=0
                for message in payload["request"]["messages"]:
                    content=message["content"]
                    if isinstance(content,list):
                        images+=sum(part["type"]=="image_blob" for part in content)
                        content="\n".join(part["text"] for part in content if part["type"]=="text")
                    text.append({"role":message["role"],"content":content})
                amount=estimate_mybot_request_tokens(text,[])+images*6400
        if call["budget_phase"]=="research" and not claims.get("child_id") and capabilities['profile']!='microapp_build':
            budget_limits=TurnBudgetLimits(**{k:v for k,v in limits.items() if k in TurnBudgetLimits.__dataclass_fields__})
            self.ledger.observe_final_projection(controller(claims),execution_id=claims["execution_id"],
                model_key=model["model"],final_input_tokens=max(amount,final_amount),limits=budget_limits,frozen_pricing=pricing)
        elif not claims.get("child_id") and capabilities['profile']!='microapp_build' and call["stage"] not in {"final","context_compaction"}:
            raise GatewayError("CAPABILITY_DENIED",403)
        if amount>model["parameters"]["max_input_tokens"] or final_amount>model["parameters"]["max_input_tokens"]:
            raise GatewayError("MODEL_WINDOW_EXCEEDED",429)
        if claims.get("child_id"):limits=self.store.root_limits(claims)
        return payload,model,limits,request,amount,final_amount,output,pricing

    @staticmethod
    def binding(claims,wire):
        if claims.get("child_id"):
            from invstbot_api.harness.children import ChildStore
            with transaction_scope() as conn:
                row=ChildStore.guard(conn,claims["execution_id"],expected_claims=claims)
            if wire!={k:row[k] for k in ("task_id","task_revision","task_state_version")}:
                raise GatewayError("CHILD_TASK_INVALID",403)
            return {**wire,"run_id":row["run_id"],"plan_version":row["plan_version"],"fencing_token":row["parent_fencing_token"]}
        return {**wire,"run_id":int(claims["run_id"]),"plan_version":claims["plan_version"],"fencing_token":claims["fencing_token"]}

    def _granted_reference_images(self,claims):
        with transaction_scope() as conn:
            row=conn.execute("SELECT payload_json FROM invstbot_engine_delivery WHERE execution_id=? AND kind='create' LIMIT 1",(claims["execution_id"],)).fetchone()
        if not row:return set()
        ref=decode(row["payload_json"]).get("input_ref")
        if not ref:return set()
        body=self.store.get_snapshot(claims,ref,expected_kind="input")["body"]
        return {item["original_ref"]["object_id"] for item in body.get("attachment_refs") or [] if item.get("kind")=="image" and isinstance(item.get("original_ref"),dict) and item["original_ref"].get("object_id")}

    @staticmethod
    def _image_blob_ids(request):
        ids=[]
        for message in request.get("messages") or []:
            content=message.get("content")
            if not isinstance(content,list):continue
            for part in content:
                if isinstance(part,dict) and part.get("type")=="image_blob":
                    blob=part.get("blob") if isinstance(part.get("blob"),dict) else {}
                    ids.append(blob.get("object_id"))
        return ids

    def _render_images(self,claims,request):
        request=copy.deepcopy(request)
        for message in request["messages"]:
            if not isinstance(message["content"],list): continue
            for i,part in enumerate(message["content"]):
                if part["type"]!="image_blob": continue
                raw=self.store.get_blob(claims,part["blob"])
                mime="image/png" if raw.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg" if raw.startswith(b"\xff\xd8\xff") else "image/webp" if raw.startswith(b"RIFF") and raw[8:12]==b"WEBP" else None
                if not mime: raise GatewayError("IMAGE_FORMAT_UNSUPPORTED",422)
                message["content"][i]={"type":"image_url","image_url":{"url":"data:"+mime+";base64,"+base64.b64encode(raw).decode()}}
        return request

    def remaining(self,claims,limits,final=False):
        seconds=TurnBudget(controller(claims),limits=limits).remaining_seconds(final=final)
        if claims.get("child_id"):
            from invstbot_api.harness.children import ChildStore
            from app.time_semantics import parse_timestamp,utc_now
            with transaction_scope() as conn:row=ChildStore.guard(conn,claims["execution_id"],expected_claims=claims)
            seconds=min(seconds,(min(parse_timestamp(row["active_deadline"]),parse_timestamp(row["absolute_expires_at"]))-utc_now()).total_seconds())
        return seconds

    async def start(self,claims,call):
        validate("ModelCall",call)
        try:
            previous=await asyncio.to_thread(self.store.call,call["model_call_id"],"model",claims=claims)
        except GatewayError as exc:
            if exc.code!="CALL_NOT_FOUND": raise
        else:
            descriptor={k:v for k,v in call.items() if k not in {"permit_id","nonce"}}
            if previous["request_hash"]!=digest(descriptor): raise GatewayError("IDEMPOTENCY_CONFLICT")
            return previous
        preflight=await asyncio.to_thread(self.preflight,claims,call)
        async with self._admission:
            if len(self.tasks)>=8:raise GatewayError("CONCURRENCY_LIMIT",429)
            row,created=await asyncio.to_thread(self.store.accept_call,claims,"model",call,self.instance_id)
            if created:
                self.notifications[row["call_key"]]=asyncio.Event()
                task=asyncio.create_task(self._run(claims,call,row,preflight))
                self.tasks[row["call_key"]]=task
                def done(_):
                    self.tasks.pop(row["call_key"],None)
                    event=self.notifications.pop(row["call_key"],None)
                    if event:event.set()
                task.add_done_callback(done)
        return row

    async def _watch(self,claims,row,parent):
        while True:
            await asyncio.sleep(1)
            try:
                await asyncio.to_thread(self._renew,claims,row)
            except Exception:
                parent.cancel();return

    def _renew(self,claims,row):
        with transaction_scope() as conn:self.store.guard(conn,claims)
        self.store.heartbeat_call(row["call_key"],self.instance_id)

    async def _run(self,claims,call,row,preflight):
        payload,model,limits,request,amount,final_amount,output,pricing=preflight
        ctrl=controller(claims);attempt="http_"+uuid.uuid4().hex
        context={"http_attempt_id":attempt,"model_step_id":call["model_step_id"],"model_call_id":call["model_call_id"],"budget_phase":call["budget_phase"],"stage":call["stage"]}
        chunks=[];usage=None;complete=False;seq=0;failure=None;registered=False;sent=False;total_bytes=0;provider_id=""
        watcher=None
        async def emit(kind,data):
            nonlocal seq
            seq+=1
            event={"v":1,"type":kind,"model_step_id":call["model_step_id"],"model_call_id":call["model_call_id"],"http_attempt_id":attempt,"stream_seq":seq,"attempt_seq":seq,"ts":timestamp(),"data":data}
            await asyncio.to_thread(self.store.append_stream,row["call_key"],event)
            notification=self.notifications.get(row["call_key"])
            if notification:notification.set()
        try:
            await asyncio.to_thread(self.store.update_call,row["call_key"],"running",None,context)
            budget_limits=TurnBudgetLimits(**{k:v for k,v in limits.items() if k in TurnBudgetLimits.__dataclass_fields__})
            ticket=await asyncio.to_thread(self.ledger.reserve,ctrl,http_attempt_id=attempt,model_step_id=call["model_step_id"],model_call_id=call["model_call_id"],execution_id=claims["execution_id"],request_sha256=digest({k:v for k,v in call.items() if k not in {"permit_id","nonce"}}),model_key=model["model"],input_tokens=amount,max_output_tokens=output,final_input_tokens=final_amount,budget_phase=call["budget_phase"],stage=call["stage"],limits=budget_limits,frozen_pricing=pricing)
            registered=True
            request.pop("max_completion_tokens",None);request["max_tokens"]=ticket["reserved_output"]
            timeout=await asyncio.to_thread(lambda:self.remaining(claims,budget_limits,call["budget_phase"]=="final"))
            if timeout<=0: raise GatewayError("BUDGET_EXHAUSTED",429)
            prepared=await self.provider.prepare(claims,model,request) if hasattr(self.provider,"prepare") else None
            timeout=await asyncio.to_thread(lambda:self.remaining(claims,budget_limits,call["budget_phase"]=="final"))
            if timeout<=0:raise GatewayError("BUDGET_EXHAUSTED",429)
            if not await asyncio.to_thread(self.ledger.begin_send,ctrl,attempt):raise GatewayError("ATTEMPT_ALREADY_SENT")
            sent=True
            watcher=asyncio.create_task(self._watch(claims,row,asyncio.current_task()))
            await emit("model.started",{"protocol":"openai_chat","reservation_id":attempt})
            async with asyncio.timeout(timeout):
                stream=self.provider.stream(claims,model,request,timeout,prepared=prepared) if prepared is not None else self.provider.stream(claims,model,request,timeout)
                async for wire in stream:
                    if wire=="[DONE]":
                        complete=True;chunks.append(wire)
                        await emit("model.delta",{"protocol":"openai_chat","wire_data":wire})
                        break
                    item=decode(wire)
                    if isinstance(item,dict) and isinstance(item.get("usage"),dict):usage=item["usage"]
                    validate("OpenAIChunk",item)
                    if not provider_id and isinstance(item.get("id"),str) and len(item["id"])<=128:provider_id=item["id"]
                    total_bytes+=len(wire.encode())
                    if total_bytes>self.store.max_blob_bytes:raise GatewayError("BLOB_TOO_LARGE",413)
                    chunks.append(wire)
                    await emit("model.delta",{"protocol":"openai_chat","wire_data":wire})
            if not complete: failure="UPSTREAM_STREAM_INTERRUPTED"
        except (Exception,asyncio.CancelledError) as exc:
            failure=exc.code if isinstance(exc,GatewayError) else "BUDGET_EXHAUSTED" if isinstance(exc,(TurnBudgetExceeded,InsufficientPointsError)) else "STALE_FENCE" if isinstance(exc,LedgerConflict) else "EXECUTION_INTERRUPTED" if isinstance(exc,asyncio.CancelledError) else "UPSTREAM_UNAVAILABLE"
        finally:
            if watcher:
                watcher.cancel()
                with suppress(asyncio.CancelledError):await watcher
            try:
                if registered:
                    known=isinstance(usage,dict) and all(type(usage.get(k)) is int and usage[k]>=0 for k in ("prompt_tokens","completion_tokens"))
                    cached=usage.get("prompt_cache_hit_tokens",(usage.get("prompt_tokens_details") or {}).get("cached_tokens",0)) if known else 0
                    known=known and type(cached) is int and 0<=cached<=usage["prompt_tokens"]
                    if known:
                        await asyncio.to_thread(self.ledger.settle,attempt,input_tokens=usage["prompt_tokens"],output_tokens=usage["completion_tokens"],cached_input_tokens=cached,receipt_sha256=digest(usage),provider_request_id=provider_id,provider_outcome="succeeded" if complete else "failed")
                    elif sent:await asyncio.to_thread(self.ledger.mark_unknown,attempt)
                    else:await asyncio.to_thread(self.ledger.release_unsent,attempt)
                response=None
                if complete:
                    response=await asyncio.to_thread(self.store.publish_blob,int(claims["user_id"]),int(claims["bot_id"]),int(claims["run_id"]),"model_payload",canonical({"protocol":"openai_chat","chunks":chunks}))
                    await asyncio.to_thread(self.store.grant_ref,claims["execution_id"],response["object_id"],"blob")
                receipt=await asyncio.to_thread(self.receipt,call,context,response,failure)
                await emit("model.finished" if complete and failure is None else "model.failed",{"receipt":receipt})
                await asyncio.to_thread(self.store.update_call,row["call_key"],receipt["status"],receipt,context)
            except Exception as exc:
                logger.error("gateway_model_reconcile_needed call=%s attempt=%s error_type=%s",call["model_call_id"],attempt,type(exc).__name__)
                # Keep durable running/attempt exposure for the reconciler.
                # Never turn a storage/settlement failure into a free success.
                pass

    def receipt(self,call,context,response=None,failure=None):
        attempts=[]
        try:row=self.ledger._accounting_identity(context["http_attempt_id"]) if context.get("http_attempt_id") else None
        except LedgerConflict:row=None
        if row and row["status"]!="released":
            settled=row["status"]=="settled"
            status=row["provider_outcome"] if settled else "uncertain" if row["status"] in {"unknown","sending"} else "failed" if row["status"]=="released" else "running"
            attempts=[{"http_attempt_id":row["http_attempt_id"],"attempt_nonce_id":row["http_attempt_id"],"budget_phase":call["budget_phase"],"stage":call["stage"],"status":status,
                "reservation_id":row["http_attempt_id"],"input_tokens":row["actual_input"] if settled else None,"output_tokens":row["actual_output"] if settled else None,"cached_input_tokens":row["cached_input"] if settled else None,
                "usage_source":"provider" if settled else "unknown","settlement":"settled" if settled else "held","settlement_revision":max(1,row["settlement_revision"])}]
        status="succeeded" if response is not None and failure is None else "uncertain" if any(a["status"]=="uncertain" for a in attempts) else "failed"
        return validate("ModelReceipt",{"model_step_id":call["model_step_id"],"model_call_id":call["model_call_id"],"status":status,"attempts":attempts,"response_ref":response,"error_code":failure})

    async def close(self):
        tasks=list(self.tasks.values())
        for task in tasks:task.cancel()
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)
