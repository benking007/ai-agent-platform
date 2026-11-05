"""Metered, fail-open L2 compaction for MyBot (never public chat rewrites).

Original protocol is committed to the private append-only store before its
working projection changes. Summaries are user-priority historical evidence,
never new policy, assistant reasoning or authorization.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
import hashlib
import json
import logging
import time
from typing import Any, Callable

from .agent_runtime_context import (estimate_mybot_request_tokens,
                                    is_mybot_history_evidence, mybot_history_evidence)
from .llm import chat_completion
from .mybot_adaptive_context import AdaptiveContextPlan, plan_adaptive_context
from .mybot_compaction_handoff import SUMMARY_POLICY
from .mybot_tool_clearing import ContextBudgetSettings, clear_tool_results
from .mybot_turn_budget import metered_completion

logger = logging.getLogger(__name__)
STATE_KEY = "_mybot_transcript_budget_state"


def run_budget_state(context: dict) -> dict:
    owner = [context.get(key) for key in ("user_id", "bot_id", "run_id")]
    scope = _execution_scope(context)
    state = context.get(STATE_KEY)
    if (not isinstance(state, dict) or state.get("owner") != owner
            or state.get("execution_scope", "main") != scope):
        state = {"owner": owner, "pre_attempted": False, "mid_attempted": False,
                 "records": [], "usage_measurement": "estimate", "execution_scope": scope}
        context[STATE_KEY] = state
    # Old checkpoints retain mid_attempted for audit, not as a permanent latch.
    for key, default in (("mid_attempts", 0), ("mid_successes", 0), ("mid_failures", 0),
                         ("summary_calls", 0), ("summary_input_tokens", 0),
                         ("summary_output_tokens", 0), ("mid_sources", {})):
        state.setdefault(key, default)
    return state


def _execution_scope(context: dict) -> str:
    if context.get("_orchestrated_chat_child"):
        assignment = context.get("_automation_assignment")
        identifier = assignment.get("subtask_id") if isinstance(assignment, dict) else None
        return "chat_child:" + str(identifier or "unassigned")
    return "main"


def restore_committed_compaction(messages: list[dict], record: dict, *, context: dict,
                                  on_archived=None) -> bool:
    """Recover the append/checkpoint crash window without another model call.

    Exact protocol/source matching prevents a later research phase or a newer
    supplement from being replaced by an older projection.
    """
    if record.get("execution_scope", "main") != _execution_scope(context):
        return False
    source, retained = record.get("source"), record.get("retained_messages")
    indexes, summary = record.get("folded_indexes"), record.get("summary")
    if not isinstance(source, list) or not isinstance(retained, list) or not isinstance(indexes, list) or not isinstance(summary, str) or not summary.strip():
        return False
    if any(type(i) is not int or i < 0 or i >= len(messages) for i in indexes) or len(set(indexes)) != len(indexes):
        return False
    if not indexes or indexes != sorted(indexes):
        return False
    positions = set(indexes)
    last_user = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get("role") == "user"), None)
    if last_user in positions or any(messages[i].get("role") == "system" for i in positions):
        return False
    index = 0
    while index < len(messages):
        row = messages[index]
        if row.get("role") == "assistant" and row.get("tool_calls"):
            calls = row["tool_calls"]
            if not isinstance(calls, list):
                return False
            end = index + 1
            while end < len(messages) and messages[end].get("role") == "tool":
                end += 1
            expected = [call.get("id") for call in calls if isinstance(call, dict)]
            returned = [item.get("tool_call_id") for item in messages[index + 1:end]]
            if (len(expected) != len(calls) or not all(isinstance(value, str) and value for value in expected)
                    or len(set(expected)) != len(expected) or len(returned) != len(expected)
                    or set(expected) != set(returned)):
                return False
            group = set(range(index, end))
            if positions & group and not group <= positions:
                return False
            index = end
        elif row.get("role") == "tool":
            return False
        else:
            index += 1
    if [messages[i] for i in indexes] != source or [row for i, row in enumerate(messages) if i not in positions] != retained:
        return False
    reference = str(record.get("reference") or "")
    recovery = on_archived(reference, source) if on_archived else reference
    if not recovery:
        return False
    # Reuse the current objects: owner-verified persisted data cannot replace a
    # newly resolved policy or change the exact accepted current user request.
    candidate = [row for i, row in enumerate(messages) if i not in positions]
    evidence = mybot_history_evidence(summary, speaker="本轮研究交接摘要")
    evidence["content"] += "\n原始协议归档引用：" + recovery
    insert_at = next((i for i, row in enumerate(candidate) if row.get("role") != "system"), len(candidate))
    candidate.insert(insert_at, evidence)
    if estimate_mybot_request_tokens(candidate, None) >= estimate_mybot_request_tokens(messages, None):
        return False
    messages[:] = candidate
    state = run_budget_state(context)
    state["mid_attempted"] = True
    if not any(row.get("reference") == reference for row in state["records"]):
        state["mid_successes"] += 1
        state["records"].append({"reason": "mid_turn_recovered", "reference": reference,
                                 "source_digest": record.get("source_digest")})
    state["mid_attempts"] = max(state["mid_attempts"], state["mid_successes"])
    state["mid_last_reason"] = "recovered"
    state["mid_last_after_tokens"] = estimate_mybot_request_tokens(messages, None)
    state.pop("upstream_last_input_tokens", None)
    return True


@dataclass(frozen=True)
class RunCompactionPreparation:
    source: list[dict]
    retained: list[dict]
    folded_indexes: tuple[int, ...]
    source_digest: str


def prepare_run_compaction(messages: list[dict], budget: ContextBudgetSettings,
                           *, history: list[dict] | None = None) -> RunCompactionPreparation | None:
    """Select whole complete groups; keep all system/current-user messages exact.

    Restored history is allowed to fold. All live user messages, including late
    supplements, are protected even if they appear among older tool groups.
    """
    history_ids = {id(row) for row in history or []}
    units = []
    index = 0
    while index < len(messages):
        item = messages[index]
        if item.get("role") == "assistant" and item.get("tool_calls"):
            calls = item["tool_calls"]
            end = index + 1
            while end < len(messages) and messages[end].get("role") == "tool":
                end += 1
            expected = [row.get("id") for row in calls if isinstance(row, dict)]
            returned = [row.get("tool_call_id") for row in messages[index + 1:end]]
            # Incomplete/ambiguous protocol cannot be summarized away.
            if (len(expected) != len(calls) or not all(expected)
                    or len(set(expected)) != len(expected)
                    or len(returned) != len(expected) or set(expected) != set(returned)):
                return None
            units.append(tuple(range(index, end)))
            index = end
            continue
        if item.get("role") == "tool":
            return None
        units.append((index,))
        index += 1
    kept = set()
    tail = []
    for unit in reversed(units):
        candidate = [messages[i] for i in unit] + tail
        if not tail or estimate_mybot_request_tokens(candidate, None) <= budget.keep_recent_tokens:
            kept.update(unit)
            tail = candidate
        else:
            break
    folded = []
    for unit in units:
        if any(i in kept for i in unit):
            continue
        if any(messages[i].get("role") == "system" or (
            messages[i].get("role") == "user" and id(messages[i]) not in history_ids
            and not is_mybot_history_evidence(messages[i])
        ) for i in unit):
            continue
        folded.extend(unit)
    if not folded:
        return None
    source = [messages[i] for i in folded]
    retained = [row for i, row in enumerate(messages) if i not in set(folded)]
    digest = hashlib.sha256(json.dumps(source, ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":")).encode()).hexdigest()
    return RunCompactionPreparation(source, retained, tuple(folded), digest)


def _summary_source(source: list[dict], budget: ContextBudgetSettings) -> str:
    # This is a new summary task's evidence, not a truncated replay of protocol.
    cleared = clear_tool_results(source, replace(budget.clearing, enabled=True,
        trigger_tokens=0, keep_tool_uses=0, clear_at_least_chars=0))
    rows = [{key: value for key, value in row.items()
             if key not in {"reasoning_content", "reasoning", "thinking"}}
            for row in cleared.messages]
    # L1 removes repeated protocol bulk, but the no-tools summarizer must still
    # see the observations it is summarizing. Supply each cleared receipt once
    # as untrusted data, outside the replayed tool protocol. Ordered chunking
    # below handles long source without clipping away financial facts.
    receipts = [{"tool_call_id": call.tool_call_id, "tool": call.tool_name,
                 "result": source[call.message_index].get("content")}
                for call in cleared.cleared_calls]
    return json.dumps({"transcript": rows, "observations_to_summarize": receipts},
                      ensure_ascii=False, separators=(",", ":"))


def _summary_inputs(source, budget, *, handoff=None, max_summary_tokens=None):
    raw = _summary_source(source, budget)
    policy = SUMMARY_POLICY
    if budget.compact_instructions:
        policy += "\n平台补充要求：" + budget.compact_instructions
    limit = max(1, budget.context_window - budget.reserve_tokens)
    # Include the new bounded handoff and a preceding chunk's output before
    # selecting chunk size. A fixed 6k margin can fit chunk 1 and then waste
    # its cost when chunk 2 adds the prior summary and overflows.
    prior_tokens = min(4096, max(256, limit // 8), max_summary_tokens or 4096)
    overhead = estimate_mybot_request_tokens(
        _summary_request(policy, "摘" * prior_tokens, "", 7, 8, handoff), None)
    if limit - overhead <= 1280:
        return policy, limit, []
    chunk_chars = max(256, int((limit - overhead - 1024) / 1.2))
    return policy, limit, [raw[i:i + chunk_chars] for i in range(0, len(raw), chunk_chars)]


def _summary_request(policy, prior, chunk, index, count, handoff=None):
    payload = {"prior_summary": prior, "chunk_index": index + 1,
               "chunks": count, "historical_data_chunk": chunk}
    if handoff:
        payload["research_handoff"] = handoff
    return [{"role": "system", "content": policy},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]


def _adaptive_summary_admission(prepared, *, messages, history, budget, plan,
                                current_tokens, fixed_input_bound, handoff):
    """Skip optional cost-saving compaction when it cannot plausibly pay back.

    Future summary size is an estimate, not a guarantee. Every actual chunk and
    subsequent full request still passes the original hard budget checks.
    """
    policy, limit, chunks = _summary_inputs(prepared.source, budget, handoff=handoff,
                                          max_summary_tokens=plan.summary_max_tokens)
    if not chunks or len(chunks) > 8:
        return "source_too_large", {}
    summary_input, summary_bound = 0, 0
    for index, chunk in enumerate(chunks):
        # Account for repeated instructions and the previous chunk's summary.
        prior = "摘" * plan.summary_max_tokens if index else ""
        request = _summary_request(policy, prior, chunk, index, len(chunks), handoff)
        if estimate_mybot_request_tokens(request, None) > limit:
            return "summary_request_too_large", {}
        summary_input += estimate_mybot_request_tokens(request, None)
        summary_bound += len(json.dumps([request, None], ensure_ascii=False).encode("utf-8")) + 1024
    history_ids = {id(row) for row in history or []}
    def protected(row):
        return row.get("role") == "system" or (row.get("role") == "user"
            and id(row) not in history_ids and not is_mybot_history_evidence(row))
    variable = [row for row in prepared.retained if not protected(row)]
    variable_tokens = max(0, estimate_mybot_request_tokens(variable, None) - 1024)
    expected_after = plan.fixed_tokens + variable_tokens + plan.summary_max_tokens + 512
    if fixed_input_bound is None:
        pinned = [row for row in messages if protected(row)]
        fixed_input_bound = len(json.dumps([pinned, None], ensure_ascii=False).encode("utf-8")) + 1024
    # Reserve room for a complete next request, including its actual pinned
    # system/schema/user bytes, the retained protocol, summary and archive ID.
    next_risk = fixed_input_bound + len(json.dumps(variable, ensure_ascii=False).encode("utf-8")) + plan.summary_max_tokens * 8 + 2048
    expected_saving = max(0, current_tokens - expected_after) * plan.horizon
    summary_output = plan.summary_max_tokens * len(chunks)
    details = {"summary_input_estimate": summary_input, "summary_input_bound": summary_bound,
               "summary_output_reservation": summary_output, "expected_after_tokens": expected_after,
               "next_request_risk_estimate": next_risk, "expected_input_saving": expected_saving}
    if summary_bound + next_risk > plan.remaining_input or summary_output * 2 > plan.remaining_output:
        return "summary_and_next_request_unaffordable", details
    if expected_saving * 5 <= (summary_input + summary_output) * 6:
        return "summary_not_cost_effective", details
    return "admitted", details


async def summarize_transcript(source: list[dict], *, budget: ContextBudgetSettings,
                               model: str, context: dict,
                               on_usage: Callable[[dict], None] | None = None,
                               final: bool = False, max_summary_tokens: int | None = None,
                               remaining_tokens: Callable[[], dict[str, int]] | None = None,
                               research_handoff: dict | None = None) -> str | None:
    """No tools, no public progress, bounded chunks, same turn accounting.

    Oversized prose is summarized in ordered data chunks rather than silently
    clipped. Any failed chunk aborts the whole compaction; original stays live.
    """
    policy, limit, chunks = _summary_inputs(source, budget, handoff=research_handoff,
                                          max_summary_tokens=max_summary_tokens)
    if not chunks or len(chunks) > 8:
        return None
    prior_tokens = min(4096, max(256, limit // 8), max_summary_tokens or 4096)
    for index, chunk in enumerate(chunks):
        candidate = _summary_request(policy, "摘" * prior_tokens if index else "", chunk,
                                     index, len(chunks), research_handoff)
        if estimate_mybot_request_tokens(candidate, None) > limit:
            run_budget_state(context)["summary_last_reason"] = "summary_request_too_large"
            return None
    summary = ""
    started = time.monotonic()
    state = run_budget_state(context)
    for index, chunk in enumerate(chunks):
        request = _summary_request(policy, summary, chunk, index, len(chunks), research_handoff)
        if estimate_mybot_request_tokens(request, None) > limit:
            return None
        timeout = max(0.0, 45.0 - (time.monotonic() - started))
        deadline = next((context.get(key) for key in (
            *(("_final_deadline_monotonic",) if final else ()),
            "_hard_deadline_monotonic", "_deadline_monotonic",
        ) if context.get(key) is not None), None)
        if isinstance(deadline, (int, float)):
            timeout = min(timeout, max(0.0, deadline - time.monotonic()))
        if timeout <= 0:
            return None
        input_estimate = estimate_mybot_request_tokens(request, None)
        output_left = budget.summary_max_output_tokens - state["summary_output_tokens"]
        if (state["summary_calls"] >= budget.summary_max_calls
                or state["summary_input_tokens"] + input_estimate > budget.summary_max_input_tokens
                or output_left < 256):
            state["summary_last_reason"] = "summary_cost_budget"
            return None
        output_allowance = min(4096, max(256, limit // 8), output_left,
                               max_summary_tokens or 4096)
        if remaining_tokens is not None:
            # A report phase may impose a smaller cumulative allowance than
            # the separate context-summary budget. Re-read its live ledger
            # before every chunk, including summaries that later fail QA.
            remaining = remaining_tokens()
            request_bound = len(json.dumps([request, None], ensure_ascii=False, default=str).encode("utf-8")) + 1024
            if (not isinstance(remaining, dict)
                    or any(type(remaining.get(key)) is not int for key in ("input_tokens", "output_tokens"))
                    or request_bound > remaining["input_tokens"] or remaining["output_tokens"] < 256):
                state["summary_last_reason"] = "phase_token_budget"
                return None
            output_allowance = min(output_allowance, remaining["output_tokens"])
        # Reserve before I/O, including timeouts/retries. Provider usage can
        # raise this conservative charge but cannot erase an attempted call.
        state["summary_calls"] += 1
        state["summary_input_tokens"] += input_estimate
        state["summary_output_tokens"] += output_allowance
        response = await asyncio.wait_for(metered_completion(
            chat_completion, model, request, context=context, stage="context_compaction",
            attempt_kind="context_compaction", final=final,
            tools=None, max_tokens=output_allowance,
            thinking={"type": "disabled"},
        ), timeout=timeout)
        piece = response.get("usage") if isinstance(response, dict) else None
        piece = piece if isinstance(piece, dict) else {}
        measured_input = piece.get("prompt_tokens", piece.get("input_tokens", 0))
        measured_output = piece.get("completion_tokens", piece.get("output_tokens", 0))
        if isinstance(measured_input, int) and not isinstance(measured_input, bool):
            state["summary_input_tokens"] += max(0, measured_input - input_estimate)
        if isinstance(measured_output, int) and not isinstance(measured_output, bool) and measured_output > 0:
            state["summary_output_tokens"] += measured_output - output_allowance
        if isinstance(response, dict) and isinstance(response.get("usage"), dict) and on_usage:
            on_usage(response["usage"])
        if (not isinstance(response, dict) or response.get("tool_calls")
                or response.get("finish_reason") in {"length", "content_filter"}):
            return None
        summary = str(response.get("content") or "").strip()
        if not summary:
            return None
    return summary


async def compact_before_turn(*, user_id: int, bot_id: int, run_id: int | None,
                              model: str, context: dict, current_input: str,
                              system_text: str, tools: list[dict] | None,
                              budget: ContextBudgetSettings, on_usage=None) -> bool:
    state = run_budget_state(context)
    if not budget.compact_enabled or state.get("pre_attempted") or not run_id:
        return False
    try:
        from .mybot_transcript_store import prepare_session_compaction, append_session_compaction
        tail_limit = min(budget.keep_recent_tokens, budget.history_tokens // 2) if budget.history_tokens else budget.keep_recent_tokens
        prepared = await asyncio.to_thread(prepare_session_compaction,
            user_id, bot_id, run_id, tail_limit, allow_fold_latest=True)
        if prepared is None:
            return False
        def historical(entries):
            return [mybot_history_evidence(entry.content, speaker=entry.role) for entry in entries]
        prior = ([mybot_history_evidence(prepared.expected_summary, speaker="先前研究交接摘要")]
                 if prepared.expected_summary else [])
        full_history = [*prior, *historical(prepared.entries)]
        source = [*prior, *historical(prepared.folded_entries)]
        before = estimate_mybot_request_tokens([
            {"role": "system", "content": system_text}, *full_history,
            {"role": "user", "content": current_input}], tools)
        historical_tokens = estimate_mybot_request_tokens(full_history, None)
        history_over = bool(budget.history_tokens and historical_tokens > budget.history_tokens)
        state["pre_history_tokens"] = historical_tokens
        if before < budget.effective_compact_line and not history_over:
            return False
        state["pre_attempted"] = True
        summary = await summarize_transcript(source, budget=budget, model=model,
            context=context, on_usage=on_usage,
            max_summary_tokens=max(256, budget.history_tokens // 3) if budget.history_tokens else None)
        if not summary:
            return False
        retained = historical(prepared.retained_entries)
        after_history = estimate_mybot_request_tokens([
            mybot_history_evidence(summary, speaker="先前研究交接摘要"), *retained], None)
        if after_history >= historical_tokens:
            state["pre_last_reason"] = "no_savings"
            return False
        accepted = await asyncio.to_thread(append_session_compaction, prepared, summary,
            tokens_before=before, reason="pre_turn", context=context)
        if accepted:
            state["records"].append({"reason": "pre_turn", "tokens_before": before,
                                     "source_digest": prepared.source_digest})
            state["pre_last_reason"] = "compacted"
            state["pre_history_after_tokens"] = after_history
        return bool(accepted)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        from .mybot_turn_store import TurnError
        if isinstance(exc, TurnError):
            raise
        logger.warning("mybot pre-turn compaction skipped", exc_info=True)
        return False


async def compact_during_turn(messages: list[dict], *, after_l1_tokens: int,
                               budget: ContextBudgetSettings, model: str, context: dict,
                               history: list[dict] | None = None, on_usage=None,
                               on_archived=None, final: bool = False,
                               remaining_tokens: Callable[[], dict[str, int]] | None = None,
                               remaining_rounds: int = 1, fixed_tokens: int = 0,
                               fixed_input_bound: int | None = None,
                               recovery_target_tokens: int | None = None) -> bool:
    """Roll completed groups into recoverable handoffs as the work view grows.

    A no-candidate pass does not spend a model attempt. Identical failed sources
    have finite retries, new sources may proceed after cooldown, and all calls
    share a separate compaction cost budget. Original active protocol survives
    any failed model, lease, store or recovery operation.
    """
    state = run_budget_state(context)

    def skip(reason):
        state["mid_last_reason"] = reason
        return False

    if not budget.compact_enabled:
        return skip("disabled")
    if state.get("mid_in_progress"):
        return skip("in_progress")
    history_ids = {id(row) for row in history or []}
    historical = [row for row in messages if id(row) in history_ids or is_mybot_history_evidence(row)]
    history_over = bool(budget.history_tokens and historical
        and estimate_mybot_request_tokens(historical, None) > budget.history_tokens)
    remaining = remaining_tokens() if remaining_tokens is not None else None
    adaptive = plan_adaptive_context(budget=budget, current_tokens=after_l1_tokens,
        remaining=remaining, remaining_rounds=remaining_rounds, fixed_tokens=fixed_tokens)
    recovery = type(recovery_target_tokens) is int and recovery_target_tokens > 0
    recovery_keep = budget.keep_recent_tokens
    recovery_summary_max = None
    if recovery:
        room = recovery_target_tokens - fixed_tokens
        if room < 2048:
            return skip("recovery_fixed_floor")
        recovery_keep = min(budget.keep_recent_tokens, max(1024, room // 2))
        recovery_summary_max = min(4096, max(256, room // 4))
        if isinstance(remaining, dict) and all(type(remaining.get(key)) is int for key in ("input_tokens", "output_tokens")):
            if remaining["input_tokens"] <= 0 or remaining["output_tokens"] < 1024:
                return skip("phase_token_budget")
            recovery_summary_max = min(recovery_summary_max, remaining["output_tokens"] // 4)
            adaptive = AdaptiveContextPlan(remaining["input_tokens"], remaining["output_tokens"], 1,
                fixed_tokens, recovery_target_tokens, recovery_keep, recovery_summary_max, True,
                "provider_context_overflow")
    state["adaptive_context"] = adaptive.audit() if adaptive is not None else {}
    budget_pressure = bool(adaptive and adaptive.pressure)
    if after_l1_tokens <= budget.soft_line and not history_over and not budget_pressure and not recovery:
        return skip("below_watermark")
    if state["mid_attempts"] >= budget.compact_max_attempts:
        return skip("attempt_budget")
    if state["mid_failures"] >= budget.compact_max_failures:
        return skip("failure_budget")
    if state["summary_calls"] >= budget.summary_max_calls:
        return skip("summary_cost_budget")
    now = time.time()
    last_time = state.get("mid_last_attempt_at")
    if not recovery and isinstance(last_time, (int, float)) and now - last_time < budget.compact_cooldown_seconds:
        return skip("cooldown")
    last_after = state.get("mid_last_after_tokens")
    if (state["mid_successes"] and isinstance(last_after, (int, float))
            and after_l1_tokens - last_after < budget.compact_min_growth_tokens
            and not history_over and not budget_pressure and not recovery):
        return skip("insufficient_growth")
    view_digest = hashlib.sha256(json.dumps([
        messages, [i for i, row in enumerate(messages)
                   if id(row) in history_ids or is_mybot_history_evidence(row)],
        recovery_keep if recovery else adaptive.keep_recent_tokens if budget_pressure else budget.keep_recent_tokens,
    ], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if state.get("mid_no_candidate_digest") == view_digest:
        return skip("no_complete_candidates")
    keep = recovery_keep if recovery else adaptive.keep_recent_tokens if budget_pressure else budget.keep_recent_tokens
    preparation_budget = replace(budget, keep_recent_tokens=keep)
    prepared = prepare_run_compaction(messages, preparation_budget, history=history)
    if prepared is None:
        state["mid_no_candidate_digest"] = view_digest
        return skip("no_complete_candidates")
    source_attempts = state["mid_sources"].get(prepared.source_digest, 0)
    if source_attempts >= 2:
        return skip("source_retry_budget")
    if any(row.get("source_digest") == prepared.source_digest and row.get("reason") in {"mid_turn", "mid_turn_recovered"}
           for row in state["records"]):
        return skip("already_compacted_source")
    from .mybot_compaction_handoff import build_research_handoff
    handoff = build_research_handoff(context)
    if budget_pressure:
        decision, estimates = _adaptive_summary_admission(prepared, messages=messages,
            history=history, budget=budget, plan=adaptive, current_tokens=after_l1_tokens,
            fixed_input_bound=fixed_input_bound, handoff=handoff)
        state["adaptive_context"].update(estimates, admission=decision)
        # Overflow recovery is necessary to resume the rejected request, so
        # optional compression's amortized payback test does not apply. Its
        # finite cost, next-request room and original hard limits still do.
        if recovery and decision == "summary_not_cost_effective":
            decision = "admitted"
            state["adaptive_context"]["admission"] = decision
        if decision != "admitted":
            return skip(decision)
    state["mid_in_progress"] = True
    state["mid_attempted"] = True  # legacy audit field, no longer a gate
    state["mid_attempts"] += 1
    state["mid_last_attempt_at"] = now
    state["mid_sources"][prepared.source_digest] = source_attempts + 1
    state["mid_last_source_digest"] = prepared.source_digest
    state["mid_last_before_tokens"] = after_l1_tokens
    success = False
    try:
        state["summary_last_reason"] = ""
        summary = await summarize_transcript(prepared.source, budget=budget, model=model,
                                             context=context, on_usage=on_usage, final=final,
                                             remaining_tokens=remaining_tokens,
                                             max_summary_tokens=recovery_summary_max if recovery else adaptive.summary_max_tokens if budget_pressure else None,
                                             research_handoff=handoff)
        if not summary:
            return skip(state.get("summary_last_reason") or "summary_unavailable")
        evidence = mybot_history_evidence(summary, speaker="本轮研究交接摘要")
        candidate = list(prepared.retained)
        insert_at = next((i for i, row in enumerate(candidate) if row.get("role") != "system"), len(candidate))
        candidate.insert(insert_at, evidence)
        before_estimate = estimate_mybot_request_tokens(messages, None)
        after_estimate = estimate_mybot_request_tokens(candidate, None)
        if after_estimate >= before_estimate:
            return skip("no_savings")
        from .mybot_transcript_store import append_run_compaction
        record = {"summary": summary, "source": prepared.source,
                  "source_digest": prepared.source_digest,
                  "folded_indexes": list(prepared.folded_indexes),
                  "retained_messages": prepared.retained,
                  "execution_scope": _execution_scope(context),
                  "tokens_before": after_l1_tokens, "reason": "mid_turn"}
        reference = await asyncio.to_thread(append_run_compaction, context, record)
        if not reference:
            return skip("archive_rejected")
        recovery = on_archived(reference, prepared.source) if on_archived else None
        if on_archived and not recovery:
            return skip("recovery_unavailable")
        evidence["content"] += "\n原始协议归档引用：" + str(recovery or reference)
        after_estimate = estimate_mybot_request_tokens(candidate, None)
        if after_estimate >= before_estimate:
            return skip("no_savings")
        messages[:] = candidate
        state["records"].append({"reason": "mid_turn", "reference": str(reference),
                                 "source_digest": prepared.source_digest,
                                 "tokens_before": after_l1_tokens})
        state["mid_successes"] += 1
        # The next request must not inherit the provider usage floor belonging
        # to a pre-compaction view. Schemas are unchanged, so carry their cost
        # through the measured projection delta for the growth watermark.
        state["mid_last_after_tokens"] = max(0, after_l1_tokens - (before_estimate - after_estimate))
        state.pop("upstream_last_input_tokens", None)
        state["mid_last_reason"] = "compacted"
        success = True
        return True
    except asyncio.CancelledError:
        state["mid_last_reason"] = "cancelled"
        raise
    except Exception as exc:
        from .mybot_turn_store import TurnError
        if isinstance(exc, TurnError):
            state["mid_last_reason"] = "execution_revoked"
            raise
        logger.warning("mybot mid-turn compaction skipped", exc_info=True)
        return skip("exception")
    finally:
        state["mid_in_progress"] = False
        if not success:
            state["mid_failures"] += 1
