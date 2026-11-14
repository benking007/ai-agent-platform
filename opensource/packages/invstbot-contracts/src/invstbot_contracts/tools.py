"""Tool descriptors, calls and results exchanged between runtime and tool bus."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ._serde import Serializable


class ToolAccess(str, Enum):
    READ = "read"
    WRITE = "write"
    INTERACTION = "interaction"


@dataclass(frozen=True)
class ToolDescriptor(Serializable):
    """Model-visible tool contract plus the capability metadata policy needs."""

    name: str
    description: str
    parameters: dict[str, Any] = field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    access: ToolAccess = ToolAccess.READ
    external: bool = False
    credential_scope: str | None = None
    timeout_sec: float | None = None

    def openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass(frozen=True)
class ToolCall(Serializable):
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


class ToolErrorCode(str, Enum):
    UNKNOWN_TOOL = "unknown_tool"
    POLICY_DENIED = "policy_denied"
    APPROVAL_DENIED = "approval_denied"
    APPROVAL_REQUIRED = "approval_required"
    INVALID_ARGUMENTS = "invalid_arguments"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    HANDLER_ERROR = "handler_error"


@dataclass(frozen=True)
class ToolResult(Serializable):
    call_id: str
    name: str
    ok: bool
    content: str
    error_code: ToolErrorCode | None = None
    truncated: bool = False
    duration_ms: int = 0
