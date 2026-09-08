"""Default-off feature flags for the D-stage screening consumers."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

SCREEN_BARRIER_ENABLED_ENV = "MYFUND_SCREEN_BARRIER_ENABLED"
SCREEN_CHAT_BINDING_ENABLED_ENV = "MYFUND_SCREEN_CHAT_BINDING_ENABLED"
SCREEN_TASK_ALLOWLIST_ENV = "MYFUND_SCREEN_TASK_ALLOWLIST"
SCREEN_KIND_ALLOWLIST_ENV = "MYFUND_SCREEN_KIND_ALLOWLIST"

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


@dataclass(frozen=True)
class ScreenGateSnapshot:
    """Immutable screening rollout configuration captured from the environment."""

    flag_enabled: bool
    task_allowlist: frozenset[str]
    kind_allowlist: frozenset[str]

    def allows(
        self,
        *,
        task_type: str | None = None,
        template_id: str | None = None,
        execution_kind: str | None = None,
    ) -> bool:
        """Return whether one task/kind is inside this rollout snapshot."""

        if not self.flag_enabled:
            return False
        # A master flag without an explicit rollout target must stay inert.
        if not self.task_allowlist and not self.kind_allowlist:
            return False
        task_identities = {
            value
            for value in (
                _normalized_identity(task_type),
                _normalized_identity(template_id),
            )
            if value
        }
        if self.task_allowlist and self.task_allowlist.isdisjoint(task_identities):
            return False
        kind = _normalized_identity(execution_kind)
        return not self.kind_allowlist or kind in self.kind_allowlist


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


def _normalized_identity(value: str | None) -> str:
    return str(value or "").strip()


def _env_allowlist(
    name: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> frozenset[str]:
    source = os.environ if environ is None else environ
    return frozenset(
        item for raw in str(source.get(name) or "").split(",") if (item := raw.strip())
    )


def _screen_gate_snapshot(
    flag_name: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> ScreenGateSnapshot:
    return ScreenGateSnapshot(
        flag_enabled=_env_bool(flag_name, environ=environ),
        task_allowlist=_env_allowlist(SCREEN_TASK_ALLOWLIST_ENV, environ=environ),
        kind_allowlist=_env_allowlist(SCREEN_KIND_ALLOWLIST_ENV, environ=environ),
    )


def screen_barrier_snapshot(
    *, environ: Mapping[str, str] | None = None
) -> ScreenGateSnapshot:
    """Capture the automation barrier rollout configuration."""

    return _screen_gate_snapshot(SCREEN_BARRIER_ENABLED_ENV, environ=environ)


def screen_chat_binding_snapshot(
    *, environ: Mapping[str, str] | None = None
) -> ScreenGateSnapshot:
    """Capture the chat binding rollout configuration."""

    return _screen_gate_snapshot(SCREEN_CHAT_BINDING_ENABLED_ENV, environ=environ)


def screen_barrier_enabled(
    *,
    task_type: str | None = None,
    template_id: str | None = None,
    execution_kind: str | None = None,
    snapshot: ScreenGateSnapshot | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Whether the D2 automation stage barrier may consume this task."""

    gate = snapshot or screen_barrier_snapshot(environ=environ)
    return gate.allows(
        task_type=task_type,
        template_id=template_id,
        execution_kind=execution_kind,
    )


def screen_chat_binding_enabled(
    *,
    task_type: str | None = None,
    template_id: str | None = None,
    execution_kind: str | None = None,
    snapshot: ScreenGateSnapshot | None = None,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Whether the D3 chat candidate binding may consume this task."""

    gate = snapshot or screen_chat_binding_snapshot(environ=environ)
    return gate.allows(
        task_type=task_type,
        template_id=template_id,
        execution_kind=execution_kind,
    )


__all__ = [
    "SCREEN_BARRIER_ENABLED_ENV",
    "SCREEN_CHAT_BINDING_ENABLED_ENV",
    "SCREEN_KIND_ALLOWLIST_ENV",
    "SCREEN_TASK_ALLOWLIST_ENV",
    "ScreenGateSnapshot",
    "screen_barrier_enabled",
    "screen_barrier_snapshot",
    "screen_chat_binding_enabled",
    "screen_chat_binding_snapshot",
]
