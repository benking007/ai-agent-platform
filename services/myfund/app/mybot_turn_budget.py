"""Fenced, shared WorkTurn accounting. No model- or tool-supplied limits.

Reservations cover *actual* provider attempts, including stream fallback and
retries. Unknown usage retains its full risk envelope. The controller's
transaction is the authority; the lock-only backend exists for isolated tests.
"""
from __future__ import annotations

import asyncio
import math
import threading
import time
import uuid
from contextvars import ContextVar
from dataclasses import asdict, dataclass, fields
from typing import Any, Callable


class TurnBudgetExceeded(RuntimeError):
    pass


_ACTIVE_IO_BUDGET: ContextVar[Any] = ContextVar("mybot_turn_io_budget", default=None)


def record_external_io(*, source="unknown"):
    """HTTP/connector instrumentation calls once immediately before I/O.

    No URL, headers or credentials are recorded. Outside a WorkTurn this is a
    no-op. Tool count is deliberately not reported as exact HTTP count.
    """
    active = _ACTIVE_IO_BUDGET.get()
    if active is not None:
        ledger, action_id = active
        ledger.record_external_io(action_id, source=source)


def bind_external_io(ledger, action_id):
    return _ACTIVE_IO_BUDGET.set((ledger, action_id))


def reset_external_io(token):
    _ACTIVE_IO_BUDGET.reset(token)


@dataclass(frozen=True)
class TurnBudgetLimits:
    input_tokens: int = 2_000_000
    output_tokens: int = 262_144
    model_steps: int = 64
    api_attempts: int = 96
    tool_calls: int = 192
    parallel_reads: int = 3
    active_seconds: float = 300.0
    final_seconds: float = 60.0
    final_input_tokens: int = 131_072
    final_output_tokens: int = 16_384
    expires_seconds: float = 86_400.0
    # Prices are server-owned budget estimates, NOT an upstream invoice.
    input_cost_per_million: float | None = None
    output_cost_per_million: float | None = None
    cost_limit: float | None = None
    price_version: str = "unconfigured"
    soft_fraction: float = 0.8
    required_extension_fraction: float = 0.1
    max_required_extensions: int = 1

    def __post_init__(self):
        for name in ("input_tokens", "output_tokens", "model_steps", "api_attempts", "tool_calls", "parallel_reads"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"invalid turn limit: {name}")
        if self.model_steps < 2 or self.api_attempts < 2 or self.parallel_reads > 8:
            raise ValueError("turn limits cannot remove finalization or concurrency guards")
        if not 0 < self.final_seconds < self.active_seconds or self.expires_seconds <= 0:
            raise ValueError("invalid turn time/finalization reservation")
        if any(not math.isfinite(value) for value in (self.active_seconds, self.final_seconds, self.expires_seconds)):
            raise ValueError("turn time guards must be finite")
        if not 0 < self.final_input_tokens < self.input_tokens or not 0 < self.final_output_tokens < self.output_tokens:
            raise ValueError("invalid turn final token reservation")
        for value in (self.input_cost_per_million, self.output_cost_per_million, self.cost_limit):
            if value is not None and (not math.isfinite(float(value)) or float(value) < 0):
                raise ValueError("invalid turn price")
        if self.cost_limit is not None and (self.input_cost_per_million is None or self.output_cost_per_million is None):
            raise ValueError("cost cap needs a versioned price envelope")
        if not 0 < self.soft_fraction <= 1 or not 0 <= self.required_extension_fraction <= 1 or self.max_required_extensions not in range(4):
            raise ValueError("invalid soft turn policy")


