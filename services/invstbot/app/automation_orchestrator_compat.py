"""Compatibility helpers for the :mod:`automation_orchestrator` facade."""

from __future__ import annotations

import sys
from typing import Any

from .facade_compat import resolve_facade_dependency


_ORIGINAL_NOT_GIVEN = object()


def facade_dependency(
    name: str,
    current: Any,
    original: Any = _ORIGINAL_NOT_GIVEN,
) -> Any:
    """Honor dependencies patched through the historical facade module."""

    if original is not _ORIGINAL_NOT_GIVEN:
        return resolve_facade_dependency(
            f"{__package__}.automation_orchestrator",
            name,
            current,
            original,
        )
    facade = sys.modules.get(f"{__package__}.automation_orchestrator")
    return getattr(facade, name, current) if facade is not None else current
