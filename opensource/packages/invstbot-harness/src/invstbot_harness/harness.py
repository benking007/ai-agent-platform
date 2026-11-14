"""The harness: one lifecycle for every run, whatever strategy does the work.

    start(RunSpec) → select strategy → resolve model → capacity slot
      → strategy (runtime loop ↔ tool bus) → finalize + usage events

The harness owns identity, lifecycle, cancellation, events, approvals, model
resolution, capacity and wall-clock budgets. Strategies own everything else.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from invstbot_contracts import (
    DEFAULT_SURFACE_POLICIES,
    DEFAULT_TOOL_POLICIES,
    ApprovalProfile,
    EventKind,
    ModelRef,
    OrchestrationRole,
    PolicySnapshot,
    RunDimensions,
    RunResult,
    RunSpec,
    RunStatus,
    SubagentPolicy,
    Surface,
    SurfacePolicy,
    ToolCall,
    ToolDescriptor,
    ToolPolicy,
    Trigger,
    Usage,
)
from invstbot_toolbus import ApprovalGate, ToolBus, ToolContext

from .adapters.base import LLMAdapter, LLMError
from .cancel import CancelToken, RunCancelled
from .capacity import CapacityExceeded, CapacityGovernor
from .events import EventEmitter, EventSink
from .lifecycle import RunLifecycle
from .loop import LoopOutcome, StepTimeout, await_cancellable
from .providers import ModelPreferences, ProviderResolver, ProviderUnavailable
from .strategies import LightChatStrategy, Strategy, StrategyRegistry, StrategyRuntime, UnknownStrategy

logger = logging.getLogger(__name__)

AdapterFactory = Callable[[ModelRef, RunSpec], LLMAdapter]


class RunTimeout(asyncio.TimeoutError):
    pass


class PolicyError(ValueError):
    pass


class ChildRunRefused(RuntimeError):
    pass


@dataclass(frozen=True)
class ChildRequest:
    prompt: str
    label: str = "expert"
    persona_role: str = "expert"
    system_prompt: str = "You are a focused expert. Answer the delegated question concisely."
    tool_policy_id: str | None = None
    max_steps: int = 4


class RunHandle:
    def __init__(self, spec: RunSpec, sinks: Iterable[EventSink], cancel: CancelToken) -> None:
        self.spec = spec
        self.identity = spec.identity
        self.emitter = EventEmitter(spec.identity, sinks)
        self.lifecycle = RunLifecycle(self.emitter)
        self.cancel = cancel
        self.task: asyncio.Task[RunResult] | None = None
        self.result: RunResult | None = None
        self.model_ref: ModelRef | None = None
        self.pending_approvals: dict[str, asyncio.Future[bool]] = {}
        self.children = 0

    @property
    def status(self) -> RunStatus:
        return self.lifecycle.status

    async def wait(self) -> RunResult:
        if self.task is None:
            raise RuntimeError("run was not started")
        return await asyncio.shield(self.task)


def _narrower(child: ToolPolicy, parent: ToolPolicy) -> bool:
    if not set(child.access) <= set(parent.access):
        return False
    if child.allow_external and not parent.allow_external:
        return False
    if parent.tools is None:
        return True
    return child.tools is not None and set(child.tools) <= set(parent.tools)


class Harness:
    def __init__(
        self,
        *,
        strategies: StrategyRegistry,
        bus: ToolBus,
        adapters: AdapterFactory,
        resolver: ProviderResolver,
        governor: CapacityGovernor | None = None,
        surface_policies: Mapping[str, SurfacePolicy] | None = None,
        tool_policies: Mapping[str, ToolPolicy] | None = None,
        approval_timeout_sec: float = 300.0,
        max_retained_runs: int = 1000,
    ) -> None:
        self.strategies = strategies
        self.bus = bus
        self.adapters = adapters
        self.resolver = resolver
        self.governor = governor or CapacityGovernor()
        self.surface_policies = dict(surface_policies or DEFAULT_SURFACE_POLICIES)
        self.tool_policies = dict(tool_policies or DEFAULT_TOOL_POLICIES)
        self.approval_timeout_sec = approval_timeout_sec
        self._runs: OrderedDict[str, RunHandle] = OrderedDict()
        self._max_retained = max_retained_runs

    # -- public API -----------------------------------------------------

    def snapshot(self, spec: RunSpec) -> PolicySnapshot:
        surface = self.surface_policies.get(spec.identity.surface.value)
        if surface is None:
            raise PolicyError(f"no surface policy for {spec.identity.surface.value}")
        tools = self.tool_policies.get(spec.dimensions.tool_policy_id)
        if tools is None:
            raise PolicyError(f"unknown tool policy {spec.dimensions.tool_policy_id!r}")
        return PolicySnapshot(surface=surface, tools=tools, approval=spec.dimensions.approval_profile)

    def start(
        self,
        spec: RunSpec,
        *,
        preferences: ModelPreferences | None = None,
        sinks: Iterable[EventSink] = (),
        services: Mapping[str, Any] | None = None,
    ) -> RunHandle:
        if spec.identity.run_id in self._runs:
            raise ValueError(f"run already exists: {spec.identity.run_id}")
        handle = self._register(RunHandle(spec, sinks, CancelToken()))
        handle.task = asyncio.ensure_future(self._execute(handle, preferences, services))
        return handle

    async def run(self, spec: RunSpec, **kwargs: Any) -> RunResult:
        return await self.start(spec, **kwargs).wait()

    def get(self, run_id: str) -> RunHandle | None:
        return self._runs.get(run_id)

    def cancel(self, run_id: str, reason: str = "cancelled by user") -> bool:
        handle = self._runs.get(run_id)
        if handle is None or handle.status.terminal:
            return False
        handle.cancel.cancel(reason)
        return True

    def resolve_approval(self, run_id: str, approval_id: str, approved: bool) -> bool:
        handle = self._runs.get(run_id)
        future = handle.pending_approvals.get(approval_id) if handle else None
        if future is None or future.done():
            return False
        future.set_result(bool(approved))
        return True

    async def run_child(self, runtime: StrategyRuntime, request: ChildRequest) -> RunResult:
        parent = self._runs.get(runtime.spec.identity.run_id)
        if parent is None:
            raise ChildRunRefused("parent run is not registered")
        policy = runtime.tool_ctx.policy
        if policy.surface.subagents is SubagentPolicy.NONE:
            raise ChildRunRefused(f"surface {policy.surface.surface} does not allow children")
        if parent.children >= policy.surface.max_children:
            raise ChildRunRefused(f"child limit {policy.surface.max_children} reached")
        tool_policy_id = request.tool_policy_id or runtime.spec.dimensions.tool_policy_id
        child_tools = self.tool_policies.get(tool_policy_id)
        if child_tools is None or not _narrower(child_tools, policy.tools):
            raise ChildRunRefused(f"tool policy {tool_policy_id!r} is wider than the parent's")
        parent.children += 1
        parent_dims = runtime.spec.dimensions
        trigger = runtime.spec.trigger if runtime.spec.trigger.external else Trigger.PARENT
        spec = RunSpec(
            identity=runtime.spec.identity.child(surface=Surface.EXPERT),
            prompt=request.prompt,
            dimensions=RunDimensions(
                persona_role=request.persona_role,
                orchestration_role=OrchestrationRole.CHILD,
                tool_policy_id=tool_policy_id,
                output_contract_id="child_result_v1",
                approval_profile=ApprovalProfile(mode=parent_dims.approval_profile.mode).inherit(
                    parent_dims.approval_profile
                ),
            ),
            trigger=trigger,
            model_ref=str(runtime.model),
            max_steps=request.max_steps,
        )
        child = self._register(RunHandle(spec, (), runtime.cancel.child()))
        runtime.emitter.emit(
            EventKind.CHILD_STARTED,
            child_run_id=spec.identity.run_id,
            label=request.label,
            objective=request.prompt[:300],
        )
        result = await self._execute(
            child,
            None,
            runtime.tool_ctx.services,
            adapter_override=(runtime.model, runtime.adapter),
            strategy_override=LightChatStrategy(request.system_prompt),
        )
        runtime.emitter.emit(
            EventKind.CHILD_COMPLETED,
            child_run_id=spec.identity.run_id,
            label=request.label,
            status=result.status.value,
            summary=result.answer[:1000],
            usage=result.usage.to_dict(),
        )
        return result

    # -- internals ------------------------------------------------------

    def _register(self, handle: RunHandle) -> RunHandle:
        self._runs[handle.identity.run_id] = handle
        while len(self._runs) > self._max_retained:
            oldest_id, oldest = next(iter(self._runs.items()))
            if not oldest.status.terminal:
                break
            del self._runs[oldest_id]
        return handle

    def _approval_gate(self, handle: RunHandle) -> ApprovalGate:
        async def gate(call: ToolCall, descriptor: ToolDescriptor, ctx: ToolContext) -> bool:
            approval_id = f"apr-{uuid.uuid4().hex[:16]}"
            future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            handle.pending_approvals[approval_id] = future
            handle.lifecycle.transition(RunStatus.WAITING_USER, reason="approval")
            handle.emitter.emit(
                EventKind.APPROVAL_REQUESTED,
                approval_id=approval_id,
                call_id=call.id,
                tool=call.name,
                access=descriptor.access.value,
                description=descriptor.description,
                arguments=json.loads(
                    self.bus.redactor(json.dumps(call.arguments, ensure_ascii=False))
                ),
            )
            try:
                approved = await await_cancellable(
                    future, handle.cancel, self.approval_timeout_sec
                )
                outcome = "approved" if approved else "denied"
            except StepTimeout:
                approved, outcome = False, "expired"
            finally:
                handle.pending_approvals.pop(approval_id, None)
            handle.lifecycle.transition(RunStatus.RUNNING)
            handle.emitter.emit(
                EventKind.APPROVAL_RESOLVED,
                approval_id=approval_id,
                approved=approved,
                outcome=outcome,
            )
            return approved

        return gate

    async def _supervise(self, handle: RunHandle, work: Awaitable[LoopOutcome], wall: float) -> LoopOutcome:
        task = asyncio.ensure_future(work)
        waiter = asyncio.ensure_future(handle.cancel.wait())
        try:
            while True:
                remaining = wall - handle.lifecycle.active_seconds()
                timeout = 0.5 if handle.lifecycle.waiting else max(remaining, 0.0)
                done, _ = await asyncio.wait(
                    {task, waiter}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
                )
                if task in done:
                    return task.result()
                if waiter in done:
                    raise RunCancelled(handle.cancel.reason or "cancelled")
                if not handle.lifecycle.waiting and wall - handle.lifecycle.active_seconds() <= 0:
                    raise RunTimeout(f"run exceeded its {wall:g}s budget")
        finally:
            waiter.cancel()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def _execute(
        self,
        handle: RunHandle,
        preferences: ModelPreferences | None,
        services: Mapping[str, Any] | None,
        *,
        adapter_override: tuple[ModelRef, LLMAdapter] | None = None,
        strategy_override: Strategy | None = None,
    ) -> RunResult:
        spec, emitter, lifecycle = handle.spec, handle.emitter, handle.lifecycle
        emitter.emit(
            EventKind.RUN_STARTED,
            identity=spec.identity.to_dict(),
            trigger=spec.trigger.value,
            dimensions=spec.dimensions.to_dict(),
        )
        outcome: LoopOutcome | None = None
        status, error = RunStatus.FAILED, None
        try:
            strategy = strategy_override or self.strategies.select(spec)
            snapshot = self.snapshot(spec)
            if adapter_override is not None:
                model_ref, adapter = adapter_override
            else:
                model_ref = self.resolver.resolve(spec.model_ref, preferences)
                adapter = self.adapters(model_ref, spec)
            handle.model_ref = model_ref
            tool_ctx = ToolContext(
                identity=spec.identity,
                policy=snapshot,
                trigger=spec.trigger,
                cancel=handle.cancel,
                services=dict(services or {}),
            )
            runtime = StrategyRuntime(
                spec=spec,
                model=model_ref,
                adapter=adapter,
                bus=self.bus,
                tool_ctx=tool_ctx,
                emitter=emitter,
                cancel=handle.cancel,
                approval_gate=self._approval_gate(handle) if snapshot.surface.interactive else None,
                harness=self,
            )
            async with self.governor.slot(spec.identity.surface.value, "run", model_ref.provider_id):
                lifecycle.transition(RunStatus.RUNNING)
                wall = float(spec.timeout_sec or snapshot.surface.timeouts.wall_sec)
                outcome = await self._supervise(handle, strategy.run(runtime), wall)
            lifecycle.transition(RunStatus.FINALIZING)
            if not outcome.answer.strip():
                error = "the model returned an empty answer"
            elif outcome.finish_reason == "max_steps":
                status = RunStatus.PARTIAL
            else:
                status = RunStatus.COMPLETED
        except (RunCancelled, asyncio.CancelledError) as exc:
            status = RunStatus.CANCELLED
            error = getattr(exc, "reason", None) or handle.cancel.reason or "cancelled"
        except asyncio.TimeoutError as exc:
            status, error = RunStatus.TIMEOUT, str(exc) or "timed out"
        except (CapacityExceeded, LLMError, UnknownStrategy, PolicyError, ProviderUnavailable, ValueError) as exc:
            error = self.bus.redactor(str(exc))
        except Exception as exc:  # noqa: BLE001 - every exit path must finalize
            logger.exception("run %s failed", spec.identity.run_id)
            error = f"internal error: {type(exc).__name__}"
        return self._finalize(handle, status, error, outcome)

    def _finalize(
        self,
        handle: RunHandle,
        status: RunStatus,
        error: str | None,
        outcome: LoopOutcome | None,
    ) -> RunResult:
        handle.lifecycle.transition(status, reason=error)
        usage = outcome.usage if outcome else Usage()
        result = RunResult(
            run_id=handle.identity.run_id,
            trace_id=handle.identity.trace_id,
            status=status,
            answer=outcome.answer if outcome else "",
            finish_reason=outcome.finish_reason if outcome else status.value,
            error=error,
            model_ref=str(handle.model_ref) if handle.model_ref else None,
            usage=usage,
            tool_calls=tuple(outcome.tool_calls) if outcome else (),
        )
        if error and status is not RunStatus.CANCELLED:
            handle.emitter.emit(EventKind.ERROR, message=error)
        handle.emitter.emit(EventKind.USAGE, **usage.to_dict())
        handle.emitter.emit(EventKind.RUN_FINISHED, result=result.to_dict())
        handle.result = result
        return result
