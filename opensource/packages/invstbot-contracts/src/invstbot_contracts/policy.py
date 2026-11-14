"""Approval profiles, tool policies and per-surface policy defaults."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from ._serde import Serializable


class ApprovalMode(str, Enum):
    """Account/bot level approval stance.

    ``never``: never ask (blocked tools are still denied).
    ``auto``: read tools run, write tools ask.
    ``ask``: every non-interaction tool asks.
    """

    NEVER = "never"
    AUTO = "auto"
    ASK = "ask"


_STRICTNESS = {ApprovalMode.NEVER: 0, ApprovalMode.AUTO: 1, ApprovalMode.ASK: 2}


class ApprovalDecision(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class ApprovalProfile(Serializable):
    mode: ApprovalMode = ApprovalMode.AUTO
    allow: tuple[str, ...] = ()
    block: tuple[str, ...] = ()

    def inherit(self, parent: ApprovalProfile) -> ApprovalProfile:
        """Child profile under ``parent``: never looser than the parent."""

        mode = max(self.mode, parent.mode, key=_STRICTNESS.__getitem__)
        allow = tuple(name for name in self.allow if name in parent.allow)
        block = tuple(dict.fromkeys(parent.block + self.block))
        return ApprovalProfile(mode=mode, allow=allow, block=block)


class SubagentPolicy(str, Enum):
    ALLOWED = "allowed"
    LIMITED = "limited"
    NONE = "none"


@dataclass(frozen=True)
class TimeoutProfile(Serializable):
    wall_sec: float
    step_sec: float
    tool_sec: float


@dataclass(frozen=True)
class SurfacePolicy(Serializable):
    surface: str
    interactive: bool
    default_approval: ApprovalMode
    timeouts: TimeoutProfile
    subagents: SubagentPolicy
    max_children: int = 0
    # Unattended or externally triggered runs may never run write tools
    # unless the deployment explicitly opts in.
    allow_external_write: bool = False


DEFAULT_SURFACE_POLICIES: dict[str, SurfacePolicy] = {
    "bot_chat": SurfacePolicy(
        surface="bot_chat",
        interactive=True,
        default_approval=ApprovalMode.AUTO,
        timeouts=TimeoutProfile(wall_sec=180, step_sec=60, tool_sec=20),
        subagents=SubagentPolicy.ALLOWED,
        max_children=4,
    ),
    "routine": SurfacePolicy(
        surface="routine",
        interactive=False,
        default_approval=ApprovalMode.AUTO,
        timeouts=TimeoutProfile(wall_sec=600, step_sec=90, tool_sec=30),
        subagents=SubagentPolicy.LIMITED,
        max_children=2,
    ),
    "microapp_build": SurfacePolicy(
        surface="microapp_build",
        interactive=True,
        default_approval=ApprovalMode.AUTO,
        timeouts=TimeoutProfile(wall_sec=900, step_sec=120, tool_sec=60),
        subagents=SubagentPolicy.LIMITED,
        max_children=2,
    ),
    "expert": SurfacePolicy(
        surface="expert",
        interactive=False,
        default_approval=ApprovalMode.AUTO,
        timeouts=TimeoutProfile(wall_sec=120, step_sec=60, tool_sec=20),
        subagents=SubagentPolicy.NONE,
        max_children=0,
    ),
}


@dataclass(frozen=True)
class ToolPolicy(Serializable):
    """Which tools a run may see. ``tools=None`` means every registered tool."""

    id: str
    tools: tuple[str, ...] | None = None
    access: tuple[str, ...] = ("read", "interaction")
    allow_external: bool = False


DEFAULT_TOOL_POLICIES: dict[str, ToolPolicy] = {
    "readonly_market": ToolPolicy(id="readonly_market", access=("read", "interaction")),
    "assistant": ToolPolicy(id="assistant", access=("read", "write", "interaction")),
    "routine_safe": ToolPolicy(id="routine_safe", access=("read",)),
    "no_tools": ToolPolicy(id="no_tools", tools=()),
}


@dataclass(frozen=True)
class PolicySnapshot(Serializable):
    """Policies frozen at run start; connector changes invalidate the snapshot."""

    surface: SurfacePolicy
    tools: ToolPolicy
    approval: ApprovalProfile = field(default_factory=ApprovalProfile)
