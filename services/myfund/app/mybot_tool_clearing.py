"""Pure L1 projections for MyBot's OpenAI-compatible request messages.

The source transcript/checkpoint is never edited. Only the ``content`` of
complete old tool responses is replaced in a shallow outbound copy. This is a
request-size estimate, not provider usage or point accounting.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from .agent_runtime_context import estimate_mybot_request_tokens

CLEARED_TOOL_RESULT_PREFIX = "[cleared tool_result:"
EVIDENCE_READ_TOOLS = frozenset({"read_run_file", "research_evidence_read", "mybot_read_observation"})
DEFAULT_CONTEXT_WINDOW = 131_072
DEFAULT_CLEAR_EXCLUDE_TOOLS = (
    "memory", "memo", "goal", "ask_user", "request_user_input", "push_message",
    "update_turn_plan", "mybot_tool_catalog", "mybot_read_observation",
    "read_run_file", "read_child_result", "research_evidence_read",
    "research_record_findings", "research_calculate_model", "expert_call",
    "create", "update", "delete", "save", "send", "set", "remove",
    "cancel", "approve", "reject", "dispatch", "notify", "write",
)
# These results were formerly permanent exemptions. Only the run-local planner
# may consider them without a reference; an outbound replacement requires a
# successfully registered original. Unknown dispatch/mutating tools stay pinned.
RECOVERABLE_RESULT_TOOLS = frozenset({
    "read_run_file", "read_child_result", "mybot_read_observation", "research_evidence_read",
    "research_calculate_model", "expert_call", "dispatch_subagent", "dispatch_to_expert",
    "call_agent", "call_agents",
})


@dataclass(frozen=True)
class ToolClearingSettings:
    enabled: bool = True
    trigger_tokens: int = 50_000
    keep_tool_uses: int = 8
    clear_at_least_chars: int = 8_000
    exclude_tools: tuple[str, ...] = DEFAULT_CLEAR_EXCLUDE_TOOLS
    allow_recoverable_default_exclusions: bool = True


@dataclass(frozen=True)
class ContextBudgetSettings:
    context_window: int
    clearing: ToolClearingSettings
    compact_enabled: bool = True
    reserve_tokens: int = 32_768
    keep_recent_tokens: int = 26_214
    compact_at_tokens: int = 200_000
    lookahead_tokens: int = 16_384
    compact_instructions: str | None = None
    history_tokens: int = 19_660
    compact_min_growth_tokens: int = 4_096
    compact_cooldown_seconds: int = 5
    compact_max_attempts: int = 8
    compact_max_failures: int = 3
    summary_max_calls: int = 12
    summary_max_input_tokens: int = 262_144
    summary_max_output_tokens: int = 16_384
    adaptive_enabled: bool = True

    @property
    def effective_compact_line(self) -> int:
        available = max(1, self.context_window - self.reserve_tokens)
        return min(available, self.compact_at_tokens) if self.compact_at_tokens else available

    @property
    def soft_line(self) -> int:
        return max(0, self.effective_compact_line - self.lookahead_tokens)


@dataclass(frozen=True)
class ClearedToolCall:
    message_index: int
    tool_name: str
    tool_call_id: str
    original_chars: int


@dataclass(frozen=True)
class ToolClearingResult:
    messages: list[dict[str, Any]]
    cleared_count: int = 0
    chars_freed: int = 0
    applied: bool = False
    cleared_calls: tuple[ClearedToolCall, ...] = ()
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ContextBudgetResult:
    messages: list[dict[str, Any]]
    emergency: bool
    cleared: ToolClearingResult
    tokens_before: int
    tokens_after: int


def _integer(value: Any, fallback: int, low: int, high: int) -> int:
    try:
        if value is None or value == "" or isinstance(value, bool):
            return fallback
        if isinstance(value, float) and not math.isfinite(value):
            return fallback
        return min(high, max(low, int(value)))
    except (TypeError, ValueError, OverflowError):
        return fallback


def _enabled(value: Any, default: bool = True) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() not in {"off", "0", "false", "no"}


def _has_explicit_excludes(value: Any) -> bool:
    items = value.split(",") if isinstance(value, str) else value
    return isinstance(items, Sequence) and any(isinstance(item, str) and item.strip() for item in items)


def _excludes(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, Sequence):
        values = value
    else:
        return DEFAULT_CLEAR_EXCLUDE_TOOLS
    parsed = tuple(str(item).strip() for item in values if isinstance(item, str) and item.strip())
    return parsed or DEFAULT_CLEAR_EXCLUDE_TOOLS


def resolve_context_budget_settings(
    context_window: int, values: Mapping[str, Any] | None = None,
) -> ContextBudgetSettings:
    """Resolve trusted config overrides; no env/file/DB writes or model calls.

    ``values`` accepts config's ``MYBOT_CTX_*`` keys for isolated tests. Missing
    or ``None`` auto-scaled settings retain the documented window defaults.
    Explicit zero keeps its documented meaning for compact-at/lookahead.
    """
    if values is None:
        from . import config
        values = vars(config)
    window = _integer(context_window, DEFAULT_CONTEXT_WINDOW, 1, 4_000_000)
    auto_trigger = min(150_000, max(50_000, window * 15 // 100))
    reserve = min(_integer(values.get("MYBOT_CTX_COMPACT_RESERVE_TOKENS"), 48_000, 0, 256_000), window // 4)
    keep = min(_integer(values.get("MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS"), 32_000, 0, 200_000), window // 5)
    instructions = values.get("MYBOT_CTX_COMPACT_INSTRUCTIONS")
    return ContextBudgetSettings(
        context_window=window,
        clearing=ToolClearingSettings(
            enabled=_enabled(values.get("MYBOT_CTX_CLEAR")),
            trigger_tokens=_integer(values.get("MYBOT_CTX_CLEAR_TRIGGER_TOKENS"), auto_trigger, 0, 4_000_000),
            keep_tool_uses=_integer(values.get("MYBOT_CTX_CLEAR_KEEP_TOOL_USES"), 8, 0, 100),
            clear_at_least_chars=_integer(values.get("MYBOT_CTX_CLEAR_AT_LEAST_CHARS"), 8_000, 0, 10_000_000),
            exclude_tools=_excludes(values.get("MYBOT_CTX_CLEAR_EXCLUDE")),
            allow_recoverable_default_exclusions=not _has_explicit_excludes(values.get("MYBOT_CTX_CLEAR_EXCLUDE")),
        ),
        compact_enabled=_enabled(values.get("MYBOT_CTX_COMPACT")),
        reserve_tokens=reserve,
        keep_recent_tokens=keep,
        compact_at_tokens=_integer(values.get("MYBOT_CTX_COMPACT_AT_TOKENS"), 200_000, 0, 4_000_000),
        lookahead_tokens=_integer(values.get("MYBOT_CTX_LOOKAHEAD_TOKENS"), min(24_000, reserve // 2), 0, 256_000),
        compact_instructions=instructions.strip() or None if isinstance(instructions, str) else None,
        history_tokens=min(window // 2, _integer(values.get("MYBOT_CTX_HISTORY_TOKENS"), min(24_000, window * 15 // 100), 0, 200_000)),
        compact_min_growth_tokens=_integer(values.get("MYBOT_CTX_COMPACT_MIN_GROWTH_TOKENS"), min(4_096, max(256, window // 32)), 0, 200_000),
        compact_cooldown_seconds=_integer(values.get("MYBOT_CTX_COMPACT_COOLDOWN_SECONDS"), 5, 0, 300),
        compact_max_attempts=_integer(values.get("MYBOT_CTX_COMPACT_MAX_ATTEMPTS"), 8, 1, 64),
        compact_max_failures=_integer(values.get("MYBOT_CTX_COMPACT_MAX_FAILURES"), 3, 1, 16),
        summary_max_calls=_integer(values.get("MYBOT_CTX_COMPACT_MAX_MODEL_CALLS"), 12, 1, 64),
        summary_max_input_tokens=_integer(values.get("MYBOT_CTX_COMPACT_MAX_INPUT_TOKENS"), window * 2, 1, 8_000_000),
        summary_max_output_tokens=_integer(values.get("MYBOT_CTX_COMPACT_MAX_OUTPUT_TOKENS"), 16_384, 1, 262_144),
        adaptive_enabled=_enabled(values.get("MYBOT_CTX_ADAPTIVE")),
    )


def is_excluded_tool_name(name: str, excludes: Sequence[str]) -> bool:
    name = name.casefold()
    return any(name == term or name.startswith(term + "_") or name.endswith("_" + term)
               or "__" + term in name or "_" + term + "_" in name
               for raw in excludes if (term := raw.strip().casefold()))


def _complete_tool_names(messages: list[dict[str, Any]]) -> dict[int, tuple[str, str]]:
    """Bind names from actual calls, never strings inside a response/user turn."""
    names = {}
    identifiers: Counter[str] = Counter()
    for message in messages:
        calls = message.get("tool_calls") if isinstance(message, dict) and message.get("role") == "assistant" else None
        if isinstance(calls, list):
            identifiers.update(call["id"] for call in calls if isinstance(call, dict) and isinstance(call.get("id"), str))
    for index, message in enumerate(messages):
        if not isinstance(message, dict) or message.get("role") != "assistant":
            continue
        calls = message.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            continue
        expected = {}
        for call in calls:
            if not isinstance(call, dict):
                break
            identifier, function = call.get("id"), call.get("function")
            name = function.get("name") if isinstance(function, dict) else None
            if not isinstance(identifier, str) or not identifier or identifier in expected or identifiers[identifier] != 1 or not isinstance(name, str) or not name:
                break
            expected[identifier] = name
        else:
            end = index + 1
            returned = []
            while end < len(messages) and isinstance(messages[end], dict) and messages[end].get("role") == "tool":
                returned.append(messages[end].get("tool_call_id"))
                end += 1
            if len(returned) == len(expected) and all(isinstance(key, str) for key in returned) and len(set(returned)) == len(returned) and set(returned) == set(expected):
                names.update({position: (expected[identifier], identifier)
                              for position, identifier in zip(range(index + 1, end), returned)})
    return names


def _text(content: Any) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list) and content and all(isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str) for part in content):
        return "\n".join(part["text"] for part in content)
    # Images/unknown multipart blocks must not be accidentally removed.
    return None


def _receipt(text: str) -> str:
    """Keep execution outcome scalars, never promote result text to authority."""
    if len(text) > 256_000:
        return ""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return ""
    if not isinstance(data, dict):
        return ""
    receipt = {key: value for key in ("ok", "status", "success", "call_id", "task_id", "run_id")
               if (value := data.get(key)) is not None
               and isinstance(value, (str, int, bool)) and len(str(value)) <= 160}
    return " receipt=" + json.dumps(receipt, ensure_ascii=False, separators=(",", ":")) if receipt else ""


def clear_tool_results(
    messages: list[dict[str, Any]], settings: ToolClearingSettings, *,
    tools: list[dict[str, Any]] | None = None, estimated_tokens: int | None = None,
    recovery_references: Mapping[str, str] | None = None,
    delivered_read_receipts: Mapping[str, str | None] | None = None,
    require_recovery: bool = False, plan_recovery: bool = False,
) -> ToolClearingResult:
    """Project old results, with a private candidate phase for run-owned storage.

    ``plan_recovery`` returns the ORIGINAL messages and candidate call IDs only;
    it must never publish an unreadable placeholder. ``require_recovery`` makes
    actual outbound clearing conditional on a confirmed recovery reference.
    """
    stats = {"attempted": False, "reason": "disabled" if not settings.enabled else "empty",
             "candidates": 0, "candidate_chars": 0, "cleared": 0, "chars_freed": 0,
             "skips": {}, "by_tool": {}}
    def unchanged(reason):
        stats["reason"] = reason
        return ToolClearingResult(messages, stats=stats)
    if not settings.enabled or not messages:
        return unchanged(stats["reason"])
    estimated = estimate_mybot_request_tokens(messages, tools) if estimated_tokens is None else estimated_tokens
    if estimated <= settings.trigger_tokens:
        return unchanged("below_trigger")
    stats["attempted"] = True
    indexes = [i for i, message in enumerate(messages) if isinstance(message, dict) and message.get("role") == "tool"]
    keep = max(0, settings.keep_tool_uses)
    retained = set(indexes[-keep:]) if keep else set()
    names = _complete_tool_names(messages)
    projected = None
    freed = 0
    candidates = []
    cleared = []
    def skip(reason, name=None, chars=0):
        stats["skips"][reason] = stats["skips"].get(reason, 0) + 1
        if name:
            row = stats["by_tool"].setdefault(name, {"candidates": 0, "cleared": 0, "chars_freed": 0, "retained_chars": 0})
            row["retained_chars"] += chars
    for index in indexes:
        if index not in names:
            skip("incomplete_protocol")
            continue
        name, identifier = names[index]
        original = _text(messages[index].get("content"))
        if index in retained:
            skip("recent", name, len(original or ""))
            continue
        if original is None or len(original) < 200 or original.startswith(CLEARED_TOOL_RESULT_PREFIX):
            skip("nontext_small_or_already_cleared", name, len(original or ""))
            continue
        delivered_receipt = (delivered_read_receipts or {}).get(identifier)
        if delivered_read_receipts is not None:
            if identifier in delivered_read_receipts and not delivered_receipt:
                skip("read_not_delivered", name, len(original))
                continue
            if "[结果已落盘]" in original:
                # Keep the existing first-read pointer reachable. Archiving a
                # preview of an archive creates observation/file alias chains.
                skip("existing_file_pointer", name, len(original))
                continue
        reference = (recovery_references or {}).get(identifier)
        has_reference = bool(delivered_receipt) or (isinstance(reference, str) and bool(reference.strip()))
        recoverable = name.casefold() in RECOVERABLE_RESULT_TOOLS
        # Explicit operator exclusions remain absolute. Only the known default
        # exemptions can be relaxed after obtaining a run-owned original.
        excluded = is_excluded_tool_name(name, settings.exclude_tools)
        if excluded and not (recoverable and settings.allow_recoverable_default_exclusions
                             and settings.exclude_tools == DEFAULT_CLEAR_EXCLUDE_TOOLS
                             and (plan_recovery or has_reference)):
            skip("excluded", name, len(original))
            continue
        if not plan_recovery and not has_reference and (require_recovery or recoverable):
            skip("recovery_unavailable", name, len(original))
            continue
        call = ClearedToolCall(index, name, identifier, len(original))
        candidates.append(call)
        stats["candidates"] += 1
        stats["candidate_chars"] += len(original)
        row = stats["by_tool"].setdefault(name, {"candidates": 0, "cleared": 0, "chars_freed": 0, "retained_chars": 0})
        row["candidates"] += 1
        if plan_recovery:
            continue
        header = f"{CLEARED_TOOL_RESULT_PREFIX} {name}; originalChars={len(original)}; tool_call_id={identifier}]"
        if delivered_receipt:
            placeholder = header + " " + delivered_receipt
        else:
            recover = (f"原文恢复引用：{reference}。" if has_reference else
                       "完整资料仍保留在当前运行记录；无确定恢复引用时不得凭此占位重做原工具操作。")
            placeholder = (header + _receipt(original) + " 已读材料已归档，沿用已提取事实；不要仅因占位重复读取。"
                           + recover + "仅确需核对尚未掌握的细节时读取该档案；禁止重新分派或重放原操作。")
        released = len(original) - len(placeholder)
        if released <= 0:
            skip("no_net_savings", name, len(original))
            continue
        if projected is None:
            projected = list(messages)
        message = messages[index]
        projected[index] = {**message, "content": placeholder if isinstance(message["content"], str) else [{"type": "text", "text": placeholder}]}
        freed += released
        cleared.append(call)
        row["cleared"] += 1
        row["chars_freed"] += released
    if plan_recovery:
        stats["reason"] = "planned" if candidates else "no_candidates"
        return ToolClearingResult(messages, cleared_calls=tuple(candidates), stats=stats)
    if projected is None or freed < settings.clear_at_least_chars:
        for row in stats["by_tool"].values():
            row["cleared"] = row["chars_freed"] = 0
        return unchanged("below_minimum_release" if projected is not None else "no_candidates")
    stats.update(reason="applied", cleared=len(cleared), chars_freed=freed)
    return ToolClearingResult(projected, len(cleared), freed, True, tuple(cleared), stats)


def apply_context_budget(
    messages: list[dict[str, Any]], budget: ContextBudgetSettings, *,
    tools: list[dict[str, Any]] | None = None, estimated_tokens: int | None = None,
    recovery_references: Mapping[str, str] | None = None,
    delivered_read_receipts: Mapping[str, str | None] | None = None,
    require_recovery: bool = False, plan_recovery: bool = False,
) -> ContextBudgetResult:
    """Normal L1 first, aggressive keep<=2 beyond the foresight soft line."""
    before = estimate_mybot_request_tokens(messages, tools) if estimated_tokens is None else estimated_tokens
    emergency = bool(messages and budget.clearing.enabled and before > budget.soft_line)
    settings = replace(budget.clearing, trigger_tokens=0,
                       keep_tool_uses=min(2, budget.clearing.keep_tool_uses), clear_at_least_chars=0) if emergency else budget.clearing
    cleared = clear_tool_results(messages, settings, tools=tools, estimated_tokens=before,
                                 recovery_references=recovery_references,
                                 delivered_read_receipts=delivered_read_receipts,
                                 require_recovery=require_recovery, plan_recovery=plan_recovery)
    after = estimate_mybot_request_tokens(cleared.messages, tools) if cleared.applied else before
    return ContextBudgetResult(cleared.messages, emergency, cleared, before, after)
