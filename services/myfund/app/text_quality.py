"""Conservative checks for damaged source text, not a fact/veracity checker."""
from __future__ import annotations

import re


def text_quality_issue(value: str) -> str | None:
    """Reject clear decoding damage without guessing a document's language.

    One quoted replacement character in a long article is not enough to reject
    it. Repeated replacements or binary control bytes are not usable evidence.
    Never try to repair already lossy text by translating/guessing its contents.
    """
    text = str(value or "")
    visible = max(1, len(re.sub(r"\s", "", text)))
    replacements = text.count("\ufffd") + text.count("\ufffe")
    if replacements >= 3 or replacements / visible > 0.02:
        return "encoding_damage"
    controls = sum(ord(char) < 32 and char not in "\n\r\t" for char in text)
    if controls >= 3 or controls / visible > 0.01:
        return "binary_text"
    if sum(text.count(marker) for marker in ("锟斤拷", "ï¿½")) >= 2:
        return "encoding_damage"
    return None
