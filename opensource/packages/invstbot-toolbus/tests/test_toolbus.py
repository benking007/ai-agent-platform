import asyncio
import json

from invstbot_contracts import (
    DEFAULT_SURFACE_POLICIES,
    ApprovalDecision,
    ApprovalMode,
    ApprovalProfile,
    PolicySnapshot,
    RunIdentity,
    ToolAccess,
    ToolCall,
    ToolDescriptor,
    ToolErrorCode,
    ToolPolicy,
    Trigger,
)
from invstbot_toolbus import (
    REDACTED,
    MemoryAuditSink,
    Redactor,
    ToolBus,
    ToolContext,
    ToolRegistry,
    decide_approval,
    object_schema,
    validate,
)

ALL_ACCESS = ToolPolicy(id="all", access=("read", "write", "interaction"))


def make_registry():
    registry = ToolRegistry()

    @registry.tool(
        "quote",
        "Get a quote",
        object_schema({"symbol": {"type": "string", "maxLength": 12}}, ["symbol"]),
    )
    async def quote(args, ctx):
        return {"symbol": args["symbol"], "user": ctx.identity.user_id, "keys": sorted(args)}

    @registry.tool("save", "Persist something", object_schema({"v": {"type": "integer"}}), access="write")
    async def save(args, ctx):
        return "saved"

    @registry.tool("slow", "Sleeps", timeout_sec=0.05)
    async def slow(args, ctx):
        await asyncio.sleep(5)

    @registry.tool("boom", "Raises")
    async def boom(args, ctx):
        raise RuntimeError("kaput sk-abcdefghijklmnopqrstu")

    @registry.tool("leak", "Returns a secret")
    async def leak(args, ctx):
        return "token: Bearer abcdefghijklmnopqrstuvwxyz password=hunter2hunter2 big " + "x" * 50

    @registry.tool("web", "External fetch", external=True)
    async def web(args, ctx):
        return "ok"

    return registry


def ctx(surface="bot_chat", tools=ALL_ACCESS, approval=None, trigger=Trigger.USER, user_id=42):
    return ToolContext(
        identity=RunIdentity.new(surface=surface, user_id=user_id),
        policy=PolicySnapshot(
            surface=DEFAULT_SURFACE_POLICIES[surface],
            tools=tools,
            approval=approval or ApprovalProfile(),
        ),
        trigger=trigger,
    )


def invoke(bus, call, context, gate=None):
    return asyncio.run(bus.invoke(call, context, approval_gate=gate))


def test_happy_path_strips_private_args_and_audits():
    audit = MemoryAuditSink()
    bus = ToolBus(make_registry(), audit=audit)
    result = invoke(
        bus, ToolCall(id="1", name="quote", arguments={"symbol": "AAA", "_user_id": 1}), ctx()
    )
    assert result.ok, result.content
    payload = json.loads(result.content)
    assert payload == {"symbol": "AAA", "user": "42", "keys": ["symbol"]}
    record = audit.records[-1]
    assert (record.tool, record.ok, record.decision) == ("quote", True, "allow")
    assert record.argument_names == ("_user_id", "symbol")
    assert "AAA" not in repr(record)


def test_unknown_tool_and_invalid_args():
    bus = ToolBus(make_registry())
    assert invoke(bus, ToolCall(id="1", name="nope"), ctx()).error_code is ToolErrorCode.UNKNOWN_TOOL
    bad = invoke(bus, ToolCall(id="1", name="quote", arguments={"symbol": 5, "x": 1}), ctx())
    assert bad.error_code is ToolErrorCode.INVALID_ARGUMENTS
    assert "expected string" in bad.content and "unexpected property" in bad.content


def test_policy_hides_tools():
    registry = make_registry()
    readonly = ToolPolicy(id="ro", access=("read",))
    names = {d.name for d in registry.descriptors(readonly)}
    assert "save" not in names and "web" not in names and "quote" in names
    bus = ToolBus(registry)
    denied = invoke(bus, ToolCall(id="1", name="save", arguments={"v": 1}), ctx(tools=readonly))
    assert denied.error_code is ToolErrorCode.POLICY_DENIED
    only_quote = ToolPolicy(id="q", tools=("quo*",), access=("read",))
    assert [d.name for d in registry.descriptors(only_quote)] == ["quote"]


def test_write_tool_asks_and_respects_gate():
    bus = ToolBus(make_registry())
    seen = []

    async def approve(call, descriptor, context):
        seen.append(call.name)
        return True

    async def reject(call, descriptor, context):
        return False

    call = ToolCall(id="1", name="save", arguments={"v": 1})
    assert invoke(bus, call, ctx(), approve).ok and seen == ["save"]
    assert invoke(bus, call, ctx(), reject).error_code is ToolErrorCode.APPROVAL_DENIED
    assert invoke(bus, call, ctx()).error_code is ToolErrorCode.APPROVAL_DENIED


