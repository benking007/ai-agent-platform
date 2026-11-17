"""Administrator budgets resolved once when a micro research run is created.

Settings apply to new runs. Each run keeps its own immutable limits snapshot;
ordinary chat uses its separate configuration namespace.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from .db import _is_mysql_conn, get_conn, transaction_scope
from .time_semantics import format_utc_storage

logger = logging.getLogger(__name__)
MICRO_RESEARCH_CONFIG_KEY = "micro_research_config"

# These same bounds are returned to the administrator UI.
LIMIT_BOUNDS: dict[str, tuple[int, int]] = {
    "max_calls": (1, 1_000),
    "max_repairs": (0, 30),
    "max_seconds": (60, 14_400),
    "max_total_tokens": (10_000, 20_000_000),
    "max_output_tokens": (1_024, 2_000_000),
    "max_context_chars": (10_000, 2_000_000),
    "max_reply_tokens": (1_024, 65_536),
    "max_tool_calls": (1, 32),
}


def _validate_changes(payload: Mapping[str, Any], *, strict: bool = True) -> dict[str, int]:
    if not isinstance(payload, Mapping):
        raise TypeError("微投研预算必须是 JSON 对象")
    unknown = set(payload) - set(LIMIT_BOUNDS)
    if strict and unknown:
        raise ValueError(f"未知微投研预算项: {', '.join(sorted(map(str, unknown)))}")
    changes = {}
    for name, value in payload.items():
        if name not in LIMIT_BOUNDS:
            continue
        # bool is an int subclass; strings and integral floats must not be
        # silently accepted by either direct callers or the HTTP endpoint.
        if type(value) is not int:
            raise TypeError(f"{name} 必须是整数")
        minimum, maximum = LIMIT_BOUNDS[name]
        if not minimum <= value <= maximum:
            raise ValueError(f"{name} 必须在 {minimum}..{maximum} 之间")
        changes[name] = value
    return changes


@dataclass(frozen=True)
class MicroResearchLimits:
    max_calls: int = 150
    max_repairs: int = 8
    max_seconds: int = 3_600
    max_total_tokens: int = 4_000_000
    max_output_tokens: int = 512_000
    max_context_chars: int = 400_000
    max_reply_tokens: int = 32_768
    max_tool_calls: int = 12

    def __post_init__(self) -> None:
        values = _validate_changes(self.to_dict())
        if values["max_output_tokens"] > values["max_total_tokens"]:
            raise ValueError("max_output_tokens 不得大于 max_total_tokens")
        if values["max_reply_tokens"] > values["max_output_tokens"]:
            raise ValueError("max_reply_tokens 不得大于 max_output_tokens")

    def to_dict(self) -> dict[str, int]:
        return asdict(self)

    @classmethod
    def from_dict(
        cls, payload: Mapping[str, Any], *, strict: bool = True
    ) -> MicroResearchLimits:
        """Fill absent fields from defaults and validate the resulting snapshot."""
        return cls(**_validate_changes(payload, strict=strict))


def _read_settings(conn, *, lock: bool = False) -> tuple[MicroResearchLimits, int | None, str | None, str]:
    suffix = " FOR UPDATE" if lock and _is_mysql_conn(conn) else ""
    row = conn.execute(
        "SELECT v, updated_at FROM app_settings WHERE k = ?" + suffix,
        (MICRO_RESEARCH_CONFIG_KEY,),
    ).fetchone()
    if row is None:
        return MicroResearchLimits(), None, None, "default"
    payload = json.loads(row["v"])
    if not isinstance(payload, dict) or not isinstance(payload.get("config"), dict):
        raise ValueError("微投研预算存储内容无效")
    updated_by = payload.get("updated_by")
    if updated_by is not None and type(updated_by) is not int:
        raise ValueError("微投研预算更新人无效")
    return (
        MicroResearchLimits.from_dict(payload["config"]),
        updated_by,
        str(row["updated_at"]) if row["updated_at"] is not None else None,
        "db",
    )


def _document(
    limits: MicroResearchLimits, updated_by: int | None, updated_at: str | None, source: str
) -> dict[str, Any]:
    return {
        "config": limits.to_dict(),
        "defaults": MicroResearchLimits().to_dict(),
        "bounds": {
            name: {"type": "integer", "min": minimum, "max": maximum}
            for name, (minimum, maximum) in LIMIT_BOUNDS.items()
        },
        "source": source,
        "updated_by": updated_by,
        "updated_at": updated_at,
        "effect": {
            "db_updates": "next_micro_research_run",
            "running_runs_unchanged": True,
            "ordinary_chat_unchanged": True,
        },
    }


def get_micro_research_config_document() -> dict[str, Any]:
    """Read without DDL; unavailable or malformed storage uses the new defaults."""
    try:
        with get_conn() as conn:
            return _document(*_read_settings(conn))
    except Exception:
        logger.warning("micro research config read failed; using defaults", exc_info=True)
        return _document(MicroResearchLimits(), None, None, "default")


def get_micro_research_limits() -> MicroResearchLimits:
    """Resolve the current budget for one newly created run, without caching."""
    return MicroResearchLimits.from_dict(get_micro_research_config_document()["config"])


def save_micro_research_config(
    changes: Mapping[str, Any], *, updated_by: int
) -> dict[str, Any]:
    """Merge a partial update against the latest row while holding its lock."""
    raw = _validate_changes(changes)
    if not raw:
        raise ValueError("至少提供一个微投研预算项")
    if type(updated_by) is not int:
        raise TypeError("微投研预算更新人必须是整数")

    # MySQL DDL may implicitly commit; prepare the existing settings table
    # before entering the transaction that protects the read/merge/write.
    from .maintenance import ensure_app_settings_table

    with get_conn() as conn:
        ensure_app_settings_table(conn)

    changed_at = format_utc_storage()
    with transaction_scope() as conn:
        initial = json.dumps({"config": MicroResearchLimits().to_dict(), "updated_by": None})
        # Establish a lockable singleton row even when two administrators save
        # the first setting simultaneously. The no-op update preserves its data.
        conn.execute(
            "INSERT INTO app_settings (k, v, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(k) DO UPDATE SET k = excluded.k",
            (MICRO_RESEARCH_CONFIG_KEY, initial, changed_at),
        )
        try:
            current, _old_by, _old_at, _source = _read_settings(conn, lock=True)
        except (TypeError, ValueError):
            # An administrator must be able to repair malformed persisted
            # JSON. Database/connection errors still abort the transaction.
            logger.warning("invalid stored micro research config; replacing from defaults", exc_info=True)
            current = MicroResearchLimits()
        updated = MicroResearchLimits.from_dict({**current.to_dict(), **raw})
        encoded = json.dumps(
            {"config": updated.to_dict(), "updated_by": updated_by},
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
        conn.execute(
            "UPDATE app_settings SET v = ?, updated_at = ? WHERE k = ?",
            (encoded, changed_at, MICRO_RESEARCH_CONFIG_KEY),
        )
    return _document(updated, updated_by, changed_at, "db")
