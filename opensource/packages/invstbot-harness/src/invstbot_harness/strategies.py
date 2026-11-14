"""Strategies decide *how* a run works; the harness owns lifecycle around them."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from invstbot_contracts import ModelRef, RunSpec, Surface
from invstbot_toolbus import ApprovalGate, ToolBus, ToolContext

from .adapters.base import LLMAdapter
from .cancel import CancelToken
from .events import EventEmitter
from .loop import LoopOutcome, run_tool_loop

if TYPE_CHECKING:
    from .harness import ChildRequest, Harness
    from invstbot_contracts import RunResult


@dataclass
class StrategyRuntime:
    """Everything a strategy may use. Strategies never touch lifecycle state."""

    spec: RunSpec
    model: ModelRef
    adapter: LLMAdapter
    bus: ToolBus
    tool_ctx: ToolContext
    emitter: EventEmitter
    cancel: CancelToken
    approval_gate: ApprovalGate | None
    harness: Harness

    def base_messages(self, system_prompt: str) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        messages.extend(
            {"role": message.role, "content": message.content}
            for message in self.spec.history
            if message.role in {"user", "assistant"}
        )
        messages.append({"role": "user", "content": self.spec.prompt})
        return messages

    async def loop(self, messages: list[dict[str, Any]], *, max_steps: int | None = None) -> LoopOutcome:
        return await run_tool_loop(
            adapter=self.adapter,
            model=self.model.model,
            messages=messages,
            bus=self.bus,
            tool_ctx=self.tool_ctx,
            emitter=self.emitter,
            cancel=self.cancel,
            max_steps=max_steps or self.spec.max_steps,
            step_timeout_sec=self.tool_ctx.policy.surface.timeouts.step_sec,
            approval_gate=self.approval_gate,
        )

    async def run_child(self, request: ChildRequest) -> RunResult:
        return await self.harness.run_child(self, request)


class Strategy(Protocol):
    name: str

    async def run(self, runtime: StrategyRuntime) -> LoopOutcome: ...


class LightChatStrategy:
    """System prompt + history + one tool loop. The default for chat surfaces."""

    name = "light_chat"

    def __init__(self, system_prompt: str = "You are a helpful assistant.") -> None:
        self.system_prompt = system_prompt

    async def run(self, runtime: StrategyRuntime) -> LoopOutcome:
        return await runtime.loop(runtime.base_messages(self.system_prompt))


class UnknownStrategy(LookupError):
    pass


class StrategyRegistry:
    def __init__(self) -> None:
        self._strategies: dict[str, Strategy] = {}
        self._defaults: dict[Surface, str] = {}

    def register(self, strategy: Strategy, *, default_for: Iterable[Surface | str] = ()) -> None:
        self._strategies[strategy.name] = strategy
        for surface in default_for:
            self._defaults[Surface(surface)] = strategy.name

    def select(self, spec: RunSpec) -> Strategy:
        name = spec.strategy or self._defaults.get(spec.identity.surface)
        if not name or name not in self._strategies:
            raise UnknownStrategy(
                f"no strategy {name!r} for surface {spec.identity.surface.value}"
            )
        return self._strategies[name]

    def names(self) -> list[str]:
        return sorted(self._strategies)
