"""Deterministic adapter for tests, demos and keyless self-hosting."""
from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from .base import LLMResponse

Script = Callable[[list[dict[str, Any]], list[dict[str, Any]]], LLMResponse | Awaitable[LLMResponse]]


class ScriptedAdapter:
    """Replays fixed responses in order, or delegates each turn to a function."""

    def __init__(self, script: Sequence[LLMResponse] | Script) -> None:
        self._script = script
        self._index = 0
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        self.calls.append({"messages": list(messages), "model": model, "tools": list(tools)})
        if callable(self._script):
            result = self._script(messages, tools)
            return await result if inspect.isawaitable(result) else result
        if self._index >= len(self._script):
            return LLMResponse(content="", finish_reason="script_exhausted")
        response = self._script[self._index]
        self._index += 1
        return response
