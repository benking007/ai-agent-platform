# -*- coding: utf-8 -*-
"""Stable mybot run failure codes for client UX (billing, recharge, etc.)."""
from __future__ import annotations

from typing import Any, Mapping

FAILURE_INSUFFICIENT_POINTS = "insufficient_points"


def failure_code_from_error(error: str) -> str:
    text = str(error or "").strip()
    if not text:
        return ""
    head = text.split(":", 1)[0].strip().lower()
    if head == FAILURE_INSUFFICIENT_POINTS:
        return FAILURE_INSUFFICIENT_POINTS
    return ""


def failure_code_for_run(*, status: str = "", error: str = "") -> str:
    if str(status or "").strip().lower() == FAILURE_INSUFFICIENT_POINTS:
        return FAILURE_INSUFFICIENT_POINTS
    return failure_code_from_error(error)


def failure_code_from_envelope(envelope: Mapping[str, Any] | None) -> str:
    if not isinstance(envelope, Mapping):
        return ""
    status = str(envelope.get("status") or "").strip().lower()
    if status == FAILURE_INSUFFICIENT_POINTS:
        return FAILURE_INSUFFICIENT_POINTS
    err = envelope.get("error") or {}
    if isinstance(err, dict):
        code = str(err.get("code") or "").strip().lower()
        if code == FAILURE_INSUFFICIENT_POINTS:
            return FAILURE_INSUFFICIENT_POINTS
        return failure_code_from_error(str(err.get("detail") or ""))
    return failure_code_from_error(str(err or ""))


def insufficient_points_error_text(detail: str = "") -> str:
    body = str(detail or "").strip()
    if body.lower().startswith(FAILURE_INSUFFICIENT_POINTS):
        return body
    return f"{FAILURE_INSUFFICIENT_POINTS}: {body or '点数不足'}"
