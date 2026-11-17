# -*- coding: utf-8 -*-
"""InvstBot public API v1: versioned aliases over the existing routers.

``/api/v1/<name>/...`` is the public InvstBot contract.  It is served by the
same handlers as the legacy ``/api/<legacy>/...`` paths, which stay mounted
as aliases for existing clients.  Only the prefixes in :data:`V1_ALIASES`
are part of v1; admin and myfund-only endpoints are deliberately absent.

Routes that are natively declared under ``/api/v1`` (``NATIVE_V1_PREFIXES``)
are passed through untouched.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

API_VERSION = "1"
V1_ROOT = "/api/v1"
VERSION_HEADER = b"x-invstbot-api-version"

# public v1 name -> legacy prefix (relative to /api)
V1_ALIASES: Mapping[str, str] = {
    "health": "health",
    "auth": "auth",
    "user": "user",
    "bots": "mybots",
    "bot-search": "mybot-search",
    "bot-shares": "mybot-shares",
    "micro-apps": "mybot/micro-apps",
    "watchlist": "watchlist",
    "instruments": "instruments",
    "search": "search",
    "connectors": "connectors",
    "channels": "channels",
    "shares": "shares",
    "public": "public",
    "artifacts": "artifacts",
    # Routines are the InvstBot name for automation tasks.
    "routines": "automations",
    "hooks": "hooks",
    "service-commands": "service-commands",
}

NATIVE_V1_PREFIXES: tuple[str, ...] = (
    "/api/v1/automations/",
)


def to_legacy_path(path: str) -> str | None:
    """Map a ``/api/v1`` path to the legacy path that serves it, or None."""
    if not path.startswith(V1_ROOT + "/") or path.startswith(NATIVE_V1_PREFIXES):
        return None
    rest = path[len(V1_ROOT) + 1:]
    name, sep, tail = rest.partition("/")
    legacy = V1_ALIASES.get(name)
    if legacy is None:
        return None
    return f"/api/{legacy}{sep}{tail}"


def to_v1_path(path: str) -> str | None:
    """Inverse of :func:`to_legacy_path` for documenting the v1 surface."""
    if not path.startswith("/api/"):
        return None
    rest = path[len("/api/"):]
    best: tuple[str, str] | None = None
    for name, legacy in V1_ALIASES.items():
        if rest == legacy or rest.startswith(legacy + "/"):
            if best is None or len(legacy) > len(best[1]):
                best = (name, legacy)
    if best is None:
        return None
    name, legacy = best
    return f"{V1_ROOT}/{name}{rest[len(legacy):]}"


class ApiV1Middleware:
    """Rewrite v1 paths onto legacy handlers and tag v1 responses."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope.get("path") or ""
        is_v1 = path.startswith(V1_ROOT + "/")
        legacy = to_legacy_path(path) if is_v1 else None
        if legacy is not None:
            scope = dict(scope)
            scope["path"] = legacy
            scope["raw_path"] = legacy.encode("utf-8")
        if not is_v1 or scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def tagged_send(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                headers.append((VERSION_HEADER, API_VERSION.encode()))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, tagged_send)


def v1_openapi(schema: Mapping[str, Any], *, title: str) -> dict[str, Any]:
    """Project a full OpenAPI schema onto the public v1 surface."""
    paths: dict[str, Any] = {}
    for path, item in (schema.get("paths") or {}).items():
        if path.startswith(NATIVE_V1_PREFIXES):
            paths[path] = item
            continue
        v1 = to_v1_path(path)
        if v1 is not None:
            paths[v1] = item
    out = {key: value for key, value in schema.items() if key != "paths"}
    out["info"] = {**dict(schema.get("info") or {}), "title": title, "version": API_VERSION}
    out["paths"] = dict(sorted(paths.items()))
    return out
