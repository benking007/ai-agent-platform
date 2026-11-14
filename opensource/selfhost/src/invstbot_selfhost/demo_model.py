"""Keyless demo model: a rule-based stand-in for an LLM.

It exercises the real harness path (tool calls, approvals, events) so the
stack is usable before any API key is configured. Replace it by adding a
provider (BYOK) or setting ``INVSTBOT_PLATFORM_LLM_*``.
"""
from __future__ import annotations

import json
import re
from typing import Any

from invstbot_contracts import ToolCall, Usage
from invstbot_harness import LLMResponse

from .market import UNIVERSE

_SYMBOL_RE = re.compile(r"\b[A-Za-z0-9]{2,8}\.[A-Za-z]{2,3}\b")
_ADD_RE = re.compile(r"(?i)(\badd\b|加入|加自选|添加|关注)")
_REMOVE_RE = re.compile(r"(?i)(\bremove\b|删除|移出|取消关注)")
_WATCH_RE = re.compile(r"(?i)(watchlist|自选)")
_HISTORY_RE = re.compile(r"(?i)(trend|history|走势|历史|最近)")

DEMO_FOOTER = (
    "\n\n> Demo model with mock data — not investment advice. "
    "Add your own model key in Settings for real answers."
)


def _symbols_in(text: str) -> list[str]:
    found = [m.group(0).upper() for m in _SYMBOL_RE.finditer(text)]
    lowered = text.lower()
    for item in UNIVERSE:
        if item.name.lower() in lowered or item.symbol.split(".")[0].lower() in lowered.split():
            found.append(item.symbol)
    return list(dict.fromkeys(found))[:3]


def _tokens(messages: list[dict[str, Any]]) -> Usage:
    prompt = sum(len(str(m.get("content") or "")) for m in messages) // 4
    return Usage(prompt_tokens=prompt, completion_tokens=60, total_tokens=prompt + 60)


def _plan(text: str, available: set[str]) -> list[ToolCall]:
    symbols = _symbols_in(text)
    calls: list[tuple[str, dict[str, Any]]] = []
    if symbols and _REMOVE_RE.search(text) and _WATCH_RE.search(text):
        calls = [("watchlist_remove", {"symbol": s}) for s in symbols]
    elif symbols and _ADD_RE.search(text):
        calls = [("watchlist_add", {"symbol": s}) for s in symbols]
    elif _WATCH_RE.search(text):
        calls = [("watchlist_list", {})]
    elif symbols:
        calls = [("market_quote", {"symbol": s}) for s in symbols]
        if _HISTORY_RE.search(text):
            calls.append(("market_history", {"symbol": symbols[0], "days": 20}))
    elif text.strip():
        calls = [("instrument_search", {"query": text.strip()[:32]})]
    return [
        ToolCall(id=f"demo-{i}", name=name, arguments=args)
        for i, (name, args) in enumerate(calls)
        if name in available
    ]


def _describe(name: str, content: str) -> str:
    try:
        data = json.loads(content)
    except ValueError:
        return f"- `{name}`: {content[:200]}"
    if name == "market_quote" and isinstance(data, dict) and "price" in data:
        sign = "+" if data["change_pct"] >= 0 else ""
        return (f"- **{data['name']}** (`{data['symbol']}`): {data['price']} {data['currency']}, "
                f"{sign}{data['change_pct']}% vs previous close ({data['as_of']})")
    if name == "market_history" and isinstance(data, dict) and "summary" in data:
        s = data["summary"]
        return (f"- `{data['symbol']}` over {len(data['points'])} days: {s['first']} → {s['last']} "
                f"({s['change_pct']}%), range {s['low']}–{s['high']}")
    if name == "watchlist_list" and isinstance(data, dict):
        if not data.get("symbols"):
            return "- Your watchlist is empty."
        rows = [f"`{q['symbol']}` {q.get('price', '—')}" for q in data.get("quotes", [])]
        return "- Watchlist: " + ", ".join(rows)
    if name in {"watchlist_add", "watchlist_remove"} and isinstance(data, dict):
        verb = "Added" if name == "watchlist_add" else "Removed"
        return f"- {verb} `{data.get('symbol')}`" if data.get("ok") else f"- Could not update: {data.get('error', 'not found')}"
    if name == "instrument_search" and isinstance(data, list):
        if not data:
            return "- No matching instruments."
        return "- Matches: " + ", ".join(f"`{i['symbol']}` {i['name']}" for i in data[:8])
    if isinstance(data, dict) and data.get("error"):
        return f"- `{name}` failed: {data['error']}"
    return f"- `{name}`: {content[:200]}"


class DemoInvestModel:
    async def complete(self, messages: list[dict[str, Any]], *, model: str,
                       tools: list[dict[str, Any]]) -> LLMResponse:
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        tail = messages[last_user + 1:]
        usage = _tokens(messages)
        if not tail:
            available = {t["function"]["name"] for t in tools}
            calls = _plan(messages[last_user]["content"], available)
            if calls:
                return LLMResponse(content="Looking that up.", tool_calls=tuple(calls),
                                   usage=usage, finish_reason="tool_calls")
            return LLMResponse(
                content=("I can quote instruments, show recent trends and manage your watchlist. "
                         "Try “ACME.US 最近走势” or “add GOLD.ETF to my watchlist”." + DEMO_FOOTER),
                usage=usage,
            )
        names = {}
        for message in tail:
            for call in message.get("tool_calls") or []:
                names[call["id"]] = call["function"]["name"]
        lines = [
            _describe(names.get(m.get("tool_call_id"), "tool"), m.get("content") or "")
            for m in tail if m["role"] == "tool"
        ]
        return LLMResponse(content="\n".join(lines) + DEMO_FOOTER, usage=usage)
