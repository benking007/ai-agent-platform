import asyncio
import json

import httpx
import pytest

from invstbot_contracts import (
    ApprovalMode,
    ApprovalProfile,
    EventKind,
    ModelSource,
    RunDimensions,
    RunIdentity,
    RunSpec,
    RunStatus,
    ToolCall,
    Trigger,
    Usage,
)
from invstbot_harness import (
    CapacityExceeded,
    CapacityGovernor,
    ChildRequest,
    ChildRunRefused,
    Harness,
    LightChatStrategy,
    LLMError,
    LLMResponse,
    ModelPreferences,
    ProviderResolver,
    ScriptedAdapter,
    StrategyRegistry,
)
from invstbot_harness.adapters.openai_compat import OpenAICompatibleAdapter
from invstbot_toolbus import MemoryAuditSink, ToolBus, ToolRegistry, object_schema


def make_bus():
    registry = ToolRegistry()

    @registry.tool("quote", "Quote", object_schema({"symbol": {"type": "string"}}, ["symbol"]))
    async def quote(args, ctx):
        return {"symbol": args["symbol"], "price": 10.5, "user": ctx.identity.user_id}

    @registry.tool("watch_add", "Add to watchlist", object_schema({"symbol": {"type": "string"}}, ["symbol"]), access="write")
    async def watch_add(args, ctx):
        ctx.services["store"].append(args["symbol"])
        return "added"

    @registry.tool("hang", "Hangs")
    async def hang(args, ctx):
        await asyncio.sleep(30)

    return ToolBus(registry, audit=MemoryAuditSink())


def make_harness(adapter, **kwargs):
    strategies = StrategyRegistry()
    strategies.register(LightChatStrategy("sys"), default_for=["bot_chat", "routine"])
    seen_refs = []

    def adapters(ref, spec):
        seen_refs.append(ref)
        return adapter

    harness = Harness(
        strategies=strategies,
        bus=kwargs.pop("bus", None) or make_bus(),
        adapters=adapters,
        resolver=ProviderResolver("platform/base"),
        **kwargs,
    )
    harness.seen_refs = seen_refs
    return harness


def spec(surface="bot_chat", prompt="hi", **kwargs):
    dims = kwargs.pop("dimensions", RunDimensions(tool_policy_id="assistant"))
    return RunSpec(identity=RunIdentity.new(surface=surface, user_id=9), prompt=prompt, dimensions=dims, **kwargs)


def call(name, **args):
    return LLMResponse(tool_calls=(ToolCall(id=f"c-{name}", name=name, arguments=args),), usage=Usage(5, 1, 6))


def kinds(events):
    return [e.kind for e in events]


