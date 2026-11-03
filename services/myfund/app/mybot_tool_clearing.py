"""Pure L1 projections for MyBot's OpenAI-compatible request messages.

The source transcript/checkpoint is never edited. Only the ``content`` of
complete old tool responses is replaced in a shallow outbound copy. This is a
request-size estimate, not provider usage or point accounting.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from .agent_runtime_context import estimate_mybot_request_tokens

CLEARED_TOOL_RESULT_PREFIX = "[cleared tool_result:"
DEFAULT_CONTEXT_WINDOW = 131_072
DEFAULT_CLEAR_EXCLUDE_TOOLS = (
    "memory", "memo", "goal", "ask_user", "request_user_input", "push_message",
    "update_turn_plan", "mybot_tool_catalog", "mybot_read_observation",
    "read_run_file", "read_child_result", "research_evidence_read",
    "research_record_findings", "research_calculate_model", "expert_call",
    "create", "update", "delete", "save", "send", "set", "remove",
    "cancel", "approve", "reject", "dispatch", "notify", "write",
)


@dataclass(frozen=True)
class ToolClearingSettings:
    enabled: bool = True
    trigger_tokens: int = 50_000
    keep_tool_uses: int = 8
    clear_at_least_chars: int = 8_000
    exclude_tools: tuple[str, ...] = DEFAULT_CLEAR_EXCLUDE_TOOLS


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
        ),
        compact_enabled=_enabled(values.get("MYBOT_CTX_COMPACT")),
        reserve_tokens=reserve,
        keep_recent_tokens=keep,
        compact_at_tokens=_integer(values.get("MYBOT_CTX_COMPACT_AT_TOKENS"), 200_000, 0, 4_000_000),
        lookahead_tokens=_integer(values.get("MYBOT_CTX_LOOKAHEAD_TOKENS"), min(24_000, reserve // 2), 0, 256_000),
        compact_instructions=instructions.strip() or None if isinstance(instructions, str) else None,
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


def clear_tool_results(
    messages: list[dict[str, Any]], settings: ToolClearingSettings, *,
    tools: list[dict[str, Any]] | None = None, estimated_tokens: int | None = None,
    recovery_references: Mapping[str, str] | None = None,
) -> ToolClearingResult:
    """Return an outbound-only projection; no source message is ever changed."""
    untouched = ToolClearingResult(messages)
    if not settings.enabled or not messages:
        return untouched
    estimated = estimate_mybot_request_tokens(messages, tools) if estimated_tokens is None else estimated_tokens
    if estimated <= settings.trigger_tokens:
        return untouched
    indexes = [i for i, message in enumerate(messages) if isinstance(message, dict) and message.get("role") == "tool"]
    keep = max(0, settings.keep_tool_uses)
    retained = set(indexes[-keep:]) if keep else set()
    names = _complete_tool_names(messages)
    projected = None
    freed = 0
    cleared = []
    for index in indexes:
        if index in retained or index not in names:
            continue
        name, identifier = names[index]
        if is_excluded_tool_name(name, settings.exclude_tools):
            continue
        message = messages[index]
        original = _text(message.get("content"))
        if original is None or len(original) < 200 or original.startswith(CLEARED_TOOL_RESULT_PREFIX):
            continue
        reference = (recovery_references or {}).get(identifier)
        recover = (f"原文恢复引用：{reference}。" if isinstance(reference, str) and reference else
                   "如已有归档索引或文件路径，读取原文；否则仅在原权限内按原参数重取只读资料，不重放修改或发送操作。")
        placeholder = (f"{CLEARED_TOOL_RESULT_PREFIX} {name}; originalChars={len(original)}; tool_call_id={identifier}] "
                       + recover)
        released = len(original) - len(placeholder)
        if released <= 0:
            continue
        if projected is None:
            projected = list(messages)
        projected[index] = {**message, "content": placeholder if isinstance(message["content"], str) else [{"type": "text", "text": placeholder}]}
        freed += released
        cleared.append(ClearedToolCall(index, name, identifier, len(original)))
    if projected is None or freed < settings.clear_at_least_chars:
        return untouched
    return ToolClearingResult(projected, len(cleared), freed, True, tuple(cleared))


def apply_context_budget(
    messages: list[dict[str, Any]], budget: ContextBudgetSettings, *,
    tools: list[dict[str, Any]] | None = None, estimated_tokens: int | None = None,
    recovery_references: Mapping[str, str] | None = None,
) -> ContextBudgetResult:
    """Normal L1 first, aggressive keep<=2 beyond the foresight soft line."""
    before = estimate_mybot_request_tokens(messages, tools) if estimated_tokens is None else estimated_tokens
    emergency = bool(messages and budget.clearing.enabled and before > budget.soft_line)
    settings = replace(budget.clearing, trigger_tokens=0,
                       keep_tool_uses=min(2, budget.clearing.keep_tool_uses), clear_at_least_chars=0) if emergency else budget.clearing
    cleared = clear_tool_results(messages, settings, tools=tools, estimated_tokens=before,
                                 recovery_references=recovery_references)
    after = estimate_mybot_request_tokens(cleared.messages, tools) if cleared.applied else before
    return ContextBudgetResult(cleared.messages, emergency, cleared, before, after)
