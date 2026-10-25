# -*- coding: utf-8 -*-
"""Turn long expert Markdown into first-class ``answer.cards`` reader payloads."""
from __future__ import annotations

import re
from typing import Any

from .chat_ask_user import extract_ask_user
from .chat_proposal import strip_display_json

READER_MIN_CHARS = 360
READER_HEADING_MIN_CHARS = 200
READER_MIN_HEADINGS = 2
TOC_LIMIT = 5
EXCERPT_LIMIT = 96
TITLE_LIMIT = 80

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.M)
_BOLD = re.compile(r"[*_`]+")


def extract_headings(markdown: str) -> list[str]:
    titles: list[str] = []
    for match in _HEADING.finditer(markdown or ""):
        title = _plain(match.group(2))
        if title:
            titles.append(title)
    return titles


def is_long_form(markdown: str) -> bool:
    body = str(markdown or "").strip()
    if not body:
        return False
    headings = extract_headings(body)
    n = len(body)
    if n >= READER_MIN_CHARS:
        return True
    if headings and n >= READER_HEADING_MIN_CHARS:
        return True
    return len(headings) >= READER_MIN_HEADINGS


def _plain(text: str) -> str:
    return _BOLD.sub("", str(text or "")).strip()


def _first_paragraph(markdown: str) -> str:
    for block in re.split(r"\n\s*\n", str(markdown or "").strip()):
        line = block.strip()
        if not line or _HEADING.match(line):
            continue
        if line.startswith("```"):
            continue
        first = line.splitlines()[0].strip()
        if first.startswith(("-", "*", ">")):
            first = first.lstrip("-*> ").strip()
        plain = _plain(first)
        if plain:
            return plain
    return ""


def _clip(text: str, limit: int) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def reader_card_from_markdown(markdown: str) -> dict[str, Any] | None:
    body = str(markdown or "").strip()
    if not is_long_form(body):
        return None
    headings = extract_headings(body)
    title = headings[0] if headings else _clip(_first_paragraph(body) or "分析报告", TITLE_LIMIT)
    excerpt = _clip(_first_paragraph(body), EXCERPT_LIMIT)
    toc = [item for item in headings[1:] if item != title][:TOC_LIMIT]
    if not toc:
        toc = [item for item in headings if item != title][:TOC_LIMIT]
    return {
        "type": "reader",
        "kind": "report",
        "title": _clip(title, TITLE_LIMIT) or "分析报告",
        "excerpt": excerpt,
        "toc": toc,
        "markdown": body,
    }


def build_answer_cards(
    text: str, *, allow_reader: bool = True
) -> tuple[str, list[dict[str, Any]]]:
    """Return ``(display_text, cards)``.

    Short answers keep the original body. Long expert Markdown becomes a
    ``reader`` card; ``display_text`` is then a brief lead-in.

    Local / light answers pass ``allow_reader=False`` so length or headings
    never mint a research page-card.
    """
    raw = str(text or "").strip()
    cards: list[dict[str, Any]] = []
    parsed = extract_ask_user(raw)
    if parsed:
        cards.append(
            {
                "type": "ask_user",
                "question": parsed.get("question") or "",
                "choices": list(parsed.get("choices") or []),
            }
        )
    if not allow_reader:
        return raw, cards
    body = strip_display_json(raw).strip()
    reader = reader_card_from_markdown(body)
    if reader:
        cards.insert(0, reader)
        lead = reader.get("excerpt") or reader.get("title") or ""
        return str(lead), cards
    return raw, cards


def reader_markdown_from_cards(cards: Any, fallback: str = "") -> str:
    if not isinstance(cards, list):
        return fallback
    for card in cards:
        if not isinstance(card, dict):
            continue
        if str(card.get("type") or "") != "reader":
            continue
        markdown = str(card.get("markdown") or "").strip()
        if markdown:
            return markdown
    return fallback
