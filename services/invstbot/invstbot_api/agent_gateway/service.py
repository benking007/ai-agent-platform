"""Gateway application work: permits, plan CAS, durable tool dispatch."""
import asyncio
import copy
from contextlib import suppress
import hashlib
import json
import logging
import uuid

from app.db import get_conn,transaction_scope
from app.mybot_turn_budget import TurnBudget,TurnBudgetLimits,TurnBudgetExceeded
from .contract import canonical,controller,decode,digest,GatewayError,plan_snapshot_body,timestamp,validate,scoped_action_id
from .model_proxy import ModelProxy
from .tool_adapter import PlatformToolAdapter,validate_tool


logger=logging.getLogger(__name__)

class GatewayService:
    def __init__(self,store,*,provider=None,tool_adapter=None,instance_id=None):
        self.store=store;self.instance_id=instance_id or "gateway_"+uuid.uuid4().hex
        self.models=ModelProxy(store,provider,instance_id=self.instance_id)
        self.tools=tool_adapter or PlatformToolAdapter(store=store);self.tasks={};self._admission=asyncio.Lock()

    def policy(self,claims,kind):
        return self.store.get_snapshot(claims,claims[{"capabilities":"capabilities_ref","limits":"limits_ref","policy":"policy_ref"}[kind]],expected_kind=kind)["body"]

    def tool_preflight(self,claims,call):
        validate("ToolDescriptor",{k:v for k,v in call.items() if k not in {"permit_id","nonce"}})
        if call["budget_phase"]!="research" or claims.get("child_id") and call["stage"]!="child":raise GatewayError("CAPABILITY_DENIED",403)
        caps=self.policy(claims,"capabilities")
        validate_tool(self.tools,call,caps,claims=claims)
        ctrl=controller(claims);ctrl.authorize_tool_binding(ModelProxy.binding(claims,call["task_binding"]))
        with transaction_scope() as conn:
            state=self.store.guard(conn,claims)
            if state["phase"]=="finalizing":raise GatewayError("BUDGET_EXHAUSTED",429)
        return caps

    def permit(self,claims,request,key):
        validate("PermitRequest",request)
        if digest(request["call"])!=request["request_sha256"]:
            raise GatewayError("IDEMPOTENCY_CONFLICT")
        call=request["call"]
        if request["kind"]=="tool":self.tool_preflight(claims,call)
        else:self.models.preflight(claims,call)
        # Phase transition and nonce publication must commit together. A bad
        # digest, expired grant or DB failure cannot strand the run finalizing.
        with transaction_scope() as conn:
            state=self.store.guard(conn,claims)
            if request["kind"]=="model" and call["budget_phase"]=="final":
                if call["task_binding"] is None:raise GatewayError("CAPABILITY_DENIED",403)
                ctrl=controller(claims)
                snapshot=ctrl.snapshot()
                task=next((t for t in snapshot["tasks"] if t["task_id"]==call["task_binding"]["task_id"]),None)
                if task is None or task["kind"] not in {"respond","report"}:raise GatewayError("CAPABILITY_DENIED",403)
                from invstbot_api.harness.children import ChildStore
                ChildStore().invalidate_parent(claims["execution_id"],error_code="PARENT_FINALIZING")
                ctrl.set_phase("finalizing")
            elif state["phase"]=="finalizing":raise GatewayError("BUDGET_EXHAUSTED",429)
            return self.store.issue_permit(claims,request,key)

    def plan_command(self,claims,request):
        validate("PlanCommand",request)
        if claims.get("child_id"):raise GatewayError("CAPABILITY_DENIED",403)
        if self.policy(claims,"capabilities")["profile"]=="microapp_build":raise GatewayError("CAPABILITY_DENIED",403)
        ctrl=controller(claims)
        with transaction_scope() as conn:
            self.store.guard(conn,claims)
            existing=conn.execute("SELECT request_hash,result_json FROM invstbot_gateway_command WHERE execution_id=? AND command_id=?",(claims["execution_id"],request["command_id"])).fetchone()
            if existing:
                if existing["request_hash"]!=digest(request):raise GatewayError("IDEMPOTENCY_CONFLICT")
                return decode(existing["result_json"])
            operation,payload=request["operation"],request["payload"]
            binding=None
            if operation=="start_task":
                binding=ctrl.start_task(payload["task_id"],expected_plan_version=request["expected_plan_version"],expected_task_state_version=payload["expected_task_state_version"])
            elif operation=="revise_plan":
                ctrl.revise_plan(payload["definition"],expected_plan_version=request["expected_plan_version"],goal_revision=claims["goal_revision"],reason=payload["reason"])
            elif operation=="rebind_task":binding=ctrl.rebind_task(ModelProxy.binding(claims,payload["task_binding"]))
            else:
                binding=ModelProxy.binding(claims,payload["task_binding"])
                from invstbot_api.harness.children import ChildStore
                if ChildStore.active_for_task(conn,claims["execution_id"],binding["task_id"],plan_version=claims["plan_version"]):
                    raise GatewayError("CHILDREN_PENDING",409)
                context=self.store.call_context(claims)
                context["_mybot_research"]=self.policy(claims,"capabilities")["profile"]=="research_readonly"
                answer=None
                if payload["answer_ref"]:
                    raw=self.store.get_blob(claims,payload["answer_ref"])
                    if len(raw)>3_500_000:raise GatewayError("BLOB_TOO_LARGE",413)
                    try:answer=raw.decode("utf-8")
                    except UnicodeError as exc:raise GatewayError("SCHEMA_INVALID",422) from exc
                if payload["proposed_status"]=="waiting_user" and (not answer or not answer.strip()):
                    # Tool approvals park independently and do not come through
                    # this model-authored clarification command.
                    raise GatewayError("CLARIFICATION_REQUIRED",422)
                current=ctrl.snapshot();task=next(t for t in current["tasks"] if t["task_id"]==binding["task_id"])
                uploads={r["id"] for r in self.store.attachment_observations(claims)}
                for ref in payload["evidence_refs"]:
                    if ref.removeprefix("attachment:") in uploads:continue
                    self.store.read_tool_receipt_by_ref(int(claims["user_id"]),int(claims["bot_id"]),int(claims["run_id"]),ref)
                ctrl.finish_task(binding,{"status":payload["proposed_status"],"evidence_refs":payload["evidence_refs"],"covered_question_ids":task["question_ids"]},context=context,answer=answer)
                if payload["proposed_status"]=="waiting_user":ctrl.deliver_waiting(answer)
                binding=None
            snapshot=ctrl.snapshot()
            body=plan_snapshot_body(snapshot)
            saved=self.store.publish_snapshot(claims["user_id"],claims["bot_id"],claims["run_id"],"plan",body,revision=snapshot["plan_version"])
            self.store.grant_ref(claims["execution_id"],saved["ref"])
            result={"command_id":request["command_id"],"accepted":True,"plan_ref":saved["ref"],"task_binding":{k:binding[k] for k in ("task_id","task_revision","task_state_version")} if binding else None,"rejection_code":None,"authorization_refresh_required":snapshot["plan_version"]!=claims["plan_version"]}
            validate("PlanCommandResult",result)
            conn.execute("INSERT INTO invstbot_gateway_command(execution_id,command_id,request_hash,result_json) VALUES(?,?,?,?)",(claims["execution_id"],request["command_id"],digest(request),canonical(result).decode()))
            return result

    async def start_tool(self,claims,call):
        validate("ToolCall",call)
        try:existing=await asyncio.to_thread(self.store.call,call["action_id"],"tool",claims=claims)
        except GatewayError as exc:
            if exc.code!="CALL_NOT_FOUND":raise
        else:
            if existing["request_hash"]!=digest({k:v for k,v in call.items() if k not in {"permit_id","nonce"}}):raise GatewayError("IDEMPOTENCY_CONFLICT")
            return self.tool_receipt(existing)
        caps=await asyncio.to_thread(self.tool_preflight,claims,call)
        async with self._admission:
            if len(self.tasks)>=32:raise GatewayError("CONCURRENCY_LIMIT",429)
            row,created=await asyncio.to_thread(self.store.accept_call,claims,"tool",call,self.instance_id)
            if created:
                task=asyncio.create_task(self._tool(claims,call,row,caps));self.tasks[row["call_key"]]=task
                task.add_done_callback(lambda _:self.tasks.pop(row["call_key"],None))
        return self.tool_receipt(row)

    @staticmethod
    def tool_receipt(row):
        if row["receipt_json"]:return validate("ToolReceipt",decode(row["receipt_json"]))
        call=decode(row["descriptor_json"])
        return validate("ToolReceipt",{"action_id":call["action_id"],"tool_call_id":call["tool_call_id"],"status":"running","executed":None,"receipt_ref":None,"result":None,"approval_id":None,"error_code":None})

    async def _tool(self,claims,call,row,caps):
        ctrl=controller(claims);context={};receipt=None;action_id=scoped_action_id(claims,call["action_id"])
        watcher=None;invoked=False
        try:
            limits=await asyncio.to_thread(self.store.root_limits,claims)
            budget_limits=TurnBudgetLimits(**{k:v for k,v in limits.items() if k in TurnBudgetLimits.__dataclass_fields__})
            binding=ModelProxy.binding(claims,call["task_binding"])
            def admit():
                with transaction_scope() as conn:
                    self.store.guard(conn,claims)
                    ctrl.authorize_tool_binding(binding)
                    TurnBudget(ctrl,limits=budget_limits).record_tool(action_id,name=call["tool"],status="started",external_unknown=True)
                    ctrl.record_action("tool",action_id,{"name":call["tool"],"arguments_hash":digest(call["arguments"]),"schema_hash":call["schema_version"],"task_revision":binding["task_revision"]},binding=binding)
                    self.store.update_call(row["call_key"],"running")
            await asyncio.to_thread(admit)
            # Input is selected from explicit platform refs, never runtime fields.
            original=await asyncio.to_thread(self.store.input_snapshot,claims)
            context=await asyncio.to_thread(self.store.call_context,claims)
            prior_context=copy.deepcopy(context)
            watcher=asyncio.create_task(self.models._watch(claims,row,asyncio.current_task()))
            timeout=await asyncio.to_thread(lambda:self.models.remaining(claims,budget_limits))
            async with asyncio.timeout(min(120,timeout)):
                invoked=True
                text,context=await self.tools.execute(claims,call,caps,original["body"],context)
            try:result=decode(text)
            except GatewayError:result={"text":text}
            approval=result.get("approval_id") if isinstance(result,dict) and result.get("code")=="approval_required" else None
            if approval and claims.get("child_id"):raise GatewayError("CHILD_APPROVAL_DENIED",403)
            if caps['profile']=='microapp_build' and call['tool'].startswith('invstbot_'):
                # Workspace reports contain negative acceptance scenarios and
                # upstream-error fixture labels even when the real test passed.
                # These platform-owned typed results must not be reinterpreted
                # by the legacy free-text failure heuristic.
                failed=not isinstance(result,dict) or result.get('ok') is False or result.get('status') in {'failed','error','rejected'}
            else:
                from app.agent_summary import _tool_result_failed
                failed=_tool_result_failed(text)
            denied=isinstance(result,dict) and result.get("code") in {"context_denied","research_readonly_boundary","approval_blocked","approval_unavailable","approval_arguments_too_large"}
            denied=denied or text.startswith(("未知工具","工具授权拒绝","未知或本轮未挂载工具"))
            status="approval_required" if approval else "rejected" if denied else "failed" if failed else "succeeded"
            evidence_id=context.pop("_gateway_observation_id",None)
            context=self.store.context_delta(prior_context,context)
            blob=await asyncio.to_thread(self.store.publish_blob,int(claims["user_id"]),int(claims["bot_id"]),int(claims["run_id"]),"tool_result",text.encode(),ref=evidence_id)
            await asyncio.to_thread(self.store.grant_ref,claims["execution_id"],blob["object_id"],"blob")
            visible=result if len(canonical(result))<=32000 else {"text":text[:8000],"truncated":True,"object_ref":blob}
            error=result.get("code") if isinstance(result,dict) and failed else None
            if error is not None:
                try:validate("Id",error)
                except GatewayError:error="TOOL_FAILED"
            receipt={"action_id":call["action_id"],"tool_call_id":call["tool_call_id"],"status":status,"executed":not bool(approval or denied),"receipt_ref":blob["object_id"],"result":visible,"approval_id":str(approval) if approval else None,"error_code":error}
            def finish_action():
                with transaction_scope() as conn:
                    self.store.guard(conn,claims)
                    action_status="failed" if approval or denied or failed else "succeeded"
                    payload={"name":call["tool"],"arguments_hash":digest(call["arguments"]),"schema_hash":call["schema_version"],
                             "task_revision":binding["task_revision"],"receipt_ref":blob["object_id"],"executed":not bool(approval or denied)}
                    ctrl.record_action("tool",action_id,payload,status=action_status,binding=binding)
                    TurnBudget(ctrl,limits=budget_limits).record_tool(action_id,name=call["tool"],status=action_status,
                        result_fingerprint=digest(result),external_unknown=True)
                    self.store.update_call(row["call_key"],receipt["status"],receipt,context)
                    if approval:ctrl.wait_for_approval([approval])
            await asyncio.to_thread(finish_action)
        except (Exception,asyncio.CancelledError) as exc:
            context={}  # No new completed observation is proven after interruption.
            receipt={"action_id":call["action_id"],"tool_call_id":call["tool_call_id"],"status":"uncertain" if invoked else "failed","executed":None if invoked else False,"receipt_ref":None,"result":None,"approval_id":None,"error_code":exc.code if isinstance(exc,GatewayError) else "BUDGET_EXHAUSTED" if isinstance(exc,TurnBudgetExceeded) else "TOOL_INTERRUPTED"}
            if "binding" in locals():
                def interrupted_action():
                    with transaction_scope() as conn:
                        self.store.guard(conn,claims)
                        payload={"name":call["tool"],"arguments_hash":digest(call["arguments"]),"schema_hash":call["schema_version"],
                                 "task_revision":binding["task_revision"],"error_code":receipt["error_code"]}
                        ctrl.record_action("tool",action_id,payload,status=receipt["status"],binding=binding)
                        TurnBudget(ctrl,limits=budget_limits).record_tool(action_id,name=call["tool"],status=receipt["status"],external_unknown=invoked)
                try:await asyncio.to_thread(interrupted_action)
                except Exception:pass  # Fenced/stale workers only retain the private receipt.
        finally:
            if watcher:
                watcher.cancel()
                with suppress(asyncio.CancelledError):await watcher
            try:
                validate("ToolReceipt",receipt)
                await asyncio.to_thread(self.store.update_call,row["call_key"],receipt["status"],receipt,context)
            except Exception as exc:logger.error("gateway_tool_reconcile_needed action=%s error_type=%s",call["action_id"],type(exc).__name__)

    async def close(self):
        tasks=list(self.tasks.values())
        for task in tasks:task.cancel()
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)
        await self.models.close()
        if hasattr(self.tools,"close"):await self.tools.close()

    async def recover_expired(self):
        rows=await asyncio.to_thread(self.store.claim_expired_calls,self.instance_id)
        for row in rows:
            try:
                call=decode(row["descriptor_json"])
                if row["kind"]=="model":
                    context=decode(row["context_json"])
                    if context.get("http_attempt_id"):
                        attempt=await asyncio.to_thread(self.models.ledger._accounting_identity,context["http_attempt_id"])
                        if attempt["status"]=="reserved":await asyncio.to_thread(self.models.ledger.release_unsent,attempt["http_attempt_id"])
                        elif attempt["status"] in {"sending","unknown"}:await asyncio.to_thread(self.models.ledger.mark_unknown,attempt["http_attempt_id"])
                    receipt=await asyncio.to_thread(self.models.receipt,call,context,None,"WORKER_INTERRUPTED")
                    events,_=await asyncio.to_thread(self.store.stream_events,row["call_key"],0)
                    # Stream can contain more than the read batch; use MAX.
                    def last():
                        with get_conn() as conn:return conn.execute("SELECT COALESCE(MAX(seq),0) AS n FROM invstbot_gateway_stream WHERE call_key=?",(row["call_key"],)).fetchone()["n"]
                    seq=await asyncio.to_thread(last)
                    event={"v":1,"type":"model.failed","model_step_id":call["model_step_id"],"model_call_id":call["model_call_id"],"http_attempt_id":context.get("http_attempt_id") or "not_sent_"+uuid.uuid4().hex,"stream_seq":seq+1,"attempt_seq":seq+1,"ts":timestamp(),"data":{"receipt":receipt}}
                    await asyncio.to_thread(self.store.append_stream,row["call_key"],event)
                else:
                    receipt={"action_id":call["action_id"],"tool_call_id":call["tool_call_id"],"status":"uncertain" if row["status"]=="running" else "failed","executed":None if row["status"]=="running" else False,"receipt_ref":None,"result":None,"approval_id":None,"error_code":"WORKER_INTERRUPTED"}
                await asyncio.to_thread(self.store.update_call,row["call_key"],receipt["status"],receipt)
            except Exception as exc:
                logger.error("gateway_call_quarantined call=%s error_type=%s",row["call_key"],type(exc).__name__)
                # Keep quarantined/recovering work for operator reconciliation;
                # never re-run a possibly sent provider call or side effect.
                continue
