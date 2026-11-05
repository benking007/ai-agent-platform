"""Private, bounded per-request context accounting; never log prompt contents.

Estimates describe request components, not invoices. Provider usage is retained
separately and includes every actual attempt (summary, retry and child calls).
No I/O beyond structured application logging runs in the request hot path.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
import hashlib
import json
import logging
import re
import threading
import time
from typing import Any
import uuid

from .agent_runtime_context import estimate_mybot_request_tokens
from .automation_prompt_context import estimate_prompt_tokens

# MyFund's Uvicorn deployment already routes this namespace at INFO. A
# module-named app logger inherits the default root WARNING level there.
logger = logging.getLogger("uvicorn.error.mybot_context_metrics")
AUDIT_KEY = "_mybot_context_audit"
_RECENT_LIMIT = 64


def request_identity(messages: list[dict], tools=None) -> dict:
    """A bounded, private identity for calibrating only the same growing view."""
    serialized = json.dumps([messages, tools], ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), default=str)
    return {"message_count": len(messages), "digest": hashlib.sha256(serialized.encode()).hexdigest()}


def growing_request_usage_floor(state: dict, messages: list[dict], tools=None) -> int:
    """A child's usage or an older unshrunk phase is not this request's floor."""
    previous = state.get("upstream_request_identity")
    value = state.get("upstream_last_input_tokens")
    if not isinstance(previous, dict) or not isinstance(value, int) or isinstance(value, bool):
        return 0
    count = previous.get("message_count")
    if type(count) is not int or count < 1 or count > len(messages):
        return 0
    identity = request_identity(messages[:count], tools)
    return max(0, value) if identity.get("digest") == previous.get("digest") else 0


def _label(value: Any) -> str:
    return re.sub(r"[^a-zA-Z0-9_.:-]", "_", str(value or "unknown"))[:96]


def _mounted_tool_names(tools) -> set[str]:
    names = set()
    for tool in tools or []:
        function = tool.get("function") if isinstance(tool, dict) else None
        name = function.get("name") if isinstance(function, dict) else None
        if isinstance(name, str) and name:
            names.add(name)
    return names


def _tool_label(name: Any, mounted: set[str]) -> str:
    if isinstance(name, str) and name in mounted:
        return _label(name)
    return "unknown_tool"


def _text(value: Any) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def _tokens(value: Any) -> int:
    text = _text(value)
    return (estimate_prompt_tokens(text) * 11 + 9) // 10 if text else 0


def describe_request(messages: list[dict], tools=None, *, history=None) -> dict:
    """Categorize server-bound history without trusting a user-authored prefix.

    The total uses the normal full-request estimator. Component estimates omit
    its fixed request overhead; the remainder is reported as protocol overhead.
    No result, argument, source path, user text or reasoning is returned.
    """
    from . import agent_runtime_context

    history_ids = {id(row) for row in history or []}
    is_history = getattr(agent_runtime_context, "is_mybot_history_evidence", lambda row: False)
    parts = dict.fromkeys(("system", "history", "current_user", "assistant", "reasoning", "tool_arguments", "tool_results", "images"), 0)
    by_tool: dict[str, dict] = {}
    call_names = {}
    mounted = _mounted_tool_names(tools)
    for row in messages:
        for call in row.get("tool_calls") or []:
            if isinstance(call, dict):
                call_names[call.get("id")] = _tool_label((call.get("function") or {}).get("name"), mounted)
    for row in messages:
        role = row.get("role")
        content = row.get("content")
        if isinstance(content, list):
            text_content = []
            for piece in content:
                if isinstance(piece, dict) and piece.get("type") == "image_url":
                    parts["images"] += 8192
                else:
                    text_content.append(piece)
            content = text_content
        bucket = "system" if role in {"system", "developer"} else "assistant"
        if role == "user":
            bucket = "history" if id(row) in history_ids or is_history(row) else "current_user"
        elif role == "tool":
            bucket = "tool_results"
        cost = _tokens(content)
        parts[bucket] += cost
        if role == "tool":
            name = call_names.get(row.get("tool_call_id"), "unknown_tool")
            aggregate = by_tool.setdefault(name, {"results": 0, "tokens_estimate": 0})
            aggregate["results"] += 1
            aggregate["tokens_estimate"] += cost
        parts["reasoning"] += _tokens(row.get("reasoning_content"))
        for call in row.get("tool_calls") or []:
            if isinstance(call, dict):
                parts["tool_arguments"] += _tokens((call.get("function") or {}).get("arguments"))
    parts["schemas"] = _tokens(tools) if tools else 0
    total = estimate_mybot_request_tokens(messages, tools)
    parts["protocol_overhead"] = max(0, total - sum(parts.values()))
    ordered = sorted(by_tool.items(), key=lambda item: (-item[1]["tokens_estimate"], item[0]))
    return {"input_estimate": total, "components": parts, "tool_results": dict(ordered[:32]), "message_count": len(messages)}


@dataclass
class ContextAudit:
    owner: tuple
    lock: threading.RLock = field(default_factory=threading.RLock)
    recent: deque = field(default_factory=lambda: deque(maxlen=_RECENT_LIMIT))
    totals: dict = field(default_factory=lambda: {
        "attempts": 0, "succeeded": 0, "failed": 0, "unknown_usage_attempts": 0,
        "estimated_input": 0, "provider_input": 0, "provider_output": 0,
        "cache_hit_input": 0, "cache_miss_input": 0,
    })
    by_stage: dict = field(default_factory=dict)


def bind_context_audit(context: dict | None) -> ContextAudit | None:
    if not isinstance(context, dict) or context.get("surface") != "mybot_local":
        return None
    owner = tuple(context.get(key) for key in ("user_id", "bot_id", "run_id"))
    audit = context.get(AUDIT_KEY)
    if not isinstance(audit, ContextAudit) or audit.owner != owner:
        audit = context[AUDIT_KEY] = ContextAudit(owner)
    return audit


def projection_metrics(*, raw, after_l1, after_l2, final, tools=None, history=None,
                       clearing=None, compaction=None, fits=True) -> dict:
    stages = {"raw": describe_request(raw, tools, history=history),
              "after_l1": describe_request(after_l1, tools, history=history),
              "after_l2": describe_request(after_l2, tools, history=history),
              "outbound": describe_request(final, tools, history=history)}
    result = {"stages": stages, "fits": bool(fits)}
    if clearing is not None:
        mounted = _mounted_tool_names(tools)
        cleared_tools = Counter(_tool_label(call.tool_name, mounted) for call in clearing.cleared_calls) if clearing.applied else {}
        result["l1"] = {"applied": bool(clearing.applied), "cleared_results": clearing.cleared_count,
                        "chars_freed": clearing.chars_freed, "cleared_tools": dict(cleared_tools)}
        stats = getattr(clearing, "stats", None)
        if isinstance(stats, dict):
            # Candidate names originate in model output. Keep numeric counts
            # but never let an unmounted name become a log label.
            by_tool = {}
            for name, counts in stats.get("by_tool", {}).items():
                by_tool.setdefault(_tool_label(name, mounted), Counter()).update(counts)
            result["l1"]["stats"] = {**stats, "by_tool": by_tool}
    if isinstance(compaction, dict):
        result["l2"] = {key: compaction[key] for key in (
            "mid_attempts", "mid_successes", "mid_failures", "mid_last_reason",
            "mid_last_before_tokens", "mid_last_after_tokens",
        ) if key in compaction}
        adaptive = compaction.get("adaptive_context")
        if isinstance(adaptive, dict):
            numeric = ("remaining_input", "remaining_output", "horizon", "fixed_tokens", "target_tokens",
                "keep_recent_tokens", "summary_max_tokens", "summary_input_estimate", "summary_input_bound",
                "summary_output_reservation", "expected_after_tokens", "next_request_risk_estimate", "expected_input_saving")
            public_stats = {key: adaptive[key] for key in numeric
                            if type(adaptive.get(key)) is int and adaptive[key] >= 0}
            reasons = {"below_target", "insufficient_allowance", "fixed_floor", "cumulative_budget",
                       "source_too_large", "summary_request_too_large", "summary_and_next_request_unaffordable",
                       "summary_not_cost_effective", "admitted", "provider_context_overflow"}
            public_stats.update({key: adaptive[key] for key in ("reason", "admission")
                                 if isinstance(adaptive.get(key), str) and adaptive[key] in reasons})
            if type(adaptive.get("pressure")) is bool:
                public_stats["pressure"] = adaptive["pressure"]
            result["l2"]["adaptive_context"] = public_stats
    return result


def _usage(raw: Any) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    def pick(*keys):
        for key in keys:
            value = raw.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None
    inp = pick("prompt_tokens", "input_tokens", "promptTokens", "input")
    out = pick("completion_tokens", "output_tokens", "completionTokens", "output")
    hit = pick("prompt_cache_hit_tokens", "cached_input_tokens", "cached_tokens")
    if hit is None:
        details = raw.get("prompt_tokens_details")
        value = details.get("cached_tokens") if isinstance(details, dict) else None
        hit = value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None
    miss = pick("prompt_cache_miss_tokens")
    if inp is None and hit is not None and miss is not None:
        inp = hit + miss
    return {"known": inp is not None and out is not None, "input": inp, "output": out,
            "cache_hit_input": hit, "cache_miss_input": miss}


def begin_attempt(context, *, model, messages, tools, stage, attempt_kind, final=False, projection=None, role=None, request_snapshot=None):
    audit = bind_context_audit(context)
    if audit is None:
        return None
    record = {"request_id": uuid.uuid4().hex, "user_id": audit.owner[0], "bot_id": audit.owner[1],
              "run_id": audit.owner[2], "model": _label(model), "stage": _label(stage),
              "role": _label(role or context.get("_agent_role")), "attempt_kind": _label(attempt_kind),
              "final": bool(final), "request": request_snapshot or describe_request(messages, tools),
              "projection": projection, "started": time.monotonic()}
    with audit.lock:
        audit.totals["attempts"] += 1
        audit.totals["estimated_input"] += record["request"]["input_estimate"]
    logger.info("mybot context request started %s", json.dumps({
        key: record[key] for key in ("request_id", "user_id", "bot_id", "run_id", "model",
            "stage", "role", "attempt_kind", "final", "request")
    }, ensure_ascii=False, separators=(",", ":")))
    return audit, record


def finish_attempt(ticket, *, result=None, status="succeeded") -> None:
    if ticket is None:
        return
    audit, record = ticket
    record = {**record, "status": _label(status),
              "duration_ms": round((time.monotonic() - record["started"]) * 1000, 2),
              "usage": _usage(result.get("usage") if isinstance(result, dict) else None)}
    record.pop("started", None)
    usage = record["usage"]
    with audit.lock:
        audit.recent.append(record)
        audit.totals["succeeded" if status == "succeeded" else "failed"] += 1
        audit.totals["unknown_usage_attempts"] += not usage["known"]
        for source, target in (("input", "provider_input"), ("output", "provider_output"),
                               ("cache_hit_input", "cache_hit_input"), ("cache_miss_input", "cache_miss_input")):
            audit.totals[target] += usage[source] or 0
        stages = audit.by_stage.setdefault(record["stage"], {"attempts": 0, "provider_input": 0,
            "provider_output": 0, "estimated_input": 0, "unknown_usage_attempts": 0})
        stages["attempts"] += 1
        stages["provider_input"] += usage["input"] or 0
        stages["provider_output"] += usage["output"] or 0
        stages["estimated_input"] += record["request"]["input_estimate"]
        stages["unknown_usage_attempts"] += not usage["known"]
        totals = dict(audit.totals)
    logger.info("mybot context request %s", json.dumps({**record,
        "aggregation_scope": "context_since_bind_not_durable_run_total", "context_totals": totals},
        ensure_ascii=False, separators=(",", ":")))
