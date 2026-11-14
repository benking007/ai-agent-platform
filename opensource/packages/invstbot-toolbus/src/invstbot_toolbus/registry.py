"""Tool registry: descriptors plus async handlers."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from invstbot_contracts import ToolAccess, ToolDescriptor, ToolPolicy

from .policy import tool_visible

if TYPE_CHECKING:
    from .bus import ToolContext

Handler = Callable[[dict[str, Any], "ToolContext"], Awaitable[Any]]


@dataclass(frozen=True)
class Tool:
    descriptor: ToolDescriptor
    handler: Handler = field(compare=False)

    @property
    def name(self) -> str:
        return self.descriptor.name


def object_schema(
    properties: dict[str, Any] | None = None, required: list[str] | None = None
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties or {},
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def add(self, descriptor: ToolDescriptor, handler: Handler) -> Tool:
        if descriptor.name in self._tools:
            raise ValueError(f"tool already registered: {descriptor.name}")
        if descriptor.parameters.get("type") != "object":
            raise ValueError(f"tool parameters must be an object schema: {descriptor.name}")
        tool = Tool(descriptor=descriptor, handler=handler)
        self._tools[descriptor.name] = tool
        return tool

    def tool(
        self,
        name: str,
        description: str,
        parameters: dict[str, Any] | None = None,
        *,
        access: ToolAccess | str = ToolAccess.READ,
        external: bool = False,
        credential_scope: str | None = None,
        timeout_sec: float | None = None,
    ) -> Callable[[Handler], Handler]:
        """Decorator form of :meth:`add`."""

        def decorate(handler: Handler) -> Handler:
            self.add(
                ToolDescriptor(
                    name=name,
                    description=description,
                    parameters=parameters or object_schema(),
                    access=ToolAccess(access),
                    external=external,
                    credential_scope=credential_scope,
                    timeout_sec=timeout_sec,
                ),
                handler,
            )
            return handler

        return decorate

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def descriptors(self, policy: ToolPolicy | None = None) -> list[ToolDescriptor]:
        return [
            tool.descriptor
            for tool in self._tools.values()
            if policy is None or tool_visible(tool.descriptor, policy)
        ]

    def openai_tools(self, policy: ToolPolicy | None = None) -> list[dict[str, Any]]:
        return [descriptor.openai_tool() for descriptor in self.descriptors(policy)]
