"""Outbound redaction applied to every tool result before the model sees it."""
from __future__ import annotations

import re
from collections.abc import Iterable

REDACTED = "[REDACTED]"

_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(
        r"(?i)((?:api[_-]?key|access[_-]?token|secret|password|passwd)"
        r"[\"']?\s*[:=]\s*[\"']?)([^\s\"',;&]{6,})"
    ),
)


class Redactor:
    """Pattern-based scrubbing plus exact literals registered at runtime."""

    def __init__(self, literals: Iterable[str] = ()) -> None:
        self._literals: set[str] = set()
        for literal in literals:
            self.add_literal(literal)

    def add_literal(self, secret: str | None) -> None:
        text = str(secret or "")
        if len(text) >= 6:
            self._literals.add(text)

    def __call__(self, text: str) -> str:
        out = str(text)
        for literal in sorted(self._literals, key=len, reverse=True):
            out = out.replace(literal, REDACTED)
        for pattern in _PATTERNS:
            if pattern.groups >= 2:
                out = pattern.sub(lambda m: m.group(1) + REDACTED, out)
            else:
                out = pattern.sub(REDACTED, out)
        return out
