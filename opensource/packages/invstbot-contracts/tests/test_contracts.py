from pathlib import Path

import pytest

from invstbot_contracts import (
    ALLOWED_TRANSITIONS,
    DEFAULT_SURFACE_POLICIES,
    TERMINAL_STATUSES,
    ApprovalMode,
    ApprovalProfile,
    ChatMessage,
    EventKind,
    ModelRef,
    ModelSource,
    PolicySnapshot,
    ProviderKind,
    ProviderPublic,
    RunDimensions,
    RunEvent,
    RunIdentity,
    RunResult,
    RunSpec,
    RunStatus,
    Surface,
    ToolAccess,
    ToolDescriptor,
    ToolPolicy,
    ToolResult,
    Usage,
    can_transition,
    key_hint,
)
from invstbot_contracts.schema import ROOT_TYPES, json_schema, render_all

SCHEMA_DIR = Path(__file__).resolve().parents[1] / "schemas"


def test_run_spec_round_trips_through_dict():
    spec = RunSpec(
        identity=RunIdentity.new(surface="bot_chat", user_id=7, bot_id="b1"),
        prompt="hello",
        dimensions=RunDimensions(approval_profile=ApprovalProfile(mode=ApprovalMode.ASK, block=("x",))),
        history=(ChatMessage("user", "earlier"),),
        metadata={"locale": "zh-CN"},
    )
    payload = spec.to_dict()
    assert payload["identity"]["surface"] == "bot_chat"
    assert payload["identity"]["user_id"] == "7"
    assert payload["dimensions"]["approval_profile"]["mode"] == "ask"
    assert RunSpec.from_dict(payload) == spec


def test_other_types_round_trip():
    samples = [
        RunResult(run_id="r", trace_id="t", status=RunStatus.PARTIAL, usage=Usage(1, 2, 3), tool_calls=("a",)),
        RunEvent(kind=EventKind.TOOL_STARTED, run_id="r", trace_id="t", seq=1, data={"name": "q"}),
        ToolDescriptor(name="q", description="d", access=ToolAccess.WRITE, timeout_sec=3.0),
        ToolResult(call_id="c", name="q", ok=True, content="{}"),
        PolicySnapshot(surface=DEFAULT_SURFACE_POLICIES["routine"], tools=ToolPolicy(id="p", tools=("a*",))),
        ProviderPublic(id="p", name="n", kind=ProviderKind.OPENAI_COMPATIBLE, models=("m",)),
    ]
    for sample in samples:
        assert type(sample).from_dict(sample.to_dict()) == sample


def test_run_spec_validation():
    identity = RunIdentity.new(surface=Surface.ROUTINE)
    with pytest.raises(ValueError):
        RunSpec(identity=identity, prompt="x", max_steps=0)
    with pytest.raises(ValueError):
        RunSpec(identity=identity, prompt="x", timeout_sec=0)
    with pytest.raises(ValueError):
        RunIdentity.new(surface="not-a-surface")


def test_lifecycle_transitions():
    assert can_transition(RunStatus.QUEUED, RunStatus.RUNNING)
    assert can_transition(RunStatus.RUNNING, RunStatus.WAITING_USER)
    assert can_transition(RunStatus.WAITING_USER, RunStatus.RUNNING)
    assert can_transition(RunStatus.FINALIZING, RunStatus.COMPLETED)
    assert not can_transition(RunStatus.QUEUED, RunStatus.COMPLETED)
    assert not can_transition(RunStatus.RUNNING, RunStatus.COMPLETED)
    for status in TERMINAL_STATUSES:
        assert status.terminal
        assert ALLOWED_TRANSITIONS[status] == frozenset()
    for status in set(RunStatus) - TERMINAL_STATUSES:
        assert can_transition(status, RunStatus.CANCELLED)


def test_child_identity_keeps_trace_and_owner():
    parent = RunIdentity.new(surface="bot_chat", user_id=1, session_id="s")
    child = parent.child()
    assert child.parent_run_id == parent.run_id
    assert child.trace_id == parent.trace_id
    assert child.user_id == "1" and child.session_id == "s"
    assert child.surface is Surface.EXPERT


def test_approval_profile_inherit_never_loosens():
    parent = ApprovalProfile(mode=ApprovalMode.ASK, allow=("a",), block=("b",))
    child = ApprovalProfile(mode=ApprovalMode.NEVER, allow=("a", "c"), block=("d",))
    merged = child.inherit(parent)
    assert merged.mode is ApprovalMode.ASK
    assert merged.allow == ("a",)
    assert set(merged.block) == {"b", "d"}


def test_surface_policies_cover_every_surface():
    assert set(DEFAULT_SURFACE_POLICIES) == {surface.value for surface in Surface}
    assert DEFAULT_SURFACE_POLICIES["bot_chat"].interactive
    assert not DEFAULT_SURFACE_POLICIES["routine"].interactive
    assert DEFAULT_SURFACE_POLICIES["expert"].max_children == 0


def test_model_ref_parse_and_key_hint():
    ref = ModelRef.parse("openai/gpt-x", source=ModelSource.BOT)
    assert (ref.provider_id, ref.model, str(ref)) == ("openai", "gpt-x", "openai/gpt-x")
    assert ModelRef.parse("p/org/model").model == "org/model"
    with pytest.raises(ValueError):
        ModelRef.parse("no-slash")
    assert key_hint("short") is None
    assert key_hint("sk-abcdefghijklmnop") == "…mnop"


def test_committed_schemas_match_generated():
    rendered = render_all()
    assert sorted(rendered) == sorted(p.name for p in SCHEMA_DIR.glob("*.json"))
    for name, text in rendered.items():
        assert (SCHEMA_DIR / name).read_text(encoding="utf-8") == text, (
            f"{name} is stale; run python -m invstbot_contracts.schema schemas"
        )


def test_schemas_declare_required_fields_and_enums():
    schema = json_schema(RunSpec)
    assert schema["required"] == ["identity", "prompt"]
    assert schema["$defs"]["Surface"]["enum"] == [s.value for s in Surface]
    assert len(ROOT_TYPES) == len(render_all())