def test_tool_loop_completes_with_ordered_events():
    adapter = ScriptedAdapter([call("quote", symbol="AAA"), LLMResponse(content="AAA is 10.5", usage=Usage(7, 3, 10))])
    harness = make_harness(adapter)
    sink = []
    result = asyncio.run(harness.run(spec(), sinks=[sink.append]))
    assert result.status is RunStatus.COMPLETED
    assert result.answer == "AAA is 10.5"
    assert result.usage == Usage(12, 4, 16)
    assert result.tool_calls == ("quote",)
    assert result.model_ref == "platform/base"
    assert [e.seq for e in sink] == list(range(1, len(sink) + 1))
    assert kinds(sink)[0] is EventKind.RUN_STARTED and kinds(sink)[-1] is EventKind.RUN_FINISHED
    assert EventKind.TOOL_COMPLETED in kinds(sink)
    statuses = [e.data["to"] for e in sink if e.kind is EventKind.STATUS_CHANGED]
    assert statuses == ["running", "finalizing", "completed"]
    tool_msg = adapter.calls[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and json.loads(tool_msg["content"])["user"] == "9"
    assert all(e.run_id == result.run_id and e.trace_id == result.trace_id for e in sink)


def test_model_resolution_order():
    resolver = ProviderResolver("platform/base")
    assert resolver.resolve().source is ModelSource.PLATFORM
    prefs = ModelPreferences(bot="b/m1", account="a/m2")
    assert str(resolver.resolve(None, ModelPreferences(account="a/m2"))) == "a/m2"
    assert resolver.resolve(None, prefs).source is ModelSource.BOT
    assert resolver.resolve("x/m3", prefs).source is ModelSource.EXPLICIT


def test_max_steps_yields_partial():
    adapter = ScriptedAdapter([call("quote", symbol="A"), call("quote", symbol="B"), LLMResponse(content="best effort")])
    result = asyncio.run(make_harness(adapter).run(spec(max_steps=2)))
    assert result.status is RunStatus.PARTIAL and result.answer == "best effort"
    assert adapter.calls[-1]["tools"] == []


def test_empty_answer_and_llm_error_fail():
    assert asyncio.run(make_harness(ScriptedAdapter([LLMResponse()])).run(spec())).status is RunStatus.FAILED

    async def broken(messages, tools):
        raise LLMError("upstream 500 with key sk-abcdefghijklmnopqrstuvwx")

    result = asyncio.run(make_harness(ScriptedAdapter(broken)).run(spec()))
    assert result.status is RunStatus.FAILED and "sk-abc" not in result.error


def test_unknown_policy_or_bad_model_ref_fail_cleanly():
    result = asyncio.run(make_harness(ScriptedAdapter([])).run(spec(dimensions=RunDimensions(tool_policy_id="nope"))))
    assert result.status is RunStatus.FAILED and "nope" in result.error
    result = asyncio.run(make_harness(ScriptedAdapter([])).run(spec(model_ref="noslash")))
    assert result.status is RunStatus.FAILED


def test_approval_flow_waits_for_user():
    store = []
    adapter = ScriptedAdapter([call("watch_add", symbol="AAA"), LLMResponse(content="done")])
    harness = make_harness(adapter)

    async def scenario():
        events = []
        handle = harness.start(spec(), sinks=[events.append], services={"store": store})
        for _ in range(100):
            await asyncio.sleep(0.01)
            if handle.pending_approvals:
                break
        assert handle.status is RunStatus.WAITING_USER
        requested = next(e for e in events if e.kind is EventKind.APPROVAL_REQUESTED)
        assert requested.data["tool"] == "watch_add"
        assert harness.resolve_approval(handle.identity.run_id, requested.data["approval_id"], True)
        return await handle.wait(), events

    result, events = asyncio.run(scenario())
    assert result.status is RunStatus.COMPLETED and store == ["AAA"]
    resolved = next(e for e in events if e.kind is EventKind.APPROVAL_RESOLVED)
    assert resolved.data["approved"] is True


def test_approval_denied_and_expired():
    adapter = ScriptedAdapter([call("watch_add", symbol="AAA"), LLMResponse(content="ok, skipped")])
    harness = make_harness(adapter, approval_timeout_sec=0.05)
    events = []
    result = asyncio.run(harness.run(spec(), sinks=[events.append], services={"store": []}))
    assert result.status is RunStatus.COMPLETED
    resolved = next(e for e in events if e.kind is EventKind.APPROVAL_RESOLVED)
    assert resolved.data["outcome"] == "expired"
    tool_done = next(e for e in events if e.kind is EventKind.TOOL_COMPLETED)
    assert tool_done.data["error_code"] == "approval_denied"


def test_waiting_for_approval_does_not_burn_wall_clock():
    adapter = ScriptedAdapter([call("watch_add", symbol="AAA"), LLMResponse(content="done")])
    harness = make_harness(adapter)

    async def scenario():
        handle = harness.start(spec(timeout_sec=0.2), services={"store": []})
        await asyncio.sleep(0.5)
        assert handle.status is RunStatus.WAITING_USER
        approval_id = next(iter(handle.pending_approvals))
        harness.resolve_approval(handle.identity.run_id, approval_id, True)
        return await handle.wait()

    assert asyncio.run(scenario()).status is RunStatus.COMPLETED


def test_routine_never_waits_and_webhook_cannot_write():
    store = []
    adapter = ScriptedAdapter([call("watch_add", symbol="AAA"), LLMResponse(content="could not add")])
    never = RunDimensions(tool_policy_id="assistant", approval_profile=ApprovalProfile(mode=ApprovalMode.NEVER))
    events = []
    result = asyncio.run(
        make_harness(adapter).run(
            spec(surface="bot_chat", dimensions=never, trigger=Trigger.WEBHOOK),
            sinks=[events.append],
            services={"store": store},
        )
    )
    assert result.status is RunStatus.COMPLETED and store == []
    assert next(e for e in events if e.kind is EventKind.TOOL_COMPLETED).data["ok"] is False

    adapter = ScriptedAdapter([call("watch_add", symbol="AAA"), LLMResponse(content="needs approval")])
    events = []
    asyncio.run(make_harness(adapter).run(spec(surface="routine"), sinks=[events.append], services={"store": store}))
    assert EventKind.APPROVAL_REQUESTED not in kinds(events)
    assert next(e for e in events if e.kind is EventKind.TOOL_COMPLETED).data["error_code"] == "approval_required"


def test_cancel_propagates_into_running_tool():
    adapter = ScriptedAdapter([call("hang"), LLMResponse(content="never")])
    harness = make_harness(adapter)

    async def scenario():
        handle = harness.start(spec())
        await asyncio.sleep(0.05)
        assert harness.cancel(handle.identity.run_id, "user stop")
        return await asyncio.wait_for(handle.wait(), 2)

    result = asyncio.run(scenario())
    assert result.status is RunStatus.CANCELLED and result.error == "user stop"


def test_wall_timeout():
    async def slow(messages, tools):
        await asyncio.sleep(5)

    result = asyncio.run(make_harness(ScriptedAdapter(slow)).run(spec(timeout_sec=0.1)))
    assert result.status is RunStatus.TIMEOUT


def test_capacity_pools_are_isolated():
    governor = CapacityGovernor({"routine:*": 1}, default_limit=4, acquire_timeout_sec=0.05)

    async def scenario():
        async with governor.slot("routine", "run", "p"):
            with pytest.raises(CapacityExceeded):
                async with governor.slot("routine", "run", "p"):
                    pass
            async with governor.slot("bot_chat", "run", "p"):
                return governor.stats()

    stats = asyncio.run(scenario())
    assert stats["routine:run:p"] == {"in_use": 1, "limit": 1}


def test_child_runs_inherit_and_respect_limits():
    class Delegate:
        name = "delegate"

        async def run(self, runtime):
            child = await runtime.run_child(ChildRequest(prompt="check AAA", label="quant"))
            with pytest.raises(ChildRunRefused):
                await runtime.run_child(ChildRequest(prompt="x", tool_policy_id="assistant_plus"))
            from invstbot_harness.loop import LoopOutcome

            return LoopOutcome(answer=f"child said: {child.answer}", finish_reason="stop", usage=child.usage)

    adapter = ScriptedAdapter([call("watch_add", symbol="AAA"), LLMResponse(content="cannot write")])
    harness = make_harness(adapter)
    from invstbot_contracts import ToolPolicy

    harness.tool_policies["assistant_plus"] = ToolPolicy(id="assistant_plus", access=("read", "write", "interaction"), allow_external=True)
    harness.strategies.register(Delegate())
    store, events = [], []
    result = asyncio.run(harness.run(spec(strategy="delegate"), sinks=[events.append], services={"store": store}))
    assert result.status is RunStatus.COMPLETED, result.error
    assert result.answer == "child said: cannot write"
    assert store == []
    started = next(e for e in events if e.kind is EventKind.CHILD_STARTED)
    child = harness.get(started.data["child_run_id"])
    assert child.identity.parent_run_id == result.run_id
    assert child.identity.trace_id == result.trace_id
    assert child.spec.dimensions.orchestration_role.value == "child"


def test_openai_compatible_adapter_parses_tool_calls():
    captured = {}

    def handler(request):
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "tool_calls", "message": {"content": "", "tool_calls": [
                {"id": "t1", "type": "function", "function": {"name": "quote", "arguments": "{\"symbol\":\"AAA\"}"}},
                {"id": "t2", "type": "function", "function": {"name": "quote", "arguments": "not json"}},
            ]}}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        })

    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        adapter = OpenAICompatibleAdapter(base_url="https://llm.example/v1/", api_key="sk-test-key-123456", client=client)
        return await adapter.complete([{"role": "user", "content": "hi"}], model="m", tools=[{"type": "function"}])

    response = asyncio.run(scenario())
    assert captured["auth"] == "Bearer sk-test-key-123456"
    assert captured["body"]["model"] == "m" and captured["body"]["tool_choice"] == "auto"
    assert response.tool_calls[0].arguments == {"symbol": "AAA"}
    assert "invalid_json" in response.tool_calls[1].arguments
    assert response.usage.total_tokens == 5


def test_openai_adapter_errors_hide_the_key():
    def handler(request):
        return httpx.Response(401, text="bad key sk-test-key-123456")

    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        adapter = OpenAICompatibleAdapter(base_url="https://llm.example/v1", api_key="sk-test-key-123456", client=client)
        await adapter.complete([], model="m", tools=[])

    with pytest.raises(LLMError) as err:
        asyncio.run(scenario())
    assert err.value.status == 401 and "sk-test-key" not in str(err.value)
