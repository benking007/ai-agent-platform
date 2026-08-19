"""Shared helpers for dashboard API routers."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from fastapi.responses import JSONResponse


SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def error_response(error: str, status_code: int = 500, **extra) -> JSONResponse:
    payload = {"error": error}
    payload.update(extra)
    return JSONResponse(payload, status_code=status_code)


def internal_error(logger: logging.Logger, message: str, *args, error: Exception | None = None) -> JSONResponse:
    if error is not None:
        logger.error(message, *args, exc_info=(type(error), error, error.__traceback__))
    else:
        logger.error(message, *args)
    return error_response("internal_server_error", 500)


def is_safe_name(value: str, *, max_len: int = 128) -> bool:
    return bool(value and len(value) <= max_len and SAFE_NAME_RE.fullmatch(value))


def safe_child_path(base: Path, *parts: str) -> Path | None:
    base_resolved = base.resolve()
    target = base_resolved.joinpath(*parts).resolve()
    if not (target == base_resolved or target.is_relative_to(base_resolved)):
        return None
    return target


def read_text_prefix(path: Path, limit: int, *, encoding: str = "utf-8") -> tuple[str, bool]:
    """Read at most limit+1 chars so callers can report whether truncation happened."""
    with path.open("r", encoding=encoding, errors="replace") as f:
        content = f.read(limit + 1)
    return content[:limit], len(content) > limit