class TurnBudget:
    def __init__(self, controller=None, *, limits: TurnBudgetLimits | None = None, clock: Callable[[], float] = time.time):
        self.controller = controller
        self.limits = limits or TurnBudgetLimits()
        self.clock = clock
        self._lock = threading.RLock()
        self._state: dict[str, Any] = {}
        self._mutate(lambda state: None)

    def _mutate(self, callback):
        now = self.clock()
        def apply(state):
            if not state:
                state.update({"schema_version": 1, "limits": asdict(self.limits), "created_at": now,
                              "expires_at": now + self.limits.expires_seconds, "active_started_at": now,
                              "active_used_seconds": 0.0, "attempts": {}, "steps": {}, "tools": {},
                              "external_io_attempts": 0, "finalizing": False})
            elif state.get("limits") != asdict(self.limits):
                # Recovery never resets a turn's original hard limits.
                self.limits = TurnBudgetLimits(**state["limits"])
            fence = getattr(self.controller, "fencing_token", None)
            for attempt in state.get("attempts", {}).values():
                if attempt["status"] == "in_flight" and attempt.get("fencing_token") != fence:
                    attempt["status"] = "unknown"
                    # A dead worker's possible bill is still fully reserved.
            return callback(state)
        if self.controller is not None:
            return self.controller.budget_mutate(apply)
        with self._lock:
            return apply(self._state)

    def _remaining(self, state, *, final=False):
        now = self.clock()
        if now >= state["expires_at"]:
            return 0.0
        active = state["active_used_seconds"]
        if state.get("active_started_at") is not None:
            active += max(0.0, now - state["active_started_at"])
        allowance = self.limits.active_seconds - (0 if final else self.limits.final_seconds)
        return max(0.0, min(allowance - active, state["expires_at"] - now))

    def remaining_seconds(self, *, final=False):
        return self._mutate(lambda state: self._remaining(state, final=final))

    def pause(self):
        def apply(state):
            if state.get("active_started_at") is not None:
                state["active_used_seconds"] += max(0, self.clock() - state["active_started_at"])
                state["active_started_at"] = None
        self._mutate(apply)

    def resume(self):
        def apply(state):
            if self.clock() >= state["expires_at"]:
                raise TurnBudgetExceeded("work turn expired")
            if state.get("active_started_at") is None:
                state["active_started_at"] = self.clock()
        self._mutate(apply)

    def _cost(self, input_tokens, output_tokens):
        if self.limits.input_cost_per_million is None or self.limits.output_cost_per_million is None:
            return None
        return (input_tokens * self.limits.input_cost_per_million + output_tokens * self.limits.output_cost_per_million) / 1_000_000

    @staticmethod
    def _exposure(state):
        return (sum(a["charged_input"] for a in state["attempts"].values()),
                sum(a["charged_output"] for a in state["attempts"].values()))

    def _final_input_reservation(self, state):
        # Persisted request projections/actual usage may raise this floor, never
        # the original hard allowance. Old ledgers still have the fixed floor.
        return max(self.limits.final_input_tokens, int(state.get("final_input_reservation") or 0))

    def _final_growth_reservation(self, state):
        # An admitted research step appends its reply and tool receipts to the
        # final packet only after admission. Keep room for the largest growth
        # observed between main-stage projections (at least one final reply).
        if "final_input_reservation" not in state:
            return 0
        return max(self.limits.final_output_tokens, int(state.get("final_growth_reservation") or 0))

    def begin_step(self, *, stage="main", final=False):
        step_id = "step-" + uuid.uuid4().hex
        def apply(state):
            if self._remaining(state, final=final) <= 0:
                raise TurnBudgetExceeded("turn active time/finalization reserve reached")
            if not final and state["finalizing"]:
                raise TurnBudgetExceeded("turn is finalizing")
            if len(state["steps"]) >= self.limits.model_steps - (0 if final and stage != "context_compaction" else 1):
                raise TurnBudgetExceeded("turn model-step guard reached")
            state["steps"][step_id] = {"stage": stage, "final": final, "status": "started", "started_at": self.clock(),
                                       "fencing_token": getattr(self.controller, "fencing_token", None)}
            return step_id
        return self._mutate(apply)

    def finish_step(self, step_id, status):
        def apply(state):
            if step_id in state["steps"]:
                state["steps"][step_id].update(status=status, finished_at=self.clock())
        self._mutate(apply)

    def reserve_attempt(self, *, step_id, input_tokens, max_output_tokens, model, final=False, attempt_kind="primary", final_input_tokens=None):
        attempt_id = "api-" + uuid.uuid4().hex
        def apply(state):
            if step_id not in state["steps"]:
                raise TurnBudgetExceeded("unregistered model step")
            if state["steps"][step_id].get("fencing_token") != getattr(self.controller, "fencing_token", None):
                raise TurnBudgetExceeded("model step belongs to an old execution fence")
            amount_in = max(1, int(input_tokens))
            final_reserve = self._final_input_reservation(state)
            if not final and final_input_tokens is not None:
                # Admission and the growing reserve share the same lock/fenced
                # transaction, including concurrent subtask/fallback attempts.
                final_reserve = max(final_reserve, amount_in, int(final_input_tokens))
                state["final_input_reservation"] = final_reserve
                if state["steps"][step_id]["stage"] == "main":
                    projected = int(final_input_tokens)
                    prior = state.get("main_final_projection")
                    if prior is not None and projected > int(prior):
                        state["final_growth_reservation"] = max(int(state.get("final_growth_reservation") or 0), projected - int(prior))
                    state["main_final_projection"] = projected
                final_reserve += self._final_growth_reservation(state)
            if self._remaining(state, final=final) <= 0:
                return TurnBudgetExceeded("turn active time/finalization reserve reached")
            # A final-phase context summary is still auxiliary work, not the
            # public answer. It may use final time but cannot take the last
            # model/API slot or spend the complete public-answer reservation.
            protected = not final or state["steps"][step_id]["stage"] == "context_compaction"
            if len(state["attempts"]) >= self.limits.api_attempts - (1 if protected else 0):
                return TurnBudgetExceeded("turn API-attempt guard reached")
            used_in, used_out = self._exposure(state)
            input_left = self.limits.input_tokens - used_in - (final_reserve if protected else 0)
            output_left = self.limits.output_tokens - used_out - (self.limits.final_output_tokens if protected else 0)
            amount_out = min(max(1, int(max_output_tokens)), output_left)
            if amount_in > input_left or amount_out < 1:
                # Commit the larger fenced reserve even when this research
                # attempt is denied. Raising inside budget_mutate would roll
                # that update back and let auxiliary work spend the reserve.
                return TurnBudgetExceeded("turn token reservation reached; finalization remains reserved")
            cost = self._cost(used_in + amount_in, used_out + amount_out)
            if self.limits.cost_limit is not None:
                final_cost = self._cost(final_reserve, self.limits.final_output_tokens) if protected else 0
                if cost + final_cost > self.limits.cost_limit:
                    return TurnBudgetExceeded("turn cost envelope reached")
            state["attempts"][attempt_id] = {"step_id": step_id, "model": str(model), "final": final,
                "attempt_kind": attempt_kind,
                "status": "in_flight", "started_at": self.clock(), "reserved_input": amount_in,
                "reserved_output": amount_out, "charged_input": amount_in, "charged_output": amount_out,
                "fencing_token": getattr(self.controller, "fencing_token", None),
                "price_version": self.limits.price_version, "usage_known": False,
                "adaptive_final_reserve": not final and final_input_tokens is not None}
            return {"attempt_id": attempt_id, "max_tokens": amount_out}
        result = self._mutate(apply)
        if isinstance(result, TurnBudgetExceeded):
            raise result
        return result

    def settle_attempt(self, attempt_id, usage=None, *, status="succeeded"):
        def apply(state):
            attempt = state["attempts"].get(attempt_id)
            if not attempt or attempt["status"] != "in_flight":
                return False
            normalized = _known_usage(usage)
            attempt.update(status=status if normalized is not None else "unknown", finished_at=self.clock(), usage_known=normalized is not None)
            if normalized is not None:
                # Actual upstream usage wins even if it exceeded our estimate.
                attempt.update(charged_input=normalized[0], charged_output=normalized[1], usage=dict(usage))
                if attempt.get("adaptive_final_reserve"):
                    state["final_input_reservation"] = max(self._final_input_reservation(state), normalized[0])
            return True
        return self._mutate(apply)

    def record_tool(self, action_id, *, name, status, external_io_attempts=0, result_fingerprint=None, external_unknown=False):
        def apply(state):
            if action_id not in state["tools"]:
                if len(state["tools"]) >= self.limits.tool_calls:
                    raise TurnBudgetExceeded("turn tool-call guard reached")
                state["tools"][action_id] = {"name": name, "status": status, "external_io_known": not external_unknown, "external_io_attempts": 0}
                state["external_io_attempts"] += max(0, int(external_io_attempts))
            else:
                state["tools"][action_id]["status"] = status
                if external_unknown:
                    state["tools"][action_id]["external_io_known"] = False
            if result_fingerprint is not None and status == "succeeded":
                state.setdefault("progress_fingerprints", {})[result_fingerprint] = True
        self._mutate(apply)

    def record_external_io(self, action_id, *, source="unknown"):
        def apply(state):
            state["external_io_attempts"] += 1
            tool = state["tools"].get(action_id)
            if tool is not None:
                tool["external_io_attempts"] += 1
                # An instrumented request is known, but one observed request
                # does not prove a nested connector has complete coverage.
        self._mutate(apply)

    def research_stop_reason(self, *, required_remaining=False):
        def apply(state):
            used_in, used_out = self._exposure(state)
            extensions = state.get("required_extensions", 0)
            threshold = min(1.0, self.limits.soft_fraction + extensions * self.limits.required_extension_fraction)
            final_reserve = self._final_input_reservation(state) + self._final_growth_reservation(state)
            reached = (used_in >= (self.limits.input_tokens - final_reserve) * threshold
                       or used_out >= (self.limits.output_tokens - self.limits.final_output_tokens) * threshold)
            if not reached:
                return None
            progress = len(state.get("progress_fingerprints", {}))
            if required_remaining and extensions < self.limits.max_required_extensions and progress > state.get("extension_progress", 0):
                state.update(required_extensions=extensions + 1, extension_progress=progress)
                return None
            return "soft token budget reached; preserve unresolved required tasks"
        return self._mutate(apply)

    def start_finalizing(self):
        self._mutate(lambda state: state.update(finalizing=True))

    def snapshot(self):
        def read(state):
            used_in, used_out = self._exposure(state)
            attempts = list(state["attempts"].values())
            stages = {}
            for step in state["steps"].values():
                section = stages.setdefault(step["stage"], {"model_steps": 0, "api_attempts": 0, "input_token_exposure": 0, "output_token_exposure": 0, "unknown_usage_attempts": 0})
                section["model_steps"] += 1
            for attempt in attempts:
                stage = state["steps"][attempt["step_id"]]["stage"]
                section = stages[stage]
                section["api_attempts"] += 1
                section["input_token_exposure"] += attempt["charged_input"]
                section["output_token_exposure"] += attempt["charged_output"]
                section["unknown_usage_attempts"] += not attempt["usage_known"]
            return {"model_steps": len(state["steps"]), "api_attempts": len(attempts), "tool_calls": len(state["tools"]),
                    "stages": stages, "retry_attempts": sum("retry" in item.get("attempt_kind", "") for item in attempts),
                    "stream_fallback_attempts": sum("stream_fallback" in item.get("attempt_kind", "") for item in attempts),
                    "tool_executions": sum(item["status"] in {"started", "succeeded", "failed", "uncertain"} for item in state["tools"].values()),
                    "tool_reused": sum(item["status"] == "reused" for item in state["tools"].values()),
                    "tool_rejected": sum(item["status"] == "rejected" for item in state["tools"].values()),
                    "external_io_attempts": state["external_io_attempts"], "input_token_exposure": used_in,
                    "external_io_unknown_calls": sum(not item.get("external_io_known", False) for item in state["tools"].values()),
                    "output_token_exposure": used_out, "unknown_usage_attempts": sum(not a["usage_known"] for a in attempts),
                    "in_flight_attempts": sum(a["status"] == "in_flight" for a in attempts),
                    "estimated_cost_exposure": self._cost(used_in, used_out), "price_version": self.limits.price_version,
                    "financial_boundary": "versioned_estimate_not_invoice" if self._cost(0, 0) is not None else "unpriced_token_and_time_caps_only",
                    "finalizing": state["finalizing"], "final_input_reservation": self._final_input_reservation(state),
                    "final_growth_reservation": self._final_growth_reservation(state),
                    "remaining_seconds": self._remaining(state, final=True),
                    "expires_at": state["expires_at"], "limits": asdict(self.limits)}
        return self._mutate(read)


