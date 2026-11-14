"""Runtime loop: one model turn at a time, tool calls through the tool bus."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from invstbot_contracts import EventKind, ToolCall, Usage
from invstbot_toolbus import ApprovalGate, ToolBus, ToolContext

from .adapters.base import LLMAdapter
from .cancel import CancelToken, RunCancelled
from .events import EventEmitter

T = TypeVar("T")

FINAL_NUDGE = (
    "The tool budget for this turn is used up. Answer now with the information "
    "you already have and say what is still missing."
)
_PREVIEW_CHARS = 400


class StepTimeout(asyncio.TimeoutError):
    pass


@dataclass
class LoopOutcome:
    answer: str
    finish_reason: str
    usage: Usage = field(default_factory=Usage)
    tool_calls: list[str] = field(default_factory=list)


async def await_cancellable(
    awaitable: Awaitable[T], cancel: CancelToken, timeout: float | None
) -> T:
    task = asyncio.ensure_future(awaitable)
    waiter = asyncio.ensure_future(cancel.wait())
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
        raise RunCancelled(cancel.reason or "cancelled")
    raise StepTimeout(f"model step exceeded {timeout:g}s")


def _assistant_message(content: str, calls: tuple[ToolCall, ...]) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content or None}
    if calls:
        message["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments, ensure_ascii=False),
                },
            }
            for call in calls
        ]
    return message


async def run_tool_loop(
    *,
    adapter: LLMAdapter,
    model: str,
    messages: list[dict[str, Any]],
    bus: ToolBus,
    tool_ctx: ToolContext,
    emitter: EventEmitter,
    cancel: CancelToken,
    max_steps: int,
    step_timeout_sec: float | None,
    approval_gate: ApprovalGate | None = None,
) -> LoopOutcome:
    tools = bus.openai_tools(tool_ctx)
    usage = Usage()
    called: list[str] = []
    for _step in range(max_steps):
        cancel.raise_if_cancelled()
        response = await await_cancellable(
            adapter.complete(messages, model=model, tools=tools), cancel, step_timeout_sec
        )
        usage = usage + response.usage
        if not response.tool_calls:
            emitter.emit(EventKind.ANSWER, text=response.content)
            return LoopOutcome(response.content, response.finish_reason or "stop", usage, called)
        if response.content.strip():
            emitter.emit(EventKind.THINKING, text=bus.redactor(response.content))
        messages.append(_assistant_message(response.content, response.tool_calls))
        for call in response.tool_calls:
            cancel.raise_if_cancelled()
            called.append(call.name)
            emitter.emit(
                EventKind.TOOL_STARTED,
                call_id=call.id,
                name=call.name,
                arguments=json.loads(bus.redactor(json.dumps(call.arguments, ensure_ascii=False))),
            )
            result = await bus.invoke(call, tool_ctx, approval_gate=approval_gate)
            if result.error_code is not None and result.error_code.value == "cancelled":
                cancel.raise_if_cancelled()
            emitter.emit(
                EventKind.TOOL_COMPLETED,
                call_id=call.id,
                name=call.name,
                ok=result.ok,
                error_code=result.error_code.value if result.error_code else None,
                duration_ms=result.duration_ms,
                preview=result.content[:_PREVIEW_CHARS],
            )
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result.content})
    cancel.raise_if_cancelled()
    messages.append({"role": "system", "content": FINAL_NUDGE})
    response = await await_cancellable(
        adapter.complete(messages, model=model, tools=[]), cancel, step_timeout_sec
    )
    usage = usage + response.usage
    emitter.emit(EventKind.ANSWER, text=response.content)
    return LoopOutcome(response.content, "max_steps", usage, called)
