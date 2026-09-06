# -*- coding: utf-8 -*-
"""统一时间语义：内部 aware UTC，边界处显式解析与展示。"""
from __future__ import annotations

import re
from datetime import datetime, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import config

UTC = timezone.utc
DEFAULT_DISPLAY_TIMEZONE = "Asia/Shanghai"
_TIMESTAMP_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}"
    r"(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$"
)


def resolve_timezone(value: str | tzinfo | None, *, fallback: str = "UTC") -> tzinfo:
    """Resolve an IANA timezone without inheriting the host timezone."""
    if isinstance(value, tzinfo):
        return value
    name = str(value or fallback).strip() or fallback
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        return ZoneInfo(fallback)


def display_timezone() -> tzinfo:
    """Configured response timezone; invalid configuration fails back explicitly."""
    name = str(
        getattr(config, "DISPLAY_TIMEZONE", DEFAULT_DISPLAY_TIMEZONE)
        or DEFAULT_DISPLAY_TIMEZONE
    ).strip()
    return resolve_timezone(name, fallback=DEFAULT_DISPLAY_TIMEZONE)


def utc_now() -> datetime:
    """Return the current instant as an aware UTC datetime."""
    return datetime.now(UTC)


def ensure_utc(value: datetime, *, naive_timezone: str | tzinfo = UTC) -> datetime:
    """Convert a datetime to aware UTC; naive inputs require an explicit contract."""
    source = value
    if source.tzinfo is None:
        source = source.replace(tzinfo=resolve_timezone(naive_timezone))
    return source.astimezone(UTC)


def parse_timestamp(
    value: Any,
    *,
    naive_timezone: str | tzinfo = UTC,
) -> datetime | None:
    """Parse a supported timestamp into aware UTC.

    Database strings without an offset are UTC by contract. Callers handling a
    legacy local-time source must pass its timezone explicitly.
    """
    if isinstance(value, datetime):
        return ensure_utc(value, naive_timezone=naive_timezone)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or not _TIMESTAMP_RE.fullmatch(text):
        return None
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    return ensure_utc(parsed, naive_timezone=naive_timezone)


def format_utc_storage(value: datetime | None = None) -> str:
    """Format an instant for timezone-neutral DATETIME/TEXT storage."""
    current = value or utc_now()
    return ensure_utc(current).replace(tzinfo=None).isoformat(
        sep=" ", timespec="seconds"
    )


def format_utc_iso(value: datetime | None = None) -> str:
    """Format an instant with an explicit UTC offset for JSON/file storage."""
    return ensure_utc(value or utc_now()).isoformat(timespec="seconds")


def format_timestamp_for_timezone(
    value: str | datetime,
    *,
    timezone_value: str | tzinfo | None = None,
    naive_timezone: str | tzinfo = UTC,
) -> str | None:
    """Convert a timestamp to the configured display timezone.

    The input's separator and fractional-second precision are preserved so API
    field formats remain stable apart from corrected wall time and UTC offset.
    """
    parsed = parse_timestamp(value, naive_timezone=naive_timezone)
    if parsed is None:
        return None
    target = timezone_value or display_timezone()
    localized = parsed.astimezone(resolve_timezone(target))
    raw = value if isinstance(value, str) else value.isoformat()
    separator = "T" if "T" in raw else " "
    fraction = re.search(r"\.([0-9]+)", raw)
    if fraction:
        digits = len(fraction.group(1))
        rendered = localized.isoformat(sep=separator, timespec="microseconds")
        if digits < 6:
            stamp, offset = rendered[:-6], rendered[-6:]
            whole, _, micros = stamp.partition(".")
            rendered = f"{whole}.{micros[:digits]}{offset}"
        return rendered
    return localized.isoformat(sep=separator, timespec="seconds")


def normalize_legacy_local_timestamp(
    value: Any,
    *,
    timezone_value: str | tzinfo = DEFAULT_DISPLAY_TIMEZONE,
) -> Any:
    """Give legacy naive local timestamps an explicit offset without shifting them."""
    if not isinstance(value, str):
        return value
    if value.endswith("Z") or re.search(r"[+-]\d{2}:\d{2}$", value):
        return value
    rendered = format_timestamp_for_timezone(
        value,
        timezone_value=timezone_value,
        naive_timezone=timezone_value,
    )
    return rendered if rendered is not None else value