def test_unattended_surface_refuses_instead_of_asking():
    bus = ToolBus(make_registry())
    result = invoke(bus, ToolCall(id="1", name="save", arguments={"v": 1}), ctx(surface="routine"))
    assert result.error_code is ToolErrorCode.APPROVAL_REQUIRED
    assert invoke(bus, ToolCall(id="2", name="quote", arguments={"symbol": "A"}), ctx(surface="routine")).ok


def test_decide_approval_matrix():
    chat = DEFAULT_SURFACE_POLICIES["bot_chat"]
    routine = DEFAULT_SURFACE_POLICIES["routine"]
    read = ToolDescriptor(name="r", description="")
    write = ToolDescriptor(name="w", description="", access=ToolAccess.WRITE)
    ask_user = ToolDescriptor(name="ask", description="", access=ToolAccess.INTERACTION)
    never = ApprovalProfile(mode=ApprovalMode.NEVER)
    auto = ApprovalProfile(mode=ApprovalMode.AUTO)
    ask = ApprovalProfile(mode=ApprovalMode.ASK)
    assert decide_approval(read, auto, chat) is ApprovalDecision.ALLOW
    assert decide_approval(write, auto, chat) is ApprovalDecision.ASK
    assert decide_approval(read, ask, chat) is ApprovalDecision.ASK
    assert decide_approval(write, never, chat) is ApprovalDecision.ALLOW
    assert decide_approval(write, ApprovalProfile(mode=ApprovalMode.NEVER, block=("w",)), chat) is ApprovalDecision.DENY
    assert decide_approval(write, ApprovalProfile(allow=("w",)), chat) is ApprovalDecision.ALLOW
    # External triggers never run writes, even with "never ask" or an allow list.
    assert decide_approval(write, never, chat, Trigger.WEBHOOK) is ApprovalDecision.DENY
    assert decide_approval(write, ApprovalProfile(allow=("w",)), chat, Trigger.WEBHOOK) is ApprovalDecision.DENY
    assert decide_approval(read, auto, routine, Trigger.WEBHOOK) is ApprovalDecision.ALLOW
    assert decide_approval(ask_user, auto, chat) is ApprovalDecision.ALLOW
    assert decide_approval(ask_user, auto, routine) is ApprovalDecision.DENY


def test_timeout_handler_error_redaction_and_truncation():
    bus = ToolBus(make_registry(), max_result_chars=60)
    assert invoke(bus, ToolCall(id="1", name="slow"), ctx()).error_code is ToolErrorCode.TIMEOUT
    boom = invoke(bus, ToolCall(id="2", name="boom"), ctx())
    assert boom.error_code is ToolErrorCode.HANDLER_ERROR
    assert "sk-abc" not in boom.content and REDACTED in boom.content
    leak = invoke(bus, ToolCall(id="3", name="leak"), ctx())
    assert "abcdefghijklmnop" not in leak.content and "hunter2" not in leak.content
    assert leak.truncated and leak.content.endswith("…[truncated]")


def test_cancellation_stops_running_handler():
    registry = ToolRegistry()

    @registry.tool("wait", "waits")
    async def wait(args, ctx):
        await asyncio.sleep(5)

    class Token:
        def __init__(self):
            self.event = asyncio.Event()

        @property
        def cancelled(self):
            return self.event.is_set()

        async def wait(self):
            await self.event.wait()

    async def scenario():
        token = Token()
        context = ctx()
        context.cancel = token
        bus = ToolBus(registry)
        task = asyncio.create_task(bus.invoke(ToolCall(id="1", name="wait"), context))
        await asyncio.sleep(0.01)
        token.event.set()
        return await task

    assert asyncio.run(scenario()).error_code is ToolErrorCode.CANCELLED


def test_redactor_literals_and_patterns():
    redact = Redactor(["my-custom-secret-value"])
    text = redact("a my-custom-secret-value b api_key=abcdef123456 eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl")
    assert "my-custom" not in text and "abcdef123456" not in text and "eyJhbGci" not in text
    assert redact("plain text 600519") == "plain text 600519"


def test_validator_subset():
    schema = object_schema(
        {"n": {"type": "integer", "minimum": 1, "maximum": 5}, "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 2}},
        ["n"],
    )
    assert validate({"n": 3, "tags": ["a"]}, schema) == []
    assert validate({"n": True}, schema)
    assert validate({"n": 9}, schema)
    assert validate({"n": 1, "tags": ["a", "b", "c"]}, schema)
    assert validate({}, schema) == ["$.n: required"]
