"""Tool visibility and approval decisions. Pure functions over contract types."""
from __future__ import annotations

from fnmatch import fnmatchcase

from invstbot_contracts import (
    ApprovalDecision,
    ApprovalMode,
    ApprovalProfile,
    SurfacePolicy,
    ToolAccess,
    ToolDescriptor,
    ToolPolicy,
    Trigger,
)


def _matches(name: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in patterns)


def tool_visible(tool: ToolDescriptor, policy: ToolPolicy) -> bool:
    """Whether the model may see (and therefore call) ``tool`` at all."""

    if policy.tools is not None and not _matches(tool.name, policy.tools):
        return False
    if tool.access.value not in policy.access:
        return False
    if tool.external and not policy.allow_external:
        return False
    return True


def decide_approval(
    tool: ToolDescriptor,
    profile: ApprovalProfile,
    surface: SurfacePolicy,
    trigger: Trigger = Trigger.USER,
) -> ApprovalDecision:
    """Block list first, then trigger and surface limits, then the mode."""

    if _matches(tool.name, profile.block):
        return ApprovalDecision.DENY
    if tool.access is ToolAccess.INTERACTION:
        return (
            ApprovalDecision.ALLOW if surface.interactive else ApprovalDecision.DENY
        )
    is_write = tool.access is ToolAccess.WRITE
    if is_write and trigger.external and not surface.allow_external_write:
        return ApprovalDecision.DENY
    if _matches(tool.name, profile.allow) and not (is_write and trigger.external):
        decision = ApprovalDecision.ALLOW
    elif profile.mode is ApprovalMode.NEVER:
        decision = ApprovalDecision.ALLOW
    elif profile.mode is ApprovalMode.AUTO:
        decision = ApprovalDecision.ASK if is_write else ApprovalDecision.ALLOW
    else:
        decision = ApprovalDecision.ASK
    if decision is ApprovalDecision.ASK and not surface.interactive:
        # Nobody is there to answer; unattended runs refuse instead of hanging.
        return ApprovalDecision.DENY
    return decision
