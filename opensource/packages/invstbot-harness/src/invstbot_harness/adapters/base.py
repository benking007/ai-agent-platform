"""Provider-neutral LLM adapter contract (OpenAI chat message format)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from invstbot_contracts import ToolCall, Usage


class LLMError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False):
        self.status = status
        self.retryable = retryable
        super().__init__(message)


@dataclass(frozen=True)
class LLMResponse:
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = field(default_factory=Usage)
    finish_reason: str = "stop"


class LLMAdapter(Protocol):
    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        tools: list[dict[str, Any]],
    ) -> LLMResponse: ...
