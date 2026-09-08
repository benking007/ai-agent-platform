"""Default-off feature flags for the D-stage screening consumers."""

from __future__ import annotations

import os
from collections.abc import Mapping

SCREEN_BARRIER_ENABLED_ENV = "MYFUND_SCREEN_BARRIER_ENABLED"
SCREEN_CHAT_BINDING_ENABLED_ENV = "MYFUND_SCREEN_CHAT_BINDING_ENABLED"

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def _env_bool(
    name: str,
    *,
    default: bool = False,
    environ: Mapping[str, str] | None = None,
) -> bool:
    source = os.environ if environ is None else environ
    value = source.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in _TRUE_VALUES


def screen_barrier_enabled(*, environ: Mapping[str, str] | None = None) -> bool:
    """Whether the D2 automation stage barrier may be consumed."""

    return _env_bool(SCREEN_BARRIER_ENABLED_ENV, environ=environ)


def screen_chat_binding_enabled(*, environ: Mapping[str, str] | None = None) -> bool:
    """Whether the D3 chat candidate binding may be consumed."""

    return _env_bool(SCREEN_CHAT_BINDING_ENABLED_ENV, environ=environ)


__all__ = [
    "SCREEN_BARRIER_ENABLED_ENV",
    "SCREEN_CHAT_BINDING_ENABLED_ENV",
    "screen_barrier_enabled",
    "screen_chat_binding_enabled",
]
