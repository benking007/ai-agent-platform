"""InvstBot public contracts: run, event, tool, policy and provider types.

Pure standard library. Every type round-trips through ``to_dict``/``from_dict``
and has a generated JSON Schema (see :mod:`invstbot_contracts.schema`).
"""
from .events import EventKind, RunEvent
from .policy import (
    DEFAULT_SURFACE_POLICIES,
    DEFAULT_TOOL_POLICIES,
    ApprovalDecision,
    ApprovalMode,
    ApprovalProfile,
    PolicySnapshot,
    SubagentPolicy,
    SurfacePolicy,
    TimeoutProfile,
    ToolPolicy,
)
from .providers import (
    RESOLUTION_ORDER,
    ModelRef,
    ModelSource,
    ProviderKind,
    ProviderPublic,
    key_hint,
)
from .run import (
    ALLOWED_TRANSITIONS,
    CONTRACT_HEADER,
    CONTRACT_VERSION,
    TERMINAL_STATUSES,
    ChatMessage,
    OrchestrationRole,
    RunDimensions,
    RunIdentity,
    RunResult,
    RunSpec,
    RunStatus,
    Surface,
    Trigger,
    Usage,
    can_transition,
)
from .tools import ToolAccess, ToolCall, ToolDescriptor, ToolErrorCode, ToolResult

__version__ = "0.1.0"

__all__ = [
    "ALLOWED_TRANSITIONS",
    "CONTRACT_HEADER",
    "CONTRACT_VERSION",
    "DEFAULT_SURFACE_POLICIES",
    "DEFAULT_TOOL_POLICIES",
    "RESOLUTION_ORDER",
    "TERMINAL_STATUSES",
    "ApprovalDecision",
    "ApprovalMode",
    "ApprovalProfile",
    "ChatMessage",
    "EventKind",
    "ModelRef",
    "ModelSource",
    "OrchestrationRole",
    "PolicySnapshot",
    "ProviderKind",
    "ProviderPublic",
    "RunDimensions",
    "RunEvent",
    "RunIdentity",
    "RunResult",
    "RunSpec",
    "RunStatus",
    "SubagentPolicy",
    "Surface",
    "SurfacePolicy",
    "TimeoutProfile",
    "ToolAccess",
    "ToolCall",
    "ToolDescriptor",
    "ToolErrorCode",
    "ToolPolicy",
    "ToolResult",
    "Trigger",
    "Usage",
    "can_transition",
    "key_hint",
]