def _known_usage(usage):
    if not isinstance(usage, dict):
        return None
    def pick(keys):
        for key in keys:
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None
    inp = pick(("prompt_tokens", "input_tokens"))
    out = pick(("completion_tokens", "output_tokens"))
    return None if inp is None or out is None else (inp, out)


def ensure_turn_budget(context):
    if not isinstance(context, dict) or context.get("_mybot_work_turn") is None:
        return None
    existing = context.get("_mybot_turn_budget")
    if existing is not None:
        controller = context["_mybot_work_turn"]
        identity = ("user_id", "bot_id", "run_id", "owner", "fencing_token")
        if not isinstance(existing, TurnBudget) or existing.controller is None or any(
            getattr(existing.controller, key, None) != getattr(controller, key, None) for key in identity
        ):
            # Never mutate the old ledger's controller: an in-flight old worker
            # could otherwise inherit a newer lease and lose fencing isolation.
            raise TurnBudgetExceeded("work-turn ledger identity/fence mismatch; attach a fresh execution context")
        _bind_deadlines(context, existing)
        return existing
    raw = context.get("_mybot_turn_limits")
    allowed = {field.name for field in fields(TurnBudgetLimits)}
    limits = TurnBudgetLimits(**{key: value for key, value in (raw or {}).items() if key in allowed})
    ledger = TurnBudget(context["_mybot_work_turn"], limits=limits)
    context["_mybot_turn_budget"] = ledger
    ledger.resume()
    _bind_deadlines(context, ledger)
    return ledger


