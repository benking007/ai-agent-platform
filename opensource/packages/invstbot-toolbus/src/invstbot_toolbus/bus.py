"""Tool bus: the single path from a model tool call to a handler.

Order of checks for every call: registered → visible under the run's tool
policy → approval decision → argument schema → handler under timeout and
cancellation → JSON serialization → redaction → truncation → audit.
``invoke`` never raises; every failure becomes a ``ToolResult`` with a code.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from invstbot_contracts import (
    DEFAULT_SURFACE_POLICIES,
    DEFAULT_TOOL_POLICIES,
    ApprovalDecision,
    PolicySnapshot,
    RunIdentity,
    ToolCall,
    ToolDescriptor,
    ToolErrorCode,
    ToolResult,
    Trigger,
)

from .audit import AuditRecord, AuditSink, NullAuditSink
from .policy import decide_approval, tool_visible
from .redact import Redactor
from .registry import ToolRegistry
from .validation import validate


class CancelSignal(Protocol):
    @property
    def cancelled(self) -> bool: ...

    async def wait(self) -> None: ...


@dataclass
class ToolContext:
    """Trusted per-run context. Handlers read identity from here, never args."""

    identity: RunIdentity
    policy: PolicySnapshot
    trigger: Trigger = Trigger.USER
    cancel: CancelSignal | None = None
    services: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def default(cls, identity: RunIdentity, **kwargs: Any) -> ToolContext:
        policy = PolicySnapshot(
            surface=DEFAULT_SURFACE_POLICIES[identity.surface.value],
            tools=DEFAULT_TOOL_POLICIES["readonly_market"],
        )
        return cls(identity=identity, policy=policy, **kwargs)


ApprovalGate = Callable[[ToolCall, ToolDescriptor, ToolContext], Awaitable[bool]]


class ToolBus:
    def __init__(
        self,
        registry: ToolRegistry,
        *,
        redactor: Redactor | None = None,
        audit: AuditSink | None = None,
        max_result_chars: int = 8000,
    ) -> None:
        self.registry = registry
        self.redactor = redactor or Redactor()
        self.audit = audit or NullAuditSink()
        self.max_result_chars = max_result_chars

    def openai_tools(self, ctx: ToolContext) -> list[dict[str, Any]]:
        return self.registry.openai_tools(ctx.policy.tools)

    async def invoke(
        self,
        call: ToolCall,
        ctx: ToolContext,
        *,
        approval_gate: ApprovalGate | None = None,
    ) -> ToolResult:
        started = time.monotonic()
        tool = self.registry.get(call.name)
        if tool is None:
            return self._finish(call, ctx, None, "n/a", started, ToolErrorCode.UNKNOWN_TOOL,
                                f"unknown tool: {call.name}")
        descriptor = tool.descriptor
        if not tool_visible(descriptor, ctx.policy.tools):
            return self._finish(call, ctx, descriptor, "n/a", started,
                                ToolErrorCode.POLICY_DENIED,
                                f"tool not permitted by policy {ctx.policy.tools.id}")
        decision = decide_approval(descriptor, ctx.policy.approval, ctx.policy.surface, ctx.trigger)
        if decision is ApprovalDecision.DENY:
            code = (
                ToolErrorCode.APPROVAL_REQUIRED
                if not ctx.policy.surface.interactive
                else ToolErrorCode.POLICY_DENIED
            )
            return self._finish(call, ctx, descriptor, decision.value, started, code,
                                "tool call refused by approval policy")
        if decision is ApprovalDecision.ASK:
            approved = False
            if approval_gate is not None:
                approved = await approval_gate(call, descriptor, ctx)
            if not approved:
                return self._finish(call, ctx, descriptor, decision.value, started,
                                    ToolErrorCode.APPROVAL_DENIED,
                                    "the user did not approve this tool call")
        arguments = {
            key: value for key, value in (call.arguments or {}).items()
            if not str(key).startswith("_")
        }
        errors = validate(arguments, descriptor.parameters)
        if errors:
            return self._finish(call, ctx, descriptor, decision.value, started,
                                ToolErrorCode.INVALID_ARGUMENTS, "; ".join(errors[:8]))
        timeout = min(
            value for value in (descriptor.timeout_sec, ctx.policy.surface.timeouts.tool_sec)
            if value is not None
        )
        try:
            output = await self._run(tool.handler(arguments, ctx), ctx, timeout)
        except asyncio.TimeoutError:
            return self._finish(call, ctx, descriptor, decision.value, started,
                                ToolErrorCode.TIMEOUT, f"tool timed out after {timeout:g}s")
        except asyncio.CancelledError:
            if ctx.cancel is not None and ctx.cancel.cancelled:
                return self._finish(call, ctx, descriptor, decision.value, started,
                                    ToolErrorCode.CANCELLED, "run cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - handler errors become results
            return self._finish(call, ctx, descriptor, decision.value, started,
                                ToolErrorCode.HANDLER_ERROR,
                                f"{type(exc).__name__}: {exc}")
        return self._finish(call, ctx, descriptor, decision.value, started, None,
                            _serialize(output))

    async def _run(self, coro: Awaitable[Any], ctx: ToolContext, timeout: float) -> Any:
        task = asyncio.ensure_future(coro)
        if ctx.cancel is None:
            return await asyncio.wait_for(task, timeout=timeout)
        waiter = asyncio.ensure_future(ctx.cancel.wait())
        try:
            done, _ = await asyncio.wait(
                {task, waiter}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            waiter.cancel()
        if task in done:
            return task.result()
        task.cancel()
        if waiter in done:
            raise asyncio.CancelledError()
        raise asyncio.TimeoutError()

    def _finish(
        self,
        call: ToolCall,
        ctx: ToolContext,
        descriptor: ToolDescriptor | None,
        decision: str,
        started: float,
        error_code: ToolErrorCode | None,
        content: str,
    ) -> ToolResult:
        text = self.redactor(content)
        truncated = len(text) > self.max_result_chars
        if truncated:
            text = text[: self.max_result_chars] + "…[truncated]"
        duration_ms = int((time.monotonic() - started) * 1000)
        self.audit.record(
            AuditRecord(
                run_id=ctx.identity.run_id,
                trace_id=ctx.identity.trace_id,
                user_id=ctx.identity.user_id,
                surface=ctx.identity.surface.value,
                tool=call.name,
                access=descriptor.access.value if descriptor else "unknown",
                credential_scope=descriptor.credential_scope if descriptor else None,
                decision=decision,
                ok=error_code is None,
                error_code=error_code.value if error_code else None,
                duration_ms=duration_ms,
                argument_names=tuple(sorted(str(k) for k in (call.arguments or {}))),
            )
        )
        return ToolResult(
            call_id=call.id,
            name=call.name,
            ok=error_code is None,
            content=text,
            error_code=error_code,
            truncated=truncated,
            duration_ms=duration_ms,
        )


def _serialize(output: Any) -> str:
    if isinstance(output, str):
        return output
    try:
        return json.dumps(output, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(output)
