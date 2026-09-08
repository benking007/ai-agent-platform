"""Compatibility resolution for collaborators moved behind legacy facades."""

from __future__ import annotations

import sys
from typing import Any, TypeVar

T = TypeVar("T")


def resolve_facade_dependency(
    facade_module: str,
    name: str,
    current: T,
    original: Any,
) -> T:
    """Resolve patches on either side of an extraction boundary.

    A changed legacy facade value wins.  Otherwise the implementation's current
    global is returned, so an untouched re-export cannot mask a direct patch on
    the implementation module.
    """

    facade = sys.modules.get(facade_module)
    facade_value = (
        getattr(facade, name, original) if facade is not None else original
    )
    return facade_value if facade_value is not original else current
