"""Compatibility helpers for the :mod:`automation_orchestrator` facade."""

from __future__ import annotations

import sys
from typing import Any


def facade_dependency(name: str, default: Any) -> Any:
    """Honor dependencies patched through the historical facade module."""

    facade = sys.modules.get(f"{__package__}.automation_orchestrator")
    return getattr(facade, name, default) if facade is not None else default