def _bind_deadlines(context, ledger):
    now = time.monotonic()
    main = now + ledger.remaining_seconds()
    final = now + ledger.remaining_seconds(final=True)
    if context.get("_specialist_subagent") or context.get("_mybot_turn_subtask"):
        main = min(main, float(context.get("_hard_deadline_monotonic", main)))
        final = min(final, float(context.get("_final_deadline_monotonic", final)))
    context["_hard_deadline_monotonic"] = main
    context["_final_deadline_monotonic"] = final
    context["_finalization_timeout_sec"] = ledger.limits.final_seconds


async def metered_completion(completion, model, messages, *, context, step_id=None, stage="main", final=False, attempt_kind="primary", context_audit=None, final_input_tokens=None, **kwargs):
    """One invocation == one HTTP attempt; call again for fallback/retry."""
    async def invoke():
        ticket = None
        if isinstance(context, dict) and context.get("surface") == "mybot_local":
            try:
                from .mybot_context_metrics import begin_attempt, describe_request
                snapshot = await asyncio.to_thread(describe_request, messages, kwargs.get("tools"))
                ticket = begin_attempt(context, model=model, messages=messages, tools=kwargs.get("tools"),
                    stage=stage, attempt_kind=attempt_kind, final=final, projection=context_audit,
                    role=kwargs.get("role"), request_snapshot=snapshot)
            except Exception:
                # Observability never changes authorization, billing or delivery.
                pass
        try:
            result = await completion(model, messages, **kwargs)
        except BaseException as exc:
            if ticket is not None:
                try:
                    from .mybot_context_metrics import finish_attempt
                    finish_attempt(ticket, status="cancelled" if isinstance(exc, asyncio.CancelledError) else "failed")
                except Exception:
                    pass
            raise
        if ticket is not None:
            try:
                from .mybot_context_metrics import finish_attempt
                finish_attempt(ticket, result=result)
            except Exception:
                pass
        return result

    ledger = ensure_turn_budget(context)
    if ledger is None:
        return await invoke()
    from .agent_runtime_context import estimate_mybot_request_tokens

    own_step = step_id is None
    step_id = step_id or ledger.begin_step(stage=stage, final=final)
    input_estimate = estimate_mybot_request_tokens(messages, kwargs.get("tools"))
    try:
        reservation = ledger.reserve_attempt(step_id=step_id, input_tokens=input_estimate,
            max_output_tokens=kwargs.get("max_tokens") or 4096, model=model, final=final, attempt_kind=attempt_kind,
            final_input_tokens=max(input_estimate, int(final_input_tokens or 0)) if not final else None)
    except BaseException:
        if own_step:
            ledger.finish_step(step_id, "denied")
        raise
    kwargs["max_tokens"] = reservation["max_tokens"]
    controller = context.get("_mybot_work_turn")
    if controller is not None:
        controller.record_action("model", reservation["attempt_id"], {"step_id": step_id, "model": model, "stage": stage,
            "input_estimate": input_estimate, "max_output": kwargs["max_tokens"], "final": final, "attempt_kind": attempt_kind}, status="started")
    try:
        result = await asyncio.wait_for(invoke(), timeout=ledger.remaining_seconds(final=final))
    except BaseException:
        ledger.settle_attempt(reservation["attempt_id"], status="failed")
        if controller is not None:
            controller.record_action("model", reservation["attempt_id"], {"usage_known": False}, status="uncertain")
        if own_step:
            ledger.finish_step(step_id, "failed")
        raise
    ledger.settle_attempt(reservation["attempt_id"], result.get("usage") if isinstance(result, dict) else None)
    if controller is not None:
        known = isinstance(result, dict) and _known_usage(result.get("usage")) is not None
        controller.record_action("model", reservation["attempt_id"], {"usage_known": known, "usage": result.get("usage") if isinstance(result, dict) else None}, status="succeeded" if known else "uncertain")
    if own_step:
        ledger.finish_step(step_id, "succeeded" if isinstance(result, dict) else "invalid")
    return result
