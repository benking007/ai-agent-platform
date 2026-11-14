"""Adapter for any OpenAI-compatible ``/chat/completions`` endpoint.

Requires the optional ``httpx`` dependency (``pip install invstbot-harness[openai]``).
"""
from __future__ import annotations

import json
from typing import Any

from invstbot_contracts import ToolCall, Usage

from .base import LLMError, LLMResponse


class OpenAICompatibleAdapter:
    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        timeout_sec: float = 60.0,
        client: Any = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        import httpx

        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key or ""
        self._headers = {"Content-Type": "application/json", **(extra_headers or {})}
        if self._api_key:
            self._headers["Authorization"] = f"Bearer {self._api_key}"
        self._client = client or httpx.AsyncClient(timeout=timeout_sec)
        self._owns_client = client is None

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _scrub(self, text: str) -> str:
        return text.replace(self._api_key, "[REDACTED]") if self._api_key else text

    async def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        import httpx

        body: dict[str, Any] = {"model": model, "messages": messages}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        try:
            response = await self._client.post(self._url, json=body, headers=self._headers)
        except httpx.HTTPError as exc:
            raise LLMError(self._scrub(f"provider request failed: {exc}"), retryable=True) from None
        if response.status_code >= 400:
            raise LLMError(
                self._scrub(f"provider returned HTTP {response.status_code}: {response.text[:300]}"),
                status=response.status_code,
                retryable=response.status_code in (408, 429) or response.status_code >= 500,
            )
        try:
            payload = response.json()
            choice = payload["choices"][0]
            message = choice.get("message") or {}
        except (ValueError, KeyError, IndexError, TypeError):
            raise LLMError("provider returned a malformed completion") from None
        calls = []
        for index, raw in enumerate(message.get("tool_calls") or []):
            function = raw.get("function") or {}
            arguments_text = function.get("arguments") or "{}"
            try:
                arguments = json.loads(arguments_text)
                if not isinstance(arguments, dict):
                    raise ValueError
            except ValueError:
                arguments = {"invalid_json": str(arguments_text)[:500]}
            calls.append(
                ToolCall(
                    id=str(raw.get("id") or f"call-{index}"),
                    name=str(function.get("name") or ""),
                    arguments=arguments,
                )
            )
        usage = payload.get("usage") or {}
        return LLMResponse(
            content=str(message.get("content") or ""),
            tool_calls=tuple(calls),
            usage=Usage(
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                total_tokens=int(usage.get("total_tokens") or 0),
            ),
            finish_reason=str(choice.get("finish_reason") or "stop"),
        )
