"""Bridge into the existing platform authorization/approval handler boundary."""
import asyncio
import copy
from concurrent.futures import Future
from dataclasses import asdict
import json
import threading

from .contract import controller,digest,GatewayError,scoped_action_id
from .model_proxy import ModelProxy


LEGACY_AGENT_TOOLS=frozenset({"dispatch_subagent","ifund_ai_analyze","fund_ai_analyze"})


def validate_execution_path(name,arguments=None,claims=None):
    if name in LEGACY_AGENT_TOOLS:raise GatewayError("LEGACY_AGENT_UNAVAILABLE",403)
    if name=="micro_app_card" and arguments is not None and arguments.get("intent","show")!="show":
        from invstbot_api.harness.microapp_store import microapp_enabled_for
        if not claims or claims.get("child_id") or not microapp_enabled_for(int(claims["user_id"])):
            raise GatewayError("MICROAPP_NATIVE_BUILD_UNAVAILABLE",403)


class PlatformToolAdapter:
    """One owned event loop keeps existing MCP/client loop affinity intact.

    Sync DB inside legacy handlers cannot block the public/control HTTP loop.
    This adapter never calls ToolSpec.handler directly.
    """
    def __init__(self,store=None):
        self._micro_store=store
        self._loop=None;self._thread=None;self._ready=threading.Event();self._guard=threading.Lock()

    def _ensure_loop(self):
        with self._guard:
            if self._thread is None:
                def run():
                    self._loop=asyncio.new_event_loop();asyncio.set_event_loop(self._loop)
                    self._ready.set();self._loop.run_forever();self._loop.close()
                self._thread=threading.Thread(target=run,name="platform-gateway-tools",daemon=True);self._thread.start()
        self._ready.wait(5)
        if not self._loop:raise GatewayError("TOOL_UNAVAILABLE",503)

    async def startup(self):
        """Own MCP transports in the Gateway process and on the tool loop."""
        self._ensure_loop()
        async def register():
            from app.agent_tools import register_ifund_mcp,register_user_data_mcp
            async def component(name,factory):
                try:
                    async with asyncio.timeout(35):ready=await factory()
                    return name,"ready" if ready else "degraded"
                except Exception:return name,"degraded"
            return dict(await asyncio.gather(component("ifund_mcp",register_ifund_mcp),component("user_data_mcp",register_user_data_mcp)))
        self.component_status=await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(register(),self._loop))
        return self.component_status

    def describe_for_execution(self,claims,name):
        from invstbot_api.harness.microapp_store import microapp_enabled_for
        native=bool(name=="micro_app_card" and not claims.get("child_id") and microapp_enabled_for(int(claims["user_id"])))
        return self.describe(name,_native_card=True) if native else self.describe(name)

    def describe(self,name,*,_native_card=False):
        if name.startswith("invstbot_"):
            from .microapp_tools import MicroappTools
            return MicroappTools.describe(name)
        from app import agent_tools
        from app.mybot_research_state import register_research_tools
        register_research_tools()
        # Legacy nested Python agent dispatch is already denied by the
        # WorkTurn handler. Do not even advertise a second model executor.
        validate_execution_path(name)
        spec=agent_tools.TOOL_REGISTRY.get(name)
        if spec is None:raise GatewayError("CAPABILITY_DENIED",403)
        parameters=copy.deepcopy(spec.schema.get("parameters",spec.schema));description=spec.description
        if name=="micro_app_card" and _native_card:
            description="展示已有应用，或按用户明确要求通过独立原生执行服务创建/修改同一微投研应用。按真实模型用量计费；不自动发布。"
        if name=="micro_app_card" and not _native_card:
            parameters["properties"]["intent"]["enum"]=["show"]
            parameters["properties"].pop("prompt",None);parameters["properties"].pop("title",None)
            parameters["required"]=["intent","app_id"]
            description="展示已有微投研应用卡片。此执行通道只允许intent=show，不启动生成、修改或发布。"
        return {"name":name,"description":description,"schema_version":"1","parameters":parameters,
                "read_only":spec.access=="read","parallel_safe":spec.access=="read" and name not in {"research_record_findings","research_calculate_model","research_state_read"},"approval_required":spec.access!="read"}

    async def execute(self,claims,call,capabilities,input_snapshot,prior_context):
        if call["tool"].startswith("invstbot_"):
            from .microapp_tools import MicroappTools
            from .store import GatewayStore
            self._ensure_loop()
            future=asyncio.run_coroutine_threadsafe(MicroappTools(self._micro_store or GatewayStore()).execute(claims,call,capabilities,input_snapshot,prior_context),self._loop)
            try:return await asyncio.wrap_future(future)
            except asyncio.CancelledError:
                future.cancel();raise
        validate_execution_path(call["tool"],call["arguments"],claims)
        if claims.get("child_id"):
            if capabilities["profile"]!="subagent_slice":raise GatewayError("CAPABILITY_DENIED",403)
            validate_tool(self,call,capabilities,claims=claims)
        self._ensure_loop()
        async def invoke():
            from app.agent_runtime import _run_handler
            from app.research_evidence import init_research_evidence,record_observation
            ctrl=controller(claims)
            context={**prior_context,"user_id":int(claims["user_id"]),"bot_id":int(claims["bot_id"]),"run_id":int(claims["run_id"]),
                "surface":"mybot_local","_mybot_work_turn":ctrl,"_tool_approval_staged":[],"turn_origin":input_snapshot["origin"]}
            names=[tool["name"] for tool in capabilities["tools"]]
            if capabilities["profile"] in {"research_readonly","subagent_slice"}:
                context.update(_readonly_tool_boundary=True,_specialist_allowed_tools=names)
            if capabilities["profile"] in {"research_readonly","subagent_slice"}:
                from app.mybot_research import build_research_spec
                from app.db import get_conn
                from app.time_semantics import parse_timestamp
                from zoneinfo import ZoneInfo
                with get_conn() as conn:
                    root=conn.execute("SELECT created_at FROM mybot_turn_state WHERE run_id=? AND user_id=? AND bot_id=?",(int(claims["run_id"]),int(claims["user_id"]),int(claims["bot_id"]))).fetchone()
                started=parse_timestamp(root["created_at"]) if root else None
                if not started:raise GatewayError("INPUT_BINDING_INVALID")
                spec=build_research_spec(input_snapshot["text"],now=started.astimezone(ZoneInfo("Asia/Shanghai")))
                context.update(_mybot_research=True,_mybot_research_spec=asdict(spec),_mybot_research_tools=names)
                context["_mybot_research_finalizer"]=False if claims.get("child_id") else ctrl.is_finalizer_task(ModelProxy.binding(claims,call["task_binding"]))
                init_research_evidence(context)
            if claims.get("child_id"):
                from app.invstbot_approvals import load_policy,decide
                policy=await asyncio.to_thread(load_policy,int(claims["user_id"]),int(claims["bot_id"]))
                if decide(policy,call["tool"],input_snapshot["origin"]).verdict!="allow":
                    raise GatewayError("CHILD_APPROVAL_DENIED",403)
                context["_tool_approval_policy"]=policy.as_dict()
            from app.mybot_turn_budget import TurnBudget,bind_external_io,reset_external_io
            from .ledger import configured_limits
            budget=TurnBudget(ctrl,limits=configured_limits())
            token=bind_external_io(budget,scoped_action_id(claims,call["action_id"]))
            try:text,_=await _run_handler(call["tool"],call["arguments"],names,context)
            finally:reset_external_io(token)
            observation=record_observation(context,call["tool"],call["arguments"],text) if context.get("_mybot_research") else {}
            private={k:context[k] for k in ("_mybot_research_evidence_state","_mybot_research_findings_state","_research_models","_mybot_research_prior_state") if k in context}
            if observation.get("ok"):private["_gateway_observation_id"]=observation["receipt_id"]
            return text,private
        future=asyncio.run_coroutine_threadsafe(invoke(),self._loop)
        try:return await asyncio.wrap_future(future)
        except asyncio.CancelledError:
            future.cancel();raise

    async def close(self):
        if self._loop and self._thread:
            async def drain():
                from app.agent_tools import shutdown_ifund_mcp,shutdown_user_data_mcp
                async def stop(factory):
                    try:
                        async with asyncio.timeout(3):await factory()
                    except Exception:pass
                await asyncio.gather(stop(shutdown_ifund_mcp),stop(shutdown_user_data_mcp))
                from app.proxy import close_http_client
                await stop(close_http_client)
                tasks=[task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
                for task in tasks:task.cancel()
                if tasks:await asyncio.gather(*tasks,return_exceptions=True)
            try:await asyncio.wait_for(asyncio.wrap_future(asyncio.run_coroutine_threadsafe(drain(),self._loop)),5)
            except TimeoutError:pass
            self._loop.call_soon_threadsafe(self._loop.stop)
            await asyncio.to_thread(self._thread.join,5)


def validate_tool(adapter,call,capabilities,*,claims=None):
    from jsonschema import Draft202012Validator
    from referencing import Registry
    validate_execution_path(call["tool"],call["arguments"],claims)
    if capabilities["profile"]=="subagent_slice":
        from .contract import control_tool_schemas
        if call["tool"] in set(control_tool_schemas())|set(LEGACY_AGENT_TOOLS)|{"micro_app_card","dispatch_slice","join_child"}:
            raise GatewayError("CAPABILITY_DENIED",403)
    allowed=next((tool for tool in capabilities["tools"] if tool["name"]==call["tool"]),None)
    if not allowed or allowed["schema_version"]!=call["schema_version"]:
        raise GatewayError("CAPABILITY_DENIED",403)
    try:Draft202012Validator(allowed["parameters"],registry=Registry()).validate(call["arguments"])
    except Exception as exc:raise GatewayError("SCHEMA_INVALID",422) from exc
    if any(key.startswith("_") for key in call["arguments"]):raise GatewayError("CAPABILITY_DENIED",403)
    actual=adapter.describe_for_execution(claims,call["tool"]) if claims is not None and hasattr(adapter,"describe_for_execution") else adapter.describe(call["tool"])
    if (call["tool"]=="micro_app_card" and call["arguments"].get("intent","show")=="show" and digest(actual["parameters"])!=digest(allowed["parameters"])):
        actual=adapter.describe(call["tool"])
    if digest(actual["parameters"])!=digest(allowed["parameters"]):raise GatewayError("TOOL_SCHEMA_CHANGED")
    if allowed["read_only"] and not actual["read_only"]:raise GatewayError("CAPABILITY_DENIED",403)
    if allowed["parallel_safe"] and not actual.get("parallel_safe",actual["read_only"]):raise GatewayError("CAPABILITY_DENIED",403)
    if capabilities["profile"] in {"research_readonly","subagent_slice"} and (not allowed["read_only"] or not actual["read_only"]):
        raise GatewayError("CAPABILITY_DENIED",403)
    return allowed
